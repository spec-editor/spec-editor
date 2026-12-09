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

from src.delegation.composed_journal import (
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
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    OwnerOnlyError,
    RoleProvenance,
    RoleSpec,
    mark_delegated,
)
from src.delegation.role_store import (
    load_composed_roles,
    save_composed_roles,
    selectable_roles,
    visible_roles,
)
from src.delegation.role_switch import (
    CURATOR,
    UnknownComposedRoleError,
    set_composed_role_state,
)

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
