"""Unit tests for the declarative plan lifecycle state machine in methodology."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from src.config._data_path import data_path
from src.config.methodology import (
    PlanDeadlineDef,
    PlanDeadlineKind,
    PlanLifecycleDef,
    PlanStateDef,
    PlanTransitionDef,
    add_missing_kernel_items,
    load_methodology,
    load_plan_lifecycle,
)
from src.tracing import verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

EXPECTED_STATES = {
    "analysis_applied",
    "coding",
    "deploy_to_test",
    "verify",
    "fix",
    "criteria_retarget",
    "reverify",
    "superseded",
    "tested",
    "released",
    "closed",
}


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False)


@verifies("COM-3005")
def test_kernel_declares_all_eleven_plan_lifecycle_states():
    """Kernel declares all 11 states with owner role, pending action, deadline and transitions."""
    lifecycle = load_plan_lifecycle()
    assert set(lifecycle.states_by_name) == EXPECTED_STATES
    assert lifecycle.initial_state == "analysis_applied"

    for name in EXPECTED_STATES:
        state = lifecycle.get_state(name)
        assert state is not None
        assert state.owner_role.strip()
        assert state.deadline is not None
        if name in {"superseded", "closed"}:
            assert state.terminal is True
            assert state.pending_action is None
            assert state.transitions == []
            assert state.deadline.kind == PlanDeadlineKind.NONE
        else:
            assert state.terminal is False
            assert state.pending_action and state.pending_action.strip()
            assert len(state.transitions) >= 1
            for tr in state.transitions:
                assert tr.to in EXPECTED_STATES
                assert tr.trigger_event.strip()


@verifies("COM-3005")
def test_load_methodology_merges_kernel_plan_lifecycle(tmp_path: Path):
    """A methodology omitting plan_lifecycle receives the kernel's table via add_missing_kernel_items."""
    path = tmp_path / "methodology.yaml"
    _write_yaml(
        path,
        {
            "name": "minimal",
            "version": "1.0",
            "aspects": [
                {
                    "name": "features",
                    "title": "Features",
                    "element_types": [{"name": "feature", "title": "Feature"}],
                }
            ],
        },
    )

    methodology = load_methodology(path)
    assert methodology.plan_lifecycle is not None
    assert set(methodology.plan_lifecycle.states_by_name) == EXPECTED_STATES
    assert load_plan_lifecycle(methodology).states_by_name.keys() == EXPECTED_STATES
    assert load_plan_lifecycle(tmp_path).states_by_name.keys() == EXPECTED_STATES
    # Second merge is a no-op.
    assert add_missing_kernel_items(methodology, path) == []


@verifies("COM-3005")
def test_plan_lifecycle_extensible_with_custom_steps(tmp_path: Path):
    """Extending the table with custom steps (hand-back judge, code review) loads cleanly."""
    path = tmp_path / "methodology.yaml"
    _write_yaml(
        path,
        {
            "name": "extended",
            "version": "1.0",
            "aspects": [
                {
                    "name": "features",
                    "title": "Features",
                    "element_types": [{"name": "feature", "title": "Feature"}],
                }
            ],
            "plan_lifecycle": {
                "states": [
                    {
                        "name": "coding",
                        "title": "Coding",
                        "owner_role": "developer",
                        "pending_action": "complete_coding_tasks",
                        "deadline": {"kind": "journal_max"},
                        "transitions": [
                            {"to": "code_review", "trigger_event": "task/done"},
                            {"to": "fix", "trigger_event": "task/failed"},
                            {"to": "superseded", "trigger_event": "plan/superseded"},
                            {"to": "closed", "trigger_event": "plan/terminal"},
                        ],
                    },
                    {
                        "name": "code_review",
                        "title": "Code review",
                        "owner_role": "developer",
                        "pending_action": "review_code_diff",
                        "deadline": {"kind": "fixed", "seconds": 1200},
                        "transitions": [
                            {
                                "to": "deploy_to_test",
                                "trigger_event": "review/approved",
                            },
                            {
                                "to": "hand_back_judge",
                                "trigger_event": "review/disputed",
                            },
                            {
                                "to": "fix",
                                "trigger_event": "review/changes_requested",
                            },
                        ],
                    },
                    {
                        "name": "hand_back_judge",
                        "title": "Hand-back judge",
                        "owner_role": "project_manager",
                        "pending_action": "judge_hand_back",
                        "deadline": {"kind": "fixed", "seconds": 600},
                        "transitions": [
                            {"to": "coding", "trigger_event": "judge/return_to_coder"},
                            {"to": "deploy_to_test", "trigger_event": "judge/accept"},
                        ],
                    },
                ]
            },
        },
    )

    lifecycle = load_plan_lifecycle(path)
    assert EXPECTED_STATES.issubset(set(lifecycle.states_by_name))
    assert "code_review" in lifecycle.states_by_name
    assert "hand_back_judge" in lifecycle.states_by_name
    assert lifecycle.allows_transition("coding", "code_review", "task/done")
    assert not lifecycle.allows_transition("coding", "deploy_to_test")
    assert lifecycle.allows_transition(
        "code_review", "hand_back_judge", "review/disputed"
    )
    assert lifecycle.allows_transition(
        "hand_back_judge", "deploy_to_test", "judge/accept"
    )
    assert lifecycle.get_state("code_review").deadline.seconds == 1200
    assert lifecycle.get_state("hand_back_judge").owner_role == "project_manager"


@verifies("COM-3005")
def test_plan_lifecycle_integrity_validation_errors(tmp_path: Path):
    """Invalid states, unknown transition targets, and malformed deadlines are rejected."""
    with pytest.raises(ValidationError, match="unknown state 'ghost'"):
        PlanLifecycleDef(
            initial_state="start",
            states=[
                PlanStateDef(
                    name="start",
                    owner_role="developer",
                    pending_action="do_work",
                    transitions=[PlanTransitionDef(to="ghost", trigger_event="go")],
                )
            ],
        )

    with pytest.raises(ValidationError, match="initial_state"):
        PlanLifecycleDef(
            initial_state="missing",
            states=[
                PlanStateDef(
                    name="closed",
                    owner_role="project_manager",
                    terminal=True,
                    deadline=PlanDeadlineDef(kind=PlanDeadlineKind.NONE),
                )
            ],
        )

    with pytest.raises(ValidationError, match="must not declare outgoing transitions"):
        PlanStateDef(
            name="closed",
            owner_role="project_manager",
            terminal=True,
            deadline=PlanDeadlineDef(kind=PlanDeadlineKind.NONE),
            transitions=[PlanTransitionDef(to="closed", trigger_event="loop")],
        )

    with pytest.raises(ValidationError, match="non-empty pending_action"):
        PlanStateDef(
            name="coding",
            owner_role="developer",
            pending_action=None,
            transitions=[PlanTransitionDef(to="closed", trigger_event="done")],
        )

    with pytest.raises(ValidationError, match="kind='fixed' must declare 'seconds'"):
        PlanDeadlineDef(kind=PlanDeadlineKind.FIXED, seconds=None)

    # Loading a YAML file with a transition to an undeclared state fails after kernel merge.
    bad_path = tmp_path / "methodology.yaml"
    _write_yaml(
        bad_path,
        {
            "name": "bad",
            "version": "1.0",
            "aspects": [],
            "plan_lifecycle": {
                "states": [
                    {
                        "name": "custom_step",
                        "owner_role": "developer",
                        "pending_action": "act",
                        "deadline": {"kind": "journal_max"},
                        "transitions": [
                            {"to": "nonexistent_state", "trigger_event": "ev"}
                        ],
                    }
                ]
            },
        },
    )
    with pytest.raises(ValueError, match="unknown state 'nonexistent_state'"):
        load_methodology(bad_path)


@verifies("COM-3005")
def test_waterfall_methodology_loads_plan_lifecycle():
    """Bundled waterfall methodology loads cleanly with all 11 plan lifecycle states."""
    waterfall = load_methodology(SAMPLE_METHODOLOGY_PATH)
    assert waterfall.plan_lifecycle is not None
    assert set(waterfall.plan_lifecycle.states_by_name) == EXPECTED_STATES
    assert waterfall.unknown_fields == ()
