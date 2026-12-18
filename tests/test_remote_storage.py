"""SRC-BUG-1792: one model writer — other processes reach the server's storage over MCP."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.config.layered_settings import storage_client_settings
from src.storage import filesystem as fs
from src.storage import remote
from src.storage.filesystem import FilesystemStorage
from src.storage.models import (
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementStatus,
)
from src.tracing import verifies


@pytest.fixture()
def owned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A project whose storage this test process owns, plus a RemoteStorage wired to it.

    The HTTP hop is replaced by a direct call of the server-side handler, so the
    test covers the whole encode → execute → decode round trip of every operation.
    """
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    store = FilesystemStorage(tmp_path)
    fs.mark_storage_owner(tmp_path)
    calls: list[str] = []

    def fake_post(port: int, body: bytes, timeout: float) -> dict:
        arguments = json.loads(body)["params"]["arguments"]
        calls.append(arguments["op"])
        return remote.handle_storage_call(tmp_path, arguments, store)

    monkeypatch.setattr(remote, "_post", fake_post)
    client = remote.RemoteStorage(tmp_path, port=1, retry_s=0)
    return store, client, calls


def _module(element_id: str = "MOD-001", title: str = "Storage") -> Element:
    return Element(
        id=element_id,
        aspect="modules",
        element_type="module",
        title=title,
        status=ElementStatus.DRAFT,
    )


def test_write_and_read_run_in_the_owning_storage(owned) -> None:
    store, client, calls = owned
    result = client.write_element(_module(), intent="create", actor="devops")
    assert result.element_id == "MOD-001"
    assert store.read_element("MOD-001").title == "Storage"
    assert client.read_element("MOD-001").title == "Storage"
    assert calls == ["write_element", "read_element"]


def test_listing_operations_round_trip(owned) -> None:
    store, client, _ = owned
    store.write_element(_module("MOD-001", "Alpha"), intent="create")
    store.write_element(_module("MOD-002", "Beta"), intent="create")
    assert [s.id for s in client.list_all()] == [s.id for s in store.list_all()]
    assert [s.id for s in client.list_aspect("modules")] == [
        s.id for s in store.list_aspect("modules")
    ]
    assert [s.id for s in client.search("Beta")] == [s.id for s in store.search("Beta")]
    assert client.count_all() == 2 and client.count_aspect("modules") == 2
    assert client.exists("MOD-002") and not client.exists("MOD-999")
    assert client.get_element_path("MOD-001") == store.get_element_path("MOD-001")
    assert client.current_revision() == store.current_revision()
    assert set(client.get_summaries(["MOD-001"])) == {"MOD-001"}
    assert client.refresh_if_changed() is False


def test_storage_errors_are_raised_as_the_same_class(owned) -> None:
    store, client, _ = owned
    store.write_element(_module(), intent="create")
    with pytest.raises(ElementIdConflictError):
        client.write_element(_module(), intent="create")
    with pytest.raises(ElementNotFoundForUpdateError):
        client.write_element(_module("MOD-404"), intent="update")
    with pytest.raises(KeyError):
        client.read_element("MOD-404")


def test_bad_token_and_unknown_operation_are_refused(owned, tmp_path: Path) -> None:
    store, _, _ = owned
    token = remote.ensure_token(tmp_path)
    bad = remote.handle_storage_call(tmp_path, {"op": "list_all", "token": "x"}, store)
    assert bad["status"] == "error" and "bad token" in bad["error"]["message"]
    unknown = remote.handle_storage_call(
        tmp_path, {"op": "relocate_misplaced", "token": token}, store
    )
    assert (
        unknown["status"] == "error"
        and "unknown operation" in unknown["error"]["message"]
    )


def test_a_process_that_does_not_own_the_model_refuses_calls(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    token = remote.ensure_token(tmp_path)
    reply = remote.handle_storage_call(tmp_path, {"op": "list_all", "token": token})
    assert reply["status"] == "error" and "does not own" in reply["error"]["message"]


def test_factory_gives_non_owners_the_remote_storage(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", "1")
    remote.ensure_token(tmp_path)
    monkeypatch.setattr(remote, "server_port", lambda project_path: 8088)
    assert isinstance(fs.shared_storage(tmp_path), remote.RemoteStorage)


def test_factory_keeps_the_owner_and_serverless_processes_local(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", "1")
    monkeypatch.setattr(remote, "server_port", lambda project_path: None)
    remote.ensure_token(tmp_path)
    assert isinstance(fs.shared_storage(tmp_path), FilesystemStorage)  # no server runs
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setattr(remote, "server_port", lambda project_path: 8088)
    fs.mark_storage_owner(tmp_path)
    assert isinstance(fs.shared_storage(tmp_path), FilesystemStorage)  # the owner


def test_switch_off_keeps_every_process_local(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", "0")
    remote.ensure_token(tmp_path)
    monkeypatch.setattr(remote, "server_port", lambda project_path: 8088)
    assert isinstance(fs.shared_storage(tmp_path), FilesystemStorage)


def test_a_storage_error_marked_is_error_reaches_the_caller() -> None:
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(
                            {
                                "status": "error",
                                "error": {
                                    "type": "ElementIdConflictError",
                                    "module": "src.storage.models",
                                    "message": "exists",
                                    "attrs": {"element_id": "MOD-001"},
                                },
                            }
                        ),
                    }
                ],
            },
        }
    )
    reply = remote.reply_from_body(body)
    assert reply["status"] == "error"
    with pytest.raises(ElementIdConflictError):
        remote._reraise(reply["error"])
    sse = "event: message\ndata: " + body + "\n\n"
    assert remote.reply_from_body(sse)["status"] == "error"


def test_an_unreachable_server_fails_the_call_and_never_writes_locally(
    tmp_path: Path, monkeypatch
) -> None:
    remote.ensure_token(tmp_path)

    def refused(port: int, body: bytes, timeout: float) -> dict:
        raise ConnectionRefusedError("down")

    monkeypatch.setattr(remote, "_post", refused)
    monkeypatch.setattr(remote, "server_port", lambda project_path: None)
    client = remote.RemoteStorage(tmp_path, port=1, retry_s=0)
    with pytest.raises(remote.RemoteStorageError):
        client.write_element(_module(), intent="create")
    assert not (tmp_path / "aspects").exists()


@verifies("COM-3017")
def test_remote_storage_default_and_serverless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", raising=False)
    monkeypatch.setenv("SPEC_EDITOR_STORAGE_REMOTE_RETRY_S", "0")
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})

    # 1. Remote client routing is enabled by default.
    assert storage_client_settings(tmp_path)["storage_remote_clients"] == 1.0

    # 2. Non-server process routes through RemoteStorage -> handle_storage_call by default.
    server_dir = tmp_path / "server_project"
    server_dir.mkdir()
    server_store = FilesystemStorage(server_dir)
    remote.ensure_token(server_dir)
    monkeypatch.setattr(remote, "server_port", lambda project_path: 8088)

    calls: list[str] = []

    def fake_post(port: int, body: bytes, timeout: float) -> dict:
        arguments = json.loads(body)["params"]["arguments"]
        calls.append(arguments["op"])
        fs.mark_storage_owner(server_dir)
        try:
            return remote.handle_storage_call(server_dir, arguments, server_store)
        finally:
            fs._STORAGE_OWNER.clear()

    monkeypatch.setattr(remote, "_post", fake_post)
    client = fs.shared_storage(server_dir)
    assert isinstance(client, remote.RemoteStorage)
    result = client.write_element(
        _module("MOD-001", "DefaultRemote"), intent="create", actor="agent"
    )
    assert result.element_id == "MOD-001"
    assert client.read_element("MOD-001").title == "DefaultRemote"
    assert server_store.read_element("MOD-001").title == "DefaultRemote"
    assert calls == ["write_element", "read_element"]

    # 3. Unreachable server never falls back to local writes.
    unreachable_dir = tmp_path / "unreachable_project"
    unreachable_dir.mkdir()
    remote.ensure_token(unreachable_dir)
    (unreachable_dir / "runtime" / "mcp-http.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 8088}), encoding="utf-8"
    )

    def refused(port: int, body: bytes, timeout: float) -> dict:
        raise ConnectionRefusedError("down")

    monkeypatch.setattr(remote, "_post", refused)
    monkeypatch.setattr(remote, "server_port", lambda project_path: None)
    unreachable_client = fs.shared_storage(unreachable_dir)
    assert isinstance(unreachable_client, remote.RemoteStorage)
    with pytest.raises(remote.RemoteStorageError):
        unreachable_client.write_element(
            _module("MOD-002", "NoFallback"), intent="create"
        )
    assert not (unreachable_dir / "aspects").exists()

    # Errors from connect_remote propagate instead of falling back to FilesystemStorage.
    broken_dir = tmp_path / "broken_project"
    broken_dir.mkdir()
    monkeypatch.setattr(
        remote,
        "connect_remote",
        lambda project_path, retry_s: (_ for _ in ()).throw(
            remote.RemoteStorageError("server unreachable")
        ),
    )
    with pytest.raises(remote.RemoteStorageError):
        fs.shared_storage(broken_dir)
    assert not (broken_dir / "aspects").exists()

    # 4. With no running server, CLI opens local FilesystemStorage as sole writer.
    monkeypatch.undo()
    monkeypatch.delenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", raising=False)
    monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
    monkeypatch.setattr(fs, "_shared_storage_cache", {})
    monkeypatch.setattr(remote, "server_port", lambda project_path: None)

    serverless_dir = tmp_path / "serverless_project"
    serverless_dir.mkdir()
    remote.ensure_token(serverless_dir)
    local = fs.shared_storage(serverless_dir)
    assert isinstance(local, FilesystemStorage)
    local.write_element(_module("MOD-003", "ServerlessCLI"), intent="create")
    assert local.read_element("MOD-003").title == "ServerlessCLI"

    # 5. The owning server process always opens local FilesystemStorage.
    owner_dir = tmp_path / "owner_project"
    owner_dir.mkdir()
    monkeypatch.setattr(remote, "server_port", lambda project_path: 8088)
    fs.mark_storage_owner(owner_dir)
    assert isinstance(fs.shared_storage(owner_dir), FilesystemStorage)


def test_remote_element_location_falls_back_to_get_element_path(tmp_path, monkeypatch):
    remote.ensure_token(tmp_path)
    client = remote.RemoteStorage(tmp_path, port=8088, retry_s=0.1)

    def _call(op: str, **args):
        if op == "element_location":
            raise remote.RemoteStorageError(
                "storage_call refused: unknown operation 'element_location'"
            )
        if op == "get_element_path":
            return "modules/MOD-004.md" if args["element_id"] == "MOD-004" else None
        raise AssertionError(f"Unexpected op: {op}")

    monkeypatch.setattr(client, "_call", _call)
    assert client.element_location("MOD-004") == str(
        tmp_path / "aspects" / "modules/MOD-004.md"
    )
    assert client.element_location("MISSING") is None

    def _other_error(op: str, **args):
        raise remote.RemoteStorageError("server unreachable")

    monkeypatch.setattr(client, "_call", _other_error)
    with pytest.raises(remote.RemoteStorageError, match="server unreachable"):
        client.element_location("MOD-004")


def _se_server_binary() -> Path:
    import subprocess

    repo_root = Path(__file__).resolve().parent.parent
    for profile in ("debug", "release"):
        candidate = repo_root / "target" / profile / "se-server"
        if candidate.is_file():
            return candidate
    subprocess.run(
        ["cargo", "build", "-p", "se-server"],
        cwd=repo_root,
        check=True,
    )
    candidate = repo_root / "target" / "debug" / "se-server"
    assert candidate.is_file(), f"se-server binary not built at {candidate}"
    return candidate


def _start_se_server(project_dir: Path):
    import subprocess
    import time

    binary = _se_server_binary()
    proc = subprocess.Popen(
        [
            str(binary),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--project",
            str(project_dir),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    record_path = project_dir / "runtime" / "mcp-http.json"
    token_file = remote.token_path(project_dir)
    deadline = time.monotonic() + 10.0
    port: int | None = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise AssertionError(
                f"se-server exited early ({proc.returncode}): {out!r} {err!r}"
            )
        if record_path.is_file() and token_file.is_file():
            try:
                data = json.loads(record_path.read_text(encoding="utf-8"))
                port = int(data["port"])
                if port > 0:
                    break
            except (OSError, ValueError, KeyError):
                pass
        time.sleep(0.05)
    assert port is not None, "se-server did not publish runtime/mcp-http.json in time"
    return proc, port


def _stop_se_server(proc) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except Exception:
        proc.kill()
        proc.wait(timeout=5)


@verifies("COM-3071")
def test_se_server_http_storage_call(tmp_path: Path) -> None:
    proc, port = _start_se_server(tmp_path)
    try:
        client = remote.RemoteStorage(tmp_path, port=port, retry_s=2.0)

        created = client.write_element(
            _module("MOD-001", "Native Storage"),
            intent="create",
            actor="tester",
        )
        assert created.element_id == "MOD-001"
        assert client.read_element("MOD-001").title == "Native Storage"

        # Error classes match handle_storage_call contract.
        with pytest.raises(ElementIdConflictError):
            client.write_element(_module("MOD-001", "Dup"), intent="create")
        with pytest.raises(ElementNotFoundForUpdateError):
            client.write_element(_module("MOD-404", "Missing"), intent="update")
        with pytest.raises(KeyError):
            client.read_element("MOD-404")

        # Update + secondary element + listing/search/path/id operations.
        client.write_element(
            _module("MOD-001", "Updated Native Storage"),
            intent="update",
            actor="tester",
        )
        assert client.read_element("MOD-001").title == "Updated Native Storage"
        client.write_element(_module("MOD-002", "Beta Module"), intent="create")

        assert {s.id for s in client.list_all()} == {"MOD-001", "MOD-002"}
        assert {s.id for s in client.list_aspect("modules")} == {"MOD-001", "MOD-002"}
        assert {s.id for s in client.list_by_type("modules", "module")} == {
            "MOD-001",
            "MOD-002",
        }
        assert [s.id for s in client.search("Beta")] == ["MOD-002"]
        assert client.count_all() == 2
        assert client.count_aspect("modules") == 2
        assert client.exists("MOD-002") and not client.exists("MOD-999")
        assert client.get_element_path("MOD-001") == "modules/MOD-001.md"
        assert set(client.get_element_paths()) == {"MOD-001", "MOD-002"}
        assert client.element_location("MOD-001") is not None
        assert set(client.get_summaries(["MOD-001"])) == {"MOD-001"}
        assert client.allocate_id("MOD") == "MOD-003"
        assert client.current_revision() == client.model_revision()
        assert client.duplicate_ids() == set()

        # Bad token is refused over HTTP /mcp.
        bad_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "storage_call",
                        "project_path": str(tmp_path),
                        "op": "list_all",
                        "args": {},
                        "token": "invalid-token",
                    },
                },
            }
        ).encode("utf-8")
        bad_reply = remote._post(port, bad_body, timeout=5.0)
        assert bad_reply["status"] == "error"
        assert "bad token" in bad_reply["error"]["message"]

        # SQLite journal + incremental projection fold work via /mcp.
        assert (tmp_path / "runtime" / "tracestorage" / "events.sqlite").is_file()
        fold_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "projection_fold",
                        "project_path": str(tmp_path),
                    },
                },
            }
        ).encode("utf-8")
        fold_reply = remote._post(port, fold_body, timeout=5.0)
        assert fold_reply["status"] == "ok"
        assert fold_reply["value"]["seq"] >= 1

        # Delete removes element from index and disk.
        client.delete_element("MOD-002")
        assert not client.exists("MOD-002")
        assert client.count_all() == 1
    finally:
        _stop_se_server(proc)


@verifies("COM-3071")
def test_se_server_rss_and_concurrency(tmp_path: Path) -> None:
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    proc, port = _start_se_server(tmp_path)
    try:
        client = remote.RemoteStorage(tmp_path, port=port, retry_s=2.0)
        for i in range(1, 13):
            client.write_element(
                _module(f"MOD-{i:03d}", f"Module {i}"), intent="create"
            )

        def _read_one(idx: int) -> str:
            c = remote.RemoteStorage(tmp_path, port=port, retry_s=2.0)
            return c.read_element(f"MOD-{(idx % 12) + 1:03d}").title

        with ThreadPoolExecutor(max_workers=8) as pool:
            titles = list(pool.map(_read_one, range(48)))
        assert len(titles) == 48
        assert all(t.startswith("Module ") for t in titles)

        # RSS must stay well under the 300 MB budget.
        rss_kb = int(
            subprocess.check_output(
                ["ps", "-o", "rss=", "-p", str(proc.pid)], text=True
            ).strip()
        )
        assert rss_kb < 300 * 1024, f"se-server RSS too high: {rss_kb} KB"
    finally:
        _stop_se_server(proc)


@verifies("COM-3116")
def test_se_server_capabilities_and_backend_setting(tmp_path: Path) -> None:
    import urllib.request

    from src.config.layered_settings import (
        CONTROL_CONTOUR_BACKEND_ENV,
        DEFAULTS,
        PROJECT_KEYS,
        control_contour_backend,
    )
    from src.mcp.control_contour import served_project

    # 1. Backend switch config reader: default, local.yaml, env override, explicit override, invalid fallback.
    assert "control_contour_backend" in PROJECT_KEYS
    assert DEFAULTS["control_contour_backend"] == "python"
    assert control_contour_backend(tmp_path, env={}) == "python"

    (tmp_path / "local.yaml").write_text(
        "control_contour_backend: se-server\n", encoding="utf-8"
    )
    assert control_contour_backend(tmp_path, env={}) == "se-server"

    # Environment variable overrides local.yaml.
    assert (
        control_contour_backend(
            tmp_path, env={CONTROL_CONTOUR_BACKEND_ENV: "python"}
        )
        == "python"
    )
    # Invalid env value falls through to local.yaml.
    assert (
        control_contour_backend(
            tmp_path, env={CONTROL_CONTOUR_BACKEND_ENV: "unknown-backend"}
        )
        == "se-server"
    )
    # Explicit CLI override beats both env and local.yaml.
    assert (
        control_contour_backend(
            tmp_path,
            env={CONTROL_CONTOUR_BACKEND_ENV: "python"},
            override="se-server",
        )
        == "se-server"
    )
    # Invalid local.yaml falls back to built-in default.
    (tmp_path / "local.yaml").write_text(
        "control_contour_backend: bogus\n", encoding="utf-8"
    )
    assert control_contour_backend(tmp_path, env={}) == "python"

    # 2. Live se-server exposes GET /capabilities and is recognized by served_project.
    proc, port = _start_se_server(tmp_path)
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/capabilities", timeout=5.0
        ) as resp:
            assert resp.status == 200
            caps = json.loads(resp.read().decode("utf-8"))
        assert caps["core"]["server"] == "se-server"
        assert caps["core"]["backend"] == "se-server"
        assert caps["plugins"] == []
        assert caps["project"]["path"] == str(tmp_path.resolve())
        assert served_project(port) == str(tmp_path.resolve())
    finally:
        _stop_se_server(proc)


@verifies("COM-3117", "COM-3117.unify_trace_event_store")
def test_unified_trace_event_store_no_split_brain(tmp_path: Path) -> None:
    import sqlite3

    from src.journal import store as jstore
    from src.journal.models import JournalEvent
    from src.mcp.runtime_tools import query_runtime

    def _mcp_system(port: int, command: str, **extra) -> dict:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": command,
                        "project_path": str(tmp_path),
                        **extra,
                    },
                },
            }
        ).encode("utf-8")
        return remote._post(port, body, timeout=5.0)

    # 1. Seed a project with a model element and legacy Python stores
    #    (runtime/events.db and runtime/op_events.db) BEFORE se-server starts.
    modules_dir = tmp_path / "aspects" / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    (modules_dir / "MOD-001.md").write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\ntitle: Unified Seed\nstatus: draft\n---\n\nSeed.\n",
        encoding="utf-8",
    )

    legacy_j = jstore.append_event(
        tmp_path,
        JournalEvent(
            seq=1,
            ts="2026-12-17T01:00:00.000Z",
            kind="run/start",
            agent="worker-py",
            run_id="run-legacy-1",
            elements=["MOD-001"],
            payload={"step": "before-migration"},
        ),
    )
    assert legacy_j.seq == 1
    assert jstore.db_path(tmp_path).is_file()

    jstore.append_op_event(
        tmp_path,
        {
            "ts": "2026-12-17T01:00:01.000Z",
            "element_id": "MOD-001",
            "operation": "seed_op",
            "event": "trace/legacy",
            "level": "info",
            "message": "legacy op trace before cutover",
            "run_id": "run-legacy-1",
            "outcome": "ok",
            "host": "default",
            "payload": {"phase": "legacy"},
        },
    )
    assert jstore.op_db_path(tmp_path).is_file()

    def _sqlite_count(db_file: Path, table: str) -> int:
        conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
        try:
            return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        finally:
            conn.close()

    legacy_journal_stat = jstore.db_path(tmp_path).stat()
    legacy_op_stat = jstore.op_db_path(tmp_path).stat()
    legacy_journal_rows = _sqlite_count(jstore.db_path(tmp_path), "journal_events")
    legacy_op_rows = _sqlite_count(jstore.op_db_path(tmp_path), "op_events")
    assert legacy_journal_rows == 1
    assert legacy_op_rows >= 1

    # 2. Start se-server: it migrates legacy stores into runtime/tracestorage/events.sqlite
    #    and publishes runtime/tracestorage/receiver.json.
    proc, port = _start_se_server(tmp_path)
    try:
        assert jstore.canonical_store_path(tmp_path).is_file()
        assert jstore.is_unified_store(tmp_path)
        assert (tmp_path / "runtime" / "tracestorage" / "receiver.json").is_file()

        # Both Rust se-server and Python see the migrated journal & operation events.
        head_reply = _mcp_system(port, "journal_head")
        assert head_reply["status"] == "ok"
        assert head_reply["value"] == 1
        assert jstore.last_seq(tmp_path) == 1

        rust_journal = _mcp_system(port, "journal_query", args={})
        assert rust_journal["status"] == "ok"
        assert [e["kind"] for e in rust_journal["value"]] == ["run/start"]

        py_journal = jstore.load_events(tmp_path)
        assert [e.kind for e in py_journal] == ["run/start"]

        rust_ops = _mcp_system(port, "op_query", args={"element": "MOD-001"})
        assert rust_ops["status"] == "ok"
        assert rust_ops["value"]["count"] == 1
        assert rust_ops["value"]["events"][0]["operation"] == "seed_op"

        py_ops = query_runtime(tmp_path, element="MOD-001")
        assert py_ops["count"] == 1
        assert py_ops["events"][0]["operation"] == "seed_op"

        # Expire trace-config poll cache so @implements calls after cutover
        # must poll trace_config from the unified store without touching legacy DBs.
        import src.tracing as _tracing
        from src.storage import trace_config

        _tracing._host_trace_cache.clear()
        assert trace_config.get_trace(tmp_path, element="MOD-004", host="default")["level"] is None
        trace_config.set_trace(tmp_path, element="MOD-001", host="default", level="info")
        assert trace_config.get_trace(tmp_path, element="MOD-001", host="default")["level"] == "info"
        assert any(r["element"] == "MOD-001" for r in trace_config.list_trace(tmp_path, host="default"))

        # 3. Python worker writes journal + trace events -> Rust se-server and Python
        #    both see them immediately; legacy DBs are untouched (no split-brain).
        py_new = jstore.append_event(
            tmp_path,
            JournalEvent(
                seq=1,
                ts="2026-12-17T01:01:00.000Z",
                kind="run/finish",
                agent="worker-py",
                run_id="run-unified-2",
                elements=["MOD-001"],
                payload={"step": "from-python"},
            ),
        )
        assert py_new.seq == 2

        jstore.append_op_event(
            tmp_path,
            {
                "ts": "2026-12-17T01:01:01.000Z",
                "element_id": "MOD-001",
                "operation": "py_worker_op",
                "event": "trace/python",
                "level": "info",
                "message": "op trace written by Python worker",
                "run_id": "run-unified-2",
                "outcome": "ok",
                "host": "default",
                "payload": {"writer": "python"},
            },
        )

        assert _mcp_system(port, "journal_head")["value"] == 2
        assert jstore.last_seq(tmp_path) == 2
        rust_journal_after_py = _mcp_system(port, "journal_query", args={})["value"]
        assert [e["kind"] for e in rust_journal_after_py] == ["run/start", "run/finish"]

        rust_ops_after_py = _mcp_system(port, "op_query", args={"element": "MOD-001"})["value"]
        assert [e["operation"] for e in rust_ops_after_py["events"]] == [
            "seed_op",
            "py_worker_op",
        ]
        py_ops_after_py = query_runtime(tmp_path, element="MOD-001")
        assert [e["operation"] for e in py_ops_after_py["events"]] == [
            "seed_op",
            "py_worker_op",
        ]

        # Legacy SQLite files must NOT be modified after cutover.
        after_journal_stat = jstore.db_path(tmp_path).stat()
        after_op_stat = jstore.op_db_path(tmp_path).stat()
        assert (after_journal_stat.st_mtime_ns, after_journal_stat.st_size) == (
            legacy_journal_stat.st_mtime_ns,
            legacy_journal_stat.st_size,
        )
        assert (after_op_stat.st_mtime_ns, after_op_stat.st_size) == (
            legacy_op_stat.st_mtime_ns,
            legacy_op_stat.st_size,
        )

        # 4. Rust se-server writes a journal event (via write_element) and an op trace
        #    (via append_operations) -> Python immediately reads both from the same store.
        client = remote.RemoteStorage(tmp_path, port=port, retry_s=2.0)
        client.write_element(_module("MOD-002", "Created by Rust"), intent="create", actor="se-server")

        rust_op_reply = _mcp_system(
            port,
            "append_operations",
            request_id="rust-op-req-1",
            events=[
                {
                    "ts": "2026-12-17T01:02:00.000Z",
                    "element_id": "MOD-002",
                    "operation": "rust_server_op",
                    "event": "trace/rust",
                    "level": "info",
                    "message": "op trace written by Rust se-server",
                    "run_id": "run-unified-3",
                    "outcome": "ok",
                    "host": "default",
                    "payload": {"writer": "rust"},
                }
            ],
        )
        assert rust_op_reply["status"] == "ok"

        assert _mcp_system(port, "journal_head")["value"] == 3
        assert jstore.last_seq(tmp_path) == 3

        py_journal_all = jstore.load_events(tmp_path)
        assert [e.kind for e in py_journal_all] == [
            "run/start",
            "run/finish",
            "element/changed",
        ]
        assert py_journal_all[-1].elements == ["MOD-002"]

        py_ops_mod2 = query_runtime(tmp_path, element="MOD-002")
        assert py_ops_mod2["count"] == 1
        assert py_ops_mod2["events"][0]["operation"] == "rust_server_op"
        assert py_ops_mod2["events"][0]["message"] == "op trace written by Rust se-server"

        py_ops_all = query_runtime(tmp_path)
        ops_seen = [e["operation"] for e in py_ops_all["events"]]
        for expected_op in ("seed_op", "py_worker_op", "rust_server_op"):
            assert expected_op in ops_seen
    finally:
        _stop_se_server(proc)


def test_remote_storage_list_all_caches_by_revision(tmp_path: Path) -> None:
    remote.token_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    remote.token_path(tmp_path).write_text("tok-123", encoding="utf-8")
    client = remote.RemoteStorage(tmp_path, port=1, retry_s=0.1)

    calls: list[tuple[str, dict]] = []
    state = {"rev": "1:1:100"}

    def fake_call(op: str, **args: object) -> object:
        calls.append((op, args))
        if op == "current_revision":
            return state["rev"]
        if op == "list_all":
            return [
                {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "One",
                    "status": "draft",
                }
            ]
        if op == "write_element":
            return {"element_id": "MOD-001", "merged": False, "kept_fields": []}
        if op == "delete_element":
            return None
        raise AssertionError(f"unexpected op: {op}")

    client._call = fake_call  # type: ignore[method-assign]

    assert len(client.list_all()) == 1
    assert len(client.list_all()) == 1
    assert [c[0] for c in calls] == ["current_revision", "list_all", "current_revision"]

    state["rev"] = "2:1:200"
    assert len(client.list_all()) == 1
    assert [c[0] for c in calls] == [
        "current_revision",
        "list_all",
        "current_revision",
        "current_revision",
        "list_all",
    ]

    client.write_element(_module("MOD-001", "One"), intent="update")
    assert len(client.list_all()) == 1
    assert calls[-1][0] == "list_all"

    client.delete_element("MOD-001")
    assert len(client.list_all()) == 1
    assert calls[-1][0] == "list_all"
