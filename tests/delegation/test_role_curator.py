"""Tests for COM-082's curator: roles nothing delegates to are archived.

Four things the requirement asks for, and one section each: the ``delegate``
step records that a role was used, the sweep archives whatever has been idle
past the configured threshold, the threshold comes from configuration, and the
archiving is reversible by the owner — with the ``team/composed`` journal
carrying every one of those decisions.
"""

from __future__ import annotations

import pytest
import yaml

from src.agents.registry import AgentRegistry, _load_composed_config
from src.delegation.composed_journal import (
    COMPOSED_JOURNAL_KIND,
    ComposedAction,
    entries_for_role,
    read_journal,
)
from src.delegation.role_curator import (
    DEFAULT_CURATOR_CONFIG,
    CuratorConfig,
    CuratorConfigError,
    RoleCurator,
    idle_role,
    inactive_roles,
    load_curator_config,
    record_delegation,
    restore_role,
    sweep,
)
from src.delegation.role_selection import AgentsTree, SelectionOutcome, select_role
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    OwnerOnlyError,
    RoleProvenance,
    RoleSpec,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    mark_delegated,
)
from src.delegation.role_store import (
    load_composed_roles,
    save_composed_roles,
    selectable_roles,
    visible_roles,
    write_composed_file,
)
from src.delegation.role_switch import (
    CURATOR,
    UnknownComposedRoleError,
    set_composed_role_state,
)
from src.mcp.registry_tools import registry_get
from src.tracing import verifies

NOW = "2026-09-24T12:00:00Z"


def _role(
    name: str = "physics_modeller",
    *,
    composed_at: str = "2026-01-01T10:00:00Z",
    last_delegated_at: str = "",
    owner: str = "",
) -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose="model the physics of the domain",
        skills=(AttachedSkill(name="physics", tools=("Solver",)),),
        provenance=RoleProvenance(
            composed_by="project-manager",
            task=f"task for {name}",
            composed_at=composed_at,
        ),
        last_delegated_at=last_delegated_at,
        owner=owner,
    )


def _stored(tmp_path, *roles: RoleSpec) -> dict[str, RoleSpec]:
    save_composed_roles(tmp_path, roles or (_role(),))
    return load_composed_roles(tmp_path)


def _configure(tmp_path, **values) -> None:
    (tmp_path / "local.yaml").write_text(
        yaml.safe_dump({"delegation": {"role_curator": values}}),
        encoding="utf-8",
    )


# ── the delegate step stamps the role it handed work to ────────────────


def test_the_delegation_stamp_is_stored_on_the_role(tmp_path) -> None:
    _stored(tmp_path)

    stamped = record_delegation(tmp_path, "physics_modeller", ts=NOW)

    assert stamped is not None
    assert stamped.last_delegated_at == NOW
    assert load_composed_roles(tmp_path)["physics_modeller"].last_delegated_at == NOW


def test_the_stamp_leaves_the_rest_of_the_record_alone(tmp_path) -> None:
    role = _stored(tmp_path)["physics_modeller"]

    stamped = record_delegation(tmp_path, "physics_modeller", ts=NOW)

    assert stamped == role.model_copy(update={"last_delegated_at": NOW})


def test_a_role_the_file_does_not_hold_is_not_stamped(tmp_path) -> None:
    _stored(tmp_path)

    assert record_delegation(tmp_path, "analyst", ts=NOW) is None


def test_a_merged_role_stamps_the_role_the_work_went_to(tmp_path) -> None:
    surviving = _role("modeller")
    merged = _role("physics_modeller").model_copy(update={"merged_into": "modeller"})
    _stored(tmp_path, surviving, merged)

    stamped = record_delegation(tmp_path, "physics_modeller", ts=NOW)

    assert stamped is not None and stamped.name == "modeller"


def test_an_empty_stamp_is_refused_rather_than_written(tmp_path) -> None:
    with pytest.raises(ValueError, match="moment"):
        mark_delegated(_role(), "   ")


# ── the sweep: idle past the threshold is archived ─────────────────────


def test_a_role_idle_past_the_threshold_is_archived(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-08-01T12:00:00Z"))

    (archived,) = sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    assert archived.name == "physics_modeller"
    assert archived.measured_from == "delegation"
    assert archived.days == pytest.approx(54.0, abs=0.1)
    stored = load_composed_roles(tmp_path)
    assert stored["physics_modeller"].archived is True
    # Reversible: nothing but the flag moved.
    assert stored["physics_modeller"].model_copy(update={"archived": False}) == _role(
        last_delegated_at="2026-08-01T12:00:00Z"
    )


def test_an_archived_role_leaves_select_and_the_tree(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-08-01T12:00:00Z"))

    sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    stored = load_composed_roles(tmp_path)
    assert selectable_roles(stored) == {}
    assert visible_roles(stored) == {}
    assert set(visible_roles(stored, include_archived=True)) == {"physics_modeller"}


def test_a_role_delegated_to_within_the_threshold_is_left_alone(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-09-20T12:00:00Z"))

    assert sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW) == ()
    assert load_composed_roles(tmp_path)["physics_modeller"].archived is False


def test_a_role_never_delegated_to_is_measured_from_its_composition(tmp_path) -> None:
    fresh = _role("fresh_role", composed_at="2026-09-23T12:00:00Z")
    old = _role("old_role", composed_at="2026-01-01T12:00:00Z")
    _stored(tmp_path, fresh, old)

    (archived,) = sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    assert archived.name == "old_role"
    assert archived.measured_from == "composition"
    assert load_composed_roles(tmp_path)["fresh_role"].archived is False


def test_a_role_whose_idleness_cannot_be_measured_is_never_archived(tmp_path) -> None:
    _stored(tmp_path, _role(composed_at=""))

    measured = idle_role(_role(composed_at=""), threshold_days=1, now=NOW)
    assert measured.measurable is False
    assert measured.over_threshold is False
    assert sweep(tmp_path, config=CuratorConfig(inactive_after_days=1), now=NOW) == ()


def test_a_role_the_owner_switched_off_is_not_archived_on_top(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))
    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=False, author=Author.HUMAN
    )

    assert sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW) == ()
    assert load_composed_roles(tmp_path)["physics_modeller"].archived is False


def test_the_sweep_is_idempotent(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))
    config = CuratorConfig(inactive_after_days=30)

    assert len(sweep(tmp_path, config=config, now=NOW)) == 1
    assert sweep(tmp_path, config=config, now=NOW) == ()
    assert len(entries_for_role(read_journal(tmp_path), "physics_modeller")) == 1


def test_a_switched_off_curator_archives_nothing(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))

    assert (
        sweep(tmp_path, config=CuratorConfig(enabled=False, inactive_after_days=1))
        == ()
    )
    assert load_composed_roles(tmp_path)["physics_modeller"].archived is False


def test_the_idle_roles_come_back_longest_idle_first(tmp_path) -> None:
    roles = _stored(
        tmp_path,
        _role("recent_role", last_delegated_at="2026-08-01T12:00:00Z"),
        _role("ancient_role", last_delegated_at="2026-02-01T12:00:00Z"),
    )

    idle = inactive_roles(roles, config=CuratorConfig(inactive_after_days=30), now=NOW)

    assert [entry.name for entry in idle] == ["ancient_role", "recent_role"]


# ── the decision is journalled, with the curator as its author ─────────


def test_archiving_is_journalled_as_the_curators_decision(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-08-01T12:00:00Z"))

    sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    (entry,) = entries_for_role(read_journal(tmp_path), "physics_modeller")
    assert entry.action is ComposedAction.ARCHIVED
    assert entry.author.name == CURATOR
    assert entry.skills == ("physics",)
    assert entry.ts == NOW
    assert "threshold of 30.0" in entry.justification
    assert "54." in entry.justification


# ── the threshold is configuration ─────────────────────────────────────


def test_an_absent_section_leaves_the_default_threshold(tmp_path) -> None:
    assert load_curator_config(tmp_path) == DEFAULT_CURATOR_CONFIG


def test_the_threshold_is_read_from_local_yaml(tmp_path) -> None:
    _configure(tmp_path, inactive_after_days=7, sweep_interval_hours=6)

    config = load_curator_config(tmp_path)

    assert config.inactive_after_days == 7
    assert config.sweep_interval_seconds == 6 * 3600


def test_the_sweep_uses_the_projects_own_threshold(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-09-10T12:00:00Z"))
    _configure(tmp_path, inactive_after_days=7)

    (archived,) = sweep(tmp_path, now=NOW)

    assert archived.threshold_days == 7
    assert load_composed_roles(tmp_path)["physics_modeller"].archived is True


@pytest.mark.parametrize(
    "values",
    [
        {"inactive_after_days": 0},
        {"inactive_after_days": -3},
        {"inactive_after_days": "soon"},
    ],
)
def test_an_unusable_section_is_reported_not_defaulted(tmp_path, values) -> None:
    _configure(tmp_path, **values)

    with pytest.raises(CuratorConfigError, match="delegation.role_curator"):
        load_curator_config(tmp_path)


def test_an_unknown_key_is_skipped_and_reported(tmp_path) -> None:
    from src.config.unknown_fields import reported_unknown_fields

    _configure(tmp_path, inactive_after_days=12, unknown_key=1)

    assert load_curator_config(tmp_path).inactive_after_days == 12
    assert reported_unknown_fields(tmp_path / "local.yaml") == {
        str(tmp_path / "local.yaml"): ("delegation.role_curator.unknown_key",)
    }


# ── restoring: the owner's reversal ────────────────────────────────────


def test_the_owner_restores_an_archived_role(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))
    sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    restored = restore_role(tmp_path, "physics_modeller")

    assert restored.archived is False
    assert restored.selectable is True
    stored = load_composed_roles(tmp_path)
    assert set(selectable_roles(stored)) == {"physics_modeller"}
    history = entries_for_role(read_journal(tmp_path), "physics_modeller")
    assert [entry.action for entry in history] == [
        ComposedAction.ARCHIVED,
        ComposedAction.RESTORED,
    ]


def test_an_agent_cannot_restore_a_role(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))
    sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    with pytest.raises(OwnerOnlyError):
        restore_role(tmp_path, "physics_modeller", caller="project-mgr")

    assert load_composed_roles(tmp_path)["physics_modeller"].archived is True


def test_a_caller_naming_itself_the_owner_of_the_role_is_still_an_agent(
    tmp_path,
) -> None:
    """The record's ``owner`` is not an identity a caller can claim at the door."""
    _stored(tmp_path, _role(owner="alice", last_delegated_at="2026-01-02T12:00:00Z"))
    sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)

    with pytest.raises(OwnerOnlyError):
        restore_role(tmp_path, "physics_modeller", caller="alice")

    assert load_composed_roles(tmp_path)["physics_modeller"].archived is True


def test_restoring_a_role_that_is_in_play_changes_nothing(tmp_path) -> None:
    role = _stored(tmp_path)["physics_modeller"]

    assert restore_role(tmp_path, "physics_modeller") == role
    assert read_journal(tmp_path) == ()


def test_restoring_an_unknown_role_is_refused(tmp_path) -> None:
    _stored(tmp_path)

    with pytest.raises(UnknownComposedRoleError):
        restore_role(tmp_path, "analyst")


# ── the periodic runner ────────────────────────────────────────────────


def test_the_curator_sweeps_on_demand_and_starts_and_stops(tmp_path) -> None:
    _stored(tmp_path, _role(last_delegated_at="2026-01-02T12:00:00Z"))
    curator = RoleCurator(tmp_path, config=CuratorConfig(inactive_after_days=30))

    with curator:
        assert curator.is_running() is True
    assert curator.is_running() is False
    assert load_composed_roles(tmp_path)["physics_modeller"].archived is True


def test_a_switched_off_curator_does_not_start(tmp_path) -> None:
    curator = RoleCurator(tmp_path, config=CuratorConfig(enabled=False))

    curator.start()

    assert curator.is_running() is False


@verifies("COM-082")
def test_archived_composed_role_not_chosen_by_delegation(tmp_path) -> None:
    (tmp_path / "agents.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "teams": [
                    {
                        "key": "project",
                        "name": "Project Team",
                        "agents": ["project-mgr"],
                    }
                ],
                "agents": {
                    "project-mgr": {
                        "name": "Project Mgr",
                        "team": "project",
                        "role": "delivery",
                        "skills": [],
                        "delegation": {"may_delegate_to": ["*"]},
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    _stored(tmp_path, _role(last_delegated_at="2026-08-01T12:00:00Z"))
    write_composed_file(
        tmp_path / "agents.composed.yaml",
        agents={
            "physics_modeller-1": {
                "name": "Physics Modeller 1",
                "role": "physics_modeller",
                "role_ref": "physics_modeller",
                "composed_for": "project-mgr",
                "origin": "task-physics",
            },
            "task_coder-1": {
                "name": "Task Coder 1",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "plan-closed",
                "archived": True,
            },
            "active_helper-1": {
                "name": "Active Helper 1",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "task-active",
            },
        },
    )

    (archived,) = sweep(tmp_path, config=CuratorConfig(inactive_after_days=30), now=NOW)
    assert archived.name == "physics_modeller"

    # The file keeps archived records with their origin readable.
    raw_composed = yaml.safe_load(
        (tmp_path / "agents.composed.yaml").read_text(encoding="utf-8")
    )
    assert raw_composed["agents"]["task_coder-1"]["archived"] is True
    assert raw_composed["agents"]["task_coder-1"]["origin"] == "plan-closed"
    assert raw_composed["agents"]["physics_modeller-1"]["origin"] == "task-physics"
    assert raw_composed["roles"]["physics_modeller"]["archived"] is True

    # _load_composed_config omits both directly archived agents and agents of archived roles.
    composed_agents, _composed_teams = _load_composed_config(tmp_path)
    assert set(composed_agents) == {"active_helper-1"}

    # AgentRegistry.load omits archived entries and blocks delegation to them.
    registry = AgentRegistry.load(tmp_path, routing=False)
    assert registry.get_agent("active_helper-1") is not None
    assert registry.get_agent("physics_modeller-1") is None
    assert registry.get_agent("task_coder-1") is None
    assert registry.can_delegate("project-mgr", "active_helper-1") is True
    assert registry.can_delegate("project-mgr", "physics_modeller") is False
    assert registry.can_delegate("project-mgr", "physics_modeller-1") is False
    assert registry.can_delegate("project-mgr", "task_coder-1") is False

    # registry_get omits archived agents and never emits delegation edges to them.
    full_view = registry_get(tmp_path, fields="full")
    assert "error" not in full_view
    full_agent_keys = {a["key"] for a in full_view["agents"]}
    assert "active_helper-1" in full_agent_keys
    assert "physics_modeller-1" not in full_agent_keys
    assert "task_coder-1" not in full_agent_keys
    edge_targets = {e["to"] for e in full_view["delegation_edges"]}
    assert "physics_modeller-1" not in edge_targets
    assert "task_coder-1" not in edge_targets
    assert "physics_modeller" not in edge_targets

    timeline_view = registry_get(tmp_path, fields="timeline")
    timeline_keys = {a["key"] for a in timeline_view["agents"]}
    assert "active_helper-1" in timeline_keys
    assert "physics_modeller-1" not in timeline_keys
    assert "task_coder-1" not in timeline_keys

    # select_role excludes the archived composed role even on an exact task/skill match.
    catalog = SkillCatalog(
        entries=(
            SkillCatalogEntry(
                name="physics",
                tools=("Solver",),
                verdict=SkillScanVerdict.SAFE,
            ),
        )
    )
    tree = AgentsTree.from_registry(registry)
    selection = select_role(
        ["physics"],
        tree,
        task="task for physics_modeller",
        catalog=catalog,
    )
    assert selection.outcome is SelectionOutcome.COMPOSED
    assert selection.role != "physics_modeller"

    # Reversibility: restoring the archived role brings it back into active loading and delegation.
    restore_role(tmp_path, "physics_modeller")
    restored_registry = AgentRegistry.load(tmp_path, routing=False)
    assert restored_registry.get_agent("physics_modeller-1") is not None
    assert restored_registry.can_delegate("project-mgr", "physics_modeller") is True
    assert restored_registry.can_delegate("project-mgr", "physics_modeller-1") is True
    restored_selection = select_role(
        ["physics"],
        AgentsTree.from_registry(restored_registry),
        task="task for physics_modeller",
        catalog=catalog,
    )
    assert restored_selection.outcome is SelectionOutcome.REUSED
    assert restored_selection.role == "physics_modeller"


@verifies("COM-082")
def test_archive_task_scoped_composed_role_when_plan_gone(
    tmp_path, monkeypatch
) -> None:
    from src.delegation import role_curator

    monkeypatch.setattr(
        role_curator,
        "_load_delivery_plans",
        lambda _p: ({}, lambda *_a, **_kw: {}),
    )
    (tmp_path / "agents.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 2,
                "teams": [
                    {
                        "key": "project",
                        "name": "Project Team",
                        "agents": ["project-mgr", "devops"],
                    }
                ],
                "agents": {
                    "project-mgr": {
                        "name": "Project Mgr",
                        "team": "project",
                        "role": "delivery",
                        "skills": [],
                        "delegation": {"may_delegate_to": ["*"]},
                    },
                    "devops": {
                        "name": "DevOps",
                        "team": "project",
                        "role": "devops",
                        "skills": [],
                    },
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    write_composed_file(
        tmp_path / "agents.composed.yaml",
        agents={
            "devops-1": {
                "name": "DevOps 1",
                "role": "devops",
                "role_ref": "devops",
                "composed_for": "project-mgr",
                "origin": "PLAN-WID-042-1770dfe9::T5",
                "for_tasks": ["T5"],
                "task_id": "T5",
                "task_title": "Deploy task",
            },
        },
    )

    before_keys = {
        a["key"] for a in registry_get(tmp_path, fields="timeline")["agents"]
    }
    assert "devops-1" in before_keys

    (archived,) = sweep(tmp_path, now=NOW)
    assert archived.name == "devops-1"
    assert archived.origin == "PLAN-WID-042-1770dfe9::T5"
    assert "gone" in archived.reason

    # Journaled under COMPOSED_JOURNAL_KIND with role, origin and reason.
    history = entries_for_role(read_journal(tmp_path), "devops-1")
    assert len(history) == 1
    entry = history[0]
    assert entry.kind == COMPOSED_JOURNAL_KIND
    assert entry.action is ComposedAction.ARCHIVED
    assert entry.origin == "PLAN-WID-042-1770dfe9::T5"
    assert "devops-1" in entry.justification
    assert "PLAN-WID-042-1770dfe9" in entry.justification
    assert "gone" in entry.justification

    # Omitted from registry_get timeline agents without restart.
    after_keys = {a["key"] for a in registry_get(tmp_path, fields="timeline")["agents"]}
    assert "devops-1" not in after_keys
    assert "devops" in after_keys

    # Kept in agents.composed.yaml as archived with its origin readable.
    raw = yaml.safe_load(
        (tmp_path / "agents.composed.yaml").read_text(encoding="utf-8")
    )
    assert raw["agents"]["devops-1"]["archived"] is True
    assert raw["agents"]["devops-1"]["origin"] == "PLAN-WID-042-1770dfe9::T5"

    # Idempotent on the next sweep.
    assert sweep(tmp_path, now=NOW) == ()
    assert len(entries_for_role(read_journal(tmp_path), "devops-1")) == 1

    # Reversible by the owner.
    restore_role(tmp_path, "devops-1")
    restored_keys = {
        a["key"] for a in registry_get(tmp_path, fields="timeline")["agents"]
    }
    assert "devops-1" in restored_keys
    assert [e.action for e in entries_for_role(read_journal(tmp_path), "devops-1")] == [
        ComposedAction.ARCHIVED,
        ComposedAction.RESTORED,
    ]


@verifies("COM-082")
def test_archive_task_scoped_composed_roles_by_plan_and_task_state(
    tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from src.delegation import role_curator

    write_composed_file(
        tmp_path / "agents.composed.yaml",
        agents={
            "live-pending-1": {
                "name": "Live Pending",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "PLAN-LIVE::T1",
                "for_tasks": ["T1"],
            },
            "live-done-1": {
                "name": "Live Done",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "PLAN-LIVE::T2",
                "for_tasks": ["T2"],
            },
            "closed-1": {
                "name": "Closed",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "PLAN-CLOSED::T1",
                "for_tasks": ["T1"],
            },
            "superseded-1": {
                "name": "Superseded",
                "role": "coding",
                "composed_for": "project-mgr",
                "origin": "PLAN-OLD::T1",
                "for_tasks": ["T1"],
            },
        },
    )

    fake_plans = {
        "PLAN-LIVE": SimpleNamespace(
            plan_id="PLAN-LIVE",
            terminal=False,
            terminal_reason="",
            superseded_by=None,
            tasks=[SimpleNamespace(id="T1"), SimpleNamespace(id="T2")],
        ),
        "PLAN-CLOSED": SimpleNamespace(
            plan_id="PLAN-CLOSED",
            terminal=True,
            terminal_reason="all_confirmed",
            superseded_by=None,
            tasks=[SimpleNamespace(id="T1")],
        ),
        "PLAN-OLD": SimpleNamespace(
            plan_id="PLAN-OLD",
            terminal=False,
            terminal_reason="",
            superseded_by="PLAN-NEW",
            tasks=[SimpleNamespace(id="T1")],
        ),
    }

    def fake_task_status(_project_path, plan_id, *, plans=None):
        if plan_id == "PLAN-LIVE":
            return {"T1": "claimed", "T2": "done"}
        return {}

    monkeypatch.setattr(
        role_curator,
        "_load_delivery_plans",
        lambda _p: (fake_plans, fake_task_status),
    )

    archived = sweep(tmp_path, now=NOW)
    archived_by_name = {entry.name: entry for entry in archived}
    assert set(archived_by_name) == {"live-done-1", "closed-1", "superseded-1"}
    assert "done" in archived_by_name["live-done-1"].reason
    assert "closed" in archived_by_name["closed-1"].reason
    assert "superseded" in archived_by_name["superseded-1"].reason

    raw = yaml.safe_load(
        (tmp_path / "agents.composed.yaml").read_text(encoding="utf-8")
    )
    assert not raw["agents"]["live-pending-1"].get("archived")
    assert raw["agents"]["live-done-1"]["archived"] is True
    assert raw["agents"]["closed-1"]["archived"] is True
    assert raw["agents"]["superseded-1"]["archived"] is True
