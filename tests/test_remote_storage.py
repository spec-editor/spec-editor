"""SRC-BUG-1792: one model writer — other processes reach the server's storage over MCP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.storage import filesystem as fs
from src.storage import remote
from src.storage.filesystem import FilesystemStorage
from src.storage.models import (
    Element,
    ElementIdConflictError,
    ElementNotFoundForUpdateError,
    ElementStatus,
)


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
    monkeypatch.delenv("SPEC_EDITOR_STORAGE_REMOTE_CLIENTS", raising=False)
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


def test_remote_resolve_path_delegates_to_get_element_path(
    tmp_path: Path, monkeypatch
) -> None:
    remote.ensure_token(tmp_path)
    client = remote.RemoteStorage(tmp_path, port=8088, retry_s=0.1)

    def _call(op: str, **args):
        if op == "get_element_path":
            return "modules/MOD-004.md" if args["element_id"] == "MOD-004" else None
        raise AssertionError(f"Unexpected op: {op}")

    monkeypatch.setattr(client, "_call", _call)
    assert (
        client._resolve_path("MOD-004") == tmp_path / "aspects" / "modules/MOD-004.md"
    )
    with pytest.raises(KeyError, match="MISSING"):
        client._resolve_path("MISSING")
