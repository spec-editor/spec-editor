""""""

import contextvars
import json

import pytest

from src.agents import tools
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module

implements_module("COM-1849", note="confirmation bypasses the server's source guard.")


@pytest.fixture
def source(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR__AUTH_BACKEND", "noop")
    monkeypatch.setattr(
        tools, "_tool_caller", contextvars.ContextVar("caller", default="")
    )
    monkeypatch.setattr(
        tools, "_tool_project_path", contextvars.ContextVar("project", default="")
    )
    (tmp_path / "project.yaml").write_text("key: t\nid: ui-delete-source-test\n")
    storage = FilesystemStorage(tmp_path)
    element = Element(
        id="SRC-1",
        title="Human source",
        aspect="sources",
        element_type="source",
        content="Keep this in the audit copy.",
    )
    storage.write_element(element, intent="create")
    return storage, element


@pytest.fixture
def restriction(request, monkeypatch):
    if request.param is None:
        monkeypatch.delenv("SPEC_EDITOR__RESTRICT_SOURCE_DELETION", raising=False)
    else:
        monkeypatch.setenv("SPEC_EDITOR__RESTRICT_SOURCE_DELETION", request.param)
    return request.param


@pytest.mark.parametrize("restriction", [None, "true", "false"], indirect=True)
async def test_confirmed_delete_archives_and_removes_source(
    source, monkeypatch, restriction
):
    storage, element = source
    tools.set_tool_caller("owner", str(storage._aspects_path.parent))
    result = await tools.delete_element_tool(
        storage,
        element.id,
        force=True,
        project_key="t",
        project_path=str(storage._aspects_path.parent),
    )
    assert result["status"] == "ok", result
    assert not storage.exists(element.id)
    archives = list(
        (storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted").glob(
            "SRC-1_*.json"
        )
    )
    assert len(archives) == 1
    assert json.loads(archives[0].read_text()) == json.loads(element.model_dump_json())


async def test_audit_failure_preserves_source(source):
    storage, element = source
    root = storage._aspects_path.parent
    tools.set_tool_caller("owner", str(root))
    # A real filesystem failure, without changing permissions on the project.
    archive_dir = storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    archive_dir.parent.mkdir(parents=True, exist_ok=True)
    archive_dir.write_text("The audit directory cannot be created here.")

    result = await tools.delete_element_tool(
        storage,
        element.id,
        force=True,
        project_key="t",
        project_path=str(root),
    )

    assert result["status"] == "error"
    assert "audit copy" in result["message"]
    assert storage.read_element(element.id) == element


async def test_repeated_deletes_keep_both_audit_copies(source, monkeypatch):
    import time

    storage, element = source
    root = storage._aspects_path.parent
    tools.set_tool_caller("owner", str(root))
    monkeypatch.setattr(time, "time", lambda: 1_700_000_000)
    contents = [element.content, "The source was recreated with new content."]
    for index, content in enumerate(contents):
        if index:
            storage.write_element(
                element.model_copy(update={"content": content}), intent="create"
            )
        result = await tools.delete_element_tool(
            storage,
            element.id,
            force=True,
            project_key="t",
            project_path=str(root),
        )
        assert result["status"] == "ok", result

    archives = list(
        (storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted").glob(
            "SRC-1_*.json"
        )
    )
    assert len(archives) == 2
    assert {json.loads(archive.read_text())["content"] for archive in archives} == set(
        contents
    )


async def test_existing_audit_copy_is_not_overwritten(source, monkeypatch):
    import time

    storage, element = source
    root = storage._aspects_path.parent
    tools.set_tool_caller("owner", str(root))
    monkeypatch.setattr(time, "time_ns", lambda: 123)
    archive_dir = storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    archive_dir.mkdir(parents=True)
    archive = archive_dir / "SRC-1_123.json"
    archive.write_text("Previous audit copy")

    result = await tools.delete_element_tool(
        storage,
        element.id,
        force=True,
        project_key="t",
        project_path=str(root),
    )

    assert result["status"] == "error"
    assert "audit copy" in result["message"]
    assert storage.read_element(element.id) == element
    assert archive.read_text() == "Previous audit copy"


async def test_invalid_settings_do_not_allow_unconfirmed_source_delete(
    source, monkeypatch
):
    storage, element = source
    root = storage._aspects_path.parent
    tools.set_tool_caller("agent:coding", str(root))
    monkeypatch.setenv("SPEC_EDITOR__RESTRICT_SOURCE_DELETION", "invalid")

    with pytest.raises(ValueError):
        await tools.delete_element_tool(
            storage,
            element.id,
            project_key="t",
            project_path=str(root),
        )

    assert storage.exists(element.id)
    assert not (
        storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    ).exists()


@pytest.mark.parametrize(
    "arguments",
    [{}, {"force": False}, {"force": "false"}, {"force": "true"}, {"force": 1}],
)
@pytest.mark.parametrize("restriction", [None, "true"], indirect=True)
async def test_unconfirmed_agent_delete_is_refused(
    source, monkeypatch, arguments, restriction
):
    storage, element = source
    tools.set_tool_caller("agent:coding", str(storage._aspects_path.parent))
    result = await tools.delete_element_tool(
        storage,
        element.id,
        project_key="t",
        project_path=str(storage._aspects_path.parent),
        **arguments,
    )
    assert result["status"] == "error"
    assert "protected" in result["message"]
    assert storage.exists(element.id)
    assert not (
        storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    ).exists()


@pytest.mark.parametrize("foreign", ["key", "path"])
async def test_confirmed_delete_still_refuses_foreign_project(source, foreign):
    storage, element = source
    root = storage._aspects_path.parent
    tools.set_tool_caller("owner", str(root))
    result = await tools.delete_element_tool(
        storage,
        element.id,
        force=True,
        project_key="foreign" if foreign == "key" else "t",
        project_path=str(root / "foreign") if foreign == "path" else str(root),
    )
    assert result["status"] == "error"
    assert result["error"] == "project/mismatch"
    assert storage.exists(element.id)
    assert not (
        storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    ).exists()


async def test_confirmation_does_not_replace_delete_authorization(source):
    storage, element = source
    result = await tools.delete_element_tool(
        storage,
        element.id,
        force=True,
        project_key="t",
        project_path=str(storage._aspects_path.parent),
    )
    assert result["status"] == "error"
    assert "Access denied" in result["message"]
    assert storage.exists(element.id)
    assert not (
        storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
    ).exists()


@pytest.mark.parametrize("restriction", [None, "true", "false"], indirect=True)
def test_mcp_dispatch_preserves_confirmed_delete_identity(
    source, monkeypatch, restriction
):
    """Exercise the same dispatcher used by an independently launched HTTP server."""
    from src.mcp.server import MCPHandler

    storage, element = source
    root = storage._aspects_path.parent
    (root / "methodology.yaml").write_text(
        "name: test\nversion: '1.0'\naspects:\n"
        "  - name: sources\n    title: Sources\n    element_types:\n"
        "      - name: source\n        title: Source\n"
    )
    handler = MCPHandler(project_path=root, writable=True, project_key="t")
    identity = {"project_key": "t", "project_path": str(root)}

    def call(tool, *, refused=False, **arguments):
        response = handler.handle_request(
            "tools/call", {"name": tool, "arguments": {**identity, **arguments}}
        )
        assert response.get("isError", False) is refused, response
        return json.loads(response["content"][0]["text"])

    info = call("get_project_info")
    identity = {
        "project_key": info["project_key"],
        "project_path": info["project_path"],
    }
    assert identity == {"project_key": "t", "project_path": str(root)}
    assert (
        handler.guard_write_project(
            "delete_element",
            identity["project_key"],
            identity["project_path"],
        )
        is None
    )
    if restriction != "false":
        for arguments in (
            {},
            {"force": False},
            {"force": "false"},
            {"force": "true"},
            {"force": 1},
        ):
            answer = call(
                "delete_element", refused=True, element_id=element.id, **arguments
            )
            assert answer["status"] == "error" and "protected" in answer["message"]
            assert FilesystemStorage(root).exists(element.id)
            assert not (
                storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted"
            ).exists()
    assert call("delete_element", element_id=element.id, force=True)["status"] == "ok"
    assert not FilesystemStorage(root).exists(element.id)
    archives = list(
        (storage._aspects_path.parent / ".spec-editor" / "archive" / "deleted").glob(
            "SRC-1_*.json"
        )
    )
    assert len(archives) == 1
    assert json.loads(archives[0].read_text())["content"] == element.content
