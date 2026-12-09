"""COM-109's deduplication: two roles closer than the threshold become one.

The metric half of the requirement is tested in ``test_role_space.py``; this
file is about what acting on it does to the registry — the union of the skills,
the tombstone left where the merged record was, the references that move with
it, and the two properties the requirement names outright: the operation is
idempotent, and it is atomic (a journal line that cannot be written leaves
``agents.composed.yaml`` exactly as it was).
"""

from __future__ import annotations

import pytest
import yaml

from src.delegation.composed_journal import (
    ComposedAction,
    ComposedJournalError,
    entries_for_role,
    read_journal,
)
from src.delegation.role_merge import (
    choose_target,
    deduplicate_role,
    merge_group,
    merge_records,
    plan_merge,
)
from src.delegation.role_space import RoleSpaceConfig
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    RoleDelegation,
    RoleMemory,
    RoleProvenance,
    RoleSpec,
)
from src.delegation.role_store import (
    composed_roles_path,
    find_role_for_task,
    live_roles,
    load_composed_roles,
    redirect_stored_references,
    resolve_role_name,
    save_composed_roles,
    selectable_roles,
)
from src.delegation.role_switch import UnknownComposedRoleError

CONFIG = RoleSpaceConfig()


def _role(
    name: str,
    *,
    skills: tuple[AttachedSkill, ...],
    composed_at: str,
    task: str = "",
    **fields: object,
) -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose=f"do the work of {name}",
        skills=skills,
        provenance=RoleProvenance(
            composed_by="project-manager",
            task=task or f"task of {name}",
            composed_at=composed_at,
        ),
        **fields,
    )


def _physics(name: str, composed_at: str, **fields: object) -> RoleSpec:
    return _role(
        name,
        skills=(
            AttachedSkill(name="physics", tools=("Solver",)),
            AttachedSkill(name="maths", tools=("Calculator",)),
        ),
        composed_at=composed_at,
        **fields,
    )


def _store(tmp_path, *roles: RoleSpec) -> dict[str, RoleSpec]:
    save_composed_roles(tmp_path, roles)
    return load_composed_roles(tmp_path)


# ── the group: which roles are one point ───────────────────────────────


def test_two_roles_at_the_same_point_are_one_group() -> None:
    roles = {
        "modeller": _physics("modeller", "2026-09-20T10:00:00Z"),
        "simulator": _physics("simulator", "2026-09-21T10:00:00Z"),
    }

    assert merge_group(roles, "simulator", config=CONFIG) == ("modeller", "simulator")


def test_a_role_beyond_the_threshold_is_a_group_of_one() -> None:
    roles = {
        "modeller": _physics("modeller", "2026-09-20T10:00:00Z"),
        "writer": _role(
            "writer",
            skills=(AttachedSkill(name="prose", tools=("Editor",)),),
            composed_at="2026-09-21T10:00:00Z",
        ),
    }

    assert merge_group(roles, "writer", config=CONFIG) == ("writer",)
    assert plan_merge(roles, "writer", config=CONFIG) is None


def test_a_role_the_owner_switched_off_is_no_part_of_the_group() -> None:
    """WID-042 over COM-109: the owner's switch is not merged around.

    The space deduplication keeps sparse is the space work is selected from, so
    a role taken out of it neither absorbs an active role — the work would go
    to a role the owner stopped — nor is absorbed by one.
    """
    roles = {
        "modeller": _physics("modeller", "2026-09-20T10:00:00Z", owner_enabled=False),
        "simulator": _physics("simulator", "2026-09-21T10:00:00Z"),
    }

    assert merge_group(roles, "simulator", config=CONFIG) == ("simulator",)
    assert merge_group(roles, "modeller", config=CONFIG) == ("modeller",)
    assert plan_merge(roles, "simulator", config=CONFIG) is None


def test_the_oldest_record_survives_the_merge() -> None:
    roles = {
        "simulator": _physics("simulator", "2026-09-21T10:00:00Z"),
        "modeller": _physics("modeller", "2026-09-20T10:00:00Z"),
    }

    plan = plan_merge(roles, "simulator", config=CONFIG)

    assert plan is not None
    assert choose_target(roles, plan.names) == "modeller"
    assert plan.target == "modeller"
    assert plan.duplicates == ("simulator",)
    assert plan.distances == {"simulator": 0.0}


# ── the union ──────────────────────────────────────────────────────────


def test_the_merged_role_holds_the_union_of_the_skills() -> None:
    target = _physics("modeller", "2026-09-20T10:00:00Z")
    other = _role(
        "simulator",
        skills=(
            AttachedSkill(name="physics", tools=("Grapher",)),
            AttachedSkill(name="plots", tools=("Plotter",)),
        ),
        composed_at="2026-09-21T10:00:00Z",
        prohibitions=("Shell",),
        memory=RoleMemory(customer="write", episodic=False),
        delegation=RoleDelegation(may_delegate_to=("writer",), max_depth=3),
    )

    merged = merge_records(target, [other])

    assert merged.skill_names == ("physics", "maths", "plots")
    assert merged.granted_tools == ("Solver", "Grapher", "Calculator", "Plotter")
    assert merged.prohibitions == ("Shell",)
    assert merged.memory.customer == "write"
    assert merged.delegation.may_delegate_to == ("writer",)
    assert merged.delegation.max_depth == 3
    # the point moved, so the stored vector is dropped rather than carried
    assert merged.vector.is_empty
    # what the role is stays the surviving record's own
    assert merged.name == "modeller"
    assert merged.purpose == target.purpose
    assert merged.provenance == target.provenance


def test_merging_with_nothing_gives_the_role_back() -> None:
    target = _physics("modeller", "2026-09-20T10:00:00Z")

    assert merge_records(target, []) is target


# ── the command: records, tombstones, references ───────────────────────


def test_the_duplicate_is_merged_and_tombstoned(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _role(
            "simulator",
            skills=(
                AttachedSkill(name="physics", tools=("Solver",)),
                AttachedSkill(name="maths", tools=("Calculator",)),
                AttachedSkill(name="plots", tools=("Plotter",)),
            ),
            composed_at="2026-09-21T10:00:00Z",
        ),
    )

    result = deduplicate_role(tmp_path, "simulator", config=CONFIG)

    assert result.performed is True
    assert result.target == "modeller"
    assert result.merged == ("simulator",)
    assert result.skills == ("physics", "maths", "plots")

    stored = load_composed_roles(tmp_path)
    assert stored["modeller"].skill_names == ("physics", "maths", "plots")
    assert stored["modeller"].merged_into == ""
    # nothing is deleted: the collapsed record stays, pointing at the survivor
    assert stored["simulator"].merged_into == "modeller"
    assert stored["simulator"].skill_names == ("physics", "maths", "plots")
    assert set(live_roles(stored)) == {"modeller"}


def test_a_merged_role_takes_no_more_work(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z", task="Model a pendulum"),
    )

    deduplicate_role(tmp_path, "simulator", config=CONFIG)

    stored = load_composed_roles(tmp_path)
    assert stored["simulator"].selectable is False
    assert stored["simulator"].merged is True
    assert set(selectable_roles(stored)) == {"modeller"}
    # the task the merged role was composed for now goes to the survivor
    reused = find_role_for_task(stored, "Model a pendulum")
    assert reused is not None and reused.name == "modeller"


def test_every_stored_reference_moves_to_the_surviving_role(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
        _role(
            "planner",
            skills=(AttachedSkill(name="planning", tools=("Board",)),),
            composed_at="2026-09-19T10:00:00Z",
            delegation=RoleDelegation(may_delegate_to=("simulator",)),
        ),
    )
    path = composed_roles_path(tmp_path)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["agents"] = {"simulator-1": {"role": "simulator", "role_ref": "simulator"}}
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")

    result = deduplicate_role(tmp_path, "simulator", config=CONFIG)

    assert result.redirects == {"simulator": "modeller"}
    assert result.redirected_roles == ("planner",)
    stored = load_composed_roles(tmp_path)
    assert stored["planner"].delegation.may_delegate_to == ("modeller",)
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert written["agents"]["simulator-1"] == {
        "role": "modeller",
        "role_ref": "modeller",
    }


def test_a_reference_to_a_merged_role_resolves_to_the_survivor(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )

    deduplicate_role(tmp_path, "simulator", config=CONFIG)

    stored = load_composed_roles(tmp_path)
    # the history nobody rewrites — a task assignment, a delegation, a memory
    # key — is read back through the resolver
    assert resolve_role_name(stored, "simulator") == "modeller"
    assert resolve_role_name(stored, "Simulator") == "modeller"
    assert resolve_role_name(stored, "modeller") == "modeller"
    assert resolve_role_name(stored, "nobody") == "nobody"


def test_a_role_would_not_be_left_delegating_to_itself() -> None:
    document = {
        "roles": {
            "modeller": {"delegation": {"may_delegate_to": ["simulator", "writer"]}},
        },
        "agents": {"simulator-1": {"role": "simulator"}},
    }

    changed = redirect_stored_references(document, {"simulator": "modeller"})

    assert document["roles"]["modeller"]["delegation"]["may_delegate_to"] == ["writer"]
    assert document["agents"]["simulator-1"]["role"] == "modeller"
    assert changed == (
        "roles.modeller.delegation.may_delegate_to",
        "agents.simulator-1.role",
    )


# ── idempotency and atomicity ──────────────────────────────────────────


def test_a_role_with_nothing_near_it_writes_nothing(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _role(
            "writer",
            skills=(AttachedSkill(name="prose", tools=("Editor",)),),
            composed_at="2026-09-21T10:00:00Z",
        ),
    )
    path = composed_roles_path(tmp_path)
    before = path.read_bytes()

    result = deduplicate_role(tmp_path, "writer", config=CONFIG)

    assert result.performed is False
    assert result.target == "writer"
    assert result.merged == ()
    assert "nothing was merged" in result.reason
    assert path.read_bytes() == before
    assert read_journal(tmp_path) == ()


def test_merging_twice_changes_nothing_the_second_time(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )
    deduplicate_role(tmp_path, "simulator", config=CONFIG)
    path = composed_roles_path(tmp_path)
    after_first = path.read_bytes()
    journalled = len(read_journal(tmp_path))

    again = deduplicate_role(tmp_path, "simulator", config=CONFIG)

    assert again.performed is False
    # the name resolves to the point it became part of rather than raising
    assert again.target == "modeller"
    assert path.read_bytes() == after_first
    assert len(read_journal(tmp_path)) == journalled


def test_a_journal_line_that_cannot_be_written_leaves_the_file_alone(
    tmp_path, monkeypatch
) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )
    path = composed_roles_path(tmp_path)
    before = path.read_bytes()

    def _refuse(*args, **kwargs):
        raise ComposedJournalError("the journal is unwritable")

    monkeypatch.setattr("src.delegation.role_merge.append_entry", _refuse)

    with pytest.raises(ComposedJournalError):
        deduplicate_role(tmp_path, "simulator", config=CONFIG)

    assert path.read_bytes() == before
    stored = load_composed_roles(tmp_path)
    assert stored["simulator"].merged_into == ""
    assert stored["modeller"].skill_names == ("physics", "maths")


def test_an_unknown_role_is_refused_without_writing(tmp_path) -> None:
    _store(tmp_path, _physics("modeller", "2026-09-20T10:00:00Z"))
    before = composed_roles_path(tmp_path).read_bytes()

    with pytest.raises(UnknownComposedRoleError):
        deduplicate_role(tmp_path, "nobody", config=CONFIG)

    assert composed_roles_path(tmp_path).read_bytes() == before


# ── the record of the decision ─────────────────────────────────────────


def test_the_merge_is_journalled_on_both_sides(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )

    deduplicate_role(tmp_path, "simulator", config=CONFIG)

    entries = read_journal(tmp_path)
    merged = entries_for_role(entries, "simulator", actions=[ComposedAction.MERGED])
    assert len(merged) == 1
    assert "'modeller'" in merged[0].justification
    assert "merge threshold" in merged[0].justification
    assert merged[0].author is not None

    updated = entries_for_role(entries, "modeller", actions=[ComposedAction.UPDATED])
    assert len(updated) == 1
    assert "absorbed 'simulator'" in updated[0].justification
    assert updated[0].skills == ("physics", "maths")


def test_the_merge_is_logged(tmp_path, caplog) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )

    with caplog.at_level("INFO", logger="src.delegation.role_merge"):
        deduplicate_role(tmp_path, "simulator", config=CONFIG)

    assert "merged 'simulator' into 'modeller'" in caplog.text


# ── the author of the write ────────────────────────────────────────────


def test_the_composer_may_merge_without_touching_the_soul(tmp_path) -> None:
    _store(
        tmp_path,
        _physics("modeller", "2026-09-20T10:00:00Z", identity="patient and exact"),
        _physics("simulator", "2026-09-21T10:00:00Z"),
    )

    result = deduplicate_role(tmp_path, "simulator", author=Author.AGENT, config=CONFIG)

    assert result.performed is True
    stored = load_composed_roles(tmp_path)
    assert stored["modeller"].identity == "patient and exact"
    assert stored["simulator"].identity == ""
