"""Input-sized call budget and fragment-based abort for analysis sub-role calls.

An analysis sub-role call's time budget is not one fixed number: it is the
role-class base of :mod:`src.providers.role_timeout` used only as a *lower
bound*, on top of a budget computed from the size of that call's own input —
the source text plus every candidate passed alongside it. The same input
(same text, same candidates) always yields the same budget
(:func:`compute_call_budget`); both the measured input size and the
resulting budget are meant to be written into the model-call log row
(:meth:`CallBudget.log_fields`).

Abort semantics count from the timestamp of the *last received output
fragment*, not from call start: :class:`FragmentLivenessTracker` treats a
call that keeps emitting accepted fragments as alive regardless of how long
it has run in total, and marks it dead once the gap since the last fragment
exceeds the budget — the reason recorded on abort is always
:data:`ABORT_REASON`.

On abort, the already-received output is never discarded: it is kept as a
draft keyed by source id and attempt (:class:`DraftStore`), readable by the
next attempt and by the operator. A retry on the same source is only let
through when its input is a compressed digest and strictly fewer candidates
than the attempt before it (:func:`check_shrinking_retry`); after two
consecutive budget aborts on one source, :class:`AbortStopRule` refuses to
start a third call and asks the caller to raise a stop question instead.







"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from src.providers.role_timeout import RoleClass, RoleTimeoutConfig, map_role_class
from src.tracing import implements_module

implements_module("COM-399", "COM-400", "COM-401", "COM-402", "COM-403", "COM-404")


#: Why a call is abandoned once the gap since the last received fragment
#: outgrows its budget — the exact string written into the call record.
ABORT_REASON = "no output longer than budget"

#: How many input characters one second of budget buys, on top of the
#: role-class base. Configuration, not a constant frozen into a call site,
#: but a single default is enough for this deterministic mapping.
DEFAULT_CHARS_PER_SECOND = 40.0

#: Consecutive budget aborts on one source before a new call is refused and
#: the stop rule fires (COM-167-adjacent: analysis call budget).
STOP_AFTER_ABORTS = 2

#: What a source is marked with once the stop rule fires.
STOP_STATUS = "the analysis does not fit the budget"

#: The Inbox/Ops question text template raised once the stop rule fires.
STOP_QUESTION = (
    "Source analysis {source_id} was aborted twice in a row by the call budget. "
    "Split the source into parts or raise the budget?"
)
STOP_QUESTION_OPTIONS = ["split the source", "raise the budget"]


def measure_input_size(source_text: str, candidates: Sequence[str] = ()) -> int:
    """The size an analysis call's input counts as: source plus candidates.

    Purely a character count — deterministic and provider-independent, so
    the same input always measures the same, whatever produced it.
    """
    return len(source_text or "") + sum(len(c or "") for c in candidates)


@dataclass(frozen=True)
class CallBudget:
    """One resolved call budget, with the inputs it was computed from."""

    role: str
    input_chars: int
    base_s: int
    input_based_s: int
    budget_s: int

    def log_fields(self) -> dict[str, Any]:
        """The budget block of the model-call log row."""
        return {
            "input_chars": self.input_chars,
            "base_s": self.base_s,
            "input_based_s": self.input_based_s,
            "budget_s": self.budget_s,
        }


def compute_call_budget(
    role: str,
    source_text: str,
    candidates: Sequence[str] = (),
    *,
    chars_per_second: float = DEFAULT_CHARS_PER_SECOND,
    role_timeout_config: RoleTimeoutConfig | None = None,
) -> CallBudget:
    """The budget of one analysis sub-role call, from its own input's size.

    The role-class base (e.g. ``other_base_s``) is a lower bound only: it is
    never a substitute for the input-based number, so a large input always
    grows the budget past the base, and a tiny one never falls below it.
    Deterministic in both inputs it reads — text length and candidate count
    — so calling this twice on identical input yields identical output.
    """
    settings = role_timeout_config or RoleTimeoutConfig()
    role_class = map_role_class(role, settings).role_class
    base_s = settings.base_for(role_class)
    input_chars = measure_input_size(source_text, candidates)
    input_based_s = max(1, round(input_chars / max(1e-9, chars_per_second)))
    return CallBudget(
        role=str(role or ""),
        input_chars=input_chars,
        base_s=base_s,
        input_based_s=input_based_s,
        budget_s=max(base_s, input_based_s),
    )


class FragmentLivenessTracker:
    """Whether a call is alive, measured from its last received fragment.

    Liveness is derived only from fragments actually received — never from
    whether the underlying process still runs — so a call that keeps
    emitting accepted output stays alive no matter how long it has run in
    total, and a call that stops emitting is dead as soon as the gap since
    its last fragment outgrows the budget.
    """

    def __init__(self, *, clock: Any = time.monotonic) -> None:
        self._clock = clock
        now = clock()
        self.started_at = now
        self.last_fragment_at = now
        self.fragments_received = 0

    def record_fragment(self) -> None:
        """Note one accepted output-stream fragment, resetting the clock."""
        self.last_fragment_at = self._clock()
        self.fragments_received += 1

    def seconds_since_last_fragment(self) -> float:
        return self._clock() - self.last_fragment_at

    def is_aborted(self, budget_s: float) -> bool:
        """Whether the gap since the last fragment has outgrown ``budget_s``.

        A call with zero fragments counts from call start — a silent call
        that never emits anything is exactly the case this must catch.
        """
        return self.seconds_since_last_fragment() > budget_s


class DraftStore:
    """Already-received output of an aborted analysis call, kept as a draft.

    Keyed by source id and attempt number so an aborted call never yields an
    empty result: the next attempt for the same source, and the operator,
    can both read back what was produced before the abort.
    """

    def __init__(self) -> None:
        self._drafts: dict[str, dict[int, str]] = defaultdict(dict)

    def save(self, source_id: str, attempt: int, partial_output: str) -> None:
        self._drafts[source_id][attempt] = partial_output

    def load(self, source_id: str, attempt: int) -> str | None:
        """The draft of exactly ``attempt``, or ``None`` if none was saved."""
        return self._drafts.get(source_id, {}).get(attempt)

    def load_latest(self, source_id: str) -> str | None:
        """The most recent draft for ``source_id``, readable by the next
        attempt and by the operator; ``None`` when nothing was ever saved."""
        drafts = self._drafts.get(source_id)
        if not drafts:
            return None
        latest_attempt = max(drafts)
        return drafts[latest_attempt]

    def clear(self, source_id: str) -> None:
        """Drop every draft of ``source_id`` (a successful attempt closes it)."""
        self._drafts.pop(source_id, None)


class ShrinkingRetryError(ValueError):
    """The next attempt's input was not smaller than the previous one's."""


def check_shrinking_retry(previous_input_chars: int, next_input_chars: int) -> None:
    """Enforce that a retry's input is strictly smaller than the last one's.

    The next attempt for the same source must receive a compressed source
    digest and strictly fewer candidates than the previous attempt — an
    attempt whose input is not smaller is rejected outright, never silently
    retried with the same (or a bigger) input.
    """
    if next_input_chars >= previous_input_chars:
        raise ShrinkingRetryError(
            f"retry input ({next_input_chars} chars) is not smaller than the "
            f"previous attempt's ({previous_input_chars} chars); a retry must "
            f"receive a compressed digest and fewer candidates"
        )


@dataclass
class StopDecision:
    """What the stop rule decided about a source after an abort."""

    source_id: str
    consecutive_aborts: int
    stopped: bool
    question: str | None = None
    options: list[str] = field(default_factory=list)


class AbortStopRule:
    """After two consecutive budget aborts on one source, stop starting new
    calls for it and raise an Ops/Inbox question instead.

    The analyst slot for that source stays free until the question is
    answered — this class only tracks the count and produces the question;
    it is the caller's job not to start a new call once :attr:`StopDecision.stopped`.
    """

    def __init__(self, *, stop_after: int = STOP_AFTER_ABORTS) -> None:
        self._stop_after = stop_after
        self._consecutive_aborts: dict[str, int] = defaultdict(int)
        self._stopped: set[str] = set()

    def record_success(self, source_id: str) -> None:
        """A call on ``source_id`` finished without a budget abort."""
        self._consecutive_aborts.pop(source_id, None)
        self._stopped.discard(source_id)

    def record_abort(self, source_id: str) -> StopDecision:
        """Note one more budget abort on ``source_id``.

        Returns the decision: once the count reaches :attr:`_stop_after`,
        ``stopped`` is ``True`` and ``question``/``options`` carry the text
        an Ops/Inbox question should be raised with.
        """
        count = self._consecutive_aborts[source_id] + 1
        self._consecutive_aborts[source_id] = count
        if count >= self._stop_after:
            self._stopped.add(source_id)
            return StopDecision(
                source_id=source_id,
                consecutive_aborts=count,
                stopped=True,
                question=STOP_QUESTION.format(source_id=source_id),
                options=list(STOP_QUESTION_OPTIONS),
            )
        return StopDecision(
            source_id=source_id, consecutive_aborts=count, stopped=False
        )

    def may_start(self, source_id: str) -> bool:
        """Whether a new analysis call may start for ``source_id`` at all."""
        return source_id not in self._stopped

    def release(self, source_id: str) -> None:
        """Free the slot once the operator has answered the stop question."""
        self._consecutive_aborts.pop(source_id, None)
        self._stopped.discard(source_id)


#: The journal event kind an aborted analysis call is expected to be logged
#: under; :func:`aggregate_abort_stats` reads exactly this kind.
ABORT_EVENT_KIND = "analysis/call_aborted"


@dataclass
class AbortStats:
    """Aggregated call-abort statistics for one period, from journal records."""

    total: int
    by_sub_role: dict[str, int]
    by_role_class: dict[str, int]
    entries: list[dict[str, Any]]
    repeated_sources: list[str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "by_sub_role": dict(self.by_sub_role),
            "by_role_class": dict(self.by_role_class),
            "entries": list(self.entries),
            "repeated_sources": list(self.repeated_sources),
        }


def aggregate_abort_stats(events: Iterable[Mapping[str, Any]]) -> AbortStats:
    """Aggregate call-abort statistics out of journal event records.

    Reads every record whose ``kind`` (or ``event``, for callers that hand
    in already-unwrapped rows) is :data:`ABORT_EVENT_KIND`, and rolls up:
    the total number of aborts, a breakdown by sub-role name and by role
    timeout class, and the durations/budgets in force at each abort — so an
    operator gets this straight out of the verify/Ops report instead of
    grepping the journal by hand. Sources aborted more than once are called
    out separately.
    """
    by_sub_role: Counter[str] = Counter()
    by_role_class: Counter[str] = Counter()
    per_source: Counter[str] = Counter()
    entries: list[dict[str, Any]] = []

    for record in events:
        kind = record.get("kind") or record.get("event")
        if kind != ABORT_EVENT_KIND:
            continue
        payload = record.get("payload", record)
        sub_role = str(payload.get("sub_role") or payload.get("role") or "")
        role_class = str(payload.get("role_class") or "")
        source_id = str(payload.get("source_id") or "")
        by_sub_role[sub_role] += 1
        by_role_class[role_class] += 1
        if source_id:
            per_source[source_id] += 1
        entries.append(
            {
                "ts": record.get("ts") or payload.get("ts"),
                "sub_role": sub_role,
                "role_class": role_class,
                "source_id": source_id,
                "duration_s": payload.get("duration_s"),
                "budget_s": payload.get("budget_s"),
            }
        )

    repeated_sources = sorted(
        source for source, count in per_source.items() if count > 1
    )
    return AbortStats(
        total=len(entries),
        by_sub_role=dict(by_sub_role),
        by_role_class=dict(by_role_class),
        entries=entries,
        repeated_sources=repeated_sources,
    )


__all__ = [
    "ABORT_EVENT_KIND",
    "ABORT_REASON",
    "DEFAULT_CHARS_PER_SECOND",
    "STOP_AFTER_ABORTS",
    "STOP_QUESTION",
    "STOP_QUESTION_OPTIONS",
    "STOP_STATUS",
    "AbortStats",
    "AbortStopRule",
    "CallBudget",
    "DraftStore",
    "FragmentLivenessTracker",
    "RoleClass",
    "ShrinkingRetryError",
    "StopDecision",
    "aggregate_abort_stats",
    "check_shrinking_retry",
    "compute_call_budget",
    "measure_input_size",
]
