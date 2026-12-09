"""Git co-edit based code <-> requirement link suggestions.



Complements the static `@implements` markup (src.tracing.implements) with an
inference step: files that were changed in the same commits as an element's
spec file are surfaced as link *suggestions* with a confidence score. A
suggestion is not a confirmed link — it is held separately until an analyst
confirms or rejects it. A confirmed suggestion becomes an ordinary link; a
rejected one is never suggested again. `@implements` stays the primary
source of links: this inference neither overrides nor rewrites it.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-558")


_CODE_EXTENSIONS = (".py", ".ts", ".tsx", ".js", ".jsx")
_STATE_RELATIVE_PATH = Path(".spec-editor") / "link_suggestions.json"


@dataclass(frozen=True)
class LinkSuggestion:
    element_id: str
    file: str
    confidence: float


def _find_aspects_root(repo_root: Path) -> Path | None:
    aspects_dir = repo_root / "aspects"
    if aspects_dir.is_dir() and any(aspects_dir.iterdir()):
        return aspects_dir
    return None


def _element_spec_paths(repo_root: Path, element_id: str) -> list[str]:
    aspects_root = _find_aspects_root(repo_root)
    if aspects_root is None:
        return []
    return [
        str(p.relative_to(repo_root)) for p in aspects_root.glob(f"*/{element_id}.md")
    ]


def _commits_touching(repo_root: Path, paths: list[str]) -> list[str]:
    if not paths:
        return []
    result = subprocess.run(
        ["git", "log", "--follow", "--format=%H", "--", *paths],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in result.stdout.splitlines() if line]


def _files_in_commit(repo_root: Path, commit: str) -> list[str]:
    result = subprocess.run(
        ["git", "show", "--name-only", "--format=", commit],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    return [line for line in result.stdout.splitlines() if line]


def _load_state(repo_root: Path) -> dict:
    state_path = repo_root / _STATE_RELATIVE_PATH
    if not state_path.exists():
        return {"confirmed": {}, "rejected": {}}
    return json.loads(state_path.read_text(encoding="utf-8"))


def _save_state(repo_root: Path, state: dict) -> None:
    state_path = repo_root / _STATE_RELATIVE_PATH
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def suggest_links(element_id: str, repo_root: str | Path = ".") -> list[LinkSuggestion]:
    """Suggest code files co-edited with `element_id`'s spec file, with confidence.

    Excludes files already confirmed or rejected for this element.
    """
    root = Path(repo_root).resolve()
    state = _load_state(root)
    confirmed = set(state.get("confirmed", {}).get(element_id, []))
    rejected = set(state.get("rejected", {}).get(element_id, []))

    commits = _commits_touching(root, _element_spec_paths(root, element_id))
    if not commits:
        return []

    counts: dict[str, int] = {}
    for commit in commits:
        for file in _files_in_commit(root, commit):
            if file.endswith(_CODE_EXTENSIONS):
                counts[file] = counts.get(file, 0) + 1

    total = len(commits)
    suggestions = [
        LinkSuggestion(
            element_id=element_id, file=file, confidence=round(count / total, 4)
        )
        for file, count in counts.items()
        if file not in confirmed and file not in rejected
    ]
    return sorted(suggestions, key=lambda s: (-s.confidence, s.file))


def confirmed_links(element_id: str, repo_root: str | Path = ".") -> list[str]:
    """Files whose suggestion for `element_id` has been confirmed as a link."""
    root = Path(repo_root).resolve()
    state = _load_state(root)
    return list(state.get("confirmed", {}).get(element_id, []))


def confirm_link(element_id: str, file: str, repo_root: str | Path = ".") -> None:
    """Turn a suggestion into an ordinary confirmed link."""
    root = Path(repo_root).resolve()
    state = _load_state(root)
    confirmed = state.setdefault("confirmed", {}).setdefault(element_id, [])
    if file not in confirmed:
        confirmed.append(file)
    _save_state(root, state)


def reject_link(element_id: str, file: str, repo_root: str | Path = ".") -> None:
    """Discard a suggestion; it will not be proposed again."""
    root = Path(repo_root).resolve()
    state = _load_state(root)
    rejected = state.setdefault("rejected", {}).setdefault(element_id, [])
    if file not in rejected:
        rejected.append(file)
    _save_state(root, state)
