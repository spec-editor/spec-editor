"""COM-149: the risk class (A/B/C/D) and ``product_visible`` flag of a change.

Every gate of MOD-005 asks the same two questions before it rules: how risky
is this change, and would a user see it. COM-149 answers both *before* the
gates run, from two inputs and nothing else:

- the **radius** — how many elements and files the change touches and how far
  apart they sit (:attr:`RiskAssessment.radius` and
  :attr:`RiskAssessment.spread`);
- **what is touched** — the subsystems behind those elements and files
  (:class:`Subsystem`).

The three rules COM-149 states, in the order they apply:

1. the methodology engine, the queues, the gates, deployment or data
   migrations are touched → the class is at least ``C``
   (:data:`HIGH_RISK_SUBSYSTEMS`);
2. screens or user scenarios are touched → ``product_visible`` is true
   (:data:`PRODUCT_VISIBLE_SUBSYSTEMS`), which is what COM-148's release gate
   escalates on;
3. an isolated change of a small radius that touches none of those → ``A``
   or ``B``.

The result travels with the gate's verdict: :meth:`RiskAssessment.as_decision_fields`
hands ``risk_class``, ``product_visible`` and ``risk_override_by`` straight to
:class:`src.methodology.gate_decision.GateDecision`, so every gate of a batch
reads one classification out of the journal instead of guessing its own. A
human who disagrees calls :meth:`RiskAssessment.override`, which keeps the
author of the override on the record — an overridden class is never anonymous.


"""

from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator

from src.tracing import implements, implements_module

implements_module("COM-149")


class RiskClass(StrEnum):
    """The risk class of the work a decision is made about (COM-149)."""

    A = "A"
    B = "B"
    C = "C"
    D = "D"


class Subsystem(StrEnum):
    """What a change can touch, as far as the risk rules care (COM-149)."""

    #: The methodology engine itself: the gates' own machinery.
    ENGINE = "engine"
    #: The queues work and questions wait in.
    QUEUES = "queues"
    #: The gates and their policies.
    GATES = "gates"
    #: Deployment: images, compose files, CI, the install path.
    DEPLOY = "deploy"
    #: Data migrations of the project model.
    MIGRATIONS = "migrations"
    #: Screens and widgets a user looks at.
    SCREENS = "screens"
    #: User scenarios and the end-to-end walks through them.
    SCENARIOS = "scenarios"


#: Touching any of these puts the class at ``C`` or above (rule 1).
HIGH_RISK_SUBSYSTEMS = frozenset(
    {
        Subsystem.ENGINE,
        Subsystem.QUEUES,
        Subsystem.GATES,
        Subsystem.DEPLOY,
        Subsystem.MIGRATIONS,
    }
)

#: Touching any of these sets ``product_visible`` (rule 2).
PRODUCT_VISIBLE_SUBSYSTEMS = frozenset({Subsystem.SCREENS, Subsystem.SCENARIOS})

#: Up to this many touched items, with everything in one place, is ``A``.
ISOLATED_RADIUS = 3
#: Up to this many touched items is ``B`` — still a contained change.
SMALL_RADIUS = 10
#: Past this radius a high-risk change is no longer one a verifier can hold in
#: its head: it goes to ``D``, where COM-148 asks a human.
WIDE_RADIUS = 20
#: The same, by connectedness: a high-risk change scattered over this many
#: distinct areas is ``D``.
WIDE_SPREAD = 4

#: Element-id prefixes that name a screen or a user scenario. Screens,
#: sections and widgets live in ``aspects/user_interface``; scenarios, their
#: high-level shape and their steps in ``aspects/user_scenarios``.
_ELEMENT_SUBSYSTEMS: dict[str, Subsystem] = {
    "SCR": Subsystem.SCREENS,
    "SEC": Subsystem.SCREENS,
    "WID": Subsystem.SCREENS,
    "DSC": Subsystem.SCENARIOS,
    "HLS": Subsystem.SCENARIOS,
    "STE": Subsystem.SCENARIOS,
}

#: Path fragments (matched on the normalised POSIX path, case-insensitively)
#: that put a file in a subsystem. First match in this order wins, so a file
#: may belong to several subsystems only by matching several patterns.
_PATH_SUBSYSTEMS: tuple[tuple[re.Pattern[str], Subsystem], ...] = (
    (re.compile(r"(^|/)src/(engine|methodology)/"), Subsystem.ENGINE),
    (re.compile(r"(^|/)src/agents/supervisor"), Subsystem.ENGINE),
    (re.compile(r"(^|/)(data/methodologies/|methodology\.yaml$)"), Subsystem.ENGINE),
    (re.compile(r"queue|questions"), Subsystem.QUEUES),
    (re.compile(r"gate"), Subsystem.GATES),
    (re.compile(r"deploy|dockerfile|docker-compose|install\.sh$"), Subsystem.DEPLOY),
    (re.compile(r"(^|/)\.github/workflows/"), Subsystem.DEPLOY),
    (re.compile(r"migrat"), Subsystem.MIGRATIONS),
    (re.compile(r"(^|/)(packages/frontend/|src/ui/)"), Subsystem.SCREENS),
    (re.compile(r"(^|/)packages/(e2e|vscode-extension)/"), Subsystem.SCENARIOS),
)

#: Who may be named as the author of a manual override: a human
#: (``human:<id>``, as :func:`src.methodology.gate_decision.by_human` writes
#: it) or a role identity. Shared with ``GateDecision.risk_override_by``, so
#: an author the assessment accepts is one the journal accepts too.
OVERRIDE_BY_RE = re.compile(r"^(human:[^\s]{1,63}|[a-z][a-z0-9_.:-]{0,63})$")

#: The class order, cheapest first — ``max`` over this is "not below".
_ORDER: tuple[RiskClass, ...] = (RiskClass.A, RiskClass.B, RiskClass.C, RiskClass.D)


def _at_least(level: RiskClass, floor: RiskClass) -> RiskClass:
    """``level`` raised to ``floor`` when it sits below it."""
    return _ORDER[max(_ORDER.index(level), _ORDER.index(floor))]


@implements("COM-149")
class RiskAssessment(BaseModel):
    """The class and the flag of one change, with the grounds for both.

    Frozen: an assessment is a reading of a change, and a new reading —
    including a human's :meth:`override` — is a new record, not an edit of
    the old one.


    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    risk_class: RiskClass
    product_visible: bool
    #: The subsystems the change was found to touch, sorted.
    subsystems: tuple[Subsystem, ...] = ()
    #: How many distinct elements and files the change touches.
    radius: int = 0
    #: Over how many distinct areas (parent modules, top-level directories)
    #: those items are spread — the connectedness half of the radius.
    spread: int = 0
    #: Why the class and the flag are what they are. Never empty.
    rationale: str
    #: Who overrode the automatic reading, when one did: ``human:<id>`` or a
    #: role identity. ``None`` on every classification the rules produced.
    overridden_by: str | None = None

    @field_validator("rationale")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("overridden_by")
    @classmethod
    def _validate_overridden_by(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not OVERRIDE_BY_RE.match(text):
            raise ValueError(
                f"{value!r} is not a valid override author: expected "
                "'human:<id>' or a role identity"
            )
        return text

    @property
    def is_overridden(self) -> bool:
        """Whether this reading came from a human rather than the rules."""
        return self.overridden_by is not None

    def override(
        self,
        *,
        by: str,
        rationale: str,
        risk_class: RiskClass | None = None,
        product_visible: bool | None = None,
    ) -> RiskAssessment:
        """This assessment as a human set it, with the author on the record.

        At least one of ``risk_class``/``product_visible`` must change
        something — an override that overrides nothing is a mistake, not a
        record — and ``by`` is kept in :attr:`overridden_by` so the journal
        shows who disagreed with the rules.
        """
        wanted_class = risk_class if risk_class is not None else self.risk_class
        wanted_flag = (
            product_visible if product_visible is not None else self.product_visible
        )
        if wanted_class == self.risk_class and wanted_flag == self.product_visible:
            raise ValueError(
                "an override must change the class or the flag: "
                f"both are already {self.risk_class}/{self.product_visible}"
            )
        return self.model_copy(
            update={
                "risk_class": wanted_class,
                "product_visible": wanted_flag,
                "rationale": rationale,
                "overridden_by": by,
            }
        )

    def as_decision_fields(self) -> dict[str, Any]:
        """The fields a :class:`GateDecision` carries this assessment in.

        The class and the flag are stored *with* the gate's verdict, so every
        gate of the batch — and everyone reading the journal afterwards —
        sees the same classification and the author of any override.
        """
        return {
            "risk_class": self.risk_class,
            "product_visible": self.product_visible,
            "risk_override_by": self.overridden_by,
        }


def subsystems_of(
    *, elements: Iterable[str] = (), files: Iterable[str] = ()
) -> tuple[Subsystem, ...]:
    """The subsystems ``elements`` and ``files`` touch, sorted.

    Element ids answer for the product side (a screen id is a screen no
    matter which file implements it); paths answer for the code side.
    """
    found: set[Subsystem] = set()
    for element in elements:
        prefix = str(element).strip().upper().split("-", 1)[0]
        subsystem = _ELEMENT_SUBSYSTEMS.get(prefix)
        if subsystem is not None:
            found.add(subsystem)
    for path in files:
        text = PurePosixPath(str(path).strip().replace("\\", "/")).as_posix().lower()
        for pattern, subsystem in _PATH_SUBSYSTEMS:
            if pattern.search(text):
                found.add(subsystem)
    return tuple(sorted(found, key=lambda item: item.value))


def _area_of(item: str) -> str:
    """The area ``item`` belongs to, for counting connectedness.

    An element belongs to its family (``COM-149`` → ``COM``), a path to its
    two topmost segments (``src/methodology/risk_class.py`` →
    ``src/methodology``) — close enough that a change inside one package
    counts as one area, and far enough that touching the frontend and the
    engine counts as two.
    """
    text = str(item).strip().replace("\\", "/")
    if "/" in text or text.endswith((".py", ".ts", ".tsx", ".yaml", ".md")):
        parts = PurePosixPath(text).parts
        return "/".join(parts[:2]) if len(parts) > 1 else text
    return text.upper().split("-", 1)[0]


@implements("COM-149")
def classify_change(
    *,
    elements: Iterable[str] = (),
    files: Iterable[str] = (),
    subsystems: Iterable[Subsystem] = (),
) -> RiskAssessment:
    """The risk class and ``product_visible`` flag of the change described.

    ``elements`` and ``files`` are what the change touches; ``subsystems``
    declares what the caller already knows is touched (a plan that says it
    rewrites the queues need not name a file to be treated as such). The
    three COM-149 rules are applied in order: the radius sets the base class,
    a high-risk subsystem raises it to at least ``C``, and a high-risk change
    of a wide radius goes to ``D``, where COM-148 asks a human.


    """
    touched = [str(item).strip() for item in (*elements, *files) if str(item).strip()]
    unique = sorted(set(touched))
    radius = len(unique)
    spread = len({_area_of(item) for item in unique})

    affected = set(subsystems_of(elements=elements, files=files)) | set(subsystems)
    sorted_affected = tuple(sorted(affected, key=lambda item: item.value))
    high_risk = tuple(item for item in sorted_affected if item in HIGH_RISK_SUBSYSTEMS)
    product_visible = bool(affected & PRODUCT_VISIBLE_SUBSYSTEMS)

    if radius <= ISOLATED_RADIUS and spread <= 1:
        level = RiskClass.A
        why = f"isolated change ({radius} element, 1 area)"
    elif radius <= SMALL_RADIUS:
        level = RiskClass.B
        why = f"small radius ({radius} elements., {spread} areas)"
    else:
        level = RiskClass.C
        why = f"wide radius ({radius} elements., {spread} areas)"

    if high_risk:
        names = ", ".join(item.value for item in high_risk)
        level = _at_least(level, RiskClass.C)
        why = f"{why}; high-risk subsystems are affected: {names}"
        if radius > WIDE_RADIUS or spread >= WIDE_SPREAD:
            level = RiskClass.D
            why = f"{why}; the radius is wider than allowed for an automatic verdict"

    if product_visible:
        visible = ", ".join(
            item.value for item in sorted_affected if item in PRODUCT_VISIBLE_SUBSYSTEMS
        )
        why = f"{why}; visible to the user: {visible}"

    return RiskAssessment(
        risk_class=level,
        product_visible=product_visible,
        subsystems=sorted_affected,
        radius=radius,
        spread=spread,
        rationale=f"class {level.value}: {why}",
    )


__all__ = [
    "HIGH_RISK_SUBSYSTEMS",
    "ISOLATED_RADIUS",
    "OVERRIDE_BY_RE",
    "PRODUCT_VISIBLE_SUBSYSTEMS",
    "SMALL_RADIUS",
    "WIDE_RADIUS",
    "WIDE_SPREAD",
    "RiskAssessment",
    "Subsystem",
    "classify_change",
    "subsystems_of",
]
