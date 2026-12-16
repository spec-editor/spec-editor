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
