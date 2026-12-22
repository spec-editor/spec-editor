"""Determinism and unknown handling of the pre-start class key (COM-090)."""

from __future__ import annotations

from src.task_data.task_class import (
    class_key,
    classify,
    is_complete,
    unknown_facets,
)
from src.task_data.task_record import UNKNOWN, FacetSource, TaskClass

PLAN_TASK = {
    "aspect": "modules",
    "element_type": "component",
    "domain": "Backend",
    "acceptance": [{"kind": "judge"}, {"kind": "deterministic"}],
}
ESTIMATE = {"size": "M", "novelty": "new", "risk": "low"}
FINGERPRINT = {"modules": ["delivery", "attribution", "delivery"]}


def test_key_is_byte_identical_regardless_of_field_order_or_call_time():
    first = classify(
        role="coder",
        plan_task=dict(reversed(list(PLAN_TASK.items()))),
        analyst_estimate=dict(reversed(list(ESTIMATE.items()))),
        fingerprint={"modules": ["attribution", "delivery"]},
    )
    second = classify(
        role="coder",
        plan_task=PLAN_TASK,
        analyst_estimate=ESTIMATE,
        fingerprint=FINGERPRINT,
    )

    assert class_key("coder", first) == class_key("coder", second)
    assert first.modules == second.modules == ["attribution", "delivery"]
    assert class_key("coder", second) == class_key("coder", second)


def test_key_normalises_case_and_whitespace():
    loud = TaskClass(size="  M ", novelty="NEW", risk="Low", domain="Backend")
    quiet = TaskClass(size="m", novelty="new", risk="low", domain="backend")

    assert class_key("Coder", loud) == class_key("coder", quiet)
    assert class_key("coder", quiet) == (
        "role=coder|size=m|novelty=new|risk=low|domain=backend"
    )


def test_facets_resolved_from_the_estimate_are_tagged_deterministic():
    task_class = classify(
        role="coder",
        plan_task=PLAN_TASK,
        analyst_estimate=ESTIMATE,
        fingerprint=FINGERPRINT,
    )

    assert task_class.facet_sources == {
        "size": FacetSource.DETERMINISTIC,
        "novelty": FacetSource.DETERMINISTIC,
        "risk": FacetSource.DETERMINISTIC,
        "domain": FacetSource.DETERMINISTIC,
    }
    assert task_class.n_ac == 2
    assert task_class.ac_kinds == ["deterministic", "judge"]
    assert is_complete("coder", task_class)


def test_missing_facets_stay_unknown_and_do_not_block_the_start():
    task_class = classify(role="coder", plan_task={"aspect": "modules"})

    assert unknown_facets("coder", task_class) == ("size", "novelty", "risk", "domain")
    assert not is_complete("coder", task_class)
    assert class_key("coder", task_class) == (
        f"role=coder|size={UNKNOWN}|novelty={UNKNOWN}|risk={UNKNOWN}|domain={UNKNOWN}"
    )
    assert task_class.facet_sources == {}
    # Nothing raises, and the key is still usable as a statistics key.
    assert task_class.n_ac is None


def test_partially_known_facets_give_a_partially_known_key():
    task_class = classify(role="tester", analyst_estimate={"size": "l", "risk": "high"})

    assert unknown_facets("tester", task_class) == ("novelty", "domain")
    assert class_key("tester", task_class) == (
        f"role=tester|size=l|novelty={UNKNOWN}|risk=high|domain={UNKNOWN}"
    )


def test_acceptance_count_is_null_when_the_plan_says_nothing():
    silent = classify(role="coder", plan_task={})
    explicit_zero = classify(role="coder", plan_task={"acceptance": []})

    assert silent.n_ac is None
    assert explicit_zero.n_ac == 0
