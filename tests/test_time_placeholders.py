"""Time placeholders {{now}} / {{today}} on write (REQ-198, REQ-199)."""

from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from src.agents.tools import write_element_tool
from src.config.methodology import load_methodology
from src.config.project_identity import caller_identity
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module
from src.utils import placeholders
from src.utils.placeholders import substitute_time_placeholders

implements_module("REQ-198", "REQ-199")


# Tool writes are refused without an identified caller (SRC-BUG-796).
pytestmark = pytest.mark.usefixtures("identified_tool_caller")


_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: data_entities
    title: Data entities
    element_types:
      - name: entity
        title: Entity
"""

_MOMENT = datetime(2026, 10, 21, 6, 45, tzinfo=UTC)
_MSK = ZoneInfo("Europe/Moscow")


def _project(tmp_path: Path, monkeypatch):
    # tmp_path must already be bound via the bound_project fixture
    (tmp_path / "methodology.yaml").write_text(_METHODOLOGY_YAML, encoding="utf-8")
    monkeypatch.setattr(placeholders, "project_zone", lambda _p: _MSK)
    real = placeholders.substitute_time_placeholders
    monkeypatch.setattr(
        placeholders,
        "substitute_time_placeholders",
        lambda t, c, z: real(t, c, z, now=_MOMENT),
    )
    return FilesystemStorage(tmp_path), load_methodology(tmp_path / "methodology.yaml")


async def test_now_substituted_in_project_zone_before_storage(
    bound_project, monkeypatch
):
    tmp_path = bound_project
    storage, methodology = _project(tmp_path, monkeypatch)
    result = await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Stamp {{now}}",
        id="ENT-001",
        content="At {{now}}",
        intent="create",
        **caller_identity(tmp_path),
    )
    assert result["status"] == "ok", result
    stored = storage.read_element("ENT-001")
    assert stored.title == "Stamp 2026-10-21 09:45 MSK"
    assert stored.content == "At 2026-10-21 09:45 MSK"


async def test_today_and_result_lists_substitutions(bound_project, monkeypatch):
    tmp_path = bound_project
    storage, methodology = _project(tmp_path, monkeypatch)
    result = await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Day",
        id="ENT-001",
        content="Date {{today}}",
        intent="create",
        **caller_identity(tmp_path),
    )
    assert storage.read_element("ENT-001").content == "Date 2026-10-21"
    assert result["substitutions"] == [
        {"placeholder": "{{today}}", "value": "2026-10-21"}
    ]


async def test_unknown_placeholder_left_untouched_and_reported(
    bound_project, monkeypatch
):
    tmp_path = bound_project
    storage, methodology = _project(tmp_path, monkeypatch)
    result = await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Keep",
        id="ENT-001",
        content="Hello {{name}}",
        intent="create",
        **caller_identity(tmp_path),
    )
    assert result["status"] == "ok"
    assert storage.read_element("ENT-001").content == "Hello {{name}}"
    assert result["unknown_placeholders"] == ["{{name}}"]


def test_helper_is_deterministic():
    title, content, subs, unknown = substitute_time_placeholders(
        "{{today}}", "{{now}} {{x}}", _MSK, now=_MOMENT
    )
    assert (title, content) == ("2026-10-21", "2026-10-21 09:45 MSK {{x}}")
    assert len(subs) == 2 and unknown == ["{{x}}"]


async def test_now_substituted_makes_one_revision(bound_project, monkeypatch):
    from src.mcp.diff_tools import element_versions

    tmp_path = bound_project
    storage, methodology = _project(tmp_path, monkeypatch)
    await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Stamp {{now}}",
        id="ENT-001",
        content="At {{now}}",
        intent="create",
        **caller_identity(tmp_path),
    )
    versions = element_versions(tmp_path, element_id="ENT-001")["versions"]
    assert len(versions) == 1


async def test_tomorrow_left_unchanged_and_reported(bound_project, monkeypatch):
    tmp_path = bound_project
    storage, methodology = _project(tmp_path, monkeypatch)
    result = await write_element_tool(
        storage,
        methodology,
        aspect="data_entities",
        element_type="entity",
        title="Later",
        id="ENT-001",
        content="See {{tomorrow}}",
        intent="create",
        **caller_identity(tmp_path),
    )
    assert result["status"] == "ok"
    assert storage.read_element("ENT-001").content == "See {{tomorrow}}"
    assert result["unknown_placeholders"] == ["{{tomorrow}}"]
    assert result["substitutions"] == []


def test_source_add_substitutes_and_lists(bound_project, monkeypatch):
    from types import SimpleNamespace

    from src.cli import commands_ingest

    tmp_path = bound_project
    storage, _ = _project(tmp_path, monkeypatch)
    fact = SimpleNamespace(
        title="Plan {{today}}", description="At {{now}} {{tomorrow}}"
    )
    extractor = SimpleNamespace(extract=lambda _c: fact)
    diff_engine = SimpleNamespace(
        analyze=lambda _t, _d: SimpleNamespace(is_duplicate=False, conflicts=[])
    )
    printed: list[str] = []
    monkeypatch.setattr(
        commands_ingest.console, "print", lambda *a, **k: printed.append(str(a[0]))
    )
    commands_ingest._analyze_content(storage, extractor, diff_engine, "test.txt", "raw")
    stored = storage.read_element("SRC-001")
    assert stored.title == "Plan 2026-10-21"
    assert stored.content == "At 2026-10-21 09:45 MSK {{tomorrow}}"
    out = "\n".join(printed)
    assert "{{today}} -> 2026-10-21" in out
    assert "{{now}} -> 2026-10-21 09:45 MSK" in out
    assert "unknown placeholder {{tomorrow}}" in out
