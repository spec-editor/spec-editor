"""TaskRecord field groups, the unique key and the idempotent store (ENT-009)."""

from __future__ import annotations

import json

from src.task_data.task_record import (
    Arm,
    CodingMode,
    Neighbour,
    Outcome,
    SkillSource,
    TaskClass,
    TaskRecord,
    TaskRecordStore,
    VerifyResult,
    content_hash,
    migrate_attempt_history,
)


def _record(**overrides) -> TaskRecord:
    fields = {
        "task_id": "T-1",
        "plan_id": "P-1",
        "element_ids": ["COM-090"],
        "role": "coder",
        "attempt": 1,
    }
    fields.update(overrides)
    return TaskRecord(**fields)


def test_all_seven_field_groups_are_present():
    record = TaskRecord(
        task_id="T-1",
        plan_id="P-1",
        element_ids=["COM-090", "COM-091"],
        role="coder",
        **{
            "class": TaskClass(
                size="m",
                novelty="new",
                risk="low",
                modules=["delivery"],
                aspect="modules",
                element_type="component",
                domain="backend",
                n_ac=2,
                ac_kinds=["judge"],
            )
        },
        arm=Arm(
            provider="claude-code",
            model="sonnet",
            effort="medium",
            skills=["python"],
            soul_version="v3",
            brief_version="v1",
        ),
        attempt=1,
        outcome=Outcome.PARTIAL,
        stop_reason="stopped_stall",
        attribution="model_capability",
        cost_usd=1.25,
        turns=30,
        tool_calls=44,
        edits=7,
        files_changed=[content_hash("print(1)\n")],
        subagents=2,
        verify=VerifyResult(verdict="fail", failed_ac=["AC-1"]),
        rework_cost_usd=0.4,
        neighbours=[Neighbour(task_id="T-0", attempt=1, outcome=Outcome.SUCCESS)],
    )

    dumped = record.model_dump(by_alias=True)
    assert dumped["task_id"] == "T-1"
    assert dumped["class"]["size"] == "m"
    assert dumped["arm"]["soul_version"] == "v3"
    assert dumped["stop_reason"] == "stopped_stall"
    assert dumped["files_changed"] == [content_hash("print(1)\n")]
    assert dumped["verify"]["failed_ac"] == ["AC-1"]
    assert dumped["neighbours"][0]["task_id"] == "T-0"
    assert record.key == ("T-1", 1)


def test_missing_metrics_are_null_and_distinguishable_from_zero():
    unmeasured = _record()
    measured = _record(
        cost_usd=0.0, turns=0, tool_calls=0, edits=0, files_changed=[], subagents=0
    )

    for field in (
        "cost_usd",
        "turns",
        "tool_calls",
        "edits",
        "files_changed",
        "subagents",
    ):
        assert getattr(unmeasured, field) is None, field
        assert getattr(measured, field) is not None, field

    assert unmeasured.cost_usd != measured.cost_usd
    assert unmeasured.rework_cost_usd is None
    assert unmeasured.task_class.n_ac is None


def test_coding_mode_is_null_until_measured_and_distinguishable_from_a_value():
    unmeasured = _record()
    assert unmeasured.coding_mode is None
    assert unmeasured.model_dump(by_alias=True)["coding_mode"] is None

    shared = _record(coding_mode=CodingMode.SHARED_SESSION)
    fresh = _record(coding_mode=CodingMode.FRESH_SESSION)
    assert shared.coding_mode == CodingMode.SHARED_SESSION
    assert fresh.coding_mode == CodingMode.FRESH_SESSION
    assert shared.coding_mode != fresh.coding_mode


def test_coding_mode_round_trips_through_json():
    record = _record(coding_mode=CodingMode.SHARED_SESSION)
    dumped = json.loads(json.dumps(record.model_dump(by_alias=True, mode="json")))
    assert dumped["coding_mode"] == "shared_session"

    restored = TaskRecord.model_validate(dumped)
    assert restored.coding_mode == CodingMode.SHARED_SESSION

    dumped_none = json.loads(
        json.dumps(_record().model_dump(by_alias=True, mode="json"))
    )
    assert dumped_none["coding_mode"] is None
    assert TaskRecord.model_validate(dumped_none).coding_mode is None


def test_files_changed_is_keyed_by_content_not_path():
    same_content_two_paths = [content_hash("body\n"), content_hash("body\n")]
    assert len(set(same_content_two_paths)) == 1
    assert content_hash("body\n") != content_hash("other\n")
    assert content_hash("body\n") == content_hash(b"body\n")


def test_upsert_is_idempotent_on_task_id_and_attempt():
    store = TaskRecordStore()
    store.upsert(_record(cost_usd=1.0))
    store.upsert(_record(cost_usd=1.0))

    assert len(store) == 1
    assert store.get("T-1", 1).cost_usd == 1.0

    store.upsert(_record(attempt=2))
    assert len(store) == 2
    assert [r.attempt for r in store.for_task("T-1")] == [1, 2]


def test_later_events_fill_in_metrics_without_duplicating_the_row():
    store = TaskRecordStore()
    store.upsert(_record(goal="add the classifier"))
    store.upsert(_record(cost_usd=2.5, turns=18))
    store.upsert(
        _record(verify=VerifyResult(verdict="confirmed"), outcome=Outcome.SUCCESS)
    )

    merged = store.get("T-1", 1)
    assert len(store) == 1
    assert merged.goal == "add the classifier"
    assert merged.cost_usd == 2.5
    assert merged.turns == 18
    assert merged.outcome is Outcome.SUCCESS
    assert merged.verify.verdict == "confirmed"


def test_class_arm_and_neighbours_are_frozen_at_attempt_start():
    store = TaskRecordStore()
    store.upsert(
        _record(
            **{
                "class": TaskClass(
                    size="s", novelty="known", risk="low", domain="backend"
                )
            },
            arm=Arm(provider="claude-code", model="sonnet"),
            neighbours=[Neighbour(task_id="T-0", attempt=1)],
        )
    )
    store.upsert(
        _record(
            **{
                "class": TaskClass(
                    size="xl", novelty="new", risk="high", domain="frontend"
                )
            },
            arm=Arm(provider="litellm", model="opus"),
            neighbours=[Neighbour(task_id="T-9", attempt=3)],
            cost_usd=3.0,
        )
    )

    stored = store.get("T-1", 1)
    assert stored.task_class.size == "s"
    assert stored.arm.model == "sonnet"
    assert [n.task_id for n in stored.neighbours] == ["T-0"]
    assert stored.cost_usd == 3.0


def test_store_round_trips_through_its_jsonl_file(tmp_path):
    path = tmp_path / "delivery_state" / "task_records.jsonl"
    store = TaskRecordStore(path)
    store.upsert(_record(attempt=2, cost_usd=1.0))
    store.upsert(_record(attempt=1))

    reloaded = TaskRecordStore(path)
    assert [r.key for r in reloaded.records()] == [("T-1", 1), ("T-1", 2)]
    assert reloaded.get("T-1", 1).cost_usd is None
    assert reloaded.get("T-1", 2).cost_usd == 1.0

    first_dump = path.read_text(encoding="utf-8")
    reloaded.upsert(_record(attempt=1))
    assert path.read_text(encoding="utf-8") == first_dump


def test_the_trial_run_of_a_picked_skill_is_a_record_like_any_other():
    """COM-111: an attempt number of its own, plus where the skill came from."""

    record = _record(attempt=3, skill_source=SkillSource.GENERATED, trial_run=True)

    dumped = record.model_dump(by_alias=True, mode="json")
    assert dumped["attempt"] == 3
    assert dumped["skill_source"] == "generated"
    assert dumped["trial_run"] is True
    assert record.key == ("T-1", 3)


def test_the_skill_of_an_attempt_is_frozen_at_its_start():
    store = TaskRecordStore()
    store.upsert(_record(skill_source=SkillSource.CATALOG, trial_run=True))
    store.upsert(
        _record(skill_source=SkillSource.GENERATED, trial_run=False, cost_usd=2.0)
    )

    stored = store.get("T-1", 1)
    assert stored.skill_source is SkillSource.CATALOG
    assert stored.trial_run is True
    assert stored.cost_usd == 2.0


def test_a_history_written_before_the_skill_fields_loads_and_migrates(tmp_path):
    path = tmp_path / "task_records.jsonl"
    path.write_text(
        json.dumps(
            {
                "task_id": "T-1",
                "plan_id": "P-1",
                "element_ids": [],
                "role": "coder",
                "attempt": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    # It already reads: the row is an attempt that picked no skill.
    old = TaskRecordStore(path).get("T-1", 1)
    assert old.skill_source is None and old.trial_run is False

    assert migrate_attempt_history(path) == (("T-1", 1),)
    migrated = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    assert migrated["skill_source"] is None
    assert migrated["trial_run"] is False

    # Idempotent, and an absent file is not created.
    assert migrate_attempt_history(path) == ()
    assert migrate_attempt_history(tmp_path / "none.jsonl") == ()
