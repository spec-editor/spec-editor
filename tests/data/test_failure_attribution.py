from data.contrastive_reflection import FailureAttribution
from data.failure_attribution import attribute_record, classify_failure
from data.task_record import Outcome, TaskRecord


def _rec(outcome: Outcome = Outcome.FAILED, **fields: object) -> TaskRecord:
    return TaskRecord(
        task_id="T1", plan_id="P1", role="coder", attempt=1, outcome=outcome, **fields
    )


def test_skill_feedback_is_skill():
    assert classify_failure(_rec(), ["user: the skill ignored lint"]) is (
        FailureAttribution.SKILL
    )


def test_prompt_feedback_is_prompt():
    assert classify_failure(_rec(), ["judge: the brief was ambiguous"]) is (
        FailureAttribution.PROMPT
    )


def test_no_or_mixed_evidence_is_unknown():
    assert classify_failure(_rec()) is FailureAttribution.UNKNOWN
    assert classify_failure(_rec(), ["skill and brief both"]) is (
        FailureAttribution.UNKNOWN
    )
    assert classify_failure(_rec(Outcome.SUCCESS), ["skill"]) is (
        FailureAttribution.UNKNOWN
    )


def test_attribute_record_writes_field():
    record = _rec()
    attribute_record(record, ["skill missed"])
    assert record.attribution == "skill"
