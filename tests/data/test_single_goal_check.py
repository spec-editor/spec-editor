"""Tests for :mod:`data.single_goal_check` — the single-goal shape (HLS-011)."""

from __future__ import annotations

from pathlib import Path

import frontmatter

from data.single_goal_check import (
    ViolationKind,
    check_single_goal,
    find_flow_items,
    parse_realized_by,
)
from src.storage.models import Element
from tests.own_model import skip_without_own_model

REPO_ROOT = Path(__file__).resolve().parents[2]
ASPECTS = REPO_ROOT / "aspects"

GOAL_BODY = """\
Goal (catalog group: Delivery). Every incoming signal ends up as a work item.

Scope of the goal:
- Entry point is the Delivery board (SCR-018).
- Signals arrive through the breakpoints column (WID-019) and the Ops tree (WID-016).

realized_by: SCR-018, WID-019, WID-016.

This element states the goal only.
"""

KNOWN_IDS = frozenset({"SCR-018", "WID-019", "WID-016", "DS-001", "HLS-011"})


def _goal(content: str = GOAL_BODY, **overrides) -> Element:
    fields: dict = {
        "aspect": "user_scenarios",
        "element_type": "high_level_scenario",
        "id": "HLS-011",
        "title": "Owner turns an incoming signal into tracked delivery work",
        "content": content,
    }
    fields.update(overrides)
    return Element(**fields)


def test_goal_with_three_resolvable_targets_passes() -> None:
    report = check_single_goal(_goal(), KNOWN_IDS)

    assert report.passed
    assert report.violations == ()
    assert report.realized_by == ("SCR-018", "WID-019", "WID-016")
    assert report.unresolved == ()


def test_unresolvable_target_fails() -> None:
    report = check_single_goal(_goal(), KNOWN_IDS - {"WID-016"})

    assert not report.passed
    assert report.kinds() == (ViolationKind.UNRESOLVED_REALIZED_BY,)
    assert report.unresolved == ("WID-016",)
    assert "WID-016" in report.violations[0].message


def test_embedded_numbered_flow_fails() -> None:
    body = (
        GOAL_BODY
        + """
Flow:
1. Owner opens Pipeline and sees the breakpoint card.
2. Owner selects the card; the inspector opens.
3. Owner triggers Formulate.
"""
    )

    report = check_single_goal(_goal(body), KNOWN_IDS)

    assert not report.passed
    assert report.kinds() == (ViolationKind.EMBEDDED_FLOW,)
    assert [item.text[:2] for item in report.flow_items] == ["1.", "2.", "3."]


def test_embedded_step_labelled_block_fails() -> None:
    body = (
        GOAL_BODY
        + """
- Step 1: open the board.
- Step 2: move the item to a lane.
"""
    )

    report = check_single_goal(_goal(body), KNOWN_IDS)

    assert report.kinds() == (ViolationKind.EMBEDDED_FLOW,)


def test_scope_bullets_are_not_a_flow() -> None:
    assert find_flow_items(GOAL_BODY) == ()


def test_single_numbered_line_is_not_a_flow() -> None:
    body = GOAL_BODY + "\n1. The one shape the goal must keep.\n"

    assert check_single_goal(_goal(body), KNOWN_IDS).passed


def test_goal_without_realizing_surface_fails() -> None:
    body = "Goal. The owner wants tracked delivery work.\n"

    report = check_single_goal(_goal(body), KNOWN_IDS)

    assert report.kinds() == (ViolationKind.NO_REALIZED_BY,)
    assert report.realized_by == ()


def test_non_goal_element_type_fails() -> None:
    report = check_single_goal(
        _goal(element_type="detailed_scenario", id="DS-001"), KNOWN_IDS
    )

    assert ViolationKind.WRONG_ELEMENT_TYPE in report.kinds()


def test_realized_by_relationships_and_body_are_merged() -> None:
    element = _goal(
        relationships={"realized_by": [{"role": "realized_by", "target": "WID-029"}]}
    )

    assert parse_realized_by(element) == ("WID-029", "SCR-018", "WID-019", "WID-016")
    assert check_single_goal(element, KNOWN_IDS).unresolved == ("WID-029",)


def _load_element(path: Path) -> Element:
    post = frontmatter.load(path)
    return Element(
        aspect=post["aspect"],
        element_type=post["element_type"],
        id=post["id"],
        title=post["title"],
        status=post.get("status", "draft"),
        parent=post.get("parent"),
        children=post.get("children", []),
        relationships=post.get("relationships", {}),
        content=post.content,
    )


@skip_without_own_model
def test_hls_011_in_the_repository_model_passes() -> None:
    """The delivery-triage goal element itself is single-goal shaped."""
    ids = (frontmatter.load(path).get("id") for path in ASPECTS.rglob("*.md"))
    known_ids = {str(element_id) for element_id in ids if element_id}
    element = _load_element(ASPECTS / "user_scenarios" / "HLS-011.md")

    report = check_single_goal(element, known_ids)

    assert report.realized_by == ("SCR-018", "WID-019", "WID-016")
    assert report.passed, [v.message for v in report.violations]
