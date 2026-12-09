"""The core skill catalog loader (COM-051)."""

from __future__ import annotations

from pathlib import Path

from src.delegation.skill_md import load_skill_catalog
from src.tracing import implements_module

implements_module("COM-051")


def _skill(root: Path, name: str, body: str) -> None:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: test\n---\n{body}\n", encoding="utf-8"
    )


def test_every_requested_skill_finds_prompt(tmp_path):
    _skill(tmp_path, "alpha", "ALPHA")
    _skill(tmp_path, "beta", "BETA")
    _skill(tmp_path, "unrequested", "NO")
    _skill(tmp_path, "empty", "")

    catalog = load_skill_catalog([tmp_path], ["alpha", "beta", "empty"])

    assert set(catalog) == {"alpha", "beta"}
    assert catalog["alpha"].prompt.strip() == "ALPHA"
    assert catalog["beta"].prompt.strip() == "BETA"


def test_empty_skill_list_loads_nothing(tmp_path):
    _skill(tmp_path, "alpha", "ALPHA")

    assert load_skill_catalog([tmp_path], []) == {}
