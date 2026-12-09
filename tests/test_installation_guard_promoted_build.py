"""SRC-BUG-917: a revision promoted while the tests ran is not a test leak."""

import os
from pathlib import Path

from tests import installation_isolation as iso


def _home(tmp_path: Path) -> tuple[Path, str, str]:
    current_rev, other_rev = "a" * 64, "b" * 64
    revisions = tmp_path / "builds" / "proj" / "revisions"
    for rev in (current_rev, other_rev):
        (revisions / rev / "src").mkdir(parents=True)
        (revisions / rev / "src" / "mod.py").write_text("", encoding="utf-8")
    os.symlink(revisions / current_rev, tmp_path / "builds" / "proj" / "current")
    return tmp_path, current_rev, other_rev


def test_files_of_the_promoted_revision_are_installation_activity(
    tmp_path, monkeypatch
):
    home, current_rev, _ = _home(tmp_path)
    monkeypatch.setattr(iso, "_LIVE_REGISTRY", str(home))
    assert iso._promoted_build_file(f"builds/proj/revisions/{current_rev}/src/mod.py")
    assert iso._installation_runtime_file(
        f"builds/proj/revisions/{current_rev}/src/mod.py"
    )


def test_files_of_a_staged_revision_are_installation_activity(tmp_path, monkeypatch):
    """COM-1923#AC-1 failed on a promotion staged in ``.<rev>.partial``."""
    home, _, _ = _home(tmp_path)
    monkeypatch.setattr(iso, "_LIVE_REGISTRY", str(home))
    staged = f"builds/proj/revisions/.{'c' * 64}.partial/.claude/skills/x/SKILL.md"
    assert iso._installation_runtime_file(staged)
    assert not iso._promoted_build_file("builds/proj/revisions/.partial/src/mod.py")


def test_operator_workspace_files_are_installation_activity():
    assert iso._installation_runtime_file("operator/tmp_sweeper.out")
    assert not iso._installation_runtime_file("operatorx/file")


def test_files_of_another_revision_still_fail_the_guard(tmp_path, monkeypatch):
    home, _, other_rev = _home(tmp_path)
    monkeypatch.setattr(iso, "_LIVE_REGISTRY", str(home))
    assert not iso._promoted_build_file(f"builds/proj/revisions/{other_rev}/src/mod.py")
    assert not iso._promoted_build_file("builds/proj/current")
    assert not iso._promoted_build_file("projects.json")
