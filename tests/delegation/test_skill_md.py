"""Tests for the ``SKILL.md`` parser/loader/renderer (COM-051)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.delegation.skill_md import (
    SKILL_MD_FILENAME,
    Skill,
    load_skill_md,
    parse_skill_md,
    render_skill_md,
)
from src.tracing import implements_module, verifies

implements_module("COM-051")


_SAMPLE = """\
---
name: sample_skill
description: One-line description of the skill.
triggers:
- refactor
- cleanup
metadata:
  tools:
  - read_file
  - edit_file
  requires_owner_confirmation: true
---

Body text of the skill prompt.

Second paragraph.
"""

_SHIPPED_SKILL_IDS = ("coding_agent", "delegate", "reengineer", "refactor")


def test_parse_skill_md_reads_front_matter_and_body() -> None:
    skill = parse_skill_md(_SAMPLE)

    assert skill.name == "sample_skill"
    assert skill.description == "One-line description of the skill."
    assert skill.triggers == ["refactor", "cleanup"]
    assert skill.tools == ["read_file", "edit_file"]
    assert skill.requires_owner_confirmation is True
    assert skill.prompt == "Body text of the skill prompt.\n\nSecond paragraph."


def test_parse_skill_md_defaults_missing_optional_fields() -> None:
    minimal = "---\nname: bare\n---\n\nJust a prompt.\n"

    skill = parse_skill_md(minimal)

    assert skill.name == "bare"
    assert skill.description == ""
    assert skill.triggers == []
    assert skill.tools == []
    assert skill.requires_owner_confirmation is False


def test_render_skill_md_round_trips_through_parse() -> None:
    skill = Skill(
        name="round_trip",
        description="Round-trips cleanly.",
        prompt="Line one.\n\nLine two.",
        tools=["search_elements"],
        requires_owner_confirmation=True,
        triggers=["trigger a"],
    )

    rendered = render_skill_md(skill)
    reparsed = parse_skill_md(rendered)

    assert reparsed == skill


def test_load_skill_md_reads_file(tmp_path: Path) -> None:
    target = tmp_path / "my_skill" / SKILL_MD_FILENAME
    target.parent.mkdir()
    target.write_text(_SAMPLE, encoding="utf-8")

    skill = load_skill_md(target)

    assert skill.name == "sample_skill"


@pytest.mark.parametrize("skill_id", _SHIPPED_SKILL_IDS)
def test_shipped_skill_md_files_parse_and_round_trip(skill_id: str) -> None:
    path = data_path("skills") / skill_id / SKILL_MD_FILENAME
    assert path.is_file(), f"missing shipped {path}"

    skill = load_skill_md(path)

    assert skill.name == skill_id
    assert skill.description
    assert skill.prompt
    assert parse_skill_md(render_skill_md(skill)) == skill


@verifies("COM-3169")
def test_skill_md_pinned_and_archived_round_trip() -> None:
    minimal = parse_skill_md("---\nname: plain\n---\n\nPrompt.\n")
    assert minimal.pinned is False
    assert minimal.archived is False
    rendered_minimal = render_skill_md(minimal)
    assert "pinned:" not in rendered_minimal
    assert "archived:" not in rendered_minimal

    guarded = Skill(
        name="guarded",
        description="Human-curated skill.",
        prompt="Keep intact.",
        pinned=True,
        archived=True,
    )
    rendered = render_skill_md(guarded)
    assert "pinned: true" in rendered
    assert "archived: true" in rendered
    assert parse_skill_md(rendered) == guarded
