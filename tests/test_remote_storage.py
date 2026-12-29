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


_BUILT_SE_SERVER: Path | None = None


def _se_server_binary() -> Path:
    import shutil
    import subprocess

    global _BUILT_SE_SERVER
    if _BUILT_SE_SERVER is not None and _BUILT_SE_SERVER.is_file():
        return _BUILT_SE_SERVER

    repo_root = Path(__file__).resolve().parent.parent
    target_root = Path(os.environ.get("CARGO_TARGET_DIR") or (repo_root / "target"))
    rust_inputs = [
        repo_root / "Cargo.toml",
        repo_root / "Cargo.lock",
        *(repo_root / "crates").rglob("Cargo.toml"),
        *(repo_root / "crates").rglob("*.rs"),
        *(repo_root / "crates").rglob("*.sql"),
    ]
    latest_mtime = max(
        (p.stat().st_mtime_ns for p in rust_inputs if p.is_file()), default=0
    )
    for profile in ("debug", "release"):
        candidate = target_root / profile / "se-server"
        if candidate.is_file() and candidate.stat().st_mtime_ns >= latest_mtime:
            _BUILT_SE_SERVER = candidate
            return candidate

    cargo = shutil.which("cargo")
    if cargo is None:
        cargo_home_bin = Path.home() / ".cargo" / "bin" / "cargo"
        if cargo_home_bin.is_file() and os.access(cargo_home_bin, os.X_OK):
            cargo = str(cargo_home_bin)
    assert cargo is not None, "cargo is required to build se-server"

    env = dict(os.environ)
    cargo_dir = str(Path(cargo).parent)
    if cargo_dir not in env.get("PATH", "").split(os.pathsep):
        env["PATH"] = f"{cargo_dir}{os.pathsep}{env.get('PATH', '')}".rstrip(os.pathsep)
    if Path("/tmp").is_dir() and len(env.get("TMPDIR", "")) > 40:
        env["TMPDIR"] = "/tmp"

    subprocess.run(
        [cargo, "build", "-p", "se-server"],
        cwd=repo_root,
        env=env,
        check=True,
    )
    candidate = target_root / "debug" / "se-server"
    assert candidate.is_file(), f"se-server binary not built at {candidate}"
    _BUILT_SE_SERVER = candidate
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


@verifies(
    "COM-3071",
    "COM-3071.serve_mcp_http",
    "COM-3071.execute_native_journal_query",
    "COM-3071.journal_ids_subset",
)
def test_se_server_rss_and_concurrency(tmp_path: Path) -> None:
    import shutil
    import sqlite3
    import subprocess
    import urllib.request
    from concurrent.futures import ThreadPoolExecutor

    from src.journal import store as jstore
    from src.journal.models import JournalEvent

    repo_root = Path(__file__).resolve().parent.parent
    archimate_fixture = repo_root / "data" / "examples" / "archimate_demo"
    bookstore_fixture = repo_root / "data" / "examples" / "bookstore"
    software_methodology = repo_root / "data" / "methodologies" / "software.yaml"
    assert (archimate_fixture / "aspects").is_dir()
    assert (archimate_fixture / "methodology.yaml").is_file()
    assert (bookstore_fixture / "aspects").is_dir()
    assert software_methodology.is_file()

    # 1. Stage real-data repository fixtures (E8): ArchiMate 3.2 enterprise model
    #    (66 elements across 6 aspects with nested hierarchy & relationships) and
    #    Bookstore model (15 elements across 4 software aspects).
    archimate_dir = shutil.copytree(archimate_fixture, tmp_path / "archimate_demo")
    bookstore_dir = shutil.copytree(bookstore_fixture, tmp_path / "bookstore")
    shutil.copyfile(software_methodology, bookstore_dir / "methodology.yaml")

    real_archimate_files = sorted((archimate_dir / "aspects").rglob("*.md"))
    real_bookstore_files = sorted((bookstore_dir / "aspects").rglob("*.md"))
    assert len(real_archimate_files) >= 60
    assert len(real_bookstore_files) >= 15

    # Seed realistic multi-chunk journal history before se-server migration:
    # 1,200 events touching APP-001 (spanning >2 chunks of 500 sequences,
    # alternating loop/heartbeat and agent/task) plus 600 agent/task events on
    # sibling real-data elements so journal_ids_subset must seek by sequence
    # rather than scanning all rows of agent/task.
    first_ev = jstore.append_event(
        archimate_dir,
        JournalEvent(
            seq=1,
            ts="2026-12-20T00:00:01.000Z",
            kind="loop/heartbeat",
            agent="worker-1",
            run_id="run-real-1",
            elements=["APP-001"],
            payload={"pid": 1001, "status": "running"},
        ),
    )
    assert first_ev.seq == 1

    seed_rows: list[tuple[int, str, str]] = []
    for seq in range(2, 1201):
        ts = f"2026-12-20T00:{(seq // 60) % 60:02d}:{seq % 60:02d}.{seq % 1000:03d}Z"
        kind = "agent/task" if seq % 2 == 0 else "loop/heartbeat"
        ev_doc = {
            "seq": seq,
            "ts": ts,
            "kind": kind,
            "agent": f"worker-{(seq % 8) + 1}",
            "run_id": f"run-real-{(seq % 16) + 1}",
            "elements": ["APP-001"] if seq % 6 != 0 else ["APP-001", "ASV-001"],
            "payload": {
                "task_id": f"TASK-{seq}",
                "status": "done",
                "message": f"completed step {seq} for Shipper Booking Portal",
            },
        }
        seed_rows.append((seq, ts, json.dumps(ev_doc)))

    other_real_ids = ["APP-002", "PRC-001", "ROL-001", "NOD-001", "SRC-001", "DAT-001"]
    for offset in range(1, 601):
        seq = 1200 + offset
        ts = f"2026-12-20T02:{(offset // 60) % 60:02d}:{offset % 60:02d}.{offset % 1000:03d}Z"
        el_id = other_real_ids[offset % len(other_real_ids)]
        ev_doc = {
            "seq": seq,
            "ts": ts,
            "kind": "agent/task",
            "agent": f"worker-{(offset % 8) + 1}",
            "run_id": f"run-other-{(offset % 12) + 1}",
            "elements": [el_id],
            "payload": {"task_id": f"OTHER-{offset}", "status": "done"},
        }
        seed_rows.append((seq, ts, json.dumps(ev_doc)))

    seed_conn = sqlite3.connect(str(jstore.db_path(archimate_dir)))
    try:
        with seed_conn:
            seed_conn.executemany(
                "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
                seed_rows,
            )
    finally:
        seed_conn.close()

    def _mcp_tool_raw(port: int, name: str, arguments: dict, req_id: int = 1) -> dict:
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            assert resp.status == 200
            return json.loads(resp.read().decode("utf-8"))

    remote.ensure_token(bookstore_dir)
    proc, port = _start_se_server(archimate_dir)
    try:
        archimate_client = remote.RemoteStorage(archimate_dir, port=port, retry_s=2.0)
        bookstore_client = remote.RemoteStorage(bookstore_dir, port=port, retry_s=2.0)

        assert archimate_client.count_all() == len(real_archimate_files)
        assert bookstore_client.count_all() == len(real_bookstore_files)
        assert (
            archimate_client.read_element("APP-001").title == "Shipper Booking Portal"
        )
        assert bookstore_client.read_element("MOD-001").title == "Book Catalog"

        events_sqlite = (
            project_runtime_dir(archimate_dir) / "tracestorage" / "events.sqlite"
        )
        assert events_sqlite.is_file()

        # Verify subject_sequences over MCP resolves all 1,200 APP-001 sequences.
        subj_rpc = _mcp_tool_raw(
            port,
            "spec_editor_system",
            {
                "command": "subject_sequences",
                "project_path": str(archimate_dir),
                "args": {"elements": ["APP-001"]},
            },
        )
        assert subj_rpc["result"]["isError"] is False
        app1_seqs = subj_rpc["result"]["structuredContent"]["value"]
        assert len(app1_seqs) == 1200
        assert app1_seqs[0] == 1 and app1_seqs[-1] == 1200

        # 2. Verify journal_ids_subset index selection: when explicit sequences are
        #    supplied (via execute_native_journal_query's subject_sequences chunks
        #    or direct sequence-batch queries), tracestorage MUST NOT force
        #    INDEXED BY event_kind_seq and must seek via the sequence index
        #    instead of scanning all rows of the requested kinds.
        idx_conn = sqlite3.connect(str(events_sqlite))
        try:
            with idx_conn:
                idx_conn.execute("DROP INDEX event_kind_seq")

            # Without explicit sequences, kind-filtered query forces event_kind_seq.
            unfiltered_kind_rpc = _mcp_tool_raw(
                port,
                "journal_query",
                {"kinds": ["agent/task"], "limit": 4, "order": "desc"},
                req_id=10,
            )
            assert unfiltered_kind_rpc["result"]["isError"] is True
            assert (
                "event_kind_seq" in unfiltered_kind_rpc["result"]["content"][0]["text"]
            )

            # Direct sequence-batch lookup with kinds seeks via sequence index.
            direct_seqs_rpc = _mcp_tool_raw(
                port,
                "spec_editor_system",
                {
                    "command": "journal_query",
                    "project_path": str(archimate_dir),
                    "args": {
                        "kinds": ["agent/task"],
                        "seqs": [1193, 1194, 1196, 1198, 1200],
                        "sequence_order": True,
                    },
                },
                req_id=11,
            )
            assert direct_seqs_rpc["result"]["isError"] is False
            direct_seqs_rows = direct_seqs_rpc["result"]["structuredContent"]["value"]
            assert [e["seq"] for e in direct_seqs_rows] == [1194, 1196, 1198, 1200]

            # With element filter -> subject_sequences -> explicit seqs, journal_ids_subset
            # does NOT force event_kind_seq and succeeds via the sequence index.
            seq_indexed_rpc = _mcp_tool_raw(
                port,
                "journal_query",
                {
                    "element": "APP-001",
                    "kinds": ["agent/task"],
                    "limit": 4,
                    "order": "desc",
                    "fields": "summary",
                },
                req_id=12,
            )
            assert seq_indexed_rpc["result"]["isError"] is False
            seq_indexed_res = json.loads(
                seq_indexed_rpc["result"]["content"][0]["text"]
            )
            assert seq_indexed_res["count"] == 4
            assert seq_indexed_res["truncated"] is True
            assert seq_indexed_res["last_seq"] == 1800
            assert [e["seq"] for e in seq_indexed_res["events"]] == [
                1200,
                1198,
                1196,
                1194,
            ]

            with idx_conn:
                idx_conn.execute(
                    "CREATE INDEX IF NOT EXISTS event_kind_seq ON events(kind,stream,seq)"
                )
                idx_conn.execute("ANALYZE")

            for batch_len in (16, 64):
                placeholders = ",".join(["?"] * batch_len)
                plan_rows = idx_conn.execute(
                    f"EXPLAIN QUERY PLAN SELECT e.id FROM events e "
                    f"WHERE e.stream=0 AND e.seq<=? AND e.archived=0 "
                    f"AND e.kind IN (SELECT id FROM kinds WHERE name IN (?)) "
                    f"AND e.seq IN ({placeholders}) ORDER BY e.seq",
                    [1800, "agent/task", *range(1201 - batch_len, 1201)],
                ).fetchall()
                plan_details = " ".join(str(r[3]) for r in plan_rows)
                assert "event_kind_seq" not in plan_details
                assert (
                    "journal_sequence" in plan_details
                    or "event_partition" in plan_details
                )
        finally:
            idx_conn.close()

        # 3. Verify execute_native_journal_query bounded subject_sequences traversal:
        #    se-server traverses bounded chunks newest-first for descending and
        #    oldest-first for ascending, stopping once limit + 1 matching rows are
        #    collected instead of fetching every chunk for the requested elements.
        exact_limit_rpc = _mcp_tool_raw(
            port,
            "journal_query",
            {
                "element": "APP-001",
                "kinds": ["agent/task"],
                "min_seq": 1194,
                "limit": 4,
                "order": "desc",
                "fields": "summary",
            },
            req_id=18,
        )
        assert exact_limit_rpc["result"]["isError"] is False
        exact_limit_res = json.loads(exact_limit_rpc["result"]["content"][0]["text"])
        assert [e["seq"] for e in exact_limit_res["events"]] == [
            1200,
            1198,
            1196,
            1194,
        ]
        assert exact_limit_res["truncated"] is False

        extra_row_rpc = _mcp_tool_raw(
            port,
            "journal_query",
            {
                "element": "APP-001",
                "kinds": ["agent/task"],
                "min_seq": 1192,
                "limit": 4,
                "order": "desc",
                "fields": "summary",
            },
            req_id=19,
        )
        assert extra_row_rpc["result"]["isError"] is False
        extra_row_res = json.loads(extra_row_rpc["result"]["content"][0]["text"])
        assert [e["seq"] for e in extra_row_res["events"]] == [
            1200,
            1198,
            1196,
            1194,
        ]
        assert extra_row_res["truncated"] is True

        bound_conn = sqlite3.connect(str(events_sqlite))
        try:

            def _fetch_payload(seq_num: int):
                row = bound_conn.execute(
                    "SELECT p.event, p.family, p.inline, p.blob, p.extra "
                    "FROM payloads p JOIN events e ON e.id = p.event "
                    "WHERE e.stream = 0 AND e.seq = ?",
                    (seq_num,),
                ).fetchone()
                assert row is not None
                return row

            saved_seq2 = _fetch_payload(2)
            saved_seq400 = _fetch_payload(400)
            saved_seq1100 = _fetch_payload(1100)
            saved_seq1200 = _fetch_payload(1200)

            # Delete payloads of seq=1100 (immediately in the 3rd chunk after the
            # 2 bounded chunks [1200..1196] and [1195..1132] needed for 5 matches)
            # and seq=2 (oldest chunk). Confirm descending limit=4 stops right
            # after collecting limit + 1 (5) newest matches without touching chunk 3.
            with bound_conn:
                bound_conn.execute(
                    "DELETE FROM payloads WHERE event IN (?, ?)",
                    (saved_seq1100[0], saved_seq2[0]),
                )
            desc_bounded_rpc = _mcp_tool_raw(
                port,
                "journal_query",
                {
                    "element": "APP-001",
                    "kinds": ["agent/task"],
                    "limit": 4,
                    "order": "desc",
                    "fields": "summary",
                },
                req_id=20,
            )
            assert desc_bounded_rpc["result"]["isError"] is False
            desc_bounded = json.loads(desc_bounded_rpc["result"]["content"][0]["text"])
            assert [e["seq"] for e in desc_bounded["events"]] == [
                1200,
                1198,
                1196,
                1194,
            ]
            assert desc_bounded["truncated"] is True

            # Confirm a larger descending limit=60 DOES reach chunk 3 (seq=1100 sentinel).
            desc_hits_chunk3 = _mcp_tool_raw(
                port,
                "journal_query",
                {
                    "element": "APP-001",
                    "kinds": ["agent/task"],
                    "limit": 60,
                    "order": "desc",
                },
                req_id=21,
            )
            assert desc_hits_chunk3["result"]["isError"] is True

            # Restore seq=1100 and seq=2, then remove seq=400 (3rd chunk past
            # [300..304] and [305..368] for min_seq=300) and seq=1200 (newest chunk).
            # Confirm ascending limit=4 with min_seq=300 stops right after collecting
            # limit + 1 (5) oldest matches >= 300 without touching chunk 3 or newest.
            with bound_conn:
                bound_conn.executemany(
                    "INSERT INTO payloads (event, family, inline, blob, extra) VALUES (?, ?, ?, ?, ?)",
                    [saved_seq1100, saved_seq2],
                )
                bound_conn.execute(
                    "DELETE FROM payloads WHERE event IN (?, ?)",
                    (saved_seq400[0], saved_seq1200[0]),
                )

            asc_bounded_rpc = _mcp_tool_raw(
                port,
                "journal_query",
                {
                    "elements": ["APP-001", "ASV-001"],
                    "kinds": ["agent/task"],
                    "min_seq": 300,
                    "limit": 4,
                    "order": "asc",
                    "fields": "full",
                },
                req_id=22,
            )
            assert asc_bounded_rpc["result"]["isError"] is False
            asc_bounded = json.loads(asc_bounded_rpc["result"]["content"][0]["text"])
            assert [e["seq"] for e in asc_bounded["events"]] == [300, 302, 304, 306]
            assert asc_bounded["truncated"] is True

            # Confirm a larger ascending limit=60 DOES reach chunk 3 (seq=400 sentinel).
            asc_hits_chunk3 = _mcp_tool_raw(
                port,
                "journal_query",
                {
                    "elements": ["APP-001", "ASV-001"],
                    "kinds": ["agent/task"],
                    "min_seq": 300,
                    "limit": 60,
                    "order": "asc",
                },
                req_id=23,
            )
            assert asc_hits_chunk3["result"]["isError"] is True

            # Restore seq=400 and seq=1200 payloads before multi-core concurrent workload.
            with bound_conn:
                bound_conn.executemany(
                    "INSERT INTO payloads (event, family, inline, blob, extra) VALUES (?, ?, ?, ?, ?)",
                    [saved_seq400, saved_seq1200],
                )
        finally:
            bound_conn.close()

        # 4. Multi-core concurrent workload on real-data fixtures under 300 MB RSS (E8):
        #    24-32 concurrent workers exercise storage_call reads/listings/searches/updates,
        #    native element-filtered journal_query (desc & asc), get_project_info,
        #    and incremental projection_fold across both real-data projects while
        #    sampling peak RSS in flight and post-load.
        import threading
        import time as _time

        archimate_ids = [s.id for s in archimate_client.list_all()]
        bookstore_ids = [s.id for s in bookstore_client.list_all()]
        workers = max(24, min(32, (os.cpu_count() or 8) * 2))

        def _read_rss_kb() -> int:
            return int(
                subprocess.check_output(
                    ["ps", "-o", "rss=", "-p", str(proc.pid)], text=True
                ).strip()
            )

        rss_samples: list[int] = [_read_rss_kb()]
        stop_sampling = threading.Event()

        def _sample_rss() -> None:
            while not stop_sampling.is_set():
                try:
                    rss_samples.append(_read_rss_kb())
                except Exception:
                    break
                _time.sleep(0.02)

        def _concurrent_op(idx: int) -> str:
            mode = idx % 8
            if mode == 0:
                c = remote.RemoteStorage(archimate_dir, port=port, retry_s=2.0)
                el_id = archimate_ids[idx % len(archimate_ids)]
                el = c.read_element(el_id)
                assert el.id == el_id and el.title
                return el.id
            if mode == 1:
                c = remote.RemoteStorage(bookstore_dir, port=port, retry_s=2.0)
                el_id = bookstore_ids[idx % len(bookstore_ids)]
                el = c.read_element(el_id)
                assert len(c.search("Book")) >= 1
                return el.id
            if mode == 2:
                rpc = _mcp_tool_raw(
                    port,
                    "journal_query",
                    {
                        "element": "APP-001",
                        "kinds": ["agent/task"],
                        "limit": 10,
                        "order": "desc",
                        "fields": "summary",
                    },
                    req_id=100 + idx,
                )
                assert rpc["result"]["isError"] is False
                payload = json.loads(rpc["result"]["content"][0]["text"])
                assert payload["count"] == 10
                assert payload["truncated"] is True
                assert payload["events"][0]["seq"] == 1200
                return "jq-desc"
            if mode == 3:
                rpc = _mcp_tool_raw(
                    port,
                    "journal_query",
                    {
                        "elements": ["APP-001", "PRC-001"],
                        "kinds": ["agent/task"],
                        "min_seq": 100,
                        "limit": 8,
                        "order": "asc",
                        "fields": "summary",
                    },
                    req_id=400 + idx,
                )
                assert rpc["result"]["isError"] is False
                payload = json.loads(rpc["result"]["content"][0]["text"])
                assert payload["count"] == 8
                assert payload["events"][0]["seq"] >= 100
                return "jq-asc"
            if mode == 4:
                c = remote.RemoteStorage(archimate_dir, port=port, retry_s=2.0)
                summaries = c.list_aspect("application")
                assert len(summaries) >= 10
                return f"aspect:{len(summaries)}"
            if mode == 5:
                rpc = _mcp_tool_raw(
                    port,
                    "get_project_info",
                    {"project_path": str(archimate_dir)},
                    req_id=700 + idx,
                )
                assert rpc["result"]["isError"] is False
                info = json.loads(rpc["result"]["content"][0]["text"])
                assert info["element_count"] == len(real_archimate_files)
                return "project-info"
            if mode == 6:
                c = remote.RemoteStorage(bookstore_dir, port=port, retry_s=2.0)
                mod1 = c.read_element("MOD-001")
                updated = c.write_element(mod1, intent="update", actor="load-worker")
                assert updated.element_id == "MOD-001"
                return "update"
            rpc = _mcp_tool_raw(
                port,
                "spec_editor_system",
                {
                    "command": "projection_fold",
                    "project_path": str(archimate_dir),
                },
                req_id=1000 + idx,
            )
            assert rpc["result"]["isError"] is False
            assert rpc["result"]["structuredContent"]["status"] == "ok"
            assert rpc["result"]["structuredContent"]["value"]["seq"] >= 1800
            return "fold"

        total_requests = workers * 8
        sampler = threading.Thread(target=_sample_rss, daemon=True)
        sampler.start()
        try:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                outcomes = list(pool.map(_concurrent_op, range(total_requests)))
        finally:
            stop_sampling.set()
            sampler.join(timeout=2.0)
        rss_samples.append(_read_rss_kb())

        assert len(outcomes) == total_requests
        assert outcomes.count("jq-desc") == workers
        assert outcomes.count("jq-asc") == workers
        assert outcomes.count("project-info") == workers
        assert outcomes.count("update") == workers
        assert outcomes.count("fold") == workers

        # Peak and post-load RSS must stay well under the 300 MB budget.
        peak_rss_kb = max(rss_samples)
        assert peak_rss_kb > 0
        assert peak_rss_kb < 300 * 1024, f"se-server RSS too high: {peak_rss_kb} KB"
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
        monkeypatch.setattr("src.journal.store.claim_journal_writer", lambda _p: False)
        monkeypatch.setattr("src.journal.store.take_store_ownership", lambda _p: None)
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


@verifies("COM-3018", "COM-3017")
def test_worker_delivery_helpers_use_shared_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Worker delivery helpers resolve storage via shared_storage, not FilesystemStorage."""
    import importlib
    import inspect
    import sys
    from types import SimpleNamespace

    from tests.architecture.storage_boundary import ROOT, violations_in_source

    def _load_delivery_helper(filename: str, symbol: str):
        for mod_path in sorted(ROOT.glob(f"plugins/*/src/*/delivery/{filename}")):
            src_dir = str(mod_path.parents[2])
            if src_dir not in sys.path:
                sys.path.insert(0, src_dir)
            pkg_name = mod_path.parents[1].name
            mod = importlib.import_module(f"{pkg_name}.delivery.{mod_path.stem}")
            return getattr(mod, symbol)
        return None

    check_protected = _load_delivery_helper(
        "coder_write_guard.py", "_check_worktree_protected_rules"
    )
    file_blame = _load_delivery_helper(
        "coder_acceptance.py", "file_baseline_blame_bug_source"
    )
    if check_protected is None and file_blame is None:
        pytest.skip("delivery helper plugin not installed in this checkout")

    def _forbid_direct_fs(*_args, **_kwargs):
        raise AssertionError("direct FilesystemStorage construction is forbidden")

    monkeypatch.setattr(fs, "FilesystemStorage", _forbid_direct_fs)

    shared_calls: list[Path] = []
    written_elements: list[Element] = []

    class _FakeSharedStore:
        def read_element(self, element_id: str) -> Element:
            if element_id == "REQ-100":
                return Element(
                    id="REQ-100",
                    aspect="requirements",
                    element_type="requirement",
                    title="Approved rule change",
                    status=ElementStatus.REVIEWED,
                )
            raise KeyError(element_id)

        def list_all(self):
            return []

        def allocate_id(self, prefix: str) -> str:
            return f"{prefix}-9001"

        def write_element(self, element: Element, **_kwargs):
            written_elements.append(element)
            return SimpleNamespace(element_id=element.id)

    fake_store = _FakeSharedStore()

    def _fake_shared_storage(project_path: Path | str, *, refresh: bool = True):
        shared_calls.append(Path(project_path))
        return fake_store

    monkeypatch.setattr(fs, "shared_storage", _fake_shared_storage)

    project_dir = tmp_path / "project"
    project_dir.mkdir()
    (project_dir / "methodology.yaml").write_text("name: sample\n", encoding="utf-8")

    if check_protected is not None:
        assert not violations_in_source(inspect.getsource(check_protected))
        tree = tmp_path / "worktree"
        protected_rel = "src/storage/filesystem.py"
        protected_file = tree / protected_rel
        protected_file.parent.mkdir(parents=True, exist_ok=True)
        protected_file.write_text(
            "def _make_path(self):\n    return 'after'\n",
            encoding="utf-8",
        )
        workspace = SimpleNamespace(
            project=project_dir,
            run_id="run-shared-storage",
            before={protected_rel: b"def _make_path(self):\n    return 'before'\n"},
        )
        result = check_protected(
            workspace,
            tree,
            [protected_rel],
            storage=None,
            task_payload={"protected_rule_change": "REQ-100"},
        )
        assert result == ""
        assert project_dir in shared_calls

    if file_blame is not None:
        assert not violations_in_source(inspect.getsource(file_blame))
        shared_calls.clear()
        bug_id, bug_rank = file_blame(
            project_dir,
            selector="tests/test_sample.py::test_preexisting",
            suspected_file="src/sample.py",
            traceback_tail="AssertionError: baseline failed",
            plan_id="PLAN-1",
            task_id="PLAN-1::T1",
            blocked_source_id="SRC-100",
            blocked_owner_rank=2,
            storage=None,
        )
        assert bug_id == "SRC-BUG-9001"
        assert bug_rank > 2
        assert shared_calls == [project_dir]
        assert len(written_elements) == 1
        assert written_elements[0].id == "SRC-BUG-9001"


@verifies("COM-3017")
def test_remote_storage_no_unbounded_list_all_cache(tmp_path: Path) -> None:
    remote.token_path(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    remote.token_path(tmp_path).write_text("tok-123", encoding="utf-8")
    client = remote.RemoteStorage(tmp_path, port=1, retry_s=0.1)

    assert not hasattr(client, "_list_all_cache")
    assert not hasattr(client, "_list_all_lock")

    calls: list[tuple[str, dict]] = []
    server_items: list[dict[str, str]] = [
        {
            "id": "MOD-001",
            "aspect": "modules",
            "element_type": "module",
            "title": "One",
            "status": "draft",
        }
    ]

    def fake_call(op: str, **args: object) -> object:
        calls.append((op, dict(args)))
        if op == "list_all":
            offset = int(args.get("offset", 0))
            limit = int(args.get("limit", 0))
            sliced = server_items[offset:]
            return sliced[:limit] if limit else sliced
        if op == "write_element":
            return {"element_id": "MOD-001", "merged": False, "kept_fields": []}
        if op == "delete_element":
            return None
        raise AssertionError(f"unexpected op: {op}")

    client._call = fake_call  # type: ignore[method-assign]

    first = client.list_all()
    assert [s.id for s in first] == ["MOD-001"]
    assert not hasattr(client, "_list_all_cache")
    assert not any(
        isinstance(v, (list, tuple, dict)) and len(v) > 0
        for v in client.__dict__.values()
    )

    # Repeated full list_all calls always query the server directly without caching.
    server_items.append(
        {
            "id": "MOD-002",
            "aspect": "modules",
            "element_type": "module",
            "title": "Two",
            "status": "draft",
        }
    )
    second = client.list_all()
    assert [s.id for s in second] == ["MOD-001", "MOD-002"]
    assert calls == [
        ("list_all", {"offset": 0, "limit": 0}),
        ("list_all", {"offset": 0, "limit": 0}),
    ]

    # Paginated calls, writes, and deletes also operate without client-side cache state.
    page = client.list_all(offset=1, limit=1)
    assert [s.id for s in page] == ["MOD-002"]
    client.write_element(_module("MOD-001", "One"), intent="update")
    client.delete_element("MOD-001")
    assert not hasattr(client, "_list_all_cache")
    assert [c[0] for c in calls] == [
        "list_all",
        "list_all",
        "list_all",
        "write_element",
        "delete_element",
    ]


def test_mcp_headers_and_post_unix_include_project_key(monkeypatch) -> None:
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "journal_head",
                    "project_key": "proj-abc",
                },
            },
        }
    ).encode("utf-8")

    headers = remote._mcp_headers(body)
    assert headers["X-Project-Key"] == "proj-abc"
    assert "X-Project-Key" not in remote._mcp_headers(b"{}")

    captured: list[dict[str, str]] = []

    class FakeResponse:
        will_close = True
        status = 200

        def read(self) -> bytes:
            return json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps({"status": "ok"})}
                        ]
                    },
                }
            ).encode("utf-8")

    class FakeUnixConn:
        def __init__(self, socket_path: str, timeout: float) -> None:
            self.timeout = timeout
            self.sock = None

        def request(
            self, method: str, path: str, body: bytes, req_headers: dict[str, str]
        ) -> None:
            captured.append(dict(req_headers))

        def getresponse(self) -> FakeResponse:
            return FakeResponse()

        def close(self) -> None:
            pass

    monkeypatch.setattr(remote, "_UnixHTTPConnection", FakeUnixConn)
    reply = remote._post_unix("/tmp/fake.sock", body, timeout=1.0)
    assert reply == {"status": "ok"}
    assert captured[0]["X-Project-Key"] == "proj-abc"


def test_post_system_command_injects_project_key_and_caches_unknown(
    tmp_path: Path, monkeypatch
) -> None:
    from src.config.project_runtime_paths import project_runtime_dir
    from src.journal import store

    runtime_dir = project_runtime_dir(tmp_path)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / "mcp-http.json").write_text(
        json.dumps({"pid": 999999, "port": 18088}), encoding="utf-8"
    )
    monkeypatch.setattr(store, "_UNKNOWN_SYSTEM_COMMANDS", set())
    monkeypatch.setattr(store, "_PROJECT_KEY_CACHE", {})
    monkeypatch.setattr(store, "_project_key_for_root", lambda _root: "se-test-key")

    seen_bodies: list[dict[str, object]] = []

    def fake_post(port: int, body: bytes, timeout: float) -> dict[str, object]:
        assert port == 18088
        seen_bodies.append(json.loads(body))
        return {"status": "error", "message": "Unknown command: journal_head"}

    monkeypatch.setattr(remote, "_post", fake_post)

    assert store._post_system_command(tmp_path, "journal_head", {}) is None
    assert len(seen_bodies) == 1
    args = seen_bodies[0]["params"]["arguments"]  # type: ignore[index]
    assert args["project_key"] == "se-test-key"

    # Second call hits _UNKNOWN_SYSTEM_COMMANDS and skips remote._post.
    assert store._post_system_command(tmp_path, "journal_head", {}) is None
    assert len(seen_bodies) == 1
