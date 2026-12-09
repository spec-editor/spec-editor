"""Tests for WID-042's rule about *who* may flip a composed role's switch.

The rule itself is one line of the requirement — «Agents cannot change
the state of the switch — this action is available only to the owner» — and these
tests hold it at both ends: at the command
(:func:`src.delegation.role_switch.set_composed_role_state`) and at the tool
surface agents actually reach, ``spec_editor_system``'s
``set_composed_role_state`` subcommand. A refused call is checked twice over:
it raises (or answers with) an explicit permission error, *and* the stored
record is exactly what it was.

Then comes COM-082's half of the same door: switching off, archiving
and restoring are lifecycle events, so each one that changes the record leaves
a ``team/composed`` line behind — and a line that cannot be written takes the
whole operation with it.

The last section is the read the Agents tree's widget makes between two such
flips (``list_composed_roles``): the roles it lists, the ``composed`` mark, the
purpose and skills shown beside each one, the ``team/composed`` records it
links to, and the archive filter that is off by default.
"""

from __future__ import annotations

import pytest
import yaml

from src.agents.tools import set_tool_caller
from src.delegation.composed_journal import (
    ComposedAction,
    ComposedJournalError,
    ComposedTrigger,
    DecisionAuthor,
    ManagerRole,
    entries_for_role,
    read_journal,
)
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    OwnerOnlyError,
    RoleProvenance,
    RoleSpec,
)
from src.delegation.role_store import (
    composed_roles_path,
    load_composed_roles,
    save_composed_roles,
    selectable_roles,
    visible_roles,
)
from src.delegation.role_switch import (
    CURATOR_DECISION,
    OWNER_CALLER,
    UnknownComposedRoleError,
    author_for_caller,
    set_composed_role_state,
)
from src.mcp.system_tools import handle_system_command
from src.tracing import verifies


def _role() -> RoleSpec:
    return RoleSpec(
        name="physics_modeller",
        purpose="model the physics of the domain",
        identity="patient and exact",
        skills=(AttachedSkill(name="physics", tools=("Solver",)),),
        provenance=RoleProvenance(
            composed_by="project-manager",
            task="Model the motion of a pendulum",
            composed_at="2026-09-24T10:00:00Z",
        ),
    )


def _stored(tmp_path) -> RoleSpec:
    save_composed_roles(tmp_path, [_role()])
    return load_composed_roles(tmp_path)["physics_modeller"]


def _call(tmp_path, **kwargs) -> dict:
    return handle_system_command(
        {
            "command": "set_composed_role_state",
            "project_path": str(tmp_path),
            **kwargs,
        }
    )


def _list(tmp_path, **kwargs) -> dict:
    return handle_system_command(
        {
            "command": "list_composed_roles",
            "project_path": str(tmp_path),
            **kwargs,
        }
    )


@pytest.fixture(autouse=True)
def _no_caller_left_over():
    """No test inherits another's caller identity from the context."""
    set_tool_caller("")
    yield
    set_tool_caller("")


# ── the command: the owner flips the switch ────────────────────────────


def test_the_owner_switches_a_role_off_and_the_record_stays(tmp_path) -> None:
    role = _stored(tmp_path)

    off = set_composed_role_state(
        tmp_path, "physics_modeller", enabled=False, author=Author.HUMAN
    )

    assert off.owner_enabled is False
    assert off.selectable is False
    assert off.model_copy(update={"owner_enabled": True}) == role
    stored = load_composed_roles(tmp_path)
    assert stored["physics_modeller"] == off
    assert selectable_roles(stored) == {}
    assert set(visible_roles(stored)) == {"physics_modeller"}


def test_the_owner_switches_the_role_back_on(tmp_path) -> None:
    role = _stored(tmp_path)
    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=False, author=Author.HUMAN
    )

    back = set_composed_role_state(
        tmp_path, "physics_modeller", enabled=True, author=Author.HUMAN
    )

    assert back == role
    assert selectable_roles(load_composed_roles(tmp_path)) == {"physics_modeller": role}


def test_the_owner_archives_a_role_and_it_leaves_the_tree(tmp_path) -> None:
    _stored(tmp_path)

    archived = set_composed_role_state(
        tmp_path, "physics_modeller", archived=True, author=Author.HUMAN
    )

    assert archived.archived is True
    stored = load_composed_roles(tmp_path)
    assert visible_roles(stored) == {}
    assert set(visible_roles(stored, include_archived=True)) == {"physics_modeller"}


def test_the_role_is_named_the_way_the_owner_wrote_it(tmp_path) -> None:
    _stored(tmp_path)

    off = set_composed_role_state(
        tmp_path, "Physics Modeller", enabled=False, author=Author.HUMAN
    )

    assert off.name == "physics_modeller"


# ── the command: an agent is refused, and nothing moves ────────────────


def test_an_agent_cannot_switch_a_role_off(tmp_path) -> None:
    role = _stored(tmp_path)
    before = composed_roles_path(tmp_path).read_text(encoding="utf-8")

    with pytest.raises(OwnerOnlyError, match="owner only"):
        set_composed_role_state(
            tmp_path, "physics_modeller", enabled=False, author=Author.AGENT
        )

    assert load_composed_roles(tmp_path)["physics_modeller"] == role
    assert composed_roles_path(tmp_path).read_text(encoding="utf-8") == before


def test_an_agent_cannot_archive_a_role(tmp_path) -> None:
    role = _stored(tmp_path)

    with pytest.raises(OwnerOnlyError):
        set_composed_role_state(
            tmp_path, "physics_modeller", archived=True, author=Author.AGENT
        )

    stored = load_composed_roles(tmp_path)
    assert stored["physics_modeller"] == role
    assert selectable_roles(stored) == {"physics_modeller": role}


def test_a_switch_aimed_at_an_unknown_role_writes_nothing(tmp_path) -> None:
    _stored(tmp_path)

    with pytest.raises(UnknownComposedRoleError, match="no composed role"):
        set_composed_role_state(
            tmp_path, "weather_modeller", enabled=False, author=Author.HUMAN
        )

    assert set(load_composed_roles(tmp_path)) == {"physics_modeller"}


def test_a_call_that_asks_for_nothing_leaves_the_file_alone(tmp_path) -> None:
    role = _stored(tmp_path)
    before = composed_roles_path(tmp_path).read_text(encoding="utf-8")

    assert (
        set_composed_role_state(tmp_path, "physics_modeller", author=Author.HUMAN)
        == role
    )
    assert composed_roles_path(tmp_path).read_text(encoding="utf-8") == before


# ── the caller identity is resolved fail-closed ────────────────────────


def test_only_the_owner_caller_is_a_human() -> None:
    assert author_for_caller(OWNER_CALLER) is Author.HUMAN
    assert author_for_caller("  Owner ") is Author.HUMAN
    assert author_for_caller("project-mgr") is Author.AGENT
    assert author_for_caller("mcp-anonymous") is Author.AGENT
    assert author_for_caller("") is Author.AGENT
    assert author_for_caller(None) is Author.AGENT


# ── the tool surface agents reach ──────────────────────────────────────


def test_the_tool_lets_the_owner_switch_a_role_off(tmp_path) -> None:
    _stored(tmp_path)

    result = _call(
        tmp_path, role_name="physics_modeller", enabled=False, _caller="owner"
    )

    assert result == {
        "status": "ok",
        "role_name": "physics_modeller",
        "enabled": False,
        "archived": False,
        "selectable": False,
    }
    assert load_composed_roles(tmp_path)["physics_modeller"].owner_enabled is False


def test_the_tool_refuses_an_agent_and_keeps_the_state(tmp_path) -> None:
    role = _stored(tmp_path)

    result = _call(
        tmp_path, role_name="physics_modeller", enabled=False, _caller="project-mgr"
    )

    assert result["status"] == "error"
    assert result["code"] == "owner_only"
    assert "owner only" in result["message"]
    assert load_composed_roles(tmp_path)["physics_modeller"] == role


def test_the_tool_refuses_an_agent_that_leaves_the_caller_out(tmp_path) -> None:
    role = _stored(tmp_path)

    result = _call(tmp_path, role_name="physics_modeller", archived=True)

    assert result["status"] == "error"
    assert result["code"] == "owner_only"
    assert load_composed_roles(tmp_path)["physics_modeller"] == role


def test_the_tool_refuses_the_caller_context_of_a_delegating_agent(tmp_path) -> None:
    role = _stored(tmp_path)
    set_tool_caller("coder-1", str(tmp_path))

    result = _call(tmp_path, role_name="physics_modeller", enabled=False)

    assert result["status"] == "error"
    assert result["code"] == "owner_only"
    assert load_composed_roles(tmp_path)["physics_modeller"] == role


def test_the_tool_reports_an_unknown_role_without_creating_one(tmp_path) -> None:
    _stored(tmp_path)

    result = _call(
        tmp_path, role_name="weather_modeller", enabled=False, _caller="owner"
    )

    assert result["status"] == "error"
    assert result["code"] == "unknown_role"
    data = yaml.safe_load(composed_roles_path(tmp_path).read_text(encoding="utf-8"))
    assert set(data["roles"]) == {"physics_modeller"}


def test_the_tool_needs_a_role_and_a_flag(tmp_path) -> None:
    _stored(tmp_path)

    assert _call(tmp_path, enabled=False, _caller="owner")["status"] == "error"
    assert (
        _call(tmp_path, role_name="physics_modeller", _caller="owner")["status"]
        == "error"
    )


# ── every flip is a team/composed record (COM-082) ─────────────────────


def test_switching_a_role_off_is_recorded_with_its_skills_and_a_reason(
    tmp_path,
) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=False, author=Author.HUMAN
    )

    (entry,) = read_journal(tmp_path)
    assert entry.action is ComposedAction.DISABLED
    assert entry.author == DecisionAuthor(
        role=ManagerRole.PRODUCT_MANAGER, name=OWNER_CALLER
    )
    assert entry.role_name == "physics_modeller"
    assert entry.skills == ("physics",)
    assert entry.justification.strip()
    assert entry.ts.endswith("Z")


def test_the_owners_own_reason_is_what_the_record_carries(tmp_path) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path,
        "physics_modeller",
        enabled=False,
        author=Author.HUMAN,
        justification="physics is no longer in the project's subject area",
    )

    (entry,) = read_journal(tmp_path)
    assert entry.justification == "physics is no longer in the project's subject area"


def test_archiving_and_restoring_are_two_records_of_the_same_role(tmp_path) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path,
        "physics_modeller",
        archived=True,
        author=Author.HUMAN,
        decided_by=CURATOR_DECISION,
        justification="was not used in delegation for longer than the threshold",
    )
    assert visible_roles(load_composed_roles(tmp_path)) == {}

    set_composed_role_state(
        tmp_path, "physics_modeller", archived=False, author=Author.HUMAN
    )

    history = entries_for_role(read_journal(tmp_path), "physics_modeller")
    assert [entry.action for entry in history] == [
        ComposedAction.ARCHIVED,
        ComposedAction.RESTORED,
    ]
    assert history[0].author == CURATOR_DECISION
    assert history[0].justification.startswith("was not used")
    assert set(visible_roles(load_composed_roles(tmp_path))) == {"physics_modeller"}

    # Both are archival decisions, and neither touched the role's skills.
    for entry in history:
        assert entry.trigger is ComposedTrigger.ARCHIVAL
        assert entry.diff.is_empty
        assert entry.skills == ("physics",)
        assert entry.ts.endswith("Z")


def test_the_plain_switch_is_not_recorded_as_an_archival_decision(tmp_path) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=False, author=Author.HUMAN
    )
    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=True, author=Author.HUMAN
    )

    # Switching off and back on leaves the role in the tree, so neither line
    # claims COM-080's archival trigger — even though coming back is the same
    # ``restored`` action archiving is reversed by.
    assert [entry.trigger for entry in read_journal(tmp_path)] == [None, None]


def test_a_flip_that_moves_both_states_records_both(tmp_path) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path,
        "physics_modeller",
        enabled=False,
        archived=True,
        author=Author.HUMAN,
    )

    assert [entry.action for entry in read_journal(tmp_path)] == [
        ComposedAction.DISABLED,
        ComposedAction.ARCHIVED,
    ]


def test_a_call_that_changes_nothing_records_nothing(tmp_path) -> None:
    _stored(tmp_path)

    set_composed_role_state(
        tmp_path, "physics_modeller", enabled=True, author=Author.HUMAN
    )
    set_composed_role_state(tmp_path, "physics_modeller", author=Author.HUMAN)

    assert read_journal(tmp_path) == ()


def test_a_refused_flip_records_nothing(tmp_path) -> None:
    _stored(tmp_path)

    with pytest.raises(OwnerOnlyError):
        set_composed_role_state(
            tmp_path, "physics_modeller", enabled=False, author=Author.AGENT
        )

    assert read_journal(tmp_path) == ()


def test_a_flip_whose_record_cannot_be_written_leaves_the_role_alone(
    tmp_path, monkeypatch
) -> None:
    role = _stored(tmp_path)
    before = composed_roles_path(tmp_path).read_text(encoding="utf-8")

    def _refuse(*args, **kwargs):
        raise ComposedJournalError("the journal is not writable")

    monkeypatch.setattr("src.delegation.role_switch.append_entry", _refuse)

    with pytest.raises(ComposedJournalError):
        set_composed_role_state(
            tmp_path, "physics_modeller", archived=True, author=Author.HUMAN
        )

    assert load_composed_roles(tmp_path)["physics_modeller"] == role
    assert composed_roles_path(tmp_path).read_text(encoding="utf-8") == before


def test_the_tool_records_the_owners_reason(tmp_path) -> None:
    _stored(tmp_path)

    result = _call(
        tmp_path,
        role_name="physics_modeller",
        archived=True,
        justification="the role has been idle for the third month",
        _caller="owner",
    )

    assert result["status"] == "ok"
    (entry,) = read_journal(tmp_path)
    assert entry.action is ComposedAction.ARCHIVED
    assert entry.justification == "the role has been idle for the third month"


# ── what the Agents tree reads back (WID-042) ──────────────────────────
#
# The widget's own half of the requirement: the roles it lists, the mark it
# lists them with, the purpose and skills shown beside each one, and the
# team/composed records it links to. The switch above is what the widget
# calls; this is what it renders between two calls.


@verifies("WID-042")
def test_the_tree_reads_the_role_with_its_mark_purpose_and_skills(tmp_path) -> None:
    """"""
    _stored(tmp_path)

    result = _list(tmp_path)

    assert result["status"] == "ok"
    (role,) = result["roles"]
    assert role["name"] == "physics_modeller"
    assert role["composed"] is True
    assert role["origin"] == "composed"
    assert role["purpose"] == "model the physics of the domain"
    assert role["skills"] == ["physics"]
    assert role["enabled"] is True
    assert role["selectable"] is True
    assert role["provenance"]["composed_by"] == "project-manager"


@verifies("WID-042")
def test_the_tree_reads_the_team_composed_record_justifying_the_role(tmp_path) -> None:
    """"""
    _stored(tmp_path)
    _call(
        tmp_path,
        role_name="physics_modeller",
        enabled=False,
        justification="the role duplicates numerics",
        _caller="owner",
    )

    (role,) = _list(tmp_path)["roles"]

    (entry,) = role["journal"]
    assert entry["ref"] == "team/composed#1"
    assert entry["action"] == "disabled"
    assert entry["justification"] == "the role duplicates numerics"
    assert entry["author"] == "product-manager (owner)"


@verifies("WID-042")
def test_a_switched_off_role_stays_in_the_tree(tmp_path) -> None:
    """"""
    _stored(tmp_path)
    _call(tmp_path, role_name="physics_modeller", enabled=False, _caller="owner")

    (role,) = _list(tmp_path)["roles"]

    assert role["enabled"] is False
    assert role["selectable"] is False
    assert role["archived"] is False


@verifies("WID-042")
def test_archived_roles_are_left_out_until_the_filter_asks(tmp_path) -> None:
    """"""
    _stored(tmp_path)
    _call(tmp_path, role_name="physics_modeller", archived=True, _caller="owner")

    assert _list(tmp_path)["roles"] == []

    result = _list(tmp_path, include_archived=True)

    assert result["include_archived"] is True
    (role,) = result["roles"]
    assert role["archived"] is True
    assert role["selectable"] is False


@verifies("COM-082")
def test_an_archived_role_is_read_back_by_its_direct_identifier(tmp_path) -> None:
    """The archive hides a role from the tree's list, not from a reader.

    COM-082's reversibility needs the record to stay readable: a read by name
    answers about the archived role whatever the tree's filter says, with the
    ``team/composed`` decisions — the archiving included — beside it, which is
    what the owner restores it from.


    """
    _stored(tmp_path)
    _call(tmp_path, role_name="physics_modeller", archived=True, _caller="owner")

    # Out of the list the tree shows, and out of the one select picks from.
    assert _list(tmp_path)["roles"] == []

    result = _list(tmp_path, role_name="Physics Modeller")

    (role,) = result["roles"]
    assert role["name"] == "physics_modeller"
    assert role["archived"] is True
    assert role["selectable"] is False
    assert role["skills"] == ["physics"]
    assert [entry["action"] for entry in role["journal"]] == ["archived"]


@verifies("COM-082")
def test_a_read_by_an_unknown_name_says_so(tmp_path) -> None:
    """"""
    _stored(tmp_path)

    result = _list(tmp_path, role_name="no_such_role")

    assert result["status"] == "error"
    assert result["code"] == "unknown_role"


@verifies("WID-042")
def test_the_read_says_whether_the_reader_may_flip_the_switch(tmp_path) -> None:
    """The widget renders the switch disabled for a caller the switch refuses.

    Same resolution as the switch itself, so the two cannot disagree: the
    owner is told it may flip, an agent — and a call that named no caller at
    all — is told it may not, and the roles are listed either way, since
    reading is open to everyone.


    """
    _stored(tmp_path)

    assert _list(tmp_path, _caller=OWNER_CALLER)["caller_is_owner"] is True

    for caller in ("project-mgr", "mcp-anonymous", ""):
        result = _list(tmp_path, _caller=caller)
        assert result["caller_is_owner"] is False, caller
        assert len(result["roles"]) == 1, caller

    assert _list(tmp_path)["caller_is_owner"] is False


@verifies("WID-042")
def test_the_read_resolves_the_caller_the_server_set_for_the_call(tmp_path) -> None:
    """"""
    _stored(tmp_path)

    set_tool_caller(OWNER_CALLER, str(tmp_path))
    assert _list(tmp_path)["caller_is_owner"] is True

    set_tool_caller("project-mgr", str(tmp_path))
    assert _list(tmp_path)["caller_is_owner"] is False


@verifies("WID-042")
def test_a_project_with_nothing_composed_reads_as_no_roles(tmp_path) -> None:
    """"""
    assert _list(tmp_path)["roles"] == []


@verifies("WID-042")
def test_the_read_needs_a_project(tmp_path) -> None:
    """"""
    result = handle_system_command({"command": "list_composed_roles"})

    assert result["status"] == "error"
    assert "project_path" in result["message"]
