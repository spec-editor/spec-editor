"""`spec-editor migrate` must anchor the journal ignore pattern: a bare
``journal/`` also ignored ``src/journal/`` (found 2026-09-19)."""

from __future__ import annotations

from pathlib import Path

from src.cli.commands_migrate import _migrate_gitignore


def _run(project: Path, *, dry_run: bool) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    _migrate_gitignore(project, dry_run=dry_run, emit=lambda k, m: out.append((k, m)))
    return out


def test_fresh_project_gets_anchored_pattern(tmp_path: Path) -> None:
    _run(tmp_path, dry_run=False)
    assert (tmp_path / ".gitignore").read_text(encoding="utf-8") == "/journal/\n"


def test_legacy_unanchored_line_is_replaced_in_place(tmp_path: Path) -> None:
    gi = tmp_path / ".gitignore"
    gi.write_text("__pycache__/\njournal/\n*.log\n", encoding="utf-8")
    assert _run(tmp_path, dry_run=True)[0][0] == "WOULD"
    assert gi.read_text(encoding="utf-8") == "__pycache__/\njournal/\n*.log\n"
    out = _run(tmp_path, dry_run=False)
    assert out[0][0] == "OK" and "replaced" in out[0][1]
    assert gi.read_text(encoding="utf-8") == "__pycache__/\n/journal/\n*.log\n"
    assert _run(tmp_path, dry_run=False)[0][0] == "SKIP"
