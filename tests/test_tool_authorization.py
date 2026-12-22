"""Tool writes require caller context and project authorization."""

import contextvars
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.agents import tools
from src.auth import NoopAuthProvider
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.config.project_identity import load_project_identity
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1803", "COM-1874", "REQ-010")


@pytest.fixture(autouse=True)
def caller_context(monkeypatch):
    monkeypatch.setattr(
        tools, "_tool_caller", contextvars.ContextVar("caller", default="")
    )
    monkeypatch.setattr(
        tools, "_tool_project_path", contextvars.ContextVar("project", default="")
    )


@pytest.mark.parametrize("action", ["write", "delete"])
def test_missing_caller_is_refused_with_allow_all_provider(
    tmp_path, monkeypatch, action
):
    provider = Mock(return_value=NoopAuthProvider())
    monkeypatch.setattr("src.auth.create_auth_provider", provider)
    tools.set_tool_caller("", str(tmp_path))

    assert tools._check_auth(object(), "COM-1", action) is False
    provider.assert_not_called()


def test_missing_project_is_refused(monkeypatch):
    provider = Mock(return_value=NoopAuthProvider())
    monkeypatch.setattr("src.auth.create_auth_provider", provider)
    tools.set_tool_caller("owner")

    assert tools._check_auth(object(), "COM-1", "write") is False
    provider.assert_not_called()


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("project_source", ["context", "storage"])
def test_provider_decides_permission(tmp_path, monkeypatch, allowed, project_source):
    auth = Mock()
    auth.check.return_value = allowed
    provider = Mock(return_value=auth)
    monkeypatch.setattr("src.auth.create_auth_provider", provider)
    tools.set_tool_caller("owner", str(tmp_path) if project_source == "context" else "")
    storage = SimpleNamespace(_aspects_path=tmp_path / "aspects")

    assert tools._check_auth(storage, "COM-1", "write") is allowed
    provider.assert_called_once_with(str(tmp_path))
    auth.check.assert_called_once_with("owner", "COM-1", "write")


@pytest.mark.parametrize("failure", ["creation", "check"])
def test_auth_backend_failure_refuses_call(tmp_path, monkeypatch, failure):
    auth = Mock()
    provider = Mock(return_value=auth)
    if failure == "creation":
        provider.side_effect = RuntimeError("auth unavailable")
    else:
        auth.check.side_effect = RuntimeError("auth unavailable")
    monkeypatch.setattr("src.auth.create_auth_provider", provider)
    tools.set_tool_caller("owner", str(tmp_path))

    assert tools._check_auth(object(), "COM-1", "write") is False


@pytest.mark.parametrize("operation", ["create", "update", "delete"])
@verifies("COM-1803")
async def test_public_tool_refuses_unidentified_mutations(
    tmp_path, monkeypatch, operation
):
    """A refused call leaves the persisted model intact; an identified call succeeds."""
    # Use the actual single-user provider, whose allow-all policy still
    # requires the tool caller to identify itself.
    monkeypatch.setenv("SPEC_EDITOR__AUTH_BACKEND", "noop")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    storage.write_element(
        Element(id="MOD-1", title="Parent", aspect="modules", element_type="module"),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-1",
            title="Existing",
            aspect="modules",
            element_type="component",
            parent="MOD-1",
        ),
        intent="create",
    )
    handlers = tools.build_all_handlers(storage, methodology)
    if operation == "delete":
        handler = handlers["delete_element"]
        arguments = {"element_id": "COM-1", "project_path": str(tmp_path)}
    else:
        handler = handlers["write_element"]
        arguments = {
            "id": "COM-2" if operation == "create" else "COM-1",
            "title": "Changed",
            "aspect": "modules",
            "element_type": "component",
            "parent": "MOD-1",
            "intent": operation,
            "project_path": str(tmp_path),
        }
    arguments["project_key"] = load_project_identity(tmp_path).key
    before = {path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")}

    refused = await handler(**arguments)

    assert refused["status"] == "error", refused
    assert "Access denied" in refused["message"]
    assert {
        path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")
    } == before
    assert FilesystemStorage(tmp_path).read_element("COM-1").title == "Existing"
    assert not storage.exists("COM-2")

    tools.set_tool_caller("owner", str(tmp_path))
    accepted = await handler(**arguments)

    assert accepted["status"] == "ok", accepted
    reopened = FilesystemStorage(tmp_path)
    if operation == "delete":
        assert not reopened.exists("COM-1")
    else:
        assert reopened.read_element(arguments["id"]).title == "Changed"


@verifies("COM-1874")
async def test_internal_write_system_caller_passes_and_external_write_no_caller_refused(
    tmp_path, monkeypatch
):
    """SRC-BUG-796: internal host writes run as the system caller; external ones stay refused."""
    monkeypatch.setenv("SPEC_EDITOR__AUTH_BACKEND", "noop")
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    storage.write_element(
        Element(id="MOD-1", title="Parent", aspect="modules", element_type="module"),
        intent="create",
    )
    args = dict(
        id="COM-2",
        title="New",
        aspect="modules",
        element_type="component",
        parent="MOD-1",
        intent="create",
        **{"project_path": str(tmp_path)},
    )
    args["project_key"] = load_project_identity(tmp_path).key

    refused = await tools.write_element_tool(storage, methodology, **args)
    assert refused["status"] == "error" and "Access denied" in refused["message"]
    assert not storage.exists("COM-2")

    with tools.system_caller(tmp_path):
        written = await tools.write_element_tool(storage, methodology, **args)
    assert written["status"] == "ok", written
    assert storage.exists("COM-2")
    assert tools.get_tool_caller() == ""


@verifies("COM-1874")
def test_refused_write_journaled_with_caller_and_path(tmp_path, monkeypatch):
    """"""
    from src.journal.reader import JournalReader

    monkeypatch.setenv("SPEC_EDITOR__AUTH_BACKEND", "noop")
    load_project_identity(tmp_path)
    tools.set_tool_caller("", str(tmp_path))
    assert tools._check_auth(object(), "COM-9", "write") is False
    events = list(JournalReader(tmp_path).iter_events(kinds=["auth/refused"]))
    assert events and events[-1].elements == ["COM-9"]
    assert events[-1].payload["action"] == "write" and events[-1].payload["path"]
    assert events[-1].payload["caller"] == ""


@verifies("COM-1875")
def test_refused_write_journaled_for_unresolved_project(tmp_path, monkeypatch):
    """A refusal for a missing project is journaled when storage still yields a path."""
    from src.journal.reader import JournalReader

    monkeypatch.setenv("SPEC_EDITOR__AUTH_BACKEND", "noop")
    load_project_identity(tmp_path)
    storage = SimpleNamespace(_aspects_path=tmp_path / "aspects")
    assert tools._check_auth(storage, "COM-8", "delete") is False  # no caller
    events = list(JournalReader(tmp_path).iter_events(kinds=["auth/refused"]))
    assert (
        events[-1].payload["caller"] == "" and events[-1].payload["action"] == "delete"
    )
