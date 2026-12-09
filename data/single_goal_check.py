"""Is a high-level scenario shaped as a single goal? (HLS-011)

A ``high_level_scenario`` element states one owner goal and nothing else.
Two properties make that statement verifiable, and this module checks both:

* **Its realizing surfaces exist.** The ``realized_by`` list of a goal names
  the screens and widgets on which the goal is met (for HLS-011: SCR-018,
  WID-019, WID-016). A name that resolves to no element in the model makes
  the goal untraceable, so every target is looked up against the ids the
  caller passes in.
* **It carries no flow.** Steps — "1. Owner opens Pipeline", "2. Owner
  selects the card" — belong to the child detailed scenarios, each with its
  own acceptance criteria. An ordered list or a step-labelled block in the
  body of a goal means a flow was inlined where a goal was expected.

A *scope* list is not a flow: the unordered bullets a goal uses to delimit
its entry points stay legal, and only ordered items (``1.``, ``2)``) or
explicitly step-labelled lines count towards :data:`MIN_FLOW_ITEMS`.

:func:`check_single_goal` is a pure function: it reads the element and the
set of known ids it is given, calls nothing, writes nothing and reads no
clock. Loading the model and deciding what to do with a failing report are
the caller's job.

@implements HLS-011
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator
from enum import StrEnum

from pydantic import BaseModel, Field

from src.storage.models import Element

__all__ = [
    "GOAL_ELEMENT_TYPE",
    "MIN_FLOW_ITEMS",
    "REALIZED_BY_ROLE",
    "FlowItem",
    "SingleGoalReport",
    "SingleGoalViolation",
    "ViolationKind",
    "check_single_goal",
    "find_flow_items",
    "parse_realized_by",
]

#: The element type this check applies to.
GOAL_ELEMENT_TYPE = "high_level_scenario"

#: Relationship role (and body key) that names the realizing surfaces.
REALIZED_BY_ROLE = "realized_by"

#: How many ordered/step-labelled items make a body count as a flow. A
#: single numbered line is a sentence; two in a row are a list of steps.
MIN_FLOW_ITEMS = 2

#: An element id as the model writes it: ``SCR-018``, ``WID-019``, ``HLS-011``.
_ELEMENT_ID = re.compile(r"\b[A-Z][A-Z0-9]{1,5}-\d+\b")

#: A body line declaring the realizing surfaces: ``realized_by: A, B, C.``
_REALIZED_BY_LINE = re.compile(
    rf"^[ \t]*{REALIZED_BY_ROLE}[ \t]*:[ \t]*(?P<targets>.+)$",
    re.MULTILINE,
)

#: ``1. …`` / ``2) …``, optionally nested under a bullet.
_ORDERED_ITEM = re.compile(r"^[ \t]*(?:[-*+][ \t]+)?\d+[.)][ \t]+\S")

#: ``Step 3: …`` / Russian ``Шаг 3. …`` ("Step 3"), bulleted or not.
_STEP_ITEM = re.compile(
    r"^[ \t]*(?:[-*+][ \t]+)?(?:step|шаг)[ \t]*\d*[ \t]*[.):][ \t]*\S",
    re.IGNORECASE,
)


class ViolationKind(StrEnum):
    """What makes an element fail the single-goal shape."""

    WRONG_ELEMENT_TYPE = "wrong_element_type"
    NO_REALIZED_BY = "no_realized_by"
    UNRESOLVED_REALIZED_BY = "unresolved_realized_by"
    EMBEDDED_FLOW = "embedded_flow"


class FlowItem(BaseModel):
    """One ordered or step-labelled line found in the body."""

    model_config = {"frozen": True}

    line: int = Field(description="1-based line number within the element body")
    text: str = Field(description="The line itself, stripped")


class SingleGoalViolation(BaseModel):
    """A single reason the element is not a single-goal statement."""

    model_config = {"frozen": True}

    kind: ViolationKind
    message: str


class SingleGoalReport(BaseModel):
    """The verdict on one element, with everything the check looked at."""

    model_config = {"frozen": True}

    element_id: str
    realized_by: tuple[str, ...] = ()
    unresolved: tuple[str, ...] = ()
    flow_items: tuple[FlowItem, ...] = ()
    violations: tuple[SingleGoalViolation, ...] = ()

    @property
    def passed(self) -> bool:
        """True when the element is a single-goal statement."""
        return not self.violations

    def kinds(self) -> tuple[ViolationKind, ...]:
        """The kinds of the violations found, in the order reported."""
        return tuple(v.kind for v in self.violations)


def parse_realized_by(element: Element) -> tuple[str, ...]:
    """The realizing surfaces of ``element``, deduplicated, in reading order.

    Both places the model writes them are read: the ``realized_by``
    relationship entries of the frontmatter, and the ``realized_by:`` line
    of the body (``realized_by: SCR-018, WID-019, WID-016.``). Ids are taken
    by pattern, so trailing punctuation and spacing do not matter.
    """
    seen: dict[str, None] = {}
    for entry in element.relationships.get(REALIZED_BY_ROLE, []):
        seen.setdefault(entry.target.strip(), None)
    for match in _REALIZED_BY_LINE.finditer(element.content):
        for target in _ELEMENT_ID.findall(match.group("targets")):
            seen.setdefault(target, None)
    return tuple(seen)


def find_flow_items(content: str) -> tuple[FlowItem, ...]:
    """Ordered and step-labelled lines of ``content``, in body order."""
    return tuple(_iter_flow_items(content))


def _iter_flow_items(content: str) -> Iterator[FlowItem]:
    for number, line in enumerate(content.splitlines(), start=1):
        if _ORDERED_ITEM.match(line) or _STEP_ITEM.match(line):
            yield FlowItem(line=number, text=line.strip())


def check_single_goal(element: Element, known_ids: Collection[str]) -> SingleGoalReport:
    """Check that ``element`` is a single-goal high-level scenario.

    ``known_ids`` are the ids of every element of the model the goal may
    point at; nothing else is consulted. The report lists one violation per
    reason, and :attr:`SingleGoalReport.passed` is the verdict.
    """
    violations: list[SingleGoalViolation] = []

    if element.element_type != GOAL_ELEMENT_TYPE:
        violations.append(
            SingleGoalViolation(
                kind=ViolationKind.WRONG_ELEMENT_TYPE,
                message=(
                    f"{element.id} is a '{element.element_type}', "
                    f"the single-goal shape applies to '{GOAL_ELEMENT_TYPE}'"
                ),
            )
        )

    realized_by = parse_realized_by(element)
    unresolved = tuple(target for target in realized_by if target not in known_ids)
    if not realized_by:
        violations.append(
            SingleGoalViolation(
                kind=ViolationKind.NO_REALIZED_BY,
                message=(
                    f"{element.id} names no realizing surface: a goal is met "
                    f"somewhere, so '{REALIZED_BY_ROLE}' must not be empty"
                ),
            )
        )
    elif unresolved:
        violations.append(
            SingleGoalViolation(
                kind=ViolationKind.UNRESOLVED_REALIZED_BY,
                message=(
                    f"{element.id} points at unknown element(s): "
                    f"{', '.join(unresolved)}"
                ),
            )
        )

    flow_items = find_flow_items(element.content)
    if len(flow_items) >= MIN_FLOW_ITEMS:
        where = ", ".join(f"line {item.line}" for item in flow_items)
        violations.append(
            SingleGoalViolation(
                kind=ViolationKind.EMBEDDED_FLOW,
                message=(
                    f"{element.id} embeds a flow of {len(flow_items)} steps "
                    f"({where}); steps belong to child detailed scenarios"
                ),
            )
        )

    return SingleGoalReport(
        element_id=element.id,
        realized_by=realized_by,
        unresolved=unresolved,
        flow_items=flow_items,
        violations=tuple(violations),
    )
