"""WID-042 end to end: a composed role's whole life in the Agents tree.

Where :mod:`tests.delegation.test_role_switch` and
:mod:`tests.delegation.test_role_selection` each check one door of WID-042 in
isolation — the tool wrapper, the search over :class:`AgentsTree` — this
module walks the same door frame the owner and the ``delegate`` skill actually
use it through, as one story rather than as separate units:

1. A task nothing in the tree covers composes a role
   (:func:`~src.agents.project_manager.task_role.compose_role_for_task`), and
   the ``list_composed_roles`` MCP tool — the read side of the Agents tree
   widget — shows it marked ``composed`` with a link to the ``team/composed``
   line that justifies it. A second, identical task is delegated to that very
   role (COM-081's reuse).
2. The owner switches the role off through the ``set_composed_role_state``
   tool. The record stays in ``agents.composed.yaml`` exactly as it was
   (skills, purpose, provenance), it drops out of
   :attr:`AgentsTree.selectable`, and the *third* occurrence of the same task
   is not handed back to it — the Project Manager composes a fresh role for
   the same competence instead, because the one the task was made for will not
   take work while it is off.
3. An agent — over the tool boundary and over
   :func:`~src.delegation.role_switch.set_composed_role_state` directly —
   cannot flip either flag; both attempts change nothing and leave no new
   journal line.
4. The owner archives the role. It is hidden from ``list_composed_roles`` by
   default, present once ``include_archived`` asks for it, and always
   reachable by ``role_name`` — the direct read WID-042's own restoration UI
   needs to work at all.




"""

from __future__ import annotations

from pathlib import Path

from src.agents.project_manager.task_role import (
    TaskRoleOutcome,
    compose_role_for_task,
    delegate_to_task_role,
)
from src.delegation import Subtask, decompose
from src.delegation.composed_journal import ComposedAction, read_journal
from src.delegation.role_selection import AgentsTree
from src.delegation.role_spec import (
    COMPOSED_JOURNAL_KIND,
    Author,
    OwnerOnlyError,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
)
from src.delegation.role_store import load_composed_roles
from src.delegation.role_switch import set_composed_role_state as switch_state
from src.delegation.skill_catalog_service import (
    SkillCatalogService,
    SkillSecurityPolicy,
)
from src.mcp.system_tools import handle_system_command
from src.tracing import implements_module

implements_module("WID-042", "COM-081", "COM-082")


TASK = "model the thermal physics of the reactor vessel"


def _service() -> SkillCatalogService:
    """A catalog holding the one domain skill the task needs, marked safe."""
    return SkillCatalogService(
        source=SkillCatalog(
            entries=(
                SkillCatalogEntry(
                    name="physics",
                    description="physics modelling of thermal processes",
                    tools=("compute",),
                    verdict=SkillScanVerdict.SAFE,
                ),
            )
        ),
        policy=SkillSecurityPolicy(),
    )


def _list_roles(tmp_path: Path, **arguments: object) -> dict:
    return handle_system_command(
        {
            "command": "list_composed_roles",
            "project_path": str(tmp_path),
            "_caller": "owner",
            **arguments,
        }
    )


def _set_state_tool(
    tmp_path: Path, role_name: str, *, caller: str, **flags: object
) -> dict:
    return handle_system_command(
        {
            "command": "set_composed_role_state",
            "project_path": str(tmp_path),
            "role_name": role_name,
            "_caller": caller,
            **flags,
        }
    )


def _delegate(tmp_path: Path) -> tuple:
    cycle = decompose(
        TASK,
        (Subtask(id="S1", goal=TASK, readiness_criteria=("the model converges",)),),
    )
    return delegate_to_task_role(cycle, tmp_path, service=_service())


def test_composed_role_lifecycle_end_to_end(tmp_path: Path) -> None:
    # ── 1. composed, shown in the tree with its mark and its journal link ──
    composition = compose_role_for_task(tmp_path, TASK, service=_service())
    assert composition.outcome is TaskRoleOutcome.COMPOSED
    role_name = composition.role_name
    assert composition.entry is not None

    listing = _list_roles(tmp_path)
    assert listing["status"] == "ok"
    assert listing["caller_is_owner"] is True
    (widget_row,) = [row for row in listing["roles"] if row["name"] == role_name]
    assert widget_row["composed"] is True
    assert widget_row["enabled"] is True
    assert widget_row["selectable"] is True
    expected_ref = f"{COMPOSED_JOURNAL_KIND}#{composition.entry.seq}"
    assert widget_row["journal_ref"] == expected_ref
    assert [entry["action"] for entry in widget_row["journal"]] == [
        ComposedAction.CREATED.value
    ]
    assert widget_row["journal"][0]["justification"]

    # A repeat of the same task is delegated to that role rather than
    # composing a second record (COM-081's reuse).
    moved, second = _delegate(tmp_path)
    assert second.outcome is TaskRoleOutcome.REUSED
    assert second.role_name == role_name
    assert moved.current is not None
    assert moved.current.role == role_name

    # ── 2. the owner switches it off: excluded from select, RoleSpec kept ──
    stored_before = load_composed_roles(tmp_path)[role_name]

    off = _set_state_tool(tmp_path, role_name, caller="owner", enabled=False)
    assert off == {
        "status": "ok",
        "role_name": role_name,
        "enabled": False,
        "archived": False,
        "selectable": False,
    }

    stored_after = load_composed_roles(tmp_path)[role_name]
    assert stored_after.owner_enabled is False
    assert stored_after.skill_names == stored_before.skill_names
    assert stored_after.purpose == stored_before.purpose
    assert stored_after.provenance == stored_before.provenance

    tree = AgentsTree.from_roles(composed=load_composed_roles(tmp_path))
    assert role_name not in [candidate.name for candidate in tree.selectable]
    assert tree.get(role_name) is not None, "the tree still answers by name"

    # A third occurrence of the very task the role was composed for is not
    # handed back to it: the role stays out of work while it is off, and a
    # fresh role is composed for the same competence instead.
    _, third = _delegate(tmp_path)
    assert third.outcome is TaskRoleOutcome.COMPOSED
    assert third.role_name != role_name

    journal = read_journal(tmp_path)
    actions = [entry.action for entry in journal if entry.role_name == role_name]
    assert actions == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
        ComposedAction.DISABLED,
    ]

    # ── 3. an agent cannot flip the switch, over either door ──
    try:
        switch_state(tmp_path, role_name, enabled=True, author=Author.AGENT)
        raise AssertionError("an agent's flip should have been refused")
    except OwnerOnlyError:
        pass

    denied = _set_state_tool(tmp_path, role_name, caller="some-agent-key", enabled=True)
    assert denied["status"] == "error"
    assert denied["code"] == "owner_only"

    still_off = load_composed_roles(tmp_path)[role_name]
    assert still_off.owner_enabled is False, "the agent's attempts changed nothing"
    journal_after_denial = read_journal(tmp_path)
    actions_after_denial = [
        entry.action for entry in journal_after_denial if entry.role_name == role_name
    ]
    assert actions_after_denial == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
        ComposedAction.DISABLED,
    ]

    # ── 4. archived roles are hidden by default, until the filter asks ──
    archived = _set_state_tool(tmp_path, role_name, caller="owner", archived=True)
    assert archived == {
        "status": "ok",
        "role_name": role_name,
        "enabled": False,
        "archived": True,
        "selectable": False,
    }

    default_listing = _list_roles(tmp_path)
    assert role_name not in [row["name"] for row in default_listing["roles"]]

    with_archived = _list_roles(tmp_path, include_archived=True)
    (archived_row,) = [
        row for row in with_archived["roles"] if row["name"] == role_name
    ]
    assert archived_row["archived"] is True
    assert archived_row["selectable"] is False

    direct_read = _list_roles(tmp_path, role_name=role_name)
    assert direct_read["status"] == "ok"
    assert [row["name"] for row in direct_read["roles"]] == [role_name]


def test_a_switch_aimed_at_an_unknown_role_via_the_tool_is_reported(
    tmp_path: Path,
) -> None:
    compose_role_for_task(tmp_path, TASK, service=_service())

    response = _set_state_tool(tmp_path, "not-a-role", caller="owner", enabled=False)

    assert response == {
        "status": "error",
        "code": "unknown_role",
        "message": response["message"],
    }
    assert "not_a_role" in response["message"]


def test_the_switch_refuses_before_reading_the_file_for_an_unknown_project(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "not-a-project"
    try:
        switch_state(missing, "whatever", enabled=False, author=Author.AGENT)
        raise AssertionError("an agent's flip should have been refused")
    except OwnerOnlyError:
        pass
    assert not missing.exists(), "a refused agent call never even reads the project"
