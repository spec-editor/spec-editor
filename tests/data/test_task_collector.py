"""The collector: journal events and coder run logs → one task record (MOD-017)."""

from __future__ import annotations

from src.journal.models import JournalEvent
from src.task_data.task_collector import (
    COLLECTED_KINDS,
    TaskRecordCollector,
    collects,
    record_from_event,
    run_log_metrics,
)
from src.task_data.task_record import CodingMode, Outcome, SkillSource, content_hash
from src.tracing import verifies


def _ev(seq: int, kind: str, payload: dict, **kwargs) -> JournalEvent:
    return JournalEvent(
        seq=seq,
        ts=f"2026-01-01T00:00:{seq:02d}.000Z",
        kind=kind,
        payload=payload,
        **kwargs,
    )


#: One attempt, told by the five events that know something about it.
def _stream() -> list[JournalEvent]:
    return [
        _ev(
            1,
            "run/start",
            {
                "task_id": "T-1",
                "attempt": 1,
                "plan_id": "P-1",
                "role": "coder",
                "element_ids": ["COM-090"],
                "element_titles": ["Deterministic class key"],
                "goal": "Compute the class key before the task starts",
                "analyst_estimate": {"size": "m", "novelty": "new", "risk": "low"},
                "plan_task": {"domain": "backend", "acceptance": [{"kind": "test"}]},
                "fingerprint": {"modules": ["delivery"]},
                "arm": {
                    "provider": "claude-code",
                    "model": "sonnet",
                    "effort": "medium",
                },
                "neighbours": [
                    {
                        "task_id": "T-0",
                        "attempt": 1,
                        "outcome": "success",
                        "cost_usd": 0.5,
                    }
                ],
            },
        ),
        _ev(
            2,
            "run/end",
            {
                "task_id": "T-1",
                "attempt": 1,
                "outcome": "partial",
                "stop_reason": "stopped_stall",
                "run_log": {
                    "total_cost_usd": 1.25,
                    "num_turns": 7,
                    "tool_calls": 12,
                    "edits": 3,
                    "subagent_stats": {"count": 2},
                    "usage": {"input_tokens": 400, "output_tokens": 90},
                },
            },
        ),
        _ev(
            3,
            "evaluation/run",
            {
                "task_id": "T-1",
                "attempt": 1,
                "verdict": "rejected",
                "failed_ac": ["AC-1"],
                "rework_cost_usd": 0.4,
            },
        ),
        _ev(
            4,
            "gate/decision",
            {"task_id": "T-1", "attempt": 1, "decision": "confirmed"},
        ),
        _ev(5, "tool/call", {"task_id": "T-1", "attempt": 1, "name": "Edit"}),
    ]


# ── which events are read ──


def test_collects_run_namespace_and_the_three_named_kinds():
    assert collects("run/start") and collects("run/end") and collects("run/transcript")
    assert set(COLLECTED_KINDS) == {
        "task/done",
        "task/failed",
        "task/verify",
        "evaluation/run",
        "gate/decision",
        # COM-040: the composition budget a task spent is an attempt fact too.
        "team/composed",
        "task/attributed",
    }
    assert all(collects(kind) for kind in COLLECTED_KINDS)
    assert not collects("tool/call")
    assert not collects("llm/call-finished")


def test_event_without_task_id_and_attempt_is_not_about_an_attempt():
    assert record_from_event(_ev(1, "run/end", {"task_id": "T-1"})) is None
    assert record_from_event(_ev(2, "run/end", {"attempt": 1})) is None
    assert (
        record_from_event(_ev(3, "tool/call", {"task_id": "T-1", "attempt": 1})) is None
    )


def test_record_from_event_is_a_pure_function_of_the_event():
    event = _stream()[0]
    assert record_from_event(event) == record_from_event(event)


# ── the coder run log ──


def test_run_log_metrics_reads_the_fields_the_coder_reports():
    metrics = run_log_metrics(
        {
            "total_cost_usd": 2.5,
            "num_turns": 9,
            "num_tool_uses": 4,
            "edits": 2,
            "subagent_stats": [{"agent": "a"}, {"agent": "b"}],
            "files_changed": [{"content": "print(1)\n"}],
        }
    )
    assert metrics["cost_usd"] == 2.5
    assert metrics["turns"] == 9
    assert metrics["tool_calls"] == 4
    assert metrics["edits"] == 2
    assert metrics["subagents"] == 2
    assert metrics["files_changed"] == [content_hash("print(1)\n")]


def test_cost_falls_back_to_the_sum_over_model_usage():
    metrics = run_log_metrics(
        {"modelUsage": {"sonnet": {"costUSD": 0.75}, "haiku": {"costUSD": 0.25}}}
    )
    assert metrics["cost_usd"] == 1.0


def test_metrics_the_log_does_not_report_stay_none_not_zero():
    metrics = run_log_metrics({"usage": {"input_tokens": 10}})
    assert metrics == {
        "cost_usd": None,
        "tokens": None,
        "model": None,
        "turns": None,
        "tool_calls": None,
        "edits": None,
        "files_changed": None,
        "subagents": None,
        "policy_hook_refusals": None,
        "cache_read_tokens": None,
        "fresh_prompt_tokens": None,
    }


def test_journal_cache_read_tokens_and_fresh_prompt_tokens():
    usage = run_log_metrics(
        {"usage": {"prompt_tokens": 1000, "cache_read_tokens": 900}}
    )
    assert (usage["cache_read_tokens"], usage["fresh_prompt_tokens"]) == (900, 100)
    model = run_log_metrics(
        {"modelUsage": {"m": {"inputTokens": 50, "cacheReadInputTokens": 400}}}
    )
    assert (model["cache_read_tokens"], model["fresh_prompt_tokens"]) == (400, 50)


# ── merging one attempt out of several events ──


def test_class_is_computed_from_the_analyst_estimate_and_the_fingerprint():
    record = record_from_event(_stream()[0])
    assert record is not None
    assert (record.task_class.size, record.task_class.novelty) == ("m", "new")
    assert record.task_class.risk == "low"
    assert record.task_class.domain == "backend"
    assert record.task_class.modules == ["delivery"]
    assert record.task_class.n_ac == 1


def test_one_attempt_is_one_record_however_many_events_described_it():
    collector = TaskRecordCollector()
    collector.observe_events(_stream())

    records = collector.records()
    assert [record.key for record in records] == [("T-1", 1)]
    record = records[0]
    # identification and class, from run/start
    assert (record.plan_id, record.role) == ("P-1", "coder")
    assert record.arm is not None and record.arm.model == "sonnet"
    assert [n.task_id for n in record.neighbours] == ["T-0"]
    # course and cost, from run/end
    assert record.outcome is Outcome.PARTIAL
    assert record.stop_reason == "stopped_stall"
    assert (record.cost_usd, record.turns, record.subagents) == (1.25, 7, 2)
    # verification: the gate has the last word over the tester's verdict
    assert record.verify is not None and record.verify.verdict == "confirmed"
    assert record.rework_cost_usd == 0.4


def test_task_failed_without_an_outcome_still_records_the_failure():
    collector = TaskRecordCollector()
    collector.observe(
        _ev(1, "task/failed", {"task_id": "T-2", "attempt": 1, "reason": "tests red"})
    )
    record = collector.store.get("T-2", 1)
    assert record is not None
    assert record.outcome is Outcome.FAILED
    assert record.stop_reason == "tests red"


def test_replaying_the_same_stream_never_creates_a_second_record():
    once = TaskRecordCollector()
    once.observe_events(_stream())

    twice = TaskRecordCollector()
    twice.observe_events(_stream())
    twice.observe_events(_stream())

    assert len(twice.store) == 1
    assert twice.records() == once.records()


def test_a_run_log_handed_over_directly_lands_in_the_same_row():
    collector = TaskRecordCollector()
    collector.observe_events(_stream()[:1])
    log = {"total_cost_usd": 0.9, "num_turns": 3}

    collector.observe_run_log("T-1", 1, log)
    after_first = collector.records()
    collector.observe_run_log("T-1", 1, log)

    assert len(collector.store) == 1
    assert collector.records() == after_first
    record = collector.store.get("T-1", 1)
    assert record is not None
    assert (record.cost_usd, record.turns) == (0.9, 3)
    # the run log carries no identification, and does not erase any
    assert (record.plan_id, record.role) == ("P-1", "coder")


def test_attempts_of_one_task_are_kept_apart():
    collector = TaskRecordCollector()
    for attempt, cost in ((1, 1.25), (2, 0.5)):
        collector.observe(
            _ev(
                attempt,
                "run/end",
                {
                    "task_id": "T-1",
                    "attempt": attempt,
                    "outcome": "failed" if attempt == 1 else "success",
                    "total_cost_usd": cost,
                },
            )
        )

    assert [r.key for r in collector.records()] == [("T-1", 1), ("T-1", 2)]
    assert [r.cost_usd for r in collector.records()] == [1.25, 0.5]


def test_a_malformed_payload_costs_its_field_not_the_record():
    collector = TaskRecordCollector()
    collector.observe(
        _ev(
            1,
            "run/start",
            {
                "task_id": "T-3",
                "attempt": 1,
                "role": "coder",
                "arm": {"model": "sonnet"},  # no provider
                "outcome": "exploded",  # not an outcome
            },
        )
    )
    record = collector.store.get("T-3", 1)
    assert record is not None
    assert record.arm is None
    assert record.outcome is None
    assert record.role == "coder"


def test_a_trial_run_of_a_picked_skill_is_collected_as_an_ordinary_attempt():
    """COM-111: the trial run is attempt 2, marked with where the skill came from."""

    collector = TaskRecordCollector()
    collector.observe(
        _ev(1, "run/start", {"task_id": "T-4", "attempt": 1, "role": "coder"})
    )
    collector.observe(
        _ev(
            2,
            "run/start",
            {
                "task_id": "T-4",
                "attempt": 2,
                "role": "coder",
                "skill_source": "external_search",
                "trial_run": True,
            },
        )
    )
    collector.observe(
        _ev(3, "run/end", {"task_id": "T-4", "attempt": 2, "outcome": "success"})
    )

    first, trial = collector.records()
    assert first.skill_source is None and first.trial_run is False
    assert trial.key == ("T-4", 2)
    assert trial.skill_source is SkillSource.EXTERNAL_SEARCH
    assert trial.trial_run is True
    # The later event does not rewrite what the attempt started with.
    assert trial.outcome is Outcome.SUCCESS


def _completion_payload(kind: str) -> dict:
    """A task/done or task/failed payload, shaped per COM-244/COM-245."""

    return {
        "task_id": "T-6",
        "attempt": 1,
        "role": "coder",
        "outcome": "success" if kind == "task/done" else "failed",
        "class": {
            "size": "m",
            "novelty": "new",
            "risk": "low",
            "domain": "backend",
            "modules": ["delivery"],
            "n_ac": 1,
        },
        "arm": {"provider": "claude-code", "model": "sonnet", "effort": "medium"},
        "run_log": {
            "total_cost_usd": 1.5,
            "num_turns": 5,
            "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            "modelUsage": {"sonnet": {"costUSD": 1.5}},
        },
    }


# ── COM-244/COM-245: the completion event's own run_log, class and arm ──


@verifies("COM-244", note="@implements COM-245")
def test_task_done_carries_run_log_class_and_arm_to_the_record():
    """"""

    record = record_from_event(_ev(1, "task/done", _completion_payload("task/done")))
    assert record is not None
    assert record.cost_usd == 1.5
    assert record.tokens == 150
    assert record.model == "sonnet"
    assert record.task_class.domain == "backend"
    assert record.arm is not None and record.arm.model == "sonnet"


@verifies("COM-244", note="@implements COM-245")
def test_task_failed_carries_run_log_class_and_arm_to_the_record():
    """"""

    record = record_from_event(
        _ev(1, "task/failed", _completion_payload("task/failed"))
    )
    assert record is not None
    assert record.cost_usd == 1.5
    assert record.tokens == 150
    assert record.model == "sonnet"
    assert record.task_class.domain == "backend"
    assert record.arm is not None and record.arm.model == "sonnet"
    assert record.outcome is Outcome.FAILED


@verifies("COM-244", note="@implements COM-245 @implements COM-246")
def test_completed_attempt_record_has_no_empty_cost_class_arm_or_verify():
    """"""

    collector = TaskRecordCollector()
    collector.observe(_ev(1, "task/done", _completion_payload("task/done")))
    collector.observe(
        _ev(
            2,
            "task/verify",
            {"task_id": "T-6", "attempt": 1, "verdict": "confirmed", "failed_ac": []},
        )
    )

    record = collector.store.get("T-6", 1)
    assert record is not None
    assert record.cost_usd is not None
    assert record.tokens is not None
    assert record.model is not None
    assert record.task_class.domain != "unknown"
    assert record.arm is not None
    assert record.verify is not None
    assert record.verify.verdict == "confirmed"
    assert record.verify.failed_ac == []


def test_an_unknown_skill_source_is_left_unset():
    record = record_from_event(
        _ev(
            1,
            "run/start",
            {"task_id": "T-5", "attempt": 1, "skill_source": "borrowed"},
        )
    )
    assert record is not None
    assert record.skill_source is None


def test_coding_mode_is_taken_from_the_plan_at_attempt_start():
    shared = record_from_event(
        _ev(
            1,
            "run/start",
            {
                "task_id": "T-7",
                "attempt": 1,
                "plan_id": "P-1",
                "coding_mode": "shared_session",
            },
        )
    )
    fresh = record_from_event(
        _ev(
            1,
            "run/start",
            {
                "task_id": "T-8",
                "attempt": 1,
                "plan_id": "P-2",
                "coding_mode": "fresh_session",
            },
        )
    )
    assert shared is not None and shared.coding_mode == CodingMode.SHARED_SESSION
    assert fresh is not None and fresh.coding_mode == CodingMode.FRESH_SESSION


def test_coding_mode_is_frozen_at_start_and_not_recomputed_later(caplog):
    collector = TaskRecordCollector()
    collector.observe(
        _ev(
            1,
            "run/start",
            {
                "task_id": "T-9",
                "attempt": 1,
                "plan_id": "P-1",
                "coding_mode": "shared_session",
            },
        )
    )
    collector.observe(
        _ev(
            2,
            "run/end",
            {
                "task_id": "T-9",
                "attempt": 1,
                "plan_id": "P-1",
                "coding_mode": "fresh_session",
            },
        )
    )
    record = collector.store.get("T-9", 1)
    assert record is not None
    assert record.coding_mode == CodingMode.SHARED_SESSION


def test_a_plan_task_attempt_without_coding_mode_is_logged_as_a_defect(caplog):
    with caplog.at_level("ERROR"):
        record = record_from_event(
            _ev(1, "run/start", {"task_id": "T-10", "attempt": 1, "plan_id": "P-3"})
        )
    assert record is not None
    assert record.coding_mode is None
    assert any("coding_mode" in message for message in caplog.messages)


@verifies("COM-2889")
def test_task_done_outcome_success():
    from src.journal.projections import apply
    from src.journal.projections.task_records import (
        TaskRecordsProjection,
        stored_records,
    )

    ok_record = record_from_event(
        _ev(1, "task/done", {"task_id": "T-11", "attempt": 1, "status": "ok"})
    )
    assert ok_record is not None
    assert ok_record.outcome is Outcome.SUCCESS

    unset_record = record_from_event(
        _ev(2, "task/done", {"task_id": "T-12", "attempt": 1})
    )
    assert unset_record is not None
    assert unset_record.outcome is Outcome.SUCCESS

    explicit_record = record_from_event(
        _ev(
            3,
            "task/done",
            {"task_id": "T-13", "attempt": 1, "status": "ok", "outcome": "partial"},
        )
    )
    assert explicit_record is not None
    assert explicit_record.outcome is Outcome.PARTIAL

    failed_status_record = record_from_event(
        _ev(4, "task/done", {"task_id": "T-14", "attempt": 1, "status": "failed"})
    )
    assert failed_status_record is not None
    assert failed_status_record.outcome is None

    projection = TaskRecordsProjection()
    assert projection.initial()["version"] >= 6
    state = apply(
        projection,
        [_ev(5, "task/done", {"task_id": "T-15", "attempt": 1, "status": "ok"})],
    )
    records = stored_records(state)
    assert len(records) == 1
    assert records[0].outcome is Outcome.SUCCESS


@verifies("COM-2959")
def test_policy_hook_refusals_in_run_metrics(tmp_path):
    import json

    from src.providers.codex_subscription_client import CodexSubscriptionClient
    from src.providers.codex_tool_policy_hook import is_policy_hook_validation_refusal

    assert is_policy_hook_validation_refusal(
        "Coder policy could not be validated during shell_router: timed out"
    )
    assert not is_policy_hook_validation_refusal(
        "Command is excluded by the configured coder policy"
    )

    assert run_log_metrics({})["policy_hook_refusals"] is None
    assert run_log_metrics({"policy_hook_refusals": 0})["policy_hook_refusals"] == 0
    assert run_log_metrics({"policy_hook_refusals": 3})["policy_hook_refusals"] == 3

    nested_done = record_from_event(
        _ev(
            1,
            "task/done",
            {
                "task_id": "T-2959-1",
                "attempt": 1,
                "status": "ok",
                "run_log": {"edits": 1, "policy_hook_refusals": 2},
            },
        )
    )
    assert nested_done is not None
    assert nested_done.policy_hook_refusals == 2

    top_level_codex = record_from_event(
        _ev(
            2,
            "task/failed",
            {
                "task_id": "T-2959-2",
                "attempt": 1,
                "run_log": "/tmp/run.jsonl",
                "policy_hook_refusals": 4,
            },
        )
    )
    assert top_level_codex is not None
    assert top_level_codex.policy_hook_refusals == 4

    collector = TaskRecordCollector()
    collector.observe(
        _ev(3, "run/start", {"task_id": "T-2959-3", "attempt": 1, "role": "coder"})
    )
    collector.observe(
        _ev(
            4,
            "run/end",
            {
                "task_id": "T-2959-3",
                "attempt": 1,
                "run_log": {"num_turns": 5, "policy_hook_refusals": 0},
            },
        )
    )
    stored = collector.store.get("T-2959-3", 1)
    assert stored is not None
    assert stored.policy_hook_refusals == 0

    client = CodexSubscriptionClient(
        tmp_path, account_id="default", home=tmp_path / "home"
    )
    policy_path = tmp_path / "policy.json"
    policy_path.write_text("{}", encoding="utf-8")
    policy_path.with_suffix(".audit").write_text(
        "\n".join(
            [
                json.dumps(
                    {"tool": "Bash", "denied": True, "validation_refusal": False}
                ),
                json.dumps(
                    {"tool": "Bash", "denied": True, "validation_refusal": True}
                ),
                json.dumps(
                    {"tool": "Bash", "denied": True, "validation_refusal": True}
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    client._policy_path = policy_path
    assert client.policy_hook_refusals == 2
