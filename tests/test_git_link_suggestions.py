"""Tests for git co-edit link suggestions (COM-558)."""

import subprocess
from pathlib import Path

import pytest

from src.git_link_suggestions import (
    confirm_link,
    confirmed_links,
    reject_link,
    suggest_links,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")

    (tmp_path / "aspects" / "modules").mkdir(parents=True)
    element_path = tmp_path / "aspects" / "modules" / "COM-999.md"
    element_path.write_text("---\nid: COM-999\n---\ncontent\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    code_path = tmp_path / "src" / "widget.py"
    code_path.write_text("x = 1\n", encoding="utf-8")

    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "add element and code together")

    code_path.write_text("x = 2\n", encoding="utf-8")
    element_path.write_text("---\nid: COM-999\n---\nupdated\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "co-edit again")

    return tmp_path


def test_git_colocation_link_suggestion(repo: Path):
    suggestions = suggest_links("COM-999", repo_root=repo)
    files = {s.file for s in suggestions}
    assert "src/widget.py" in files
    match = next(s for s in suggestions if s.file == "src/widget.py")
    assert match.confidence == 1.0

    # Not a confirmed link yet.
    assert confirmed_links("COM-999", repo_root=repo) == []

    confirm_link("COM-999", "src/widget.py", repo_root=repo)
    assert confirmed_links("COM-999", repo_root=repo) == ["src/widget.py"]

    # Confirmed files stop showing up as new suggestions.
    suggestions_after = suggest_links("COM-999", repo_root=repo)
    assert "src/widget.py" not in {s.file for s in suggestions_after}


def test_git_colocation_link_suggestion_rejected_not_reproposed(repo: Path):
    reject_link("COM-999", "src/widget.py", repo_root=repo)
    suggestions = suggest_links("COM-999", repo_root=repo)
    assert "src/widget.py" not in {s.file for s in suggestions}
    assert confirmed_links("COM-999", repo_root=repo) == []
