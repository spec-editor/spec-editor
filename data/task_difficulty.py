"""How hard a task looks *before* its first attempt, computed deterministically.

Every rung of the escalation ladder is picked by attempt number: the first
attempt goes on the role's profile or the cheapest rung, and a stronger model
is reached for only after a failure is on record. That makes a small task with
a stated path and a cross-module task start the same way, and the price of the
wrong guess is always paid by an empty run. This module is the reading that
was missing — what the task itself says about its difficulty, available before
anything is launched.

Seven features, and all seven come out of the task's own records — the plan
task, the analyst estimate, the fingerprint and the neighbours frozen on the
record (:mod:`data.task_neighbours`):

``size``
    the size facet the analyst or the plan gave;
``modules``
    how many modules the fingerprint says the task touches;
``path``
    whether the task was handed an execution path (the ``approach`` the
    analysis wrote for it) or has to find one;
``tests``
    whether an acceptance criterion names a command to run;
``past_failures``
    how work like this failed before — the failure class of the neighbouring
    attempts, or ``none`` when the neighbours did not fail;
``risk_level``
    the requirement's `risk_level` attribute (COM-559), read off the plan
    task or the analyst estimate the same way ``size`` is;
``verification_method``
    the requirement's `verification_method` attribute (COM-559), read the
    same way.

No model is called, no clock is read, no state is consulted: the same features
always give the same score, whatever order the fields arrived in, because each
one is read by name and the features are emitted in :data:`DIFFICULTY_FEATURES`
order. That is the whole of what this module does — importing it costs
nothing beyond :mod:`data.task_record`, and there is nothing here to reach the
network with.

What each feature *weighs* and where one band ends is not decided here: the
weights and the band boundaries are read from the ``difficulty:`` section of
``delivery/routing.yaml`` (:mod:`data.difficulty_policy`), which is why every
function below takes the policy it is to score against. This module holds no
number of its own — a constant here would be a second source the policy file
could not correct (COM-340).

A feature that cannot be derived stays :data:`~data.task_record.UNKNOWN` and
contributes nothing to the score. The estimate is then
:attr:`~data.task_record.TaskDifficulty.incomplete`, which is a normal
estimate: it never blocks a start, exactly as an unknown class facet does not
(COM-090).

The estimate does not replace the class key. The key stays the statistics key
of :mod:`data.task_class`; this is carried beside it, in
:attr:`~data.task_record.TaskRecord.difficulty`, written once before the first
attempt and frozen there with the rest of the start group.

@implements COM-337
@implements COM-338
@implements COM-340
@implements COM-560
@implements COM-1118
@implements COM-1733
@implements COM-1732
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from data.difficulty_policy import DifficultyPolicy
from data.task_record import UNKNOWN, Neighbour, Outcome, TaskDifficulty
from src.tracing import implements

#: The features of the estimate, in the one order they are ever written in.
#: Fixing the order here is what makes the estimate independent of the order
#: of the fields it was computed from.
DIFFICULTY_FEATURES: tuple[str, ...] = (
    "size",
    "modules",
    "path",
    "tests",
    "past_failures",
    "risk_level",
    "verification_method",
)

#: The feature value of "asked and answered no" — a task that was looked at
#: and has no path, no tests, or neighbours that did not fail. It is not
#: :data:`UNKNOWN`: "there are none" is knowledge, "nobody said" is not.
NONE = "none"

#: The feature value of "yes, it has one".
STATED = "stated"

#: The three plan-task fields that make up a "code-level instruction"
#: (COM-338): a target file, what to change in it, and the existing
#: function/class it extends or replaces.
CODE_LEVEL_FIELDS: tuple[str, ...] = ("path", "what_to_change", "code_target")

__all__ = [
    "CODE_LEVEL_FIELDS",
    "DIFFICULTY_FEATURES",
    "NONE",
    "STATED",
    "FAST_PASS_MAX_FILES",
    "FAST_PASS_MAX_LINES",
    "check_fast_pass_conditions",
    "classify_fast_pass",
    "code_level_hints",
    "derive_fast_pass_fields",
    "difficulty_features",
    "fast_pass_revision",
    "difficulty_score",
    "estimate_difficulty",
    "unknown_features",
]


def _text(value: Any) -> str:
    """One value, normalised so equal facts give an equal feature."""

    return " ".join(str(value).split()).lower() if value is not None else ""


def _stated(value: Any) -> bool:
    """Whether ``value`` says anything at all."""

    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping | list | tuple | set):
        return bool(value)
    return True


def _size(plan_task: Mapping[str, Any], analyst_estimate: Mapping[str, Any]) -> str:
    """The ``size`` feature — the size facet the analyst or the plan gave."""

    return (
        _text(analyst_estimate.get("size")) or _text(plan_task.get("size")) or UNKNOWN
    )


def _risk_level(
    plan_task: Mapping[str, Any], analyst_estimate: Mapping[str, Any]
) -> str:
    """The ``risk_level`` feature — the requirement's `risk_level` (COM-559)."""

    return (
        _text(analyst_estimate.get("risk_level"))
        or _text(plan_task.get("risk_level"))
        or UNKNOWN
    )


def _verification_method(
    plan_task: Mapping[str, Any], analyst_estimate: Mapping[str, Any]
) -> str:
    """The ``verification_method`` feature — the requirement's `verification_method`
    (COM-559)."""

    return (
        _text(analyst_estimate.get("verification_method"))
        or _text(plan_task.get("verification_method"))
        or UNKNOWN
    )


def _modules(
    fingerprint: Mapping[str, Any], analyst_estimate: Mapping[str, Any]
) -> str:
    """The ``modules`` feature — how many distinct modules the task touches.

    Counted off the same deduplicated set the fingerprint is normalised to, so
    a module named twice is one module. A task nobody fingerprinted has an
    unknown count; a fingerprint that lists no module is a count of zero.
    """

    for source in (fingerprint, analyst_estimate):
        listed = source.get("modules")
        if not _stated(listed):
            continue
        if isinstance(listed, str):
            names = {listed.strip()}
        elif isinstance(listed, Mapping | Sequence | set | frozenset):
            names = {str(name).strip() for name in listed}
        else:
            continue
        return str(len({name for name in names if name}))
    return UNKNOWN


def _path(plan_task: Mapping[str, Any]) -> str:
    """The ``path`` feature — was the task handed a way to do the work.

    ``approach`` is where the analysis of the source writes it, and a task
    carrying it starts knowing where to go; one without it has to work that
    out first, which is what the weight pays for. A plan task that says
    nothing about an approach at all leaves the feature unknown — an empty
    approach is a plan that was written without one, and no approach key is
    nobody having looked.
    """

    if "approach" not in plan_task:
        return UNKNOWN
    if _stated(plan_task.get("approach")):
        return STATED
    return NONE


def _tests(plan_task: Mapping[str, Any]) -> str:
    """The ``tests`` feature — does an acceptance criterion name a command.

    Read off the acceptance criteria the plan task carries, the same list
    :func:`data.task_class.classify` counts: a criterion with a ``command`` is
    a test the attempt can run and be judged by. No acceptance information at
    all leaves the feature unknown.
    """

    criteria = plan_task.get("acceptance")
    if not isinstance(criteria, Sequence) or isinstance(criteria, str):
        return UNKNOWN
    commands = [
        item
        for item in criteria
        if isinstance(item, Mapping) and _stated(item.get("command"))
    ]
    if commands:
        return STATED
    return NONE


def _past_failures(neighbours: Sequence[Any]) -> str:
    """The ``past_failures`` feature — how work like this failed before.

    The failure classes of the neighbouring attempts, deduplicated and sorted
    so the value does not depend on the order the neighbours came in. An
    attempt that failed without a class recorded still counts as a failure and
    is named :data:`UNKNOWN` inside the value. With no neighbours the feature
    is unknown; with neighbours that did not fail it is :data:`NONE`.
    """

    if not neighbours:
        return UNKNOWN
    classes: set[str] = set()
    for neighbour in neighbours:
        outcome = _text(_attribute(neighbour, "outcome"))
        if outcome != Outcome.FAILED:
            continue
        classes.add(_text(_attribute(neighbour, "failure_class")) or UNKNOWN)
    if not classes:
        return NONE
    return ",".join(sorted(classes))


def _attribute(neighbour: Any, name: str) -> Any:
    """One field of a neighbour, given as a model or as its dump."""

    if isinstance(neighbour, Mapping):
        return neighbour.get(name)
    return getattr(neighbour, name, None)


def code_level_hints(plan_task: Mapping[str, Any] | None) -> bool | None:
    """Whether ``plan_task`` names code-level instructions (COM-338).

    ``True`` when ``path``, ``what_to_change`` and ``code_target`` are all
    stated — a coding agent has a file, what to do in it and the existing
    unit of code to extend or replace. ``False`` when the plan task uses that
    schema but leaves one of the three blank — instructions were attempted
    and are incomplete. ``None`` when the plan task names none of the three
    fields at all, which leaves the choice to the band-based estimate instead
    of asserting an absence nobody stated.
    """

    plan = plan_task or {}
    if not any(field in plan for field in CODE_LEVEL_FIELDS):
        return None
    return all(_stated(plan.get(field)) for field in CODE_LEVEL_FIELDS)


def difficulty_features(
    *,
    plan_task: Mapping[str, Any] | None = None,
    analyst_estimate: Mapping[str, Any] | None = None,
    fingerprint: Mapping[str, Any] | None = None,
    neighbours: Sequence[Neighbour | Mapping[str, Any]] = (),
) -> dict[str, str]:
    """The seven features, in :data:`DIFFICULTY_FEATURES` order.

    Pure: the values depend on the contents of the arguments and on nothing
    else — not on the time of the call, not on the order of the fields, not on
    a model.
    """

    plan = plan_task or {}
    estimate = analyst_estimate or {}
    marks = fingerprint or {}
    resolved = {
        "size": _size(plan, estimate),
        "modules": _modules(marks, estimate),
        "path": _path(plan),
        "tests": _tests(plan),
        "past_failures": _past_failures(list(neighbours or ())),
        "risk_level": _risk_level(plan, estimate),
        "verification_method": _verification_method(plan, estimate),
    }
    return {name: resolved[name] for name in DIFFICULTY_FEATURES}


def difficulty_score(features: Mapping[str, str], policy: DifficultyPolicy) -> int:
    """What the features weigh, by the policy in force — and by nothing else.

    Every weight comes from ``policy``; an unknown feature weighs nothing,
    whatever the policy says, because there is no fact to charge for.

    @implements COM-340
    """

    score = 0
    size = features.get("size", UNKNOWN)
    if size != UNKNOWN:
        score += policy.size_weight(size)
    modules = features.get("modules", UNKNOWN)
    if modules != UNKNOWN:
        score += policy.module_weight(int(modules))
    if features.get("path", UNKNOWN) == NONE:
        score += policy.no_path_weight
    if features.get("tests", UNKNOWN) == NONE:
        score += policy.no_tests_weight
    past = features.get("past_failures", UNKNOWN)
    if past not in (UNKNOWN, NONE):
        score += policy.past_failure_weight
    risk_level = features.get("risk_level", UNKNOWN)
    if risk_level != UNKNOWN:
        score += policy.risk_level_weight(risk_level)
    verification_method = features.get("verification_method", UNKNOWN)
    if verification_method != UNKNOWN:
        score += policy.verification_method_weight(verification_method)
    return score


def unknown_features(difficulty: TaskDifficulty) -> tuple[str, ...]:
    """The features that could not be derived, in feature order."""

    return tuple(
        name
        for name in DIFFICULTY_FEATURES
        if difficulty.features.get(name, UNKNOWN) == UNKNOWN
    )


def estimate_difficulty(
    *,
    policy: DifficultyPolicy,
    plan_task: Mapping[str, Any] | None = None,
    analyst_estimate: Mapping[str, Any] | None = None,
    fingerprint: Mapping[str, Any] | None = None,
    neighbours: Sequence[Neighbour | Mapping[str, Any]] = (),
) -> TaskDifficulty:
    """The pre-start difficulty of a task, with the features it was read from.

    Args:
        policy: the weights and band boundaries in force, as
            :func:`~data.difficulty_policy.load_difficulty_policy` read them
            from ``delivery/routing.yaml``. It is required: there is no
            fallback table in this module, so an estimate always names the
            revision of the thresholds it was computed under (COM-340).

    The score is what :func:`difficulty_score` charges the resolved features,
    and the band is the policy's
    :meth:`~data.difficulty_policy.DifficultyPolicy.band_of` of that score.
    An unknown feature weighs nothing and marks the estimate
    :attr:`~data.task_record.TaskDifficulty.incomplete` — the caller may route
    on it anyway, and nothing here refuses a start.

    Deterministic and free of any call out: given equal arguments the result is
    byte-identical however the fields were ordered and whenever it is asked
    for.
    """

    features = difficulty_features(
        plan_task=plan_task,
        analyst_estimate=analyst_estimate,
        fingerprint=fingerprint,
        neighbours=neighbours,
    )
    score = difficulty_score(features, policy)
    return TaskDifficulty(
        score=score,
        band=policy.band_of(score),
        features=features,
        incomplete=UNKNOWN in features.values(),
        code_level_hints=code_level_hints(plan_task),
    )


#: The bound of a fast-pass change (COM-1118): files and lines.
FAST_PASS_MAX_FILES = 2
FAST_PASS_MAX_LINES = 40
#: A source with more numbered Expected points than this is never fast (COM-1732).
FAST_PASS_MAX_POINTS = 3
#: Aspects whose elements count as the elements of a fast-pass change (COM-1732).
_FAST_PASS_ASPECTS = frozenset({"modules", "implementation"})

#: Change kinds that always send a source to the normal lane.
_FAST_PASS_EXCLUDED_CHANGES = frozenset(
    {"methodology", "schema", "migration", "release_check", "new_element_type"}
)


def classify_fast_pass(
    source: Mapping[str, Any],
    open_plan_elements: Sequence[str] = (),
) -> str:
    """The lane of a source at intake: ``"fast_pass"`` or ``"normal"``.

    @implements COM-1118

    An owner-set ``fast_pass`` boolean on the source forces the lane and wins
    over the computed result. Otherwise every condition must hold: the source
    is owner-approved or human-posed, names its elements and its files or UI
    place, the change is bounded (at most :data:`FAST_PASS_MAX_FILES` files and
    :data:`FAST_PASS_MAX_LINES` lines, no excluded change kind), the risk class
    is ``A``, and no open plan touches the same elements. Pure: no model, no
    clock, no state beyond the arguments.
    """

    forced = source.get("fast_pass")
    if isinstance(forced, bool):
        return "fast_pass" if forced else "normal"
    return (
        "fast_pass"
        if all(check_fast_pass_conditions(source, open_plan_elements).values())
        else "normal"
    )


def check_fast_pass_conditions(
    source: Mapping[str, Any],
    open_plan_elements: Sequence[str] = (),
) -> dict[str, bool]:
    """Every condition of :func:`classify_fast_pass`, evaluated on its own.

    @implements COM-1733

    The result maps each condition name to whether it holds; the owner's
    ``fast_pass`` flag is not consulted here, the caller applies it. Pure.
    """

    elements = {_text(e) for e in source.get("elements") or () if _text(e)}
    places = source.get("files") or source.get("ui_place")
    files = source.get("expected_files")
    lines = source.get("expected_lines")
    points = source.get("expected_points")
    changes = {_text(c) for c in source.get("change_kinds") or ()}
    approved = bool(source.get("owner_approved")) or _text(
        source.get("author_kind")
    ) == "human"
    open_elements = {_text(e) for e in open_plan_elements}
    return {
        "approved": approved,
        "elements": bool(elements),
        "places": _stated(places),
        "expected_files": isinstance(files, int)
        and not isinstance(files, bool)
        and files <= FAST_PASS_MAX_FILES,
        "expected_lines": isinstance(lines, int | float)
        and not isinstance(lines, bool)
        and lines <= FAST_PASS_MAX_LINES,
        "expected_points": not isinstance(points, int)
        or isinstance(points, bool)
        or points <= FAST_PASS_MAX_POINTS,
        "change_kinds": not changes & _FAST_PASS_EXCLUDED_CHANGES,
        "risk_class": _text(source.get("risk_class")) == "a",
        "no_open_plan": not elements & open_elements,
    }


def fast_pass_revision(title: Any, content: Any, attributes: Mapping[str, Any]) -> str:
    """The source revision a ``fast_pass/classified`` record is bound to.

    @implements COM-1733
    """

    return hashlib.sha256(
        json.dumps([title, content, dict(attributes)], sort_keys=True, default=str).encode()
    ).hexdigest()[:12]


_CHANGE_KIND_WORDS = {
    "methodology": ("methodology",),
    "schema": ("schema",),
    "migration": ("migration", "migrate"),
    "release_check": ("release check", "release_check"),
    "new_element_type": ("new element type", "new_element_type"),
}
_FILE_RE = re.compile(r"[\w./-]+\.(?:py|ts|tsx|js|yaml|yml|md|json|css)\b")
_ELEMENT_RE = re.compile(r"\b[A-Z]{2,5}-\d+\b")


_EXPECTED_RE = re.compile(r"(?im)^.*\bexpected\b.*$")
_POINT_RE = re.compile(r"(?m)^\s*(?:E|Expected\s*)?(\d+)\s*[.):]\s*(\S.*)$")


def numbered_expected_points(text: str) -> dict[int, str]:
    """The numbered Expected points of a source text: number -> point text.

    @implements COM-1732
    @implements COM-1824

    Only numbered lines at or after the first line that says "expected"
    count; a text without numbered points yields ``{}``.
    """

    header = _EXPECTED_RE.search(text or "")
    if header is None:
        return {}
    return {
        int(m.group(1)): m.group(2).strip()
        for m in _POINT_RE.finditer(text, header.start())
    }


@implements("COM-1732")
def derive_fast_pass_fields(
    source: Mapping[str, Any],
    bindings: Mapping[str, Sequence[str]] | None = None,
    journal: Callable[[dict[str, Any]], None] | None = None,
    element_aspects: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Derive the fields :func:`classify_fast_pass` reads (COM-1732).

    Elements are the ids named in the source text that ``element_aspects``
    (element id -> aspect) places in an implementation aspect; source ids and
    ids unknown to the model never count. Files are the text's paths plus the
    ``bindings`` (element id -> files) of every named element. Without an
    explicit line estimate, a source naming one or two files and at most
    :data:`FAST_PASS_MAX_POINTS` numbered Expected points gets an intake line
    estimate within :data:`FAST_PASS_MAX_LINES`; otherwise a missing line
    estimate stays missing so the line condition fails. More than
    :data:`FAST_PASS_MAX_POINTS` numbered Expected points fail the
    ``expected_points`` condition. Returns ``{"fields": ..., "evidence": ...,
    "lane": ...}``; the fields are also written to a copy of the source before
    the lane is computed, and each field's value and evidence is passed to
    ``journal`` when given. Values the source already carries are kept. Pure
    apart from ``journal``.
    """

    text = " ".join(
        str(source.get(k) or "") for k in ("title", "text", "description")
    )
    bound = bindings or {}
    aspects = element_aspects or {}
    fields: dict[str, Any] = {}
    evidence: dict[str, str] = {}

    elements = list(source.get("elements") or ())
    if elements:
        evidence["elements"] = "already on the source"
    else:
        named = sorted(set(_ELEMENT_RE.findall(text)))
        elements = [e for e in named if aspects.get(e) in _FAST_PASS_ASPECTS]
        evidence["elements"] = (
            f"ids named in the source text: {named}; "
            f"implementation-aspect elements of them: {elements}"
        )
    fields["elements"] = elements

    src_files = source.get("files")
    extra_files = set(src_files) if isinstance(src_files, list | tuple | set) else set()
    files = sorted(
        {f for e in elements for f in bound.get(e, ())}
        | set(_FILE_RE.findall(text))
        | extra_files
    )
    place = source.get("files") or source.get("ui_place") or files
    fields["files"] = place
    evidence["files"] = (
        "already on the source"
        if source.get("files") or source.get("ui_place")
        else f"bindings of the elements and paths in the text: {files}"
    )
    if isinstance(source.get("expected_files"), int) and not isinstance(
        source.get("expected_files"), bool
    ):
        fields["expected_files"] = source["expected_files"]
        evidence["expected_files"] = "already on the source"
    else:
        fields["expected_files"] = len(files)
        evidence["expected_files"] = f"count of distinct files {files}"
    points = numbered_expected_points(str(source.get("text") or "")) or {}
    if isinstance(source.get("expected_points"), int) and not isinstance(
        source.get("expected_points"), bool
    ):
        fields["expected_points"] = source["expected_points"]
        evidence["expected_points"] = "already on the source"
    else:
        fields["expected_points"] = len(points)
        evidence["expected_points"] = f"numbered Expected points in the text: {sorted(points)}"
    if source.get("expected_lines") is not None:
        fields["expected_lines"] = source["expected_lines"]
        evidence["expected_lines"] = "already on the source"
    else:
        file_count = fields["expected_files"]
        point_count = fields["expected_points"]
        if (
            isinstance(file_count, int)
            and not isinstance(file_count, bool)
            and 1 <= file_count <= FAST_PASS_MAX_FILES
            and isinstance(point_count, int)
            and not isinstance(point_count, bool)
            and point_count <= FAST_PASS_MAX_POINTS
        ):
            estimate = min(FAST_PASS_MAX_LINES, 10 * file_count + 5 * point_count)
            fields["expected_lines"] = estimate
            evidence["expected_lines"] = (
                f"intake estimate for {file_count} file(s) and "
                f"{point_count} Expected point(s)"
            )
        else:
            fields["expected_lines"] = None
            evidence["expected_lines"] = "no estimate in the source: the line condition fails"
    lowered = text.lower()
    kinds = sorted(
        k for k, words in _CHANGE_KIND_WORDS.items() if any(w in lowered for w in words)
    )
    fields["change_kinds"] = list(source.get("change_kinds") or kinds)
    evidence["change_kinds"] = (
        "already on the source" if source.get("change_kinds") else f"keywords: {kinds}"
    )
    if source.get("risk_class"):
        fields["risk_class"] = source["risk_class"]
        evidence["risk_class"] = "already on the source"
    else:
        risky = bool(kinds) or len(files) > FAST_PASS_MAX_FILES
        if risky:
            fields["risk_class"] = "B"
            evidence["risk_class"] = "excluded change kind or too many files"
        elif not place:
            fields["risk_class"] = None
            evidence["risk_class"] = "no files or UI place named"
        else:
            fields["risk_class"] = "A"
            evidence["risk_class"] = "bounded change"

    written = {**source, **fields}
    for name, value in fields.items():
        if journal is not None:
            journal({"event": "fast_pass_field", "field": name, "value": value,
                     "evidence": evidence[name]})
    return {"fields": fields, "evidence": evidence, "lane": classify_fast_pass(written)}
