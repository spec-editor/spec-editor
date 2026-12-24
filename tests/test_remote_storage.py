"""SRC-BUG-1792: one model writer — other processes reach the server's storage over MCP."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from src.config.layered_settings import storage_client_settings
from src.config.project_runtime_paths import project_runtime_dir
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
    (project_runtime_dir(unreachable_dir) / "mcp-http.json").write_text(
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
    record_path = project_runtime_dir(project_dir) / "mcp-http.json"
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
        assert (
            project_runtime_dir(tmp_path) / "tracestorage" / "events.sqlite"
        ).is_file()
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
        control_contour_backend(tmp_path, env={CONTROL_CONTOUR_BACKEND_ENV: "python"})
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
        assert (
            project_runtime_dir(tmp_path) / "tracestorage" / "receiver.json"
        ).is_file()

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
        assert (
            trace_config.get_trace(tmp_path, element="MOD-004", host="default")["level"]
            is None
        )
        trace_config.set_trace(
            tmp_path, element="MOD-001", host="default", level="info"
        )
        assert (
            trace_config.get_trace(tmp_path, element="MOD-001", host="default")["level"]
            == "info"
        )
        assert any(
            r["element"] == "MOD-001"
            for r in trace_config.list_trace(tmp_path, host="default")
        )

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

        rust_ops_after_py = _mcp_system(port, "op_query", args={"element": "MOD-001"})[
            "value"
        ]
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
        client.write_element(
            _module("MOD-002", "Created by Rust"), intent="create", actor="se-server"
        )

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
        assert (
            py_ops_mod2["events"][0]["message"] == "op trace written by Rust se-server"
        )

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


def test_server_port_prefers_live_mcp_http_record_over_registry_port(
    tmp_path: Path, monkeypatch
) -> None:
    import socket

    s_reg = socket.socket()
    s_reg.bind(("127.0.0.1", 0))
    s_reg.listen(1)
    reg_port = s_reg.getsockname()[1]

    s_live = socket.socket()
    s_live.bind(("127.0.0.1", 0))
    s_live.listen(1)
    live_port = s_live.getsockname()[1]
    try:
        (tmp_path / "runtime").mkdir(parents=True, exist_ok=True)
        (tmp_path / "runtime" / "mcp-http.json").write_text(
            json.dumps({"pid": os.getpid(), "port": live_port}),
            encoding="utf-8",
        )
        monkeypatch.delenv("SPEC_EDITOR_CONTROL_PORT", raising=False)
        monkeypatch.setattr(
            "src.config.project_registry.project_ports",
            lambda _p: {"mcp": reg_port, "ui": 0},
        )
        assert remote.server_port(tmp_path) == live_port
    finally:
        s_reg.close()
        s_live.close()


@verifies("COM-3155", "COM-3155.resolve_native_runtime_dir")
def test_rust_se_server_and_tracestorage_runtime_dir(tmp_path: Path) -> None:
    # 1. Fresh project resolves consolidated .spec-editor/runtime with no top-level runtime/.
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    proc, port = _start_se_server(fresh)
    try:
        consolidated = fresh / ".spec-editor" / "runtime"
        assert (consolidated / "mcp-http.json").is_file()
        assert (consolidated / "storage-call.token").is_file()
        assert (consolidated / "tracestorage" / "events.sqlite").is_file()
        assert (consolidated / "tracestorage" / "receiver.json").is_file()
        assert not (fresh / "runtime").exists()

        client = remote.RemoteStorage(fresh, port=port, retry_s=2.0)
        created = client.write_element(
            _module("MOD-001", "Consolidated Runtime"),
            intent="create",
            actor="tester",
        )
        assert created.element_id == "MOD-001"
        assert client.read_element("MOD-001").title == "Consolidated Runtime"
    finally:
        _stop_se_server(proc)

    # 2. Legacy project with top-level runtime/ and no .spec-editor/runtime falls back to runtime/.
    legacy = tmp_path / "legacy"
    (legacy / "runtime").mkdir(parents=True)
    proc, _port = _start_se_server(legacy)
    try:
        legacy_rt = legacy / "runtime"
        assert (legacy_rt / "mcp-http.json").is_file()
        assert (legacy_rt / "storage-call.token").is_file()
        assert (legacy_rt / "tracestorage" / "events.sqlite").is_file()
        assert (legacy_rt / "tracestorage" / "receiver.json").is_file()
        assert not (legacy / ".spec-editor" / "runtime").exists()
    finally:
        _stop_se_server(proc)

    # 3. When both exist, consolidated .spec-editor/runtime takes precedence.
    both = tmp_path / "both"
    (both / "runtime").mkdir(parents=True)
    (both / ".spec-editor" / "runtime").mkdir(parents=True)
    proc, _port = _start_se_server(both)
    try:
        consolidated = both / ".spec-editor" / "runtime"
        assert (consolidated / "mcp-http.json").is_file()
        assert (consolidated / "storage-call.token").is_file()
        assert (consolidated / "tracestorage" / "events.sqlite").is_file()
        assert (consolidated / "tracestorage" / "receiver.json").is_file()
        assert not (both / "runtime" / "mcp-http.json").exists()
    finally:
        _stop_se_server(proc)


@verifies("COM-3160", "COM-3160.ingest_runtime_traces")
def test_se_server_trace_ingest_conformance(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request

    from src.mcp.runtime_tools import query_runtime

    repo_root = Path(__file__).resolve().parent.parent
    fixture_path = (
        repo_root
        / "crates"
        / "tracestorage"
        / "tests"
        / "trace_ingest_conformance.json"
    )
    assert fixture_path.is_file(), f"missing conformance fixture: {fixture_path}"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    element_id = fixture["element_id"]

    # Seed the model leaf element targeted by the conformance fixture.
    modules_dir = tmp_path / "aspects" / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    (modules_dir / f"{element_id}.md").write_text(
        f"---\nid: {element_id}\naspect: modules\nelement_type: module\ntitle: Conformance Target\nstatus: draft\n---\n\nTarget.\n",
        encoding="utf-8",
    )

    proc, port = _start_se_server(tmp_path)
    try:
        rt_dir = project_runtime_dir(tmp_path)
        events_sqlite = rt_dir / "tracestorage" / "events.sqlite"
        receiver_file = rt_dir / "tracestorage" / "receiver.json"
        assert events_sqlite.is_file()
        assert receiver_file.is_file()

        receiver_desc = json.loads(receiver_file.read_text(encoding="utf-8"))
        receiver_token = receiver_desc["token"]
        storage_token = remote.ensure_token(tmp_path)
        assert receiver_desc.get("ingest_url") == (
            f"http://127.0.0.1:{port}{fixture['endpoints']['canonical']}"
        )

        committed_seqs: dict[str, list[int]] = {}
        expected_persisted_ops: list[str] = []

        for case in fixture["cases"]:
            case_id = case["id"]
            path = case["path"]
            auth = case["auth"]
            content_type = case["content_type"]
            body_spec = case["body"]
            headers: dict[str, str] = {"Content-Type": content_type}
            if case.get("request_id_header"):
                headers["X-Request-Id"] = case["request_id_header"]

            if isinstance(body_spec, str):
                raw_body = body_spec.encode("utf-8")
            else:
                payload = json.loads(json.dumps(body_spec))
                if auth == "body_token":
                    assert isinstance(payload, dict)
                    payload["token"] = receiver_token
                raw_body = json.dumps(payload).encode("utf-8")

            if auth == "bearer_receiver":
                headers["Authorization"] = f"Bearer {receiver_token}"
            elif auth == "bearer_storage":
                headers["Authorization"] = f"Bearer {storage_token}"
            elif auth == "invalid":
                headers["Authorization"] = "Bearer invalid-conformance-token"

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=raw_body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    status = resp.status
                    reply = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                status = exc.code
                reply = json.loads(exc.read().decode("utf-8"))

            assert status == case["expected_status"], (
                f"case {case_id}: expected HTTP {case['expected_status']}, got {status}: {reply}"
            )

            if status == 200:
                assert reply["status"] == "ok", f"case {case_id}: {reply}"
                assert reply["accepted"] == case["expected_accepted"], (
                    f"case {case_id}: expected accepted={case['expected_accepted']}, got {reply}"
                )
                ops = [ev["operation"] for ev in reply["events"]]
                assert ops == case["expected_operations"], (
                    f"case {case_id}: expected ops {case['expected_operations']}, got {ops}"
                )
                seqs = [int(ev["seq"]) for ev in reply["events"]]
                orig_id = case.get("idempotent_of")
                if orig_id:
                    assert seqs == committed_seqs[orig_id], (
                        f"case {case_id}: idempotent replay seq mismatch"
                    )
                else:
                    committed_seqs[case_id] = seqs
                    expected_persisted_ops.extend(ops)
            else:
                assert reply["status"] == "error", f"case {case_id}: {reply}"

        # Verify persisted events via se-server MCP op_query and Python query_runtime.
        op_query_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "op_query",
                        "project_path": str(tmp_path),
                        "args": {"element": element_id},
                    },
                },
            }
        ).encode("utf-8")
        rust_ops = remote._post(port, op_query_body, timeout=5.0)
        assert rust_ops["status"] == "ok"
        assert [e["operation"] for e in rust_ops["value"]["events"]] == (
            expected_persisted_ops
        )

        py_ops = query_runtime(tmp_path, element=element_id)
        assert [e["operation"] for e in py_ops["events"]] == expected_persisted_ops
    finally:
        _stop_se_server(proc)


@verifies("COM-3160", "COM-3160.ingest_runtime_traces")
def test_se_server_trace_ingest_versioned_contract(tmp_path: Path) -> None:
    import urllib.error
    import urllib.request

    from src.mcp.runtime_tools import query_runtime

    repo_root = Path(__file__).resolve().parent.parent
    fixture_path = (
        repo_root
        / "crates"
        / "tracestorage"
        / "tests"
        / "trace_ingest_conformance.json"
    )
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    element_id = fixture["element_id"]

    modules_dir = tmp_path / "aspects" / "modules"
    modules_dir.mkdir(parents=True, exist_ok=True)
    (modules_dir / f"{element_id}.md").write_text(
        f"---\nid: {element_id}\naspect: modules\nelement_type: module\ntitle: Versioned Contract Target\nstatus: draft\n---\n\nTarget.\n",
        encoding="utf-8",
    )

    proc, port = _start_se_server(tmp_path)
    try:
        rt_dir = project_runtime_dir(tmp_path)
        receiver_desc = json.loads(
            (rt_dir / "tracestorage" / "receiver.json").read_text(encoding="utf-8")
        )
        assert receiver_desc["schema_version"] == fixture["schema_version"]
        assert receiver_desc["ingest_url"] == (
            f"http://127.0.0.1:{port}{fixture['endpoints']['canonical']}"
        )
        receiver_token = receiver_desc["token"]

        def _get_json(path: str) -> dict:
            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}{path}", timeout=5.0
            ) as resp:
                assert resp.status == 200
                return json.loads(resp.read().decode("utf-8"))

        contract_doc = _get_json(fixture["endpoints"]["contract"])
        ingest_get_doc = _get_json(fixture["endpoints"]["canonical"])
        capabilities_doc = _get_json("/capabilities")

        assert contract_doc == ingest_get_doc
        assert capabilities_doc["trace_ingest"] == contract_doc
        assert contract_doc["schema_version"] == fixture["schema_version"]
        assert (
            contract_doc["supported_schema_versions"]
            == fixture["supported_schema_versions"]
        )
        assert contract_doc["component"] == fixture["component"]
        assert contract_doc["endpoints"] == fixture["endpoints"]
        assert contract_doc["storage_target"] == fixture["storage_target"]
        assert contract_doc["limits"] == fixture["limits"]
        assert (
            contract_doc["canonical_event_fields"] == fixture["canonical_event_fields"]
        )

        def _post_ingest(
            payload: dict, extra_headers: dict[str, str] | None = None
        ) -> tuple[int, dict]:
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {receiver_token}",
            }
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{fixture['endpoints']['canonical']}",
                data=json.dumps(payload).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5.0) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        valid_payload = {
            "schema_version": 1,
            "request_id": "versioned-contract-ok-1",
            "events": [
                {
                    "ts": "2026-12-21T05:00:00.000Z",
                    "element_id": element_id,
                    "operation": "versioned_contract_op",
                    "event": "op/finished",
                    "level": "info",
                    "run_id": "run-versioned-1",
                    "outcome": "ok",
                    "host": "sdk-csharp-host",
                    "source": "sdk-csharp",
                    "payload": {"lang": "csharp"},
                }
            ],
        }
        status, reply = _post_ingest(
            valid_payload, extra_headers={"X-Trace-Schema-Version": "1"}
        )
        assert status == 200, reply
        assert reply["status"] == "ok"
        assert reply["schema_version"] == 1
        assert reply["accepted"] == 1

        # Unsupported numeric schema_version in envelope is rejected with 400.
        bad_ver_payload = {
            **valid_payload,
            "schema_version": 99,
            "request_id": "versioned-contract-bad-1",
        }
        status, reply = _post_ingest(bad_ver_payload)
        assert status == 400, reply
        assert reply["status"] == "error"
        assert "schema_version" in reply["error"]

        # Non-integer schema_version in envelope is rejected with 400.
        bad_type_payload = {
            **valid_payload,
            "schema_version": "v1",
            "request_id": "versioned-contract-bad-2",
        }
        status, reply = _post_ingest(bad_type_payload)
        assert status == 400, reply
        assert reply["status"] == "error"
        assert "schema_version" in reply["error"]

        # Unsupported X-Trace-Schema-Version header is rejected with 400.
        status, reply = _post_ingest(
            {
                **valid_payload,
                "request_id": "versioned-contract-bad-3",
            },
            extra_headers={"X-Trace-Schema-Version": "99"},
        )
        assert status == 400, reply
        assert reply["status"] == "error"
        assert "schema_version" in reply["error"]

        # Only the valid versioned event landed in unified tracestorage/events.sqlite.
        assert (rt_dir / "tracestorage" / "events.sqlite").is_file()
        py_ops = query_runtime(tmp_path, element=element_id)
        assert [e["operation"] for e in py_ops["events"]] == ["versioned_contract_op"]
    finally:
        _stop_se_server(proc)


@verifies("COM-3017")
def test_mcp_upstream_uses_remote_storage_against_se_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.mcp import server, server_lifecycle

    proc, se_port = _start_se_server(tmp_path)
    try:
        seed_client = remote.RemoteStorage(tmp_path, port=se_port, retry_s=2.0)
        seed_client.write_element(
            _module("MOD-001", "Owned By SeServer"),
            intent="create",
            actor="se-server",
        )

        monkeypatch.setattr(fs, "_STORAGE_OWNER", set())
        monkeypatch.setattr(fs, "_shared_storage_cache", {})
        monkeypatch.delenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", raising=False)
        monkeypatch.setenv("SPEC_EDITOR_UPSTREAM_INTERNAL", "1")
        monkeypatch.delenv("SPEC_EDITOR_CONTROL_PORT", raising=False)

        owner_calls: list[Path] = []
        real_mark_owner = fs.mark_storage_owner
        real_fs_cls = fs.FilesystemStorage

        def _spy_mark_owner(project_path: Path | str) -> None:
            owner_calls.append(Path(project_path).resolve())
            real_mark_owner(project_path)

        monkeypatch.setattr(fs, "mark_storage_owner", _spy_mark_owner)

        def _forbid_local_fs(*args, **kwargs):
            raise AssertionError(
                "mcp-upstream must not construct a local FilesystemStorage index"
            )

        monkeypatch.setattr(fs, "FilesystemStorage", _forbid_local_fs)

        monkeypatch.setattr("src.tracing.bind_process_project", lambda p: p)
        monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **kw: None)
        monkeypatch.setattr(
            "src.config.release_config_check.refuse_unloadable_config",
            lambda *a, **kw: None,
        )
        monkeypatch.setattr(server, "publish_server_started", lambda *a, **kw: None)
        monkeypatch.setattr(
            server, "check_supervisor_environment", lambda *a, **kw: None
        )
        monkeypatch.setattr(server, "report_foreign_environment", lambda *a, **kw: None)
        monkeypatch.setattr(server, "start_pipeline_lifecycle", lambda *a, **kw: None)
        monkeypatch.setattr(server, "_start_plugin_services", lambda *a, **kw: None)
        monkeypatch.setattr(server, "_start_parent_watchdog", lambda: None)
        monkeypatch.setattr(
            server, "_run_warmup_reporting_crash", lambda *a, **kw: None
        )
        monkeypatch.setattr(server, "_record_engine_url", lambda *a, **kw: None)
        monkeypatch.setattr(server, "hold_until_running", lambda _p, fn: fn)
        monkeypatch.setattr(
            "src.journal.store.claim_journal_writer", lambda _p: False
        )
        monkeypatch.setattr(
            "src.journal.store.take_store_ownership", lambda _p: None
        )
        monkeypatch.setattr(
            "src.mcp.loop_down.start_loop_down_watch", lambda *a, **kw: None
        )
        monkeypatch.setattr(server, "bind_http_server", lambda *a, **kw: object())

        captured_storage: list[object] = []

        class _FakeHandler:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def _get_state(self, project_path: str) -> dict:
                store = fs.shared_storage(project_path)
                captured_storage.append(store)
                return {"storage": store, "project_path": project_path}

            def start_journal_bridge(self, project_path: str) -> None:
                pass

            def stop_journal_bridge(self) -> None:
                pass

        monkeypatch.setattr(server, "MCPHandler", _FakeHandler)
        monkeypatch.setattr(server, "run_http_server", lambda *a, **kw: None)
        monkeypatch.setattr(server, "run_with_auto_restart", lambda fn: fn())

        server_lifecycle.mcp_server(
            path=str(tmp_path),
            transport="http",
            port=8087,
            key="upstream-test",
        )

        assert owner_calls == []
        assert not fs.is_storage_owner(tmp_path)
        assert len(captured_storage) == 1
        upstream_store = captured_storage[0]
        assert isinstance(upstream_store, remote.RemoteStorage)
        assert upstream_store._port == se_port
        assert upstream_store.read_element("MOD-001").title == "Owned By SeServer"
        upstream_store.write_element(
            _module("MOD-002", "Written Via Upstream"),
            intent="create",
            actor="upstream",
        )
        assert seed_client.read_element("MOD-002").title == "Written Via Upstream"

        # Without SPEC_EDITOR_UPSTREAM_INTERNAL=1, mcp_server still marks storage owner.
        monkeypatch.setattr(fs, "FilesystemStorage", real_fs_cls)
        monkeypatch.delenv("SPEC_EDITOR_UPSTREAM_INTERNAL", raising=False)
        monkeypatch.setattr(
            "src.config.project_registry.record_project_port", lambda *a, **kw: None
        )
        owner_calls.clear()
        server_lifecycle.mcp_server(
            path=str(tmp_path),
            transport="http",
            port=8088,
            key="control-test",
        )
        assert owner_calls == [tmp_path.resolve()]
        assert fs.is_storage_owner(tmp_path)
    finally:
        _stop_se_server(proc)
