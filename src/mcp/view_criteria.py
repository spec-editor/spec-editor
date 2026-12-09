"""Whether an acceptance criterion looks at the rendered view."""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-816")


#: user_interface element types whose acceptance must look at the rendered view.
VIEW_ASPECT = "user_interface"
VIEW_ELEMENT_TYPES = frozenset({"screen", "widget"})

_PLAYWRIGHT_RE = re.compile(r"playwright", re.IGNORECASE)
_REFERENCE_SHOT_RE = re.compile(
    r"toHaveScreenshot|toMatchSnapshot|screenshot|reference|snapshot", re.IGNORECASE
)

# A scenario names a user action and the observable outcome of that action.
_ACTION_RE = re.compile(
    r"\b(click|clicks|clicked|type|types|typed|fill|fills|press|presses|drag|drags|hover|"
    r"keyboard|navigate|navigates|navigation|select|selects|scroll|scrolls|opens?|"
    r"double-click|submit|submits)\b",
    re.IGNORECASE,
)
_OUTCOME_RE = re.compile(
    r"\b(render\w*|shown|shows?|visible|appears?|displays?\w*|contains?|updated?|changed?|"
    r"written|lands?|landed|url|address|text|content|state|no console error|no error toast|"
    r"toHaveText|toHaveURL|toContainText|toHaveScreenshot)\b",
    re.IGNORECASE,
)

SCENARIO_RULE = (
    "An e2e criterion is a user scenario: the user opens an address, performs "
    "at least one action that exercises the element (click, type, drag, "
    "keyboard, navigation), observes the feature's own result (content "
    "rendered, state changed, write landed, address updated), the page shows "
    "no console error and no error toast, and a screenshot of the result is "
    "attached. Presence of a container, a root marker, a tab or a count badge "
    "is never sufficient"
)

MISSING_VIEW_CRITERION = (
    "a judge criterion with needs_vision (screenshot of the view) or a "
    "Playwright run comparing the view with a reference screenshot"
)


def is_e2e_criterion(criterion: Mapping[str, Any]) -> bool:
    """A deterministic criterion whose command is a Playwright run."""
    return criterion.get("kind") != "judge" and bool(
        _PLAYWRIGHT_RE.search(str(criterion.get("command") or ""))
    )


@implements("REQ-161", note="names a user action and an observable outcome.")
def is_scenario_criterion(criterion: Mapping[str, Any]) -> bool:
    """"""
    text = " ".join(
        str(criterion.get(k) or "")
        for k in ("command", "expected", "match", "judge_prompt")
    )
    return bool(_ACTION_RE.search(text) and _OUTCOME_RE.search(text))


def is_view_element(aspect: str | None, element_type: str | None) -> bool:
    return aspect == VIEW_ASPECT and element_type in VIEW_ELEMENT_TYPES


def is_view_criterion(criterion: Mapping[str, Any]) -> bool:
    """Needs-vision judge, or a Playwright reference-screenshot scenario
    (REQ-161: with an action and an outcome)."""
    if criterion.get("kind") == "judge" and criterion.get("needs_vision"):
        return True
    command = str(criterion.get("command") or "")
    return bool(
        _PLAYWRIGHT_RE.search(command)
        and _REFERENCE_SHOT_RE.search(command)
        and is_scenario_criterion(criterion)
    )


def has_view_criterion(criteria: Iterable[Mapping[str, Any]] | None) -> bool:
    return any(is_view_criterion(c) for c in criteria or ())
