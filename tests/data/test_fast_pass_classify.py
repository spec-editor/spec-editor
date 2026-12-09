"""The deterministic fast-pass lane classification of a source (COM-1118)."""

from __future__ import annotations

import socket

import pytest

from data.task_difficulty import (
    FAST_PASS_MAX_FILES,
    FAST_PASS_MAX_LINES,
    classify_fast_pass,
)
from src.tracing import implements_module

implements_module("COM-1118")


#: A source inside every bound: approved, names its element and file, small,
#: risk class A.
SOURCE = {
    "owner_approved": True,
    "elements": ["COM-042"],
    "files": ["packages/frontend/src/components/Tooltip.tsx"],
    "expected_files": 1,
    "expected_lines": 5,
    "change_kinds": ["label"],
    "risk_class": "A",
}


def _source(**changes):
    source = dict(SOURCE)
    for key, value in changes.items():
        if value is None:
            source.pop(key, None)
        else:
            source[key] = value
    return source


def test_classify_fast_pass_in_bounds_source():
    assert classify_fast_pass(SOURCE) == "fast_pass"


def test_classify_fast_pass_at_the_bounds():
    source = _source(
        expected_files=FAST_PASS_MAX_FILES, expected_lines=FAST_PASS_MAX_LINES
    )
    assert classify_fast_pass(source) == "fast_pass"


def test_classify_fast_pass_human_posed_without_approval():
    source = _source(owner_approved=None, author_kind="human")
    assert classify_fast_pass(source) == "fast_pass"


def test_classify_fast_pass_ui_place_instead_of_files():
    source = _source(files=None, ui_place="Tooltip of the element tree")
    assert classify_fast_pass(source) == "fast_pass"


@pytest.mark.parametrize(
    "broken",
    [
        {"owner_approved": False},
        {"elements": []},
        {"files": None},
        {"expected_files": FAST_PASS_MAX_FILES + 1},
        {"expected_files": None},
        {"expected_lines": FAST_PASS_MAX_LINES + 1},
        {"expected_lines": None},
        {"change_kinds": ["methodology"]},
        {"change_kinds": ["schema"]},
        {"change_kinds": ["migration"]},
        {"change_kinds": ["release_check"]},
        {"change_kinds": ["new_element_type"]},
        {"risk_class": "B"},
        {"risk_class": None},
    ],
    ids=lambda broken: "-".join(f"{k}={v}" for k, v in broken.items()),
)
def test_classify_fast_pass_single_broken_condition_goes_normal(broken):
    assert classify_fast_pass(_source(**broken)) == "normal"


def test_classify_fast_pass_open_plan_on_same_elements_goes_normal():
    assert classify_fast_pass(SOURCE, ["COM-042"]) == "normal"
    assert classify_fast_pass(SOURCE, ["COM-043"]) == "fast_pass"


def test_classify_fast_pass_owner_flag_forces_fast_lane():
    source = _source(
        fast_pass=True, risk_class="C", expected_files=9, change_kinds=["schema"]
    )
    assert classify_fast_pass(source, ["COM-042"]) == "fast_pass"


def test_classify_fast_pass_owner_flag_forces_normal_lane():
    assert classify_fast_pass(_source(fast_pass=False)) == "normal"


def test_classify_fast_pass_is_deterministic_and_calls_nothing(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("classify_fast_pass reached for the network")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)

    reordered = dict(reversed(list(SOURCE.items())))
    snapshot = dict(SOURCE)
    results = {classify_fast_pass(SOURCE, ["COM-043"]) for _ in range(5)}
    results.add(classify_fast_pass(reordered, ("COM-043",)))

    assert results == {"fast_pass"}
    assert snapshot == SOURCE


def test_check_fast_pass_conditions_names_each_failing_condition():
    from data.task_difficulty import check_fast_pass_conditions

    assert all(check_fast_pass_conditions(SOURCE).values())
    result = check_fast_pass_conditions(_source(risk_class="B", expected_lines=500))
    assert [k for k, ok in result.items() if not ok] == ["expected_lines", "risk_class"]
    # the owner flag is not part of the check; classify applies it
    assert classify_fast_pass(_source(risk_class="B", fast_pass=True)) == "fast_pass"
