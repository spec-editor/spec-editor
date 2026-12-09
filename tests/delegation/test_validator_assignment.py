"""COM-109's independence rule at the door a verifier is assigned through.

The metric is tested in ``test_role_space.py``; this file is about applying it
to a project — the roles read off ``agents.composed.yaml``, the refusal that
comes back with a code rather than only with a sentence, the journal line the
UI reads it from, and the assignment API on top of both.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.delegation.role_space import IndependenceCode, RoleSpaceConfig
from src.delegation.role_spec import (
    AttachedSkill,
    RoleLLM,
    RoleProvenance,
    RoleSpec,
)
from src.delegation.role_store import load_composed_roles, save_composed_roles
from src.delegation.role_switch import UnknownComposedRoleError
from src.delegation.validator_assignment import (
    VALIDATOR_ASSIGNED_KIND,
    VALIDATOR_BLOCKED_KIND,
    assign_task_validator,
    check_assignment,
)
from src.mcp.sse_journal import _small_payload
from src.mcp.system_tools import handle_system_command
from src.tracing import verifies

TASK = "check the heat balance calculation"

CONFIG = RoleSpaceConfig()

#: Two SOUL cores pointing in opposite directions — as far apart as the axis
#: goes, which is what a verifier needs when it runs the performer's model.
_CORES = {"coder": (1.0, 0.0), "reviewer": (-1.0, 0.0), "coder_twin": (1.0, 0.0)}


def _role(name: str, *skills: str, model: str = "opus") -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose=f"do the work of {name}",
        skills=tuple(AttachedSkill(name=skill, tools=()) for skill in skills),
        llm=RoleLLM(model=model),
        provenance=RoleProvenance(
            composed_by="project-manager",
            task=f"task of {name}",
            composed_at="2026-09-20T10:00:00Z",
        ),
    )


def _store(tmp_path: Path, *roles: RoleSpec) -> dict[str, RoleSpec]:
    save_composed_roles(tmp_path, roles)
    return load_composed_roles(tmp_path)


def _journal_lines(tmp_path: Path) -> list[dict]:
    from src.journal.reader import JournalReader

    return [
        event.model_dump(mode="json") for event in JournalReader(tmp_path).iter_events()
    ]


# ── the decision ───────────────────────────────────────────────────────


def test_an_independent_verifier_is_assigned(tmp_path: Path) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "review", model="sonnet"),
    )

    verdict = check_assignment(
        roles,
        performer="coder",
        validator="reviewer",
        config=CONFIG,
        soul_cores=_CORES,
    )

    assert verdict.independent
    assert verdict.violation is None
    assert verdict.code == ""


def test_a_verifier_under_the_threshold_is_blocked_with_its_code(
    tmp_path: Path,
) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("coder_twin", "python", "ruff", model="opus"),
    )

    verdict = check_assignment(
        roles,
        performer="coder",
        validator="coder_twin",
        config=CONFIG,
        soul_cores=_CORES,
    )

    violation = verdict.violation
    assert not verdict.independent
    assert violation is not None
    assert violation.code is IndependenceCode.VALIDATOR_TOO_CLOSE
    assert violation.threshold == CONFIG.independence_threshold
    assert violation.measured == verdict.distance.total
    # The axes that would have to move: the two roles share both deciding ones.
    assert violation.axes == ("soul", "model")


def test_skills_alone_are_refused_on_the_axis_rule(tmp_path: Path) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", "pytest", model="opus"),
        _role("other", "docker", "terraform", model="opus"),
    )
    skills_only = RoleSpaceConfig(soul_weight=0.0, model_weight=0.0, skill_weight=1.0)

    verdict = check_assignment(
        roles,
        performer="coder",
        validator="other",
        config=skills_only,
        # One SOUL core, shared: the roles differ on skills and nothing else.
        soul_cores={"coder": (1.0, 0.0), "other": (1.0, 0.0)},
    )

    violation = verdict.violation
    assert verdict.distance.total == 1.0
    assert violation is not None
    assert violation.code is IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL
    assert violation.axes == ("soul", "model")


def test_another_model_alone_is_enough_to_be_assigned(tmp_path: Path) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("second_eyes", "python", model="sonnet"),
    )
    # One axis apart is a third of the space, so the bound has to sit under it
    # for the axis rule — not the distance — to be what decides.
    config = RoleSpaceConfig(independence_threshold=0.3)

    verdict = check_assignment(
        roles,
        performer="coder",
        validator="second_eyes",
        config=config,
        # The same SOUL core on both sides: only the model differs.
        soul_cores={"coder": (1.0, 0.0), "second_eyes": (1.0, 0.0)},
    )

    assert verdict.independent
    assert verdict.violation is None
    assert verdict.distance.differing_axes == ("model",)


def test_another_soul_core_alone_is_enough_to_be_assigned(tmp_path: Path) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "python", model="opus"),
    )
    config = RoleSpaceConfig(independence_threshold=0.3)

    verdict = check_assignment(
        roles,
        performer="coder",
        validator="reviewer",
        config=config,
        # The same model on both sides: only the SOUL core differs.
        soul_cores={"coder": (1.0, 0.0), "reviewer": (-1.0, 0.0)},
    )

    assert verdict.independent
    assert verdict.violation is None
    assert verdict.distance.differing_axes == ("soul",)


def test_a_role_may_never_verify_itself(tmp_path: Path) -> None:
    roles = _store(tmp_path, _role("coder", "python", model="opus"))

    verdict = check_assignment(
        roles, performer="coder", validator="coder", config=CONFIG, soul_cores=_CORES
    )

    assert not verdict.independent
    assert verdict.distance.total == 0.0


def test_a_role_the_project_does_not_hold_is_refused_by_name(
    tmp_path: Path,
) -> None:
    roles = _store(tmp_path, _role("coder", "python", model="opus"))

    with pytest.raises(UnknownComposedRoleError, match="validator"):
        check_assignment(roles, performer="coder", validator="ghost", config=CONFIG)


def test_a_merged_validator_is_measured_at_the_point_it_became(
    tmp_path: Path,
) -> None:
    roles = _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "review", model="sonnet"),
        _role("old_reviewer", "review", model="sonnet"),
    )
    merged = {
        **roles,
        "old_reviewer": roles["old_reviewer"].model_copy(
            update={"merged_into": "reviewer"}
        ),
    }

    verdict = check_assignment(
        merged,
        performer="coder",
        validator="old_reviewer",
        config=CONFIG,
        soul_cores=_CORES,
    )

    assert verdict.validator == "reviewer"
    assert verdict.independent


# ── the operation: thresholds off the project, and the journal ─────────


def test_the_assignment_reads_the_projects_own_thresholds(tmp_path: Path) -> None:
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "review", model="sonnet"),
    )
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump({"delegation": {"role_space": {"independence_threshold": 1.0}}}),
        encoding="utf-8",
    )

    assignment = assign_task_validator(
        tmp_path, TASK, performer="coder", validator="reviewer"
    )

    # Independent under the default 0.5, refused under the project's own 1.0.
    assert not assignment.assigned
    assert assignment.code == IndependenceCode.VALIDATOR_TOO_CLOSE.value


def test_a_blocked_assignment_is_journalled_with_the_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "1")
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("coder_twin", "python", "ruff", model="opus"),
    )

    assignment = assign_task_validator(
        tmp_path,
        TASK,
        performer="coder",
        validator="coder_twin",
        soul_cores=_CORES,
    )

    assert not assignment.assigned
    blocked = [
        line
        for line in _journal_lines(tmp_path)
        if line["kind"] == VALIDATOR_BLOCKED_KIND
    ]
    assert len(blocked) == 1
    payload = blocked[0]["payload"]
    assert payload["code"] == IndependenceCode.VALIDATOR_TOO_CLOSE.value
    assert payload["performer"] == "coder"
    assert payload["validator"] == "coder_twin"
    assert payload["axes"] == "soul, model"
    assert payload["threshold"] == 0.5
    assert payload["assigned"] is False
    # The whole cause reaches the UI; nested writer metadata is omitted by SSE.
    assert _small_payload(payload) == {
        k: v for k, v in payload.items() if k not in ("writer_id", "copy")
    }


def test_a_shared_soul_and_model_is_journalled_with_its_own_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "1")
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("auditor", "docker", model="opus"),
    )

    assignment = assign_task_validator(
        tmp_path,
        TASK,
        performer="coder",
        validator="auditor",
        config=RoleSpaceConfig(independence_threshold=0.3),
        soul_cores={"coder": (1.0, 0.0), "auditor": (1.0, 0.0)},
    )

    assert not assignment.assigned
    # Far enough by the weighted distance: it is the axis rule that refused.
    assert assignment.verdict.distance.total >= 0.3
    assert assignment.code == IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL.value
    blocked = [
        line
        for line in _journal_lines(tmp_path)
        if line["kind"] == VALIDATOR_BLOCKED_KIND
    ]
    assert len(blocked) == 1
    payload = blocked[0]["payload"]
    assert payload["code"] == IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL.value
    assert payload["axes"] == "soul, model"
    assert payload["threshold"] == 0.3
    assert payload["distance"] == assignment.verdict.distance.total
    assert _small_payload(payload) == {
        k: v for k, v in payload.items() if k not in ("writer_id", "copy")
    }


def test_a_granted_assignment_is_journalled_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "1")
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "review", model="sonnet"),
    )

    assignment = assign_task_validator(
        tmp_path, TASK, performer="coder", validator="reviewer", soul_cores=_CORES
    )

    assert assignment.assigned
    kinds = [line["kind"] for line in _journal_lines(tmp_path)]
    assert VALIDATOR_ASSIGNED_KIND in kinds
    assert VALIDATOR_BLOCKED_KIND not in kinds


def test_a_task_without_a_statement_is_not_an_assignment(tmp_path: Path) -> None:
    _store(tmp_path, _role("coder", "python", model="opus"))

    with pytest.raises(ValueError, match="task"):
        assign_task_validator(tmp_path, "   ", performer="coder", validator="coder")


# ── the assignment API ─────────────────────────────────────────────────


def test_the_api_answers_a_block_with_the_machine_readable_cause(
    tmp_path: Path,
) -> None:
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("coder_twin", "python", "ruff", model="opus"),
    )

    answer = handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
            "validator": "coder_twin",
        }
    )

    assert answer["status"] == "error"
    assert answer["assigned"] is False
    assert answer["code"] == IndependenceCode.VALIDATOR_TOO_CLOSE.value
    assert answer["violated_axes"] == ["soul", "model"]
    assert answer["threshold"] == 0.5
    assert answer["distance"] < 0.5
    assert "independence threshold" in answer["message"]


def test_the_api_assigns_an_independent_verifier(tmp_path: Path) -> None:
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("reviewer", "review", model="sonnet"),
    )

    answer = handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
            "validator": "reviewer",
        }
    )

    assert answer["status"] == "ok"
    assert answer["assigned"] is True
    assert "model" in answer["differing_axes"]


def test_the_api_answers_a_shared_axis_block_with_its_own_code(
    tmp_path: Path,
) -> None:
    _store(
        tmp_path,
        _role("coder", "python", model="opus"),
        _role("auditor", "docker", model="opus"),
    )
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump({"delegation": {"role_space": {"independence_threshold": 0.3}}}),
        encoding="utf-8",
    )

    answer = handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
            "validator": "auditor",
        }
    )

    assert answer["status"] == "error"
    assert answer["assigned"] is False
    assert answer["code"] == IndependenceCode.VALIDATOR_SHARES_SOUL_AND_MODEL.value
    assert answer["violated_axes"] == ["soul", "model"]
    assert answer["threshold"] == 0.3
    # Not a distance refusal: the roles are far enough and still dependent.
    assert answer["distance"] >= 0.3
    assert "skills alone" in answer["message"]


def _assign_through_api(tmp_path: Path, validator: str) -> dict:
    return handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
            "validator": validator,
        }
    )


@verifies("COM-109")
def test_the_api_tells_another_soul_from_the_performers_by_identity(
    tmp_path: Path,
) -> None:
    """COM-109 AC-3 through the API, which holds no SOUL embeddings."""
    _store(
        tmp_path,
        _role("coder", "python", model="opus").model_copy(
            update={"identity": "a careful builder"}
        ),
        _role("same_soul", "review", model="opus").model_copy(
            update={"identity": "a careful  builder"}
        ),
        _role("other_soul", "review", model="opus").model_copy(
            update={"identity": "a sceptical auditor"}
        ),
        _role("other_model", "review", model="sonnet").model_copy(
            update={"identity": "a careful builder"}
        ),
    )

    blocked = _assign_through_api(tmp_path, "same_soul")
    assert blocked["status"] == "error"
    assert blocked["assigned"] is False
    assert blocked["code"] == IndependenceCode.VALIDATOR_TOO_CLOSE.value
    assert blocked["violated_axes"] == ["soul", "model"]
    assert "same_soul" in blocked["reason"] and "coder" in blocked["reason"]

    for validator, axis in (("other_soul", "soul"), ("other_model", "model")):
        answer = _assign_through_api(tmp_path, validator)
        assert answer["status"] == "ok", answer
        assert answer["assigned"] is True
        assert axis in answer["differing_axes"]


def test_the_api_names_a_role_the_project_does_not_hold(tmp_path: Path) -> None:
    _store(tmp_path, _role("coder", "python", model="opus"))

    answer = handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
            "validator": "ghost",
        }
    )

    assert answer["status"] == "error"
    assert answer["code"] == "unknown_role"


def test_the_api_requires_both_roles(tmp_path: Path) -> None:
    answer = handle_system_command(
        {
            "command": "assign_task_validator",
            "project_path": str(tmp_path),
            "task": TASK,
            "performer": "coder",
        }
    )

    assert answer["status"] == "error"
    assert "validator" in answer["message"]
