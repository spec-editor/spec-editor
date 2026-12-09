"""Naming conventions of REQ-343 checked on the live model and on src/."""

import ast
import re
from pathlib import Path

import pytest
import yaml

from src.tracing import implements_module

implements_module("REQ-343")


ROOT = Path(__file__).resolve().parent.parent
LIVE_STATUSES = {"deprecated", "deleted", "rejected", "obsolete"}
IRREGULAR_PAST = {
    "Began",
    "Broke",
    "Built",
    "Chose",
    "Fell",
    "Found",
    "Gave",
    "Got",
    "Left",
    "Made",
    "Ran",
    "Sent",
    "Set",
    "Took",
    "Went",
    "Wrote",
    "Lost",
    "Put",
    "Read",
}
NOUN_SUFFIXES = (
    "tion",
    "sion",
    "ment",
    "ness",
    "ity",
    "ance",
    "ence",
    "ing",
    "er",
    "or",
    "ship",
)
BUILTIN_BASES = {
    "Exception",
    "ValueError",
    "RuntimeError",
    "OSError",
    "KeyError",
    "TypeError",
}


def _live_elements(element_type: str):
    found = []
    for path in sorted((ROOT / "aspects").rglob("*.md")):
        if "_deleted" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            continue
        # A closing fence at the end of the file (an element without a body, such as a kpi) ends
        # the front matter too.
        head = re.split(r"\n---[ \t]*(?:\n|\Z)", text, maxsplit=1)[0]
        meta = yaml.safe_load(head[4:]) or {}
        if (
            meta.get("element_type") != element_type
            or meta.get("status") in LIVE_STATUSES
        ):
            continue
        found.append((str(meta.get("id", path.stem)), str(meta.get("title", ""))))
    return found


def _words(name: str):
    return re.findall(
        r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", name.replace("_", " ").replace("-", " ")
    )


def _is_past(name: str):
    words = _words(name)
    return bool(words) and (
        words[-1].lower().endswith("ed") or words[-1].capitalize() in IRREGULAR_PAST
    )


def _is_noun_only(name: str):
    words = _words(name)
    if len(words) < 2:
        return True
    first = words[0].lower()
    return (
        first.endswith(NOUN_SUFFIXES)
        or first.endswith("s")
        and not first.endswith("ss")
    )


def test_naming_operations_titles_are_not_noun_only():
    bad = [f"{i}:{t}" for i, t in _live_elements("operation") if _is_noun_only(t)]
    assert not bad, bad


def test_naming_state_names_are_adjectives():
    bad = [
        f"{i}:{t}"
        for i, t in _live_elements("state")
        if _words(t) and _words(t)[-1].lower().endswith(NOUN_SUFFIXES)
    ]
    assert not bad, bad


def test_naming_event_names_are_past_tense():
    if not (ROOT / "aspects").is_dir():
        pytest.skip("private aspects/ model not present in public snapshot")
    events = _live_elements("event")
    assert events
    bad = [f"{i}:{t}" for i, t in events if not _is_past(t)]
    assert not bad, bad


def test_naming_exceptions_end_in_error():
    bad = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.ClassDef)
                and not node.name.endswith("Error")
                and any(
                    getattr(b, "id", getattr(b, "attr", "")) in BUILTIN_BASES
                    for b in node.bases
                )
            ):
                bad.append(f"{path}:{node.lineno}:{node.name}")
    assert not bad, bad
