"""The collector: journal events and coder run logs → one task record.

What an attempt was — its class, its arm, its neighbours — is decided before
it starts; what it cost and how it ended is known only after. Those facts
arrive as separate journal events and as the coder's own run log, and this
module is the one place they are put back together: every ``run/*``,
``task/failed``, ``task/verify``, ``evaluation/run`` and ``gate/decision``
event is turned into a partial :class:`~src.task_data.task_record.TaskRecord` and
merged into the row of its ``(task_id, attempt)``, so one attempt is one
record however many events described it.

It only assembles and stores. Nothing here picks an arm, weighs a cost or
reroutes anything: the record is the factual base those decisions are read
from (:mod:`src.task_data.task_class`, :mod:`src.task_data.task_neighbours`,
:mod:`src.task_data.run_metrics`), and keeping the base free of them is what lets the
same history be replayed under a routing rule that did not exist when it was
written. Being the door every finished result comes through, it does say
*that* a result was stored — :attr:`TaskRecordCollector.on_result` — which is
where the skill lifecycle of COM-112 is hung
(the attribution extension); the collector neither knows nor decides
what the observer makes of it.

Reprocessing is therefore free. :func:`record_from_event` is a pure function
of one event, and
:func:`~src.task_data.task_record.merge_records` ignores what an incoming record does
not carry and never rewrites what was frozen at the start of the attempt, so
feeding the same event a second time leaves the store exactly as it was —
which is what makes the ``task_records`` projection
(:mod:`src.journal.projections.task_records`) safe to fold from any point.

**The payload contract.** Every event the collector reads is keyed by
``task_id`` and ``attempt``; one that carries neither is not about an attempt
and is skipped. Beyond that each event contributes what it knows:

``run/*``
    identification (``plan_id``, ``role``, ``element_ids``, ``goal``,
    ``element_titles``), the class — either ready-made under ``class``, or
    computed here from ``plan_task``, ``analyst_estimate`` and ``fingerprint``
    (:func:`~src.task_data.task_class.classify`) — the pre-start ``difficulty``, again
    ready-made or computed from the same sources and the announced neighbours
    (:func:`~data.task_difficulty.estimate_difficulty`, COM-337) — the
    ``arm``, the ``neighbours``, the
    skill the attempt was given (``skill_source`` and ``trial_run``, COM-111),
    the ``outcome`` and ``stop_reason``, and the coder run log: ``total_cost_usd``,
    ``usage``, ``modelUsage``, ``num_turns``, ``subagent_stats``, plus
    ``tool_calls``, ``edits`` and ``files_changed``, read from ``run_log`` when
    the payload nests it and from the payload itself when it does not.
``task/failed``
    the failure — ``outcome`` (``failed`` unless the payload says otherwise),
    ``stop_reason`` and ``attribution``.
``task/verify``
    the tester's verdict on the attempt and the acceptance criteria it failed
    on, published once per ``(task_id, attempt)`` by
    the verifier's ``publish_attempt_verify`` (COM-246) —
    this is what fills the record's ``verify`` group.
``evaluation/run``
    the tester's ``verdict`` and ``failed_ac``, and ``rework_cost_usd``.
``gate/decision``
    the gate's ``decision`` and the criteria it failed on. It is the last word
    on an attempt: a later verification event replaces the earlier verdict
    rather than adding to it.
``team/composed``
    the agent-composition budget the task spent — ``agents``, the ids of the
    agents the compose-before-escalate gate composed for this attempt's task
    (COM-040). Only a composition that names the task and attempt it was run
    for is an attempt fact; one that does not (a composition outside the
    delivery gate) is skipped like any other event without a key.

An attempt first seen on a late event keeps empty identification — the record
says "nobody announced this attempt" instead of inventing a plan for it, and
the freeze that protects a real ``run/start`` from being rewritten applies to
that emptiness too.

"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from math import fsum
from typing import Any, TypeVar

from pydantic import BaseModel

from src.tracing import implements_module

implements_module(
    "MOD-017",
    "COM-111",
    "COM-040",
    "MOD-023",
    "COM-244",
    "COM-245",
    "COM-454",
    "COM-091",
)


_ModelT = TypeVar("_ModelT", bound=BaseModel)

from src.extensions.symbols import PluginUnavailableError, plugin_module, plugin_symbol
from src.journal.models import JournalEvent
from src.task_data.difficulty_policy import DifficultyPolicy
from src.task_data.task_class import classify
from src.task_data.task_neighbours import NeighbourIndex
from src.task_data.task_record import (
    Arm,
    CodingMode,
    ManagerRunReason,
    Neighbour,
    Outcome,
    SkillSource,
    TaskClass,
    TaskDifficulty,
    TaskRecord,
    TaskRecordStore,
    VerifyResult,
    content_hash,
)
from src.tracing import implements

_logger = logging.getLogger(__name__)


#: The namespace whose every event is about a run of a task.
RUN_NAMESPACE = "run/"

#: The event kinds outside :data:`RUN_NAMESPACE` the collector reads.
COLLECTED_KINDS: frozenset[str] = frozenset(
    {
        "task/done",
        "task/failed",
        "task/verify",
        "evaluation/run",
        "gate/decision",
        "team/composed",
        "task/attributed",
    }
)

#: The two kinds that end an attempt and carry its run_log (COM-244, COM-245).
_ATTEMPT_END_KINDS = ("task/done", "task/failed")

#: Where the verdict of a verification event is named, in the order tried.
_VERDICT_KEYS: dict[str, tuple[str, ...]] = {
    "task/verify": ("verdict", "result"),
    "evaluation/run": ("verdict", "result"),
    "gate/decision": ("decision", "verdict"),
}

#: A ``files_changed`` entry that is already a content hash (ENT-009: files
#: are identified by content, never by path).
_HASH = re.compile(r"^[0-9a-f]{64}$")

__all__ = [
    "COLLECTED_KINDS",
    "RUN_NAMESPACE",
    "TaskRecordCollector",
    "collects",
    "record_from_event",
    "run_log_metrics",
]


# ── reading payload values ──


def _text(value: Any) -> str:
    """One payload string, whitespace-collapsed; ``""`` for anything else."""

    if isinstance(value, str):
        return " ".join(value.split())
    return ""


def _first(*values: Any) -> Any:
    for value in values:
        if value is not None:
            return value
    return None


def _number(value: Any) -> float | None:
    """A measured amount, or ``None`` — never ``0`` for "not measured"."""

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value)


def _strings(value: Any) -> list[str]:
    """A payload list of ids or titles, in the order given, blanks dropped."""

    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    seen: dict[str, None] = {}
    for item in value:
        text = _text(item)
        if text:
            seen.setdefault(text, None)
    return list(seen)


def _outcome(value: Any) -> Outcome | None:
    try:
        return Outcome(_text(value).lower()) if _text(value) else None
    except ValueError:
        _logger.warning("Unknown task outcome %r; left unset.", value)
        return None


@implements("COM-111")
def _skill_source(value: Any) -> SkillSource | None:
    """Where the skill the attempt ran with came from, or ``None`` (COM-111).

    An attempt that picked no skill simply does not carry the key; a value
    outside the three sources is dropped rather than guessed at, the way an
    unknown outcome is.

    """

    text = _text(value).lower()
    if not text:
        return None
    try:
        return SkillSource(text)
    except ValueError:
        _logger.warning("Unknown skill source %r; left unset.", value)
        return None


@implements("COM-454")
def _coding_mode(value: Any) -> CodingMode | None:
    """The coder context mode of the attempt's plan, or ``None`` (COM-454).

    A value outside the two coding modes is dropped rather than guessed at,
    the same way an unknown outcome or skill source is.

    """

    text = _text(value).lower()
    if not text:
        return None
    try:
        return CodingMode(text)
    except ValueError:
        _logger.warning("Unknown coding_mode %r; left unset.", value)
        return None


def _validated(model: type[_ModelT], raw: Any) -> _ModelT | None:
    """``raw`` as ``model``, or ``None`` if it is not one.

    A malformed payload costs its own field, never the fold: a projection
    that raised on one bad event would lose every record after it.
    """

    if not isinstance(raw, Mapping):
        return None
    try:
        return model.model_validate(dict(raw))
    except Exception:
        _logger.warning("Ignoring malformed %s payload.", model.__name__, exc_info=True)
        return None


# ── the coder run log ──


@implements("COM-699")
def _run_cost(log: Mapping[str, Any]) -> float | None:
    """What the run cost: the total it reports, else model/usage/equivalent cost.

    ``modelUsage`` is per-model and ``total_cost_usd`` already covers it, so
    the sum is only ever reached when no total was reported. Subscription runs
    that report no direct cost preserve ``equivalent_cost_usd``.
    """

    total = _number(log.get("total_cost_usd"))
    if total is not None:
        return total

    model_usage = log.get("modelUsage")
    if isinstance(model_usage, Mapping):
        costs = [
            cost
            for entry in model_usage.values()
            if isinstance(entry, Mapping)
            for cost in (_number(entry.get("costUSD")),)
            if cost is not None
        ]
        if costs:
            return fsum(costs)

    usage = log.get("usage")
    if isinstance(usage, Mapping):
        direct = _number(_first(usage.get("total_cost_usd"), usage.get("cost_usd")))
        if direct is not None:
            return direct

    equivalent = _number(log.get("equivalent_cost_usd"))
    if equivalent is not None:
        return equivalent

    if isinstance(usage, Mapping):
        return _number(usage.get("equivalent_cost_usd"))
    return None


#: Token counts of a ``usage`` block, summed when it reports no total.
#: ``cache_read_tokens`` is not among them: every provider shape the cost
#: layer reads already counts it inside ``prompt_tokens``.
_USAGE_TOKENS = ("prompt_tokens", "completion_tokens")

#: Token counts of one entry of a ``modelUsage`` block. Here the cache
#: columns *are* separate from the input column, so all four are summed.
_MODEL_USAGE_TOKENS = (
    "inputTokens",
    "outputTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
)


@implements("COM-699", "REQ-009")
def _run_tokens(log: Mapping[str, Any]) -> int | None:
    """How many tokens the run spent: its own total, else the sum of parts.

    Reads both nested ``usage``/``modelUsage`` blocks and flat
    ``prompt_tokens``/``completion_tokens`` counts. ``None`` when the log
    reports no token counts at all — an unmeasured run must not enter the
    per-rung totals as a run that spent nothing (REQ-009).
    """

    usage = log.get("usage")
    if isinstance(usage, Mapping):
        total = _int(usage.get("total_tokens"))
        if total is not None:
            return total
        parts = [_int(usage.get(name)) for name in _USAGE_TOKENS]
        measured = [part for part in parts if part is not None]
        if measured:
            return sum(measured)

    model_usage = log.get("modelUsage")
    if isinstance(model_usage, Mapping):
        counted = [
            part
            for entry in model_usage.values()
            if isinstance(entry, Mapping)
            for name in _MODEL_USAGE_TOKENS
            for part in (_int(entry.get(name)),)
            if part is not None
        ]
        if counted:
            return sum(counted)

    total = _int(log.get("total_tokens"))
    if total is not None:
        return total

    flat_parts = [_int(log.get(name)) for name in _USAGE_TOKENS]
    flat_measured = [part for part in flat_parts if part is not None]
    if flat_measured:
        return sum(flat_measured)
    return None


def _prompt_tokens_from_mapping(
    source: Mapping[str, Any],
) -> dict[str, int | None] | None:
    prompt = _int(source.get("prompt_tokens"))
    if prompt is None:
        return None
    cache_read = _int(
        _first(source.get("cache_read_tokens"), source.get("cache_read_input_tokens"))
    )
    cache_write = _int(
        _first(
            source.get("cache_write_tokens"),
            source.get("cache_creation_input_tokens"),
        )
    )
    if cache_read is None and cache_write is None:
        cached = _int(source.get("cache_tokens")) or 0
        return {
            "cache_read_tokens": cached,
            "fresh_prompt_tokens": max(prompt - cached, 0),
        }
    read_val = cache_read or 0
    write_val = cache_write or 0
    return {
        "cache_read_tokens": read_val,
        "fresh_prompt_tokens": max(prompt - read_val - write_val, 0),
    }


@implements("COM-699", "REQ-085")
def _run_prompt_tokens(log: Mapping[str, Any]) -> dict[str, int | None]:
    """Cache-read and fresh prompt tokens of the run, ``None`` when unmeasured.

    ``prompt_tokens`` (nested under ``usage`` or flat on the run log) already
    contains the cache-read and cache-write parts, so the fresh part is the
    difference; in ``modelUsage`` the input column is the fresh part already
    and the cache-read column is separate.
    """

    usage = log.get("usage")
    if isinstance(usage, Mapping):
        nested = _prompt_tokens_from_mapping(usage)
        if nested is not None:
            return nested

    model_usage = log.get("modelUsage")
    if isinstance(model_usage, Mapping):
        entries = [e for e in model_usage.values() if isinstance(e, Mapping)]
        fresh_counts = [_int(e.get("inputTokens")) for e in entries]
        cached_counts = [_int(e.get("cacheReadInputTokens")) for e in entries]
        fresh = [n for n in fresh_counts if n is not None]
        cache_reads = [n for n in cached_counts if n is not None]
        if fresh or cache_reads:
            return {
                "cache_read_tokens": sum(cache_reads),
                "fresh_prompt_tokens": sum(fresh),
            }

    flat = _prompt_tokens_from_mapping(log)
    if flat is not None:
        return flat

    return {"cache_read_tokens": None, "fresh_prompt_tokens": None}


def _run_model(log: Mapping[str, Any]) -> str | None:
    """The model(s) the run actually spent tokens on, from ``modelUsage``.

    A single model comes back as its own name; more than one (a rung that
    escalated mid-run) is joined so the fact that more than one model ran is
    not lost. ``None`` when the log names none, distinct from an attempt that
    is known to have used no model.
    """

    model_usage = log.get("modelUsage")
    if isinstance(model_usage, Mapping) and model_usage:
        names = [_text(name) for name in model_usage if _text(name)]
        if names:
            return "+".join(names)

    return _text(log.get("model")) or None


def _subagents(value: Any) -> int | None:
    """How many subagents the run spawned, from ``subagent_stats``."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Mapping):
        counted = _int(_first(value.get("count"), value.get("total")))
        return len(value) if counted is None else counted
    if isinstance(value, Sequence) and not isinstance(value, str):
        return len(value)
    return None


def _encode_edited_file(
    path: str | None = None, *, digest: str | None = None
) -> str | None:
    try:
        fn = plugin_symbol("pipeline_data.difficulty_accuracy", "encode_edited_file")
        return fn(path, digest=digest)
    except PluginUnavailableError:
        if not path:
            return digest
        return f"{path}:{digest}" if digest else path


def _estimate_difficulty(**kwargs: Any) -> Any:
    try:
        fn = plugin_symbol("pipeline_data.task_difficulty", "estimate_difficulty")
        return fn(**kwargs)
    except PluginUnavailableError:
        return None


@implements("COM-339")
def _files_changed(value: Any) -> list[str] | None:
    """The changed files in the shared edited-module representation.

    Preserves top-level module identity (``<module>/<sha256>`` for nested
    paths, ``./<sha256>`` for root-level files) without storing raw file
    content, while keeping bare content hashes for mapping entries that supply
    only content or hash.
    """

    if not isinstance(value, Sequence) or isinstance(value, str):
        return None
    if len(value) == 0:
        return []
    entries: set[str] = set()
    for item in value:
        if isinstance(item, Mapping):
            path = _text(_first(item.get("path"), item.get("file"))) or None
            stored = _text(_first(item.get("content_hash"), item.get("hash"))).lower()
            digest: str | None = stored if _HASH.match(stored) else None
            if digest is None:
                content = item.get("content")
                if isinstance(content, str | bytes):
                    digest = content_hash(content)
            encoded = _encode_edited_file(path, digest=digest)
            if encoded is not None:
                entries.add(encoded)
            continue
        if isinstance(item, str):
            encoded = _encode_edited_file(item)
            if encoded is not None:
                entries.add(encoded)
    return sorted(entries) or None


@implements("COM-260", "COM-609", note="reached through the core's plugin_symbols")
def _failure_class_and_reason(payload: Mapping[str, Any]) -> dict[str, Any]:
    """The class of one failure and its refining reason, for the record.

    The class is whatever the failure event named. The reason is COM-260's:
    taken from the event when it carries one and, when it does not, computed
    from the run's own traces in the same payload — a run of the class
    ``stall_no_edits`` therefore reaches its attempt record with a reason
    whether or not the producer of the event wrote one down, which is what
    makes "no such failure without a refining reason" hold for the stored
    history and not only for new events.

    """
    fields: dict[str, Any] = {}
    failure_class = _text(payload.get("failure_class"))
    try:
        # Operator hotfix 2026-10-01 23:20 (SRC-BUG-141 leftover of COM-637):
        # the stall-reason classifier moved to the plugin; the core folds
        # task records without it (no refined reason, no failure), as the
        # boundary requires -- this import broke the task_records projection
        # (missing optional plugin module) and the run-time view with it.
        # extension point, never by importing the plugin.
        stall_reason = plugin_module("delivery.stall_reason")
        FAILURE_CLASS_STALL_NO_EDITS = stall_reason.FAILURE_CLASS_STALL_NO_EDITS
        is_stall_no_edits = stall_reason.is_stall_no_edits
        stall_no_edits_reason_of = stall_reason.stall_no_edits_reason_of
    except ImportError:
        if failure_class:
            fields["failure_class"] = failure_class
        return fields
    reason = stall_no_edits_reason_of(payload)
    if not failure_class and reason is not None and is_stall_no_edits(payload):
        failure_class = FAILURE_CLASS_STALL_NO_EDITS
    if failure_class:
        fields["failure_class"] = failure_class
    if reason is not None:
        fields["failure_reason"] = reason.value
    return fields


@implements("COM-2959", "COM-2959.record_policy_hook_refusals")
def run_log_metrics(log: Mapping[str, Any]) -> dict[str, Any]:
    """The cost-and-volume group of a record, read off one coder run log.

    Every metric the log does not report comes back ``None`` — "not measured"
    stays distinguishable from "cost nothing" all the way to
    :mod:`src.task_data.run_metrics`.
    """

    return {
        "cost_usd": _run_cost(log),
        "tokens": _run_tokens(log),
        "model": _run_model(log),
        "turns": _int(log.get("num_turns")),
        "tool_calls": _int(_first(log.get("tool_calls"), log.get("num_tool_uses"))),
        "edits": _int(log.get("edits")),
        "files_changed": _files_changed(log.get("files_changed")),
        "subagents": _subagents(log.get("subagent_stats")),
        "policy_hook_refusals": _int(log.get("policy_hook_refusals")),
        **_run_prompt_tokens(log),
    }


# ── one event ──


#: run/* kinds whose ``attempt`` is not the task's attempt. Operator hotfix 23.11
#: (SRC-BUG-1811): run/transcript carries the gateway's LLM-call counter there
#: (1, 3, 5 … 55 within one coder run), and folding it made recorded_attempt
#: requeue a lost task at «attempt 55», which then failed as attempts_exhausted.
_NOT_TASK_ATTEMPT_KINDS: frozenset[str] = frozenset({"run/transcript"})


def collects(kind: str) -> bool:
    """Whether an event of ``kind`` can say anything about an attempt."""

    return kind.startswith(RUN_NAMESPACE) or kind in COLLECTED_KINDS


@implements("COM-2889")
def _task_class(payload: Mapping[str, Any], role: str) -> TaskClass | None:
    """The class the event carries, ready-made or computed from its sources."""

    for key in ("class", "task_class"):
        raw = payload.get(key)
        if isinstance(raw, Mapping) and raw:
            ready = _validated(TaskClass, raw)
            if ready is not None:
                return ready

    plan_task = payload.get("plan_task")
    estimate = payload.get("analyst_estimate")
    fingerprint = payload.get("fingerprint")
    sources = [
        part
        for part in (plan_task, estimate, fingerprint)
        if isinstance(part, Mapping) and part
    ]
    if not sources:
        return None
    return classify(
        role=role,
        plan_task=plan_task if isinstance(plan_task, Mapping) else None,
        analyst_estimate=estimate if isinstance(estimate, Mapping) else None,
        fingerprint=fingerprint if isinstance(fingerprint, Mapping) else None,
    )


@implements("COM-2889")
def _arm(payload: Mapping[str, Any]) -> Arm | None:
    """The arm the event carries, from nested ``arm`` or flat provider/model."""

    nested = _validated(Arm, payload.get("arm"))
    if nested is not None and nested.provider.strip() and nested.model.strip():
        return nested

    provider = _text(payload.get("provider"))
    model = _text(payload.get("model"))
    if not provider or not model:
        return None
    arm_fields: dict[str, Any] = {
        "provider": provider,
        "model": model,
    }
    account_id = _text(_first(payload.get("account_id"), payload.get("account")))
    if account_id:
        arm_fields["account_id"] = account_id
    effort = _text(payload.get("effort"))
    if effort:
        arm_fields["effort"] = effort
    skills = _strings(payload.get("skills"))
    if skills:
        arm_fields["skills"] = skills
    soul_version = _text(payload.get("soul_version"))
    if soul_version:
        arm_fields["soul_version"] = soul_version
    brief_version = _text(payload.get("brief_version"))
    if brief_version:
        arm_fields["brief_version"] = brief_version
    return _validated(Arm, arm_fields)


@implements("COM-337", "COM-340")
def _difficulty(
    payload: Mapping[str, Any],
    neighbours: Sequence[Neighbour],
    policy: DifficultyPolicy | None,
) -> TaskDifficulty | None:
    """The pre-start difficulty the event carries, ready-made or computed (COM-337).

    Computed from the very fields the class is computed from, plus the
    neighbours the event announced, so that an attempt whose start event
    carried the sources is stored with the estimate it started under. It is
    frozen like the class: a later event about the same attempt cannot move it.

    Computing one needs the thresholds in force, and those live in the policy
    file, not here (COM-340): without a ``policy`` the sources are left
    unscored rather than scored against numbers this module invented. An
    estimate the event already carries — the one whoever launched the attempt
    computed before the start — is taken as it is either way.

    """

    ready = _validated(TaskDifficulty, payload.get("difficulty"))
    if ready is not None:
        return ready
    if policy is None:
        return None

    plan_task = payload.get("plan_task")
    estimate = payload.get("analyst_estimate")
    fingerprint = payload.get("fingerprint")
    sources = [
        part
        for part in (plan_task, estimate, fingerprint)
        if isinstance(part, Mapping) and part
    ]
    if not sources and not neighbours:
        return None
    return _estimate_difficulty(
        policy=policy,
        plan_task=plan_task if isinstance(plan_task, Mapping) else None,
        analyst_estimate=estimate if isinstance(estimate, Mapping) else None,
        fingerprint=fingerprint if isinstance(fingerprint, Mapping) else None,
        neighbours=neighbours,
    )


def _neighbours(value: Any) -> list[Neighbour]:
    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    found = [_validated(Neighbour, item) for item in value]
    return [neighbour for neighbour in found if neighbour is not None]


def _verify(kind: str, payload: Mapping[str, Any]) -> VerifyResult | None:
    keys = _VERDICT_KEYS.get(kind)
    if keys is None:
        return None
    verdict = next(
        (_text(payload.get(key)) for key in keys if _text(payload.get(key))), ""
    )
    if not verdict:
        return None
    return VerifyResult(verdict=verdict, failed_ac=_strings(payload.get("failed_ac")))


@implements(
    "COM-2889",
    "COM-2959",
    "COM-040",
    "MOD-023",
    note="the agent-composition budget the task spent.; the category task/attributed (COM-095) gave",
)
def record_from_event(
    event: JournalEvent, *, difficulty_policy: DifficultyPolicy | None = None
) -> TaskRecord | None:
    """The part of a task record one journal event carries, or ``None``.

    Pure: the same event and the same ``difficulty_policy`` always yield the
    same record, which is what makes merging it twice a no-op.

    ``difficulty_policy`` is the revision of the difficulty thresholds a
    pre-start estimate may be computed with when the event carried the sources
    but not the estimate (COM-340). Without it such an event is stored without
    an estimate — this module holds no thresholds of its own.
    """

    if not collects(event.kind) or event.kind in _NOT_TASK_ATTEMPT_KINDS:
        return None

    payload = event.payload
    task_id = _text(payload.get("task_id"))
    attempt = _int(payload.get("attempt"))
    if not task_id or attempt is None:
        return None

    from src.agents.role_alias import fold_role

    role = fold_role(_text(payload.get("role")))
    neighbours = _neighbours(payload.get("neighbours"))
    fields: dict[str, Any] = {
        "task_id": task_id,
        "attempt": attempt,
        "plan_id": _text(payload.get("plan_id")),
        "role": role,
        "element_ids": _strings(payload.get("element_ids")) or _strings(event.elements),
        "element_titles": _strings(payload.get("element_titles")),
        "goal": _text(payload.get("goal")) or None,
        "outcome": _outcome(payload.get("outcome")),
        "stop_reason": _text(_first(payload.get("stop_reason"), payload.get("reason")))
        or None,
        "attribution": _text(payload.get("attribution")) or None,
        "rework_cost_usd": _number(payload.get("rework_cost_usd")),
        "neighbours": neighbours,
        # The trial run of a newly picked skill is an ordinary attempt row
        # (COM-111): these two are read off the event that announced it, and
        # are frozen with the rest of what the attempt started with.
        "skill_source": _skill_source(payload.get("skill_source")),
        "trial_run": payload.get("trial_run") is True,
        # COM-454: the coder context mode of this attempt's plan, frozen with
        # the rest of what the attempt started with.
        "coding_mode": _coding_mode(payload.get("coding_mode")),
        "project": event.project,
    }

    if (
        event.kind.startswith(RUN_NAMESPACE)
        and fields["plan_id"]
        and fields["coding_mode"] is None
    ):
        # COM-454: an attempt of a plan task with no coding_mode is a defect,
        # not a silently skipped field.
        _logger.error(
            "Attempt %s/%s of plan %s started without a coding_mode.",
            task_id,
            attempt,
            fields["plan_id"],
        )

    task_class = _task_class(payload, role)
    if task_class is not None:
        fields["class"] = task_class
    difficulty = _difficulty(payload, neighbours, difficulty_policy)
    if difficulty is not None:
        fields["difficulty"] = difficulty
    arm = _arm(payload)
    if arm is not None:
        fields["arm"] = arm

    if event.kind.startswith(RUN_NAMESPACE) or event.kind in _ATTEMPT_END_KINDS:
        # COM-244: the run_log of the attempt's completion event carries the
        # same shape as a run/* event's, nested under `run_log` when the
        # payload nests it and read off the payload itself when it does not.
        log = payload.get("run_log")
        fields.update(run_log_metrics(log if isinstance(log, Mapping) else payload))
        if fields.get("policy_hook_refusals") is None:
            refusals = _int(payload.get("policy_hook_refusals"))
            if refusals is not None:
                fields["policy_hook_refusals"] = refusals

    if event.kind == "task/failed":
        if fields["outcome"] is None:
            fields["outcome"] = Outcome.FAILED
        fields.update(_failure_class_and_reason(payload))
    elif event.kind == "task/done":
        if fields["outcome"] is None and _text(payload.get("status")).lower() in (
            "",
            "ok",
        ):
            fields["outcome"] = Outcome.SUCCESS
    elif event.kind == "team/composed":
        # The event a successful composition writes is the only place the
        # budget comes from, so the record of the attempt whose failure ran
        # the gate carries the composed agent ids; folding the same event
        # twice stores the same list, which is what makes a re-delivered
        # `task_failed` (or a restart) see a spent budget instead of
        # composing a second agent. A `team/composed` that names no task
        # attempt at all -- a composition outside the delivery gate -- is
        # not an attempt row and was already dropped above.
        fields["composed_agents"] = _strings(payload.get("agents"))
    elif event.kind == "task/attributed":
        # this attempt, delivered to the record its projection is folded
        # into. Folding the same event twice stores the same category.
        category = _text(payload.get("category"))
        if category:
            fields["attribution_category"] = category

    fields.update(_manager_runs(payload.get("manager_runs")))

    verify = _verify(event.kind, payload)
    if verify is not None:
        fields["verify"] = verify

    return TaskRecord.model_validate(fields)


@implements("COM-408")
def _manager_runs(value: Any) -> dict[str, Any]:
    """The role-manager aggregate of a task's events, published with its attempt record.

    ``value`` is the list of prompted manager runs the task's own events
    caused, each ``{"reason": ..., "cost_usd": ...}``. An empty list is a
    measured zero (the task went through mechanical transitions only), while
    an absent key says nothing and leaves the fields unmeasured. The event
    carries the task's whole list, so folding it twice stores the same totals.

    """

    if not isinstance(value, Sequence) or isinstance(value, str):
        return {}
    cost = 0.0
    reasons: list[ManagerRunReason] = []
    runs = 0
    for run in value:
        if not isinstance(run, Mapping):
            continue
        runs += 1
        cost += _number(run.get("cost_usd")) or 0.0
        raw_reason: Any = run.get("reason")  # the enum rejects a missing one
        try:
            reasons.append(ManagerRunReason(raw_reason))
        except ValueError:
            _logger.warning(
                "Ignoring unknown manager run reason %r.", run.get("reason")
            )
    return {
        "manager_runs": runs,
        "manager_cost_usd": cost,
        "manager_run_reasons": reasons,
    }


# ── the collector ──


class TaskRecordCollector:
    """Keeps one task record per attempt, fed by events and by run logs.

    Both doors lead to :meth:`~src.task_data.task_record.TaskRecordStore.upsert`, so it
    makes no difference to the stored row whether a metric arrived inside a
    ``run/end`` payload or from the coder's log handed over directly — and
    handing over the same log twice changes nothing.

    Being both doors, this is also the point a finished task result is
    observed from. :attr:`on_result` is called with the stored record after
    every merge — the collector still decides nothing, it only says what it
    stored — and is how the COM-112 skill birth
    (the attribution extension's skill birth) is hung on the
    result without this layer knowing anything about skills.
    """

    def __init__(
        self,
        store: TaskRecordStore | None = None,
        *,
        on_result: Callable[[TaskRecord], Any] | None = None,
        difficulty_policy: DifficultyPolicy | None = None,
        neighbour_index: NeighbourIndex | None = None,
    ) -> None:
        self._store = store if store is not None else TaskRecordStore()
        #: COM-091: the embedding index; fills ``neighbours[]`` of a record
        #: that starts an attempt and is fed every record that is stored.
        self.neighbour_index = neighbour_index
        #: Called with every stored record, right after the merge.
        self.on_result = on_result
        #: The difficulty thresholds in force, for the events that carry the
        #: sources of a pre-start estimate but not the estimate (COM-340).
        self.difficulty_policy = difficulty_policy

    @property
    def store(self) -> TaskRecordStore:
        """The records collected so far, for the classifier, the neighbour
        search and :func:`~src.task_data.run_metrics.run_metrics`."""

        return self._store

    def records(self) -> list[TaskRecord]:
        """Every stored record, in ``(task_id, attempt)`` order."""

        return self._store.records()

    def observe(self, event: JournalEvent) -> TaskRecord | None:
        """Merge one journal event into its attempt's record.

        Returns the stored record, or ``None`` when the event says nothing
        about an attempt.
        """

        record = record_from_event(event, difficulty_policy=self.difficulty_policy)
        return None if record is None else self._stored(record)

    def observe_events(self, events: Iterable[JournalEvent]) -> None:
        """Merge a stream of journal events, in the order given."""

        for event in events:
            self.observe(event)

    def observe_run_log(
        self, task_id: str, attempt: int, log: Mapping[str, Any]
    ) -> TaskRecord:
        """Merge one coder run log into the record of ``(task_id, attempt)``."""

        return self._stored(
            TaskRecord.model_validate(
                {
                    "task_id": task_id,
                    "plan_id": "",
                    "role": "",
                    "attempt": attempt,
                    **run_log_metrics(log),
                }
            )
        )

    def _stored(self, record: TaskRecord) -> TaskRecord:
        """Merge ``record`` and hand what was stored to :attr:`on_result`."""

        index = self.neighbour_index
        if (
            index is not None
            and not record.neighbours
            and self._store.get(record.task_id, record.attempt) is None
        ):
            # COM-091: the neighbours are written before the attempt starts,
            # i.e. on the first record of (task_id, attempt).
            index.attach(record)
        stored = self._store.upsert(record)
        if index is not None:
            index.add(stored)
        if self.on_result is not None:
            self.on_result(stored)
        return stored
