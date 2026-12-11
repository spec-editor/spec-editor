"""HTTP, stdio, and Unix socket server lifecycle, startup, and watchdog helpers."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

from src.config import get_logger
from src.mcp.http_server import BoundedHTTPServer
from src.mcp.restart import (
    EXIT_OK,
    check_supervisor_environment,
    hold_until_running,
    publish_server_started,
    start_pipeline_lifecycle,
)
from src.mcp.server_constants import (
    _LOCALHOST_ONLY,
    _MAX_RESTART_ATTEMPTS,
    _PARENT_WATCHDOG_INTERVAL_SECONDS,
    _RESTART_DELAY_SECONDS,
    _SPEC_EDITOR_DIR,
)
from src.mcp.server_helpers import (
    _is_green_copy,
    _load_local_yaml_dict,
    _log_perf,
    _server_attr,
    _start_plugin_services,
    _stop_plugin_services,
)
from src.mcp.server_http import _MCPHTTPHandler
from src.providers.shared_env_check import report_foreign_environment
from src.tracing import implements, implements_module
from src.ui.adapters.base import IEditorAdapter

if TYPE_CHECKING:
    from src.mcp.server import MCPHandler

implements_module(
    "COM-2932",
    note="HTTP, stdio, and socket server lifecycle extracted from src/mcp/server.py.",
)

logger = get_logger("src.mcp.server")

# ======================================================================
# Stdio transport
# ======================================================================


def run_stdio_server(handler: MCPHandler) -> None:
    """Run MCP server over stdio (JSON-RPC via stdin/stdout)."""
    for line in sys.stdin:
        try:
            request = json.loads(line.strip())
        except json.JSONDecodeError:
            continue

        method = request.get("method", "")
        req_id = request.get("id", 0)
        params = request.get("params", {})

        if method == "shutdown":
            break

        # REQ-001: measure from transport layer entry to response emission
        start = time.perf_counter()
        result = handler.handle_request(method, params)
        _server_attr("_respond_stdio", _respond_stdio)(req_id, result)
        if method == "tools/call":
            _server_attr("_log_perf", _log_perf)(
                params.get("name", ""), (time.perf_counter() - start) * 1000
            )


def _respond_stdio(req_id, result: dict) -> None:
    sys.stdout.write(
        json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "result": result}, ensure_ascii=False
        )
        + "\n"
    )
    sys.stdout.flush()


# ======================================================================
# HTTP server bind and lifecycle
# ======================================================================


@implements("COM-2252")
def _warn_wide_bind(bind_host: str) -> None:
    """Log one network-reachability warning when binding to 0.0.0.0."""
    if bind_host == "0.0.0.0":
        _server_attr("logger", logger).warning(
            "MCP HTTP server binds to 0.0.0.0 and is reachable from the network"
        )


@implements("COM-1043", "REQ-225", note="admission covers every route, including SSE,")
def bind_http_server(
    host: str, port: int, project_path: Path | None = None
) -> BoundedHTTPServer:
    """Bind the HTTP listener (127.0.0.1 unless ``host`` is 0.0.0.0).

    Called before the control agents start, so the port answers while they and
    the projection warm-up come up.


    """
    from src.mcp import gc_maintain

    bind_host = host if host == "0.0.0.0" else _LOCALHOST_ONLY
    server_cls = _server_attr("BoundedHTTPServer", BoundedHTTPServer)
    handler_cls = _server_attr("_MCPHTTPHandler", _MCPHTTPHandler)
    with gc_maintain.report_startup_phase(project_path, "bind"):
        from src.speech import AtlasSpeech

        # plugin requests and clients that never finish sending their headers.
        server = server_cls((bind_host, port), handler_cls)
        server.atlas_speech = AtlasSpeech(project_path)
        return server


@implements("COM-2246")
def _record_engine_url(
    key: str | None, project_path: Path | None, port: int | None
) -> None:
    """Write (``port`` given) or clear (``None``) this server's address in its own record."""
    if not key or project_path is None:
        return
    try:
        from src.config.project_registry import register_engine_url, registry_home

        register_engine_url(
            registry_home(),
            key,
            None if port is None else f"http://127.0.0.1:{port}/mcp",
        )
    except Exception:
        _server_attr("logger", logger).warning(
            "engine_url_record_failed", exc_info=True
        )


@implements("COM-1042")
def _exit_on_startup_error(exc: BaseException) -> NoReturn:
    """A loader error at start-up ends the process: message on stderr, exit 1."""
    print(f"[spec-editor] startup failed: {exc}", file=sys.stderr, flush=True)
    sys.exit(1)


@implements(
    "COM-2753",
    "COM-2753.name_port_holder",
    note="A3: the start failure of a held port names its holder",
)
def _name_port_holder(exc: Exception, port: int) -> Exception:
    """``exc`` with the holder's pid and command added when ``port`` is already held."""
    if not (isinstance(exc, OSError) and exc.errno == errno.EADDRINUSE):
        return exc
    from src.mcp.supervisor import find_port_holder

    found = find_port_holder(port)
    if found is None:
        return exc
    pid, command = found
    return OSError(
        exc.errno, f"{exc.strerror}: port {port} is held by pid {pid}: {command}"
    )


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@implements("COM-2374")
def remove_stale_stack_files(base: Path | None = None) -> None:
    """Remove empty stacks-<pid>.log files of dead processes at server start.

    Non-empty files and files of live pids are kept.


    """
    base = base or _server_attr("_SPEC_EDITOR_DIR", _SPEC_EDITOR_DIR)
    pid_alive = _server_attr("_pid_alive", _pid_alive)
    try:
        for path in base.glob("stacks-*.log"):
            try:
                pid = int(path.stem.removeprefix("stacks-"))
                if path.stat().st_size == 0 and not pid_alive(pid):
                    path.unlink()
            except (ValueError, OSError):
                continue
    except OSError:
        pass


@implements("COM-2373", "COM-2703")
def create_stack_dump_on_signal(base: Path | None = None) -> None:
    """Register SIGUSR1 to dump all thread stacks into
    .spec-editor/diagnostics/stacks-<pid>.log. The file is created only when
    the signal arrives, each dump preceded by a pid and time header.


    """
    base = base or _server_attr("_SPEC_EDITOR_DIR", _SPEC_EDITOR_DIR)

    def _dump(signum: int, frame: Any) -> None:
        from src.profiling import dump_all_thread_stacks

        try:
            target = base / "diagnostics"
            target.mkdir(parents=True, exist_ok=True)
            with open(target / f"stacks-{os.getpid()}.log", "a") as f:
                dump_all_thread_stacks(f)
        except Exception:
            _server_attr("logger", logger).warning("stack_dump_failed", exc_info=True)

    try:
        signal.signal(signal.SIGUSR1, _dump)
    except (AttributeError, ValueError, OSError):
        pass


@implements(
    "REQ-002",
    "DSC-004",
    "COM-1195",
    "COM-1735",
    note="tracing only when the heap profile is opted in.; a stand/copy server never writes the live runtime/mcp-http.json.",
)
def _resolve_ui_port(project_path: Path | None) -> int | None:
    """Resolve the web UI port for CORS allowlisting (COM-2251).

    Honors ``SPEC_EDITOR_UI_PORT`` when explicitly set (e.g. a green test stand
    launched by ``deploy-local.sh`` on its own UI/MCP port pair) before falling
    back to the project registry's blue UI port.
    """
    env_ui_port = os.environ.get("SPEC_EDITOR_UI_PORT", "").strip()
    if env_ui_port:
        try:
            parsed = int(env_ui_port)
            if 1 <= parsed <= 65535:
                return parsed
        except ValueError:
            pass
        _server_attr("logger", logger).warning("ui_port_env_invalid", value=env_ui_port)
    if project_path is not None:
        try:
            from src.config.project_registry import project_ports

            return project_ports(project_path)["ui"]
        except Exception:
            _server_attr("logger", logger).warning(
                "ui_port_lookup_failed", exc_info=True
            )
    return None


def run_http_server(
    handler: MCPHandler,
    host: str,
    port: int,
    project_path: Path | None = None,
    server: BoundedHTTPServer | None = None,
) -> None:
    """Run MCP server over HTTP POST /mcp.

    REQ-002: Defaults to 127.0.0.1 (localhost) for security.
    When ``host`` is explicitly set to ``0.0.0.0`` (e.g. Docker),
    respects the argument to allow container port forwarding.


    """
    bind_host = host if host == "0.0.0.0" else _LOCALHOST_ONLY
    if project_path is not None:
        # COM-2582: before any store is opened.
        from src.runtime_stores import start_stand_stores
        from src.tracing import stamp_build_revision

        start_stand_stores(project_path, stamp_build_revision())
    handler_cls = _server_attr("_MCPHTTPHandler", _MCPHTTPHandler)
    handler_cls.mcp_handler = handler  # type: ignore[assignment]
    resolved_ui_port = _server_attr("_resolve_ui_port", _resolve_ui_port)(project_path)
    if resolved_ui_port is not None:
        handler_cls.ui_port = resolved_ui_port
    _server_attr("_warn_wide_bind", _warn_wide_bind)(bind_host)
    # Operator diagnostics 2026-09-28 (SRC-BUG-142/151): `kill -USR1 <pid>` dumps
    # every thread's Python stack — the only way to see where an in-server
    # worker or the engine sweep is stuck.
    _server_attr("remove_stale_stack_files", remove_stale_stack_files)()
    _server_attr("create_stack_dump_on_signal", create_stack_dump_on_signal)()

    _heap_on = os.environ.get("SPEC_EDITOR_HEAP_PROFILE", "").lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        load_local_yaml = _server_attr("_load_local_yaml_dict", _load_local_yaml_dict)
        _heap_on = (
            _heap_on
            or load_local_yaml(project_path or ".")
            .get("engine", {})
            .get("heap_profile")
            is True
        )
    except Exception:
        pass
    if _heap_on:
        import tracemalloc

        if not tracemalloc.is_tracing():
            tracemalloc.start(3)

    if server is None:
        server = _server_attr("bind_http_server", bind_http_server)(
            host, port, project_path
        )
    print(
        f"[spec-editor] MCP HTTP server listening on http://{bind_host}:{port}/mcp",
        file=sys.stderr,
    )
    print(f"[spec-editor] Read-only: {not handler._writable}", file=sys.stderr)
    print(
        "[spec-editor] Waiting for agent connection... (Ctrl+C to stop)",
        file=sys.stderr,
    )
    # The UI can discover HTTP servers launched with an arbitrary --port.
    record = None
    receipt = None

    if (
        project_path is not None
        and not _server_attr("_is_green_copy", _is_green_copy)()
    ):
        from src.storage.atomic_write import atomic_write_text

        record = Path(project_path) / "runtime" / "mcp-http.json"
        record.parent.mkdir(parents=True, exist_ok=True)
        receipt = json.dumps({"pid": os.getpid(), "port": server.server_address[1]})
        atomic_write_text(record, receipt)
    if not hasattr(server, "atlas_speech"):
        from src.speech import AtlasSpeech

        server.atlas_speech = AtlasSpeech(project_path)
    try:
        server.serve_forever()
    finally:
        server.atlas_speech.close()
        server.server_close()
        if record is not None and record.exists() and record.read_text() == receipt:
            record.unlink()


# ======================================================================
# Parent watchdog (COM-528)
# ======================================================================


@implements("COM-528")
def _start_parent_watchdog() -> None:
    """Exit this process the ordinary way once its parent has disappeared.

    Armed only when the process environment has any ``E2E_*`` variable set
    (e.g. E2E_PROJECT_DIR, E2E_MCP_PORT) — such a server is a fixture spawned
    by an e2e run, and has no other way to notice its runner is gone (crash,
    Ctrl-C, timeout) than polling its own ppid (SRC-BUG-177). A server
    started without E2E_* env is left alone: this watchdog never arms.

    Signals SIGTERM to itself, which a handler installed alongside this
    turns into ``sys.exit(EXIT_OK)`` on the main thread — the same "ordinary
    stop" exit code and path (atexit handlers releasing taken tasks, closing
    connections) any other clean shutdown goes through.
    """
    if not any(key.startswith("E2E_") for key in os.environ):
        return
    if not hasattr(os, "getppid") or not hasattr(signal, "SIGTERM"):
        return

    def _on_sigterm(signum, frame) -> None:
        sys.exit(EXIT_OK)

    signal.signal(signal.SIGTERM, _on_sigterm)

    def _watch() -> None:
        while True:
            interval = _server_attr(
                "_PARENT_WATCHDOG_INTERVAL_SECONDS",
                _PARENT_WATCHDOG_INTERVAL_SECONDS,
            )
            time.sleep(interval)
            if os.getppid() == 1:
                _server_attr("logger", logger).warning(
                    "parent_watchdog_parent_gone", pid=os.getpid()
                )
                signal.raise_signal(signal.SIGTERM)
                return

    threading.Thread(target=_watch, name="parent-watchdog", daemon=True).start()


# ======================================================================
# Auto-restart watchdog (REQ-004)
# ======================================================================


@implements("REQ-004")
def run_with_auto_restart(fn) -> None:
    """Wrap a callable with auto-restart on crash (REQ-004).

    Up to _MAX_RESTART_ATTEMPTS retries with _RESTART_DELAY_SECONDS delay
    between attempts. KeyboardInterrupt (Ctrl+C) is propagated immediately.
    """
    import time

    max_attempts = _server_attr("_MAX_RESTART_ATTEMPTS", _MAX_RESTART_ATTEMPTS)
    restart_delay = _server_attr("_RESTART_DELAY_SECONDS", _RESTART_DELAY_SECONDS)

    for attempt in range(1, max_attempts + 1):
        try:
            fn()
            return  # Clean exit, no restart needed
        except KeyboardInterrupt:
            print("\n[spec-editor] Shutting down...", file=sys.stderr)
            return
        except Exception as exc:
            if attempt < max_attempts:
                print(
                    f"[spec-editor] Server crashed ({exc}). "
                    f"Restarting in {restart_delay}s "
                    f"(attempt {attempt}/{max_attempts})...",
                    file=sys.stderr,
                )
                time.sleep(restart_delay)
            else:
                print(
                    f"[spec-editor] Server crashed ({exc}). "
                    f"Max retries ({max_attempts}) exceeded. Giving up.",
                    file=sys.stderr,
                )
                raise


# ======================================================================
# Entry point and startup phases
# ======================================================================


@implements(
    "COM-990",
    "COM-993",
    "REQ-376",
    "COM-2225",
    "COM-2618",
    "COM-2299",
    note="each restore and any snapshot-version mismatch is journalled.",
)
def restore_projections_on_start(project_path: Path) -> None:
    """Restore every projection from its persisted snapshot
    (``runtime/events.db:journal_projections``, the ``task_records`` state behind
    ``task_records_snapshot``, the seq cache) and fold only the events after
    it — never the whole journal.

    The first warm-up step (COM-2618): every projection is restored before
    the call returns, never in a background thread.
    """
    from src.journal.projections import (
        get_merged_projections,
        migrate_projection_tables,
    )

    # COM-2225: row tables are built and superseded versions dropped here,
    # before the port is bound, never in the first sweep.
    try:
        migrate_projection_tables(project_path)
    except Exception:
        _server_attr("logger", logger).warning(
            "migrate_projection_tables_failed", exc_info=True
        )
    _server_attr("_restore_projections", _restore_projections)(
        project_path, get_merged_projections()
    )


@implements(
    "COM-2724",
    note="even a cold large projection is saved; save small projections now; defer large ones until",
)
def _restore_projections(project_path: Path, projections: dict) -> None:
    """Restore ``projections`` from their snapshots and journal the reports."""
    from src.journal.projections import (
        LARGE_PROJECTION_KEYS,
        ProjectionCache,
        load_projection,
        restore_to_journal_head,
    )
    from src.journal.projections.cache import take_last_save
    from src.journal.reader import JournalReader, hot_window_since
    from src.mcp.gc_maintain import (
        report_projection_restore,
        report_snapshot_mismatch,
    )

    cache = ProjectionCache(project_path)
    # COM-993: journalled after every projection is restored, so the reports
    # never become tail events of the projections still being restored.
    reports: list[tuple[str, dict, tuple | None]] = []
    for key, projection in projections.items():
        cache.mismatch = None  # never report another projection's mismatch
        take_last_save(project_path, key)  # COM-2300: report only this restore's save
        try:
            reader = JournalReader(project_path)
            # Operator hotfix 23.11 (warm-up): presence and the restored cursor are
            # read without assembling a large projection's rows; load_projection
            # below assembles them once (was three times: 39 s -> ~13 s on a copy).
            # COM-2299: existence, last_seq and version from one meta-row read.
            has_snapshot, from_seq, found_version = cache.restore_projection_rows(key)
            if not has_snapshot:
                # No snapshot: cold fold of the hot window only.
                # by the writer only after running, beyond the first sweep.
                cache.get(
                    projection, reader, cold_since_ts=hot_window_since(), save=False
                )
                info = cache.last_restore
            else:
                expected_version = projection.initial().get("version")
                if (
                    key not in LARGE_PROJECTION_KEYS
                    or found_version != expected_version
                ):
                    # Small projection, or another build's version: the full read
                    # picks the right slot and records the mismatch report.
                    _, from_seq = cache._load(projection)
                started = time.perf_counter()
                load_projection(project_path, key)
                info = {
                    "restored_from_seq": from_seq,
                    "tail_events": max(0, reader.last_seq() - from_seq),
                    "fold_ms": round((time.perf_counter() - started) * 1000, 1),
                    "full_fold": from_seq == 0,
                }
            if info is cache.last_restore:
                load_projection(project_path, key)
            reports.append(
                (key, {**info, **take_last_save(project_path, key)}, cache.mismatch)
            )
        except Exception:
            _server_attr("logger", logger).debug(
                "restore_projection_failed key=%s", key, exc_info=True
            )
    # running so their save never precedes the first engine sweep.
    try:
        restore_to_journal_head(project_path, large=False)
    except Exception:
        _server_attr("logger", logger).debug(
            "restore_to_journal_head_failed", exc_info=True
        )
    for key, info, mismatch in reports:
        if mismatch is not None:
            report_snapshot_mismatch(project_path, key, *mismatch)
        report_projection_restore(project_path, key, **info)


def _startup_stream_store(project_path: Path):
    """Read-only view of the raw queue address (``keys``/``length``/``pending``), or None
    when no redis address is configured or reachable. Never renames or deletes."""
    try:
        import os

        import redis

        url = os.environ.get("SPEC_EDITOR_QUEUE_URL", "")
        local_yaml = Path(project_path) / "local.yaml"
        if not url and local_yaml.exists():
            from src.config.layered_settings import read_project_settings

            url = (read_project_settings(local_yaml.parent)).get("queue_url", "")
        if "redis" not in url:
            return None
        client = redis.Redis.from_url(url.split("?")[0])
        client.ping()
    except Exception:
        return None

    class _Store:
        def keys(self, pattern: str) -> list[str]:
            return [k.decode() for k in client.scan_iter(pattern, _type="stream")]

        def length(self, key: str) -> int:
            return int(client.xlen(key))

        def pending(self, key: str) -> int:
            return sum(int(g.get("pending", 0)) for g in client.xinfo_groups(key))

    return _Store()


@implements("COM-2170")
def _run_warmup_reporting_crash(project_path: Path | None, handler: Any = None) -> None:
    """Run the warm-up thread body; an exception is journalled as
    ``server/warmup_crashed {error}`` so the release check sees it at once.


    """
    try:
        _server_attr("_run_startup_phases", _run_startup_phases)(project_path, handler)
    except BaseException as exc:
        _server_attr("logger", logger).error("projection_warmup_crashed", exc_info=True)
        if project_path is not None:
            with contextlib.suppress(Exception):
                from src.tracing import emit_op_event

                emit_op_event(
                    "server/warmup_crashed",
                    "error",
                    "projection warm-up crashed",
                    {"error": f"{type(exc).__name__}: {exc}"},
                    project_path=str(project_path),
                    element_id="COM-2170",
                    delivery=True,
                    operation="server/warmup_crashed",
                    outcome="error",
                )
        raise


@implements(
    "COM-981",
    "COM-1522",
    "COM-1537",
    "COM-2040.recreate_validation_store",
    "COM-2617",
    "COM-2741",
    "COM-2620.raise_starting_overrun_incident",
    "COM-2690",
    "COM-2724",
    note="the first atlas snapshot is built in the warm-up.; running is entered only once every step is done.; compact before the engine starts.; checked periodically until running.; warm-up includes the first sweep and the",
)
def _run_startup_phases(project_path: Path | None, handler: Any = None) -> None:
    """The start-up phases — schema check, then the warm-up steps of
    :func:`_warmup_steps` run one after another while the pipeline is
    starting (COM-2618) — each phase journalled as ``server/starting``;
    ``bind`` is journalled by :func:`run_http_server`. The initial fold runs
    in chunks with the GC enabled and is frozen afterwards (COM-992).

    """
    from src.config.project_identity import ensure_project_identity
    from src.mcp import gc_maintain

    if project_path is not None:
        # COM-2582: a stand of a non-released build opens its own copy of the stores.
        from src.runtime_stores import start_stand_stores
        from src.tracing import stamp_build_revision

        start_stand_stores(project_path, stamp_build_revision())
        # COM-1371: the server process binds its project before its first
        # traced call (ensure_project_identity emits); without this the green
        # stand died at start-up with «process project is not bound» and never
        # answered /capabilities (SRC-BUG-513, 14.10 23:32).
        from src.tracing import bind_process_project, resolve_native_core

        # Validates the selection only; the control-loop claim installs (COM-1623).
        resolve_native_core(bind_process_project(project_path), control=None)
        stream_store = _server_attr("_startup_stream_store", _startup_stream_store)
        ensure_project_identity(project_path, store=stream_store(project_path))
        with gc_maintain.report_startup_phase(project_path, "schema_check"):
            try:
                from src.journal import store as _journal_store
                from src.legacy_db import migrated

                _conn = (
                    None
                    if migrated(project_path)
                    else _journal_store.connect(project_path, create=False)
                )
                if _conn is not None:
                    _conn.close()
                    _journal_store.compact_journal_at_start(project_path)
            except Exception:
                _server_attr("logger", logger).debug(
                    "gc_schema_check_failed", exc_info=True
                )

        try:
            from src.mcp.validation_requests import recreate_validation_store
            from src.runtime_stores import store_root

            store = (
                store_root(project_path)
                / ".spec-editor"
                / "validation-requests.sqlite3"
            )
            recreate_validation_store(store)
        except Exception:
            _server_attr("logger", logger).warning(
                "validation_store_recreate_failed", exc_info=True
            )

    if project_path is None:
        with gc_maintain.report_startup_phase(project_path, "projections"):
            gc_maintain.gc_maintain("freeze")
        return

    from src.mcp.restart import (
        PIPELINE_STARTING,
        get_pipeline_lifecycle,
        measured_startup_seconds,
        start_pipeline_lifecycle,
        watch_starting_overrun,
    )

    lifecycle = get_pipeline_lifecycle(project_path)
    if lifecycle.state != PIPELINE_STARTING:
        lifecycle = start_pipeline_lifecycle(project_path)
    watch_starting_overrun(lifecycle, measured_startup_seconds(project_path))
    warmup_steps_fn = _server_attr("_warmup_steps", _warmup_steps)
    lifecycle.run_warmup_steps(warmup_steps_fn(project_path, handler))
    # transition to running. Only then may the writer save large projections.
    from src.mcp.restart import PIPELINE_RUNNING

    if lifecycle.state == PIPELINE_RUNNING:
        from src.journal.projections import start_projection_writer

        start_projection_writer(project_path)


@implements("COM-2618")
def _warmup_steps(project_path: Path, handler: Any = None) -> dict[str, Any]:
    """The warm-up steps run one after another by
    :meth:`PipelineLifecycle.run_warmup_steps`: restore the projections,
    catch up the journal tail after the snapshot, build the model indexes,
    one engine sweep. None of them runs in a thread of its own."""
    from src.mcp import gc_maintain
    from src.mcp.restart import (
        WARMUP_BUILD_INDEXES,
        WARMUP_CATCH_UP_JOURNAL,
        WARMUP_FIRST_SWEEP,
        WARMUP_RESTORE_PROJECTIONS,
    )

    def restore() -> None:
        restore_fn = _server_attr(
            "restore_projections_on_start", restore_projections_on_start
        )
        with gc_maintain.report_startup_phase(project_path, "journal_fold"):
            gc_maintain.startup_fold(lambda: restore_fn(project_path))

    def catch_up() -> None:
        # Events journalled while the snapshots were restored fold in here.
        from src.journal.projections import get_merged_projections, load_projection

        for key in get_merged_projections():
            try:
                load_projection(project_path, key)
            except Exception:
                _server_attr("logger", logger).debug(
                    "journal_tail_catch_up_failed key=%s", key, exc_info=True
                )

    def build_indexes() -> None:
        with gc_maintain.report_startup_phase(project_path, "projections"):
            gc_maintain.gc_maintain("freeze")
        if handler is None:
            return
        with gc_maintain.report_startup_phase(project_path, "snapshot"):
            try:
                from src.mcp.atlas_snapshot import snapshot_bytes

                state = handler._get_state(str(project_path))
                snapshot_bytes(
                    state["storage"],
                    state["methodology"].methodology,
                    Path(state["project_path"]),
                )
            except Exception:
                _server_attr("logger", logger).warning(
                    "snapshot_warmup_failed", exc_info=True
                )

    def first_sweep() -> None:
        from src.extensions.registry import get_extension

        get_extension("delivery").first_engine_sweep(str(project_path))

    return {
        WARMUP_RESTORE_PROJECTIONS: restore,
        WARMUP_CATCH_UP_JOURNAL: catch_up,
        WARMUP_BUILD_INDEXES: build_indexes,
        WARMUP_FIRST_SWEEP: first_sweep,
    }


@implements(
    "REQ-002",
    "COM-1361",
    "COM-1537",
    "COM-1623",
    "COM-877",
    "COM-128",
    "COM-1043",
    "COM-1677",
    "COM-1148",
    "COM-2246",
    "COM-2794.report_foreign_environment",
    note=").; a file the release step refuses is refused here too.; resident duty remedies, reports and escalation proposals.; the control server owns the events.db writer;; the record holds the address while we serve.",
)
def mcp_server(
    path: str | None = None,
    transport: str = "stdio",
    port: int | None = None,
    read_only: bool = False,
    host: str = "127.0.0.1",
    socket: str = "",
    adapter: IEditorAdapter | None = None,
    key: str | None = None,
) -> None:
    """Start MCP server with specified transport and mode.

    Serves exactly one registered project, started by ``key``; without a key
    it refuses to start (

    Args:
        path: Path to spec-editor project directory
        transport: "stdio" (default) or "http"
        port: HTTP port (default: the project record's MCP port, COM-2056)
        read_only: If True, only read-only tools are registered (HTTP only)
        host: HTTP bind address; the server binds to 127.0.0.1 and binds to
            0.0.0.0 only when given explicitly, for containers (REQ-002)
        adapter: EditorAdapter instance (default: StandaloneAdapter)
    """
    exit_on_error = _server_attr("_exit_on_startup_error", _exit_on_startup_error)
    is_green = _server_attr("_is_green_copy", _is_green_copy)
    log = _server_attr("logger", logger)

    if not key:
        exit_on_error(ValueError("engine needs a project key"))
        raise RuntimeError("engine needs a project key")
    project_path = Path(path).resolve() if path else None
    if port is None and transport == "http" and project_path is not None:
        from src.config.project_registry import project_ports

        port = project_ports(project_path)["mcp"]
    elif port is not None and transport == "http" and project_path is not None:
        from src.config.project_registry import record_project_port, registry_home

        record_project_port(registry_home(), key, "mcp", port)  # COM-2056: as given
    if project_path is not None:
        # COM-1371: bind before ANY emit of this process (the start-up phases
        # bind too, but the first journal writes happen earlier) — SRC-BUG-513.
        from src.tracing import bind_process_project

        bind_process_project(project_path)
        if transport == "http" and not is_green():
            # SRC-BUG-1792: the blue control server is the only model writer;
            # marked before any store opens, so it never takes a remote storage.
            from src.storage.filesystem import mark_storage_owner

            mark_storage_owner(project_path)
        from src.tracing import resolve_native_core

        # The control-loop claim installs; this only validates (COM-1623).
        resolve_native_core(project_path, control=None)

        from src.config.release_config_check import refuse_unloadable_config

        try:
            refuse_unloadable_config(project_path, process="server")
        except Exception as exc:
            exit_on_error(exc)

    # For stdio, always full access (local, no security risk)
    writable = True if transport == "stdio" else not read_only

    handler_cls = _server_attr("MCPHandler", None)
    if handler_cls is None:
        from src.mcp.server import MCPHandler

        handler_cls = MCPHandler

    try:
        handler = handler_cls(
            project_path=project_path,
            writable=writable,
            adapter=adapter,
            project_key=key,
        )
    except Exception as exc:
        exit_on_error(exc)

    # Bind the listener before the control agents (plugin services) start.
    http_server = None
    if transport == "http":
        bind_fn = _server_attr("bind_http_server", bind_http_server)
        name_holder = _server_attr("_name_port_holder", _name_port_holder)
        try:
            http_server = bind_fn(host, cast(int, port), project_path)
        except Exception as exc:
            exit_on_error(name_holder(exc, cast(int, port)))

    # Pre-declared so it's always bound below, even if resolving it raises
    # — `_start_plugin_services` (phase 11.1, further down) reuses it.
    storage = None
    try:
        if project_path is not None:
            state = handler._get_state(str(project_path))
            storage = state.get("storage")
    except Exception:
        log.warning("mcp_server_storage_resolve_failed", exc_info=True)

    # ── server/restarted — announce this process BEFORE any background
    #    service is started, i.e. before a single new task can be claimed:
    #    the event says why the server came back (the reason/bundle hash
    #    the previous process left in its restart handoff, or
    #    "cold_start"), and what that process exited with. HTTP only —
    #    it's the long-lived, supervised transport; a stdio server is
    #    started and stopped by the editor per session and has no restart
    #    protocol to report on. See src/mcp/restart.py (
    if transport == "http" and project_path is not None and not is_green():
        _server_attr("publish_server_started", publish_server_started)(project_path)
        _server_attr("check_supervisor_environment", check_supervisor_environment)()
        try:
            _server_attr("report_foreign_environment", report_foreign_environment)(
                project_path
            )
        except Exception:
            log.warning("mcp_server_shared_env_check_failed", exc_info=True)
    if project_path is not None and not is_green():
        # COM-2617: a server start enters starting, before any service starts.
        _server_attr("start_pipeline_lifecycle", start_pipeline_lifecycle)(project_path)

    # ── COM-307: which revision of the blue (control) copy this process is
    #    running goes on the timeline at start, next to the restart reason
    #    above — the one place "what code is the pipeline executing" can be
    #    read without guessing. A project with no blue copy configured is
    #    journalled with an empty revision rather than silently, and a
    #    failure to journal it never blocks the start. A green-copy stand
    #    (SPEC_EDITOR_COPY=green) never overwrites the blue server's record.
    if project_path is not None and not is_green():
        try:
            from src.extensions.registry import get_extension

            get_extension("delivery").publish_running_revision(project_path)
        except Exception:
            log.warning("mcp_server_blue_revision_publish_failed", exc_info=True)

    # ── Plugin services — a plugin's own background services (e.g. an
    #    in-server runner/worker manager) register and start here, see
    #    SpecEditorPlugin.register_services — called
    #    for every plugin after core startup (each plugin decides for
    #    itself, from ServiceContext, whether it has anything to start),
    #    stopped on interpreter exit. See SpecEditorPlugin.register_services.
    try:
        _server_attr("_start_plugin_services", _start_plugin_services)(
            project_path, storage, transport, writable
        )
        import atexit

        atexit.register(_server_attr("_stop_plugin_services", _stop_plugin_services))
    except Exception:
        log.warning("plugin_services_startup_failed", exc_info=True)

    # ── Journal->SSE bridge — republishes journal events (written by
    #    plugins, CLI commands, the pipeline runner, agents — anything that
    #    doesn't call sse_hub.notify(...) directly) as SSE, so connected
    #    clients still see them. HTTP only: that's the only transport with
    #    an /events endpoint for anyone to be listening on. Stopped on
    #    interpreter exit, same as plugin services above.
    if transport == "http" and project_path is not None:
        try:
            handler.start_journal_bridge(str(project_path))
            import atexit

            atexit.register(handler.stop_journal_bridge)
        except Exception:
            log.warning("journal_sse_bridge_startup_failed", exc_info=True)

    _server_attr("_start_parent_watchdog", _start_parent_watchdog)()

    from src.mcp import gc_maintain

    # Projection warm-up runs after the bind; http only, otherwise inline.

    if transport == "http":
        threading.Thread(
            target=_server_attr(
                "_run_warmup_reporting_crash", _run_warmup_reporting_crash
            ),
            args=(project_path, handler),
            name="projection-warmup",
            daemon=True,
        ).start()
    else:
        _server_attr("_run_startup_phases", _run_startup_phases)(project_path, handler)

    def _idle_gc_loop() -> None:
        while True:
            time.sleep(gc_maintain.IDLE_AFTER_S)
            gc_maintain.collect_if_idle()

    # COM-2619: maintenance threads start their work only once the pipeline is running.
    hold_fn = _server_attr("hold_until_running", hold_until_running)
    threading.Thread(
        target=(
            _idle_gc_loop
            if project_path is None
            else hold_fn(project_path, _idle_gc_loop)
        ),
        name="gc-idle",
        daemon=True,
    ).start()

    if transport == "http" and project_path is not None and not is_green():
        from src.agents.operator_on_duty import start_duty_loop

        start_duty_loop(project_path)

    obs_marks_stop = threading.Event()
    if project_path is not None:
        from src.journal.store import (
            claim_journal_writer,
            drain_journal_spill,
            run_hourly_archive,
            take_store_ownership,
        )

        if transport == "http" and not is_green():
            take_store_ownership(project_path)  # the blue server re-takes events.owner

        # other processes spill and the owner drains their spill files.
        if transport == "http" and claim_journal_writer(project_path):

            def _drain_spill_loop() -> None:
                while True:
                    try:
                        drain_journal_spill(project_path)
                    except Exception:
                        _server_attr("logger", logger).warning(
                            "journal_spill_drain_failed", exc_info=True
                        )
                    time.sleep(1.0)

            threading.Thread(
                target=_drain_spill_loop, name="journal-spill-drain", daemon=True
            ).start()
        if transport == "http":

            def _observation_marks_loop() -> None:
                from src.services.observation_marks import (
                    OBSERVATION_MARKS_INTERVAL_S,
                    flush_observation_marks,
                    refresh_armed_from_live_marks,
                )

                if obs_marks_stop.is_set():
                    return
                try:
                    refresh_armed_from_live_marks(project_path)
                except Exception:
                    _server_attr("logger", logger).warning(
                        "observation_marks_startup_refresh_failed", exc_info=True
                    )
                while not obs_marks_stop.wait(OBSERVATION_MARKS_INTERVAL_S):
                    try:
                        flush_observation_marks(
                            project_path,
                            record_marks=not is_green(),
                            refresh=True,
                        )
                    except Exception:
                        _server_attr("logger", logger).warning(
                            "observation_marks_cycle_failed", exc_info=True
                        )

            threading.Thread(
                target=hold_fn(project_path, _observation_marks_loop),
                name="observation-marks",
                daemon=True,
            ).start()
        if transport == "http" and not is_green():

            @implements("COM-1677", note="duty cycle every CADENCE_S.")
            def _duty_loop() -> None:
                """"""
                from src.agents.duty_runtime import CADENCE_S
                from src.agents.operator_on_duty import (
                    build_duty_agent,
                    run_duty_proposals,
                )
                from src.agents.questions import QuestionList

                while True:
                    time.sleep(CADENCE_S)
                    try:
                        run_duty_proposals(
                            QuestionList(project_path),
                            build_duty_agent(project_path),
                        )
                    except Exception:
                        _server_attr("logger", logger).warning(
                            "duty_cycle_failed", exc_info=True
                        )

            threading.Thread(
                target=hold_fn(project_path, _duty_loop),
                name="operator-on-duty",
                daemon=True,
            ).start()
        from src.mcp.loop_down import start_loop_down_watch

        start_loop_down_watch(str(project_path))
        threading.Thread(
            target=hold_fn(project_path, run_hourly_archive),
            args=(str(project_path),),
            name="archive-hot-events",
            daemon=True,
        ).start()

    auto_restart = _server_attr("run_with_auto_restart", run_with_auto_restart)
    record_url = _server_attr("_record_engine_url", _record_engine_url)

    if transport == "http":
        record_url(key, project_path, port)
        try:
            http_runner = _server_attr("run_http_server", run_http_server)
            auto_restart(
                lambda: http_runner(
                    handler, host, cast(int, port), project_path, http_server
                )
            )
        finally:
            obs_marks_stop.set()
            record_url(key, project_path, None)
    elif transport == "socket":
        socket_runner = _server_attr("_run_socket_server", _run_socket_server)
        auto_restart(lambda: socket_runner(handler, socket))
    else:
        stdio_runner = _server_attr("run_stdio_server", run_stdio_server)
        auto_restart(lambda: stdio_runner(handler))


def _run_socket_server(handler, socket_path: str) -> None:
    """Run MCP server on a Unix domain socket."""
    import asyncio
    import os as _os

    if not socket_path:
        raise ValueError("socket path required for socket transport")

    # Remove stale socket
    if _os.path.exists(socket_path):
        _os.unlink(socket_path)

    async def _handle_client(reader, writer):
        # REQ-001: measure from transport layer entry to response emission
        start = time.perf_counter()
        data = await reader.read(65536)
        if not data:
            writer.close()
            return
        try:
            request = json.loads(data.decode())
            method = request.get("method", "")
            params = request.get("params", {})
            response = handler.handle_request(request)
            writer.write(json.dumps(response).encode() + b"\n")
        except Exception as exc:
            method = ""
            params = {}
            writer.write(
                json.dumps(
                    {"jsonrpc": "2.0", "error": {"code": -32603, "message": str(exc)}}
                ).encode()
                + b"\n"
            )
        await writer.drain()
        writer.close()
        if method == "tools/call":
            _server_attr("_log_perf", _log_perf)(
                params.get("name", ""), (time.perf_counter() - start) * 1000
            )

    async def _serve():
        server = await asyncio.start_unix_server(_handle_client, path=socket_path)
        print(f"MCP socket: {socket_path}", flush=True)
        async with server:
            await server.serve_forever()

    asyncio.run(_serve())
