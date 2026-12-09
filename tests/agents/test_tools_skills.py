"""The agent's explicit way into levels 2 and 3 of the skills catalog (COM-051).

Levels 2 and 3 are behind a tool call the role makes itself: a prompt carries
level 1 (names and one-line summaries) and nothing more, and the metadata,
triggers and ``SKILL.md`` bodies only ever arrive as the answer to
``list_skills`` / ``view_skill``.


"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.tools import get_tool_definitions
from src.agents.tools_skills import (
    add_skill_tools_handlers,
    list_skills_tool,
    view_skill_tool,
)
from src.tracing import implements_module, verifies
from tests.needs_plugin import plugin_or_skip

implements_module("COM-051")


_SKILL_MD = """\
---
name: {name}
description: {description}
triggers:
- {trigger}
metadata:
  tools:
  - read_element
  requires_owner_confirmation: false
---

Full prompt body of {name}, which only level 3 ever shows.
"""


def _write_skill(project: Path, name: str, description: str, trigger: str) -> None:
    skill_dir = project / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        _SKILL_MD.format(name=name, description=description, trigger=trigger),
        encoding="utf-8",
    )


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    _write_skill(root, "alpha", "Does alpha work.", "alpha-trigger")
    _write_skill(root, "beta", "Does beta work.", "beta-trigger")
    return root


@pytest.fixture()
@verifies("COM-2816")
def plugin_skills() -> None:
    """Skip a test of the skills service the plugin provides: needs the plugin."""
    plugin_or_skip("skills_memory", "SkillsMemoryService")


# ── nothing above level 1 reaches the prompt on its own ─────────────


@pytest.mark.usefixtures("plugin_skills")
def test_role_prompt_carries_level_1_only(project: Path) -> None:
    from src.mcp.system_tools import _build_role_system_prompt

    prompt = _build_role_system_prompt("coding", str(project), "You are a coder.")

    assert "- alpha — Does alpha work." in prompt  # level 1
    assert "alpha-trigger" not in prompt  # level 2
    assert "beta-trigger" not in prompt
    assert "Full prompt body of alpha" not in prompt  # level 3
    assert "Full prompt body of beta" not in prompt


# ── level 2, by explicit request, for the named skills only ─────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("plugin_skills")
async def test_list_skills_answers_level_2_for_named_skills_only(project: Path) -> None:
    answer = await list_skills_tool(str(project), ["alpha"])

    assert answer["status"] == "ok"
    assert answer["level"] == 2
    assert [skill["name"] for skill in answer["skills"]] == ["alpha"]
    assert answer["skills"][0]["triggers"] == ["alpha-trigger"]
    assert answer["skills"][0]["tools"] == ["read_element"]
    # The body stays at level 3, and beta was not asked about.
    assert "Full prompt body" not in str(answer)
    assert "beta" not in str(answer)


@pytest.mark.asyncio
@pytest.mark.usefixtures("plugin_skills")
async def test_list_skills_reports_names_it_found_nothing_for(project: Path) -> None:
    answer = await list_skills_tool(str(project), ["alpha", "nope"])

    assert [skill["name"] for skill in answer["skills"]] == ["alpha"]
    assert answer["unknown"] == ["nope"]


@pytest.mark.asyncio
async def test_list_skills_without_names_is_refused(project: Path) -> None:
    answer = await list_skills_tool(str(project), [])

    assert answer["status"] == "error"
    assert answer["code"] == "names_required"
    assert "skills" not in answer


# ── level 3, by explicit request, for the named skill ───────────────


@pytest.mark.asyncio
@pytest.mark.usefixtures("plugin_skills")
async def test_view_skill_answers_level_3_from_skill_md(project: Path) -> None:
    answer = await view_skill_tool(str(project), "alpha")

    assert answer["status"] == "ok"
    assert answer["level"] == 3
    assert answer["name"] == "alpha"
    assert "Full prompt body of alpha" in answer["skill_md"]
    assert "name: alpha" in answer["skill_md"]
    assert "Full prompt body of beta" not in answer["skill_md"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("plugin_skills")
async def test_view_skill_of_unknown_name_is_an_error(project: Path) -> None:
    answer = await view_skill_tool(str(project), "nope")

    assert answer["status"] == "error"
    assert answer["code"] == "unknown_skill"


# ── both levels are reachable as read-only agent tools ──────────────


def test_both_levels_are_registered_read_only_tools() -> None:
    names = {tool.name for tool in get_tool_definitions(writable=False)}

    assert {"list_skills", "view_skill"}.issubset(names)


@pytest.mark.asyncio
@pytest.mark.usefixtures("plugin_skills")
async def test_registered_handlers_answer_for_the_loaded_project(project: Path) -> None:
    handlers: dict = {}
    add_skill_tools_handlers(handlers, str(project / "source"))

    listing = await handlers["list_skills"](names=["beta"])
    view = await handlers["view_skill"](name="beta")

    assert [skill["name"] for skill in listing["skills"]] == ["beta"]
    assert "Full prompt body of beta" in view["skill_md"]
