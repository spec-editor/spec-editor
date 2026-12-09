"""Accuracy of the difficulty classifier in the delivery stats (COM-339).

The shares of hits, underestimates and overestimates of the start rung, per
class key, over the observation window — counted from task records only, and
counted the same way every time.
"""

from __future__ import annotations

import random
from pathlib import Path

from data.difficulty_accuracy import (
    ClassifierAccuracy,
    StartRungVerdict,
    TaskOutcome,
    classifier_accuracy,
    edited_modules,
    start_rung_verdict,
)
from data.difficulty_policy import DifficultyPolicy, load_difficulty_policy
from data.task_collector import TaskRecordCollector, run_log_metrics
from data.task_record import (
    Arm,
    DifficultyBand,
    Outcome,
    TaskClass,
    TaskDifficulty,
    TaskRecord,
    VerifyResult,
)
from src.journal.models import JournalEvent
from src.tracing import verifies

PROJECT = Path(__file__).resolve().parents[2]
CODER_CLASS = "role=coder|size=s|novelty=known|risk=low|domain=core"
WINDOW_DAYS = 7


def _policy() -> DifficultyPolicy:
    """The thresholds the project ships — no number of the test's own."""

    return load_difficulty_policy(PROJECT)


def _record(
    task_id: str,
    *,
    attempt: int = 1,
    role: str = "coder",
    model: str = "sonnet",
    effort: str = "medium",
    band: DifficultyBand | None = DifficultyBand.LOW,
    incomplete: bool = False,
    verdict: str | None = None,
    turns: int | None = None,
    files_changed: list[str] | None = None,
) -> TaskRecord:
    """One attempt record; ``band`` ``None`` is an attempt with no estimate."""

    return TaskRecord(
        task_id=task_id,
        plan_id="PLAN-1",
        role=role,
        attempt=attempt,
        **{"class": TaskClass(size="s", novelty="known", risk="low", domain="core")},
        arm=Arm(provider="anthropic", model=model, effort=effort),
        difficulty=(
            None
            if band is None
            else TaskDifficulty(score=1, band=band, incomplete=incomplete)
        ),
        outcome=Outcome.SUCCESS if verdict == "confirmed" else None,
        cost_usd=1.0,
        turns=turns,
        files_changed=files_changed,
        verify=None if verdict is None else VerifyResult(verdict=verdict),
    )


CHEAP_EDITS = ["src/agents/manager.py", "src/agents/plans.py"]


def _outcomes() -> list[TaskOutcome]:
    """One fixed set of records: every verdict the measure can reach, once."""

    return [
        # Confirmed on the cheap rung the estimate picked — a hit.
        TaskOutcome(
            attempts=(_record("hit", verdict="confirmed", turns=30),), age_days=1.0
        ),
        # Cheap start, failed, confirmed only after the ladder raised the rung.
        TaskOutcome(
            attempts=(
                _record("under", verdict="rejected"),
                _record(
                    "under", attempt=2, model="opus", effort="high", verdict="confirmed"
                ),
            ),
            age_days=2.0,
        ),
        # Strong start, confirmed at once on an outcome a cheap rung could
        # have produced: few turns, edits inside one module.
        TaskOutcome(
            attempts=(
                _record(
                    "over",
                    model="opus",
                    effort="high",
                    band=DifficultyBand.HIGH,
                    verdict="confirmed",
                    turns=4,
                    files_changed=CHEAP_EDITS,
                ),
            ),
            age_days=3.0,
        ),
        # Strong start, confirmed at once, but the work was not cheap.
        TaskOutcome(
            attempts=(
                _record(
                    "strong",
                    model="opus",
                    effort="high",
                    band=DifficultyBand.HIGH,
                    verdict="confirmed",
                    turns=90,
                    files_changed=CHEAP_EDITS,
                ),
            ),
            age_days=4.0,
        ),
        # Two attempts, both on the rung the estimate picked — a retry.
        TaskOutcome(
            attempts=(
                _record("retry", verdict="rejected"),
                _record("retry", attempt=2, verdict="confirmed"),
            ),
            age_days=5.0,
        ),
        # Still running, and one started without a usable estimate.
        TaskOutcome(attempts=(_record("open"),), age_days=1.0),
        TaskOutcome(attempts=(_record("unclassified", band=None),), age_days=1.0),
        TaskOutcome(
            attempts=(_record("partial-estimate", incomplete=True),), age_days=1.0
        ),
        # Another class, so the rows are more than one.
        TaskOutcome(
            attempts=(_record("tester", role="tester", verdict="confirmed"),),
            age_days=1.0,
        ),
        # Outside the window: counted nowhere.
        TaskOutcome(
            attempts=(_record("old", verdict="confirmed"),), age_days=WINDOW_DAYS + 0.5
        ),
    ]


def _measure(outcomes: list[TaskOutcome] | None = None) -> ClassifierAccuracy:
    return classifier_accuracy(
        outcomes if outcomes is not None else _outcomes(),
        policy=_policy(),
        window_days=WINDOW_DAYS,
    )


# ── the shares themselves ──


def test_classifier_accuracy_stats_are_the_three_shares_per_class():
    table = _measure()

    row = table.of(CODER_CLASS)
    assert row is not None
    assert (row.hits, row.underestimates, row.overestimates) == (2, 1, 1)
    assert row.retries_on_start_rung == 1
    assert row.tasks == 5
    assert row.hit_share == 0.4
    assert row.underestimate_share == 0.2
    assert row.overestimate_share == 0.2
    # The window and the policy revision travel with the numbers.
    assert table.window_days == WINDOW_DAYS
    assert table.thresholds_version == _policy().thresholds_version


def test_classifier_accuracy_stats_count_every_task_of_the_window_once():
    row = _measure().of(CODER_CLASS)

    assert row is not None
    assert (
        row.hits + row.underestimates + row.overestimates + row.retries_on_start_rung
        == row.tasks
    )
    # Neither the unfinished task nor the two without a usable estimate are
    # graded — they are reported apart from the shares.
    assert row.unconfirmed == 1
    assert row.without_classifier == 2


def test_classifier_accuracy_stats_leave_the_window_behind():
    """The task at ``WINDOW_DAYS + 0.5`` is the one that must not be counted."""

    inside = _measure()
    everything = classifier_accuracy(
        _outcomes(), policy=_policy(), window_days=WINDOW_DAYS + 1
    )

    assert inside.of(CODER_CLASS).tasks == 5
    assert everything.of(CODER_CLASS).tasks == 6
    assert everything.of(CODER_CLASS).hits == 3


def test_classifier_accuracy_stats_are_unknown_without_a_graded_task():
    """A class nobody graded has no accuracy — not an accuracy of zero."""

    table = _measure(
        [
            TaskOutcome(attempts=(_record("open"),), age_days=1.0),
            TaskOutcome(attempts=(_record("unclassified", band=None),), age_days=1.0),
        ]
    )

    row = table.of(CODER_CLASS)
    assert row.tasks == 0
    assert row.hit_share is None
    assert row.underestimate_share is None
    assert row.overestimate_share is None


def test_classifier_accuracy_stats_of_an_empty_window_are_no_rows():
    assert _measure([]).classes == []


# ── determinism ──


def test_classifier_accuracy_stats_are_deterministic_on_one_set_of_records():
    """Same records, same numbers — whatever order they arrive in."""

    first = _measure().model_dump(mode="json")

    rng = random.Random(20260927)
    for _ in range(5):
        shuffled = _outcomes()
        rng.shuffle(shuffled)
        # The attempts of a task are re-ordered too: the measure sorts them.
        shuffled = [
            TaskOutcome(
                attempts=tuple(reversed(outcome.attempts)), age_days=outcome.age_days
            )
            for outcome in shuffled
        ]
        assert _measure(shuffled).model_dump(mode="json") == first

    # And the rows come out in class-key order, every time.
    assert [row.class_key for row in _measure().classes] == sorted(
        row.class_key for row in _measure().classes
    )


# ── the two signs of a cheap outcome ──


def test_classifier_accuracy_stats_read_the_turn_ceiling_from_the_policy():
    policy = _policy()
    ceiling = policy.cheap_outcome_turns_max

    def verdict(turns: int) -> StartRungVerdict:
        return start_rung_verdict(
            TaskOutcome(
                attempts=(
                    _record(
                        "t",
                        model="opus",
                        effort="high",
                        band=DifficultyBand.HIGH,
                        verdict="confirmed",
                        turns=turns,
                        files_changed=CHEAP_EDITS,
                    ),
                ),
                age_days=1.0,
            ),
            policy=policy,
        )

    assert verdict(ceiling) is StartRungVerdict.OVERESTIMATE
    assert verdict(ceiling + 1) is StartRungVerdict.HIT


def test_classifier_accuracy_stats_count_edits_by_module():
    assert edited_modules(CHEAP_EDITS) == 1
    assert edited_modules(["src/a.py", "packages/frontend/b.ts"]) == 2
    assert edited_modules(["./src/a.py", "src/b.py"]) == 1
    assert edited_modules(["Makefile"]) == 1
    assert edited_modules([]) == 0
    # An attempt that recorded no file list is not an attempt that edited one
    # module: the sign is unknown, so the outcome is not a cheap one.
    assert edited_modules(None) is None
    unmeasured = TaskOutcome(
        attempts=(
            _record(
                "t",
                model="opus",
                effort="high",
                band=DifficultyBand.HIGH,
                verdict="confirmed",
                turns=1,
            ),
        ),
        age_days=1.0,
    )
    assert start_rung_verdict(unmeasured, policy=_policy()) is StartRungVerdict.HIT


@verifies("COM-339")
def test_edited_modules_consistent_representation():
    policy = _policy()

    def _collect_task(
        task_id: str,
        *,
        files_changed: list[object],
        turns: int = 3,
        verdict: str = "confirmed",
    ) -> TaskRecord:
        collector = TaskRecordCollector()
        collector.observe_events(
            [
                JournalEvent(
                    seq=1,
                    ts="2026-12-05T10:00:00Z",
                    kind="run/start",
                    payload={
                        "task_id": task_id,
                        "attempt": 1,
                        "plan_id": "PLAN-1",
                        "role": "coder",
                        "class": {
                            "size": "s",
                            "novelty": "known",
                            "risk": "low",
                            "domain": "core",
                        },
                        "arm": {
                            "provider": "anthropic",
                            "model": "opus",
                            "effort": "high",
                        },
                        "difficulty": {
                            "score": 8,
                            "band": "high",
                            "incomplete": False,
                        },
                    },
                ),
                JournalEvent(
                    seq=2,
                    ts="2026-12-05T10:05:00Z",
                    kind="task/done",
                    payload={
                        "task_id": task_id,
                        "attempt": 1,
                        "run_log": {
                            "num_turns": turns,
                            "files_changed": files_changed,
                        },
                    },
                ),
                JournalEvent(
                    seq=3,
                    ts="2026-12-05T10:06:00Z",
                    kind="gate/decision",
                    payload={
                        "task_id": task_id,
                        "attempt": 1,
                        "decision": verdict,
                    },
                ),
            ]
        )
        record = collector.store.get(task_id, 1)
        assert record is not None
        return record

    # Single-module bare paths from live coders preserve top-level module identity
    # without leaking inner paths/content and classify a cheap strong-rung pass
    # as an overestimate.
    single_mod = _collect_task(
        "live-single",
        files_changed=["src/agents/manager.py", "./src/agents/plans.py"],
    )
    assert single_mod.files_changed is not None
    assert len(single_mod.files_changed) == 2
    assert all(entry.startswith("src/") for entry in single_mod.files_changed)
    assert all("manager.py" not in entry for entry in single_mod.files_changed)
    assert edited_modules(single_mod.files_changed) == 1
    assert (
        run_log_metrics({"files_changed": single_mod.files_changed})["files_changed"]
        == single_mod.files_changed
    )

    # Multi-module bare paths are counted as >1 module, so strong-rung pass is a hit.
    multi_mod = _collect_task(
        "live-multi",
        files_changed=["src/a.py", "packages/frontend/b.ts"],
    )
    assert edited_modules(multi_mod.files_changed) == 2

    # Root-level files stay distinct modules without leaking filenames.
    root_one = _collect_task("live-root-1", files_changed=["Makefile"])
    root_two = _collect_task("live-root-2", files_changed=["Makefile", "README.md"])
    assert edited_modules(root_one.files_changed) == 1
    assert edited_modules(root_two.files_changed) == 2

    # Mapping entries with path + private content keep module identity and never
    # leak the private content.
    with_content = _collect_task(
        "live-content",
        files_changed=[
            {"path": "src/secret_mod.py", "content": "SECRET_KEY = 'top-secret'\n"}
        ],
    )
    assert with_content.files_changed is not None
    assert all(
        "SECRET_KEY" not in entry and "top-secret" not in entry
        for entry in with_content.files_changed
    )
    assert edited_modules(with_content.files_changed) == 1

    # Mapping with content only (no path) yields bare hash -> module count unknown.
    bare_hash = run_log_metrics({"files_changed": [{"content": "print(1)\n"}]})[
        "files_changed"
    ]
    assert edited_modules(bare_hash) is None

    # End-to-end classifier_accuracy over collected live records evaluates
    # overestimates and hits rather than permanent missing data.
    table = classifier_accuracy(
        [
            TaskOutcome(attempts=(single_mod,), age_days=1.0),
            TaskOutcome(attempts=(multi_mod,), age_days=1.0),
            TaskOutcome(attempts=(root_one,), age_days=1.0),
            TaskOutcome(attempts=(root_two,), age_days=1.0),
        ],
        policy=policy,
        window_days=WINDOW_DAYS,
    )
    row = table.of(CODER_CLASS)
    assert row is not None
    assert row.overestimates == 2
    assert row.hits == 2
    assert row.overestimate_share == 0.5
    assert row.hit_share == 0.5
