"""Tests for COM-082's ``team/composed`` journal and the role's owner.

What a record holds (moment, manager, role, skills, justification), what it
cannot be written without, the append-only file beside
``agents.composed.yaml``, and the fact that an archived role stays visible
here while it is gone from the tree and from ``select``.

Beside them COM-080's rationale: the trigger the decision was taken on, the
skills it had to cover and the diff it made to the role — written, read back,
and absent from a line that predates them.

And COM-081's three additions: the task a decision was taken over, the reuse
and the escalation (the record that names no role), the rotation that bounds
the file without dropping a record, and the filtered, paged reading a UI works
from.
"""

from __future__ import annotations

import json

import pytest
import yaml

from src.delegation.composed_journal import (
    COMPOSED_JOURNAL_ARCHIVE_FILE_NAME,
    COMPOSED_JOURNAL_FILE_NAME,
    COMPOSED_JOURNAL_KIND,
    ComposedAction,
    ComposedJournalEntry,
    ComposedJournalError,
    ComposedTrigger,
    DecisionAuthor,
    ManagerRole,
    RoleDiff,
    append_entry,
    composed_journal_archive_path,
    composed_journal_path,
    entries_for_role,
    entries_for_task,
    entry_for_escalation,
    entry_for_role,
    filter_entries,
    read_journal,
    read_journal_page,
    rotate_journal,
)
from src.delegation.role_composer import decide_role_strategy
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    OwnerOnlyError,
    RoleSpec,
    set_archived,
    set_owner,
    task_key,
)
from src.delegation.role_store import (
    COMPOSED_ROLES_KEY,
    composed_roles_path,
    load_composed_roles,
    migrate_composed_roles,
    save_composed_roles,
    selectable_roles,
)
from src.delegation.role_vector import RoleVector, SkillVector
from src.mcp.system_tools import handle_system_command

_PM = DecisionAuthor(role=ManagerRole.PROJECT_MANAGER, name="pm-1")
_WHY = "no role covers physics modelling: gap closed"


def _role(name: str = "physics_modeller") -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose="model the physics of the domain",
        skills=(
            AttachedSkill(name="physics", tools=("Solver",)),
            AttachedSkill(name="plotting", tools=("Plot",)),
        ),
    )


def _entry(**overrides) -> ComposedJournalEntry:
    fields = {
        "action": ComposedAction.CREATED,
        "author": _PM,
        "role_name": "physics_modeller",
        "skills": ("physics", "plotting"),
        "justification": _WHY,
    }
    fields.update(overrides)
    return ComposedJournalEntry(**fields)


# ── what a record holds ────────────────────────────────────────────────


def test_a_record_holds_the_five_fields_the_journal_is_for() -> None:
    entry = _entry(ts="2026-09-24T10:00:00.000Z")

    assert entry.kind == COMPOSED_JOURNAL_KIND == "team/composed"
    assert entry.ts == "2026-09-24T10:00:00.000Z"
    assert entry.author == _PM
    assert entry.role_name == "physics_modeller"
    assert entry.skills == ("physics", "plotting")
    assert entry.justification == _WHY


def test_a_record_is_built_from_the_role_it_is_about() -> None:
    entry = entry_for_role(
        _role(),
        action=ComposedAction.CREATED,
        author=_PM,
        justification=_WHY,
    )

    assert entry.role_name == "physics_modeller"
    assert entry.skills == ("physics", "plotting")
    assert entry.action is ComposedAction.CREATED


def test_the_four_events_and_the_way_back_are_all_recordable() -> None:
    assert {action.value for action in ComposedAction} == {
        "created",
        "updated",
        "disabled",
        "archived",
        "restored",
        # COM-109's deduplication is a lifecycle decision like the rest
        "merged",
        # COM-081's two outcomes that compose nothing and still decide
        "reused",
        "escalated",
    }


def test_only_the_two_managers_may_author_a_decision() -> None:
    assert {role.value for role in ManagerRole} == {
        "product-manager",
        "delivery-coordinator",
    }
    with pytest.raises(ValueError):
        DecisionAuthor(role="developer")


def test_the_role_and_its_skills_are_canonical() -> None:
    entry = _entry(role_name="Physics Modeller", skills=("Physics", "physics", " "))

    assert entry.role_name == "physics_modeller"
    assert entry.skills == ("physics",)


# ── the rationale a decision carries (COM-080) ─────────────────────────


def test_a_composition_records_its_trigger_gap_and_resulting_role() -> None:
    entry = entry_for_role(
        _role(),
        action=ComposedAction.CREATED,
        author=_PM,
        justification=_WHY,
        trigger=ComposedTrigger.INIT,
        required_skills=("Physics",),
        previous_skills=(),
    )

    assert entry.trigger is ComposedTrigger.INIT
    # The required skills are canonical, like the role's own.
    assert entry.required_skills == ("physics",)
    # Composed from nothing: everything the role holds is an addition.
    assert entry.diff.added == ("physics", "plotting")
    assert entry.diff.removed == ()
    assert not entry.diff.is_empty


def test_an_extension_records_only_the_skills_the_gap_added() -> None:
    entry = entry_for_role(
        _role(),
        action=ComposedAction.UPDATED,
        author=_PM,
        justification=_WHY,
        trigger=ComposedTrigger.COVERAGE_GAP,
        required_skills=("plotting",),
        previous_skills=("physics",),
    )

    assert entry.trigger is ComposedTrigger.COVERAGE_GAP
    assert entry.diff.added == ("plotting",)
    assert entry.diff.removed == ()
    assert str(entry.diff) == "+plotting"


def test_a_recomposition_that_dropped_a_skill_says_so() -> None:
    diff = RoleDiff.between(("physics", "Thermal"), ("physics", "plotting"))

    assert diff.added == ("plotting",)
    assert diff.removed == ("thermal",)
    assert str(diff) == "+plotting, -thermal"


def test_a_decision_that_does_not_touch_the_skills_claims_no_diff() -> None:
    entry = entry_for_role(
        _role(),
        action=ComposedAction.ARCHIVED,
        author=_PM,
        justification="was not used",
        trigger=ComposedTrigger.ARCHIVAL,
    )

    assert entry.trigger is ComposedTrigger.ARCHIVAL
    assert entry.diff.is_empty
    assert str(entry.diff) == "no change"


def test_the_trigger_is_one_of_the_paths_that_change_the_team() -> None:
    assert {trigger.value for trigger in ComposedTrigger} == {
        "init",
        "coverage-gap",
        "archival",
    }
    with pytest.raises(ValueError):
        _entry(trigger="whenever")


def test_a_decision_outside_those_paths_leaves_the_trigger_unset() -> None:
    entry = _entry()

    assert entry.trigger is None
    assert entry.required_skills == ()
    assert entry.diff.is_empty


def test_the_rationale_survives_the_file(tmp_path) -> None:
    stored = append_entry(
        tmp_path,
        _entry(
            trigger=ComposedTrigger.COVERAGE_GAP,
            required_skills=("physics", "plotting"),
            diff=RoleDiff(added=("plotting",)),
        ),
    )

    (read_back,) = read_journal(tmp_path)
    assert read_back == stored
    assert read_back.trigger is ComposedTrigger.COVERAGE_GAP
    assert read_back.required_skills == ("physics", "plotting")
    assert read_back.diff.added == ("plotting",)
    # And the moment the decision was taken, which the file stamps.
    assert read_back.ts.endswith("Z")

    line = json.loads(
        composed_journal_path(tmp_path).read_text(encoding="utf-8").splitlines()[0]
    )
    assert line["trigger"] == "coverage-gap"
    assert line["required_skills"] == ["physics", "plotting"]
    assert line["diff"] == {"added": ["plotting"], "removed": []}


def test_a_line_written_before_the_rationale_existed_still_reads(tmp_path) -> None:
    composed_journal_path(tmp_path).write_text(
        json.dumps(
            {
                "seq": 1,
                "ts": "2026-09-24T10:00:00.000Z",
                "kind": COMPOSED_JOURNAL_KIND,
                "action": "created",
                "author": {"role": "product-manager", "name": ""},
                "role_name": "physics_modeller",
                "skills": ["physics"],
                "justification": _WHY,
            }
        )
        + "\n",
        encoding="utf-8",
    )

    (entry,) = read_journal(tmp_path)

    assert entry.trigger is None
    assert entry.required_skills == ()
    assert entry.diff.is_empty


def test_the_applied_rule_survives_the_file_and_reaches_the_tool(tmp_path) -> None:
    decision = decide_role_strategy(
        SkillVector(skills=("physics", "plotting", "meshing")),
        RoleVector(name="analyst", skills=SkillVector(skills=("physics",))),
    )
    stored = append_entry(
        tmp_path,
        entry_for_role(
            _role(),
            action=ComposedAction.CREATED,
            author=_PM,
            justification=_WHY,
            trigger=ComposedTrigger.COVERAGE_GAP,
            required_skills=("physics", "plotting", "meshing"),
            previous_skills=(),
            decision=decision.rationale,
        ),
    )

    (read_back,) = read_journal(tmp_path)
    assert read_back == stored
    assert read_back.decision == decision.rationale

    line = json.loads(
        composed_journal_path(tmp_path).read_text(encoding="utf-8").splitlines()[0]
    )
    assert line["decision"]["condition"] == "gap_share"
    assert line["decision"]["gap_size"] == 2
    assert line["decision"]["max_missing_share"] == 0.5
    assert line["decision"]["proximity_metric"] == "skill_jaccard"

    (answered,) = _read(tmp_path)["entries"]
    assert answered["decision"] == line["decision"]


def test_a_record_the_rule_did_not_decide_carries_no_condition(tmp_path) -> None:
    append_entry(tmp_path, _entry())

    (read_back,) = read_journal(tmp_path)

    assert read_back.decision is None
    assert _read(tmp_path)["entries"][0]["decision"] is None


def test_a_decision_that_is_not_a_mapping_is_reported(tmp_path) -> None:
    composed_journal_path(tmp_path).write_text(
        json.dumps({**_entry().to_json_dict(), "seq": 1, "decision": "gap_size"})
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ComposedJournalError, match="decision"):
        read_journal(tmp_path)


def test_a_diff_that_is_not_a_mapping_is_reported(tmp_path) -> None:
    composed_journal_path(tmp_path).write_text(
        json.dumps({**_entry().to_json_dict(), "seq": 1, "diff": "+physics"}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ComposedJournalError, match="diff"):
        read_journal(tmp_path)


# ── what cannot be written ─────────────────────────────────────────────


def test_a_record_without_a_justification_is_not_written(tmp_path) -> None:
    with pytest.raises(ComposedJournalError, match="justification"):
        append_entry(tmp_path, _entry(justification="   "))

    assert not composed_journal_path(tmp_path).exists()


def test_a_record_without_an_author_is_not_written(tmp_path) -> None:
    with pytest.raises(ComposedJournalError, match="author"):
        append_entry(tmp_path, _entry(author=None))

    assert not composed_journal_path(tmp_path).exists()


def test_a_record_of_another_kind_is_refused() -> None:
    with pytest.raises(ValueError):
        _entry(kind="team/other")


# ── the append-only file beside agents.composed.yaml ───────────────────


def test_the_journal_sits_beside_the_composed_roles_file(tmp_path) -> None:
    journal = composed_journal_path(tmp_path)

    assert journal.parent == composed_roles_path(tmp_path).parent
    assert journal.name == COMPOSED_JOURNAL_FILE_NAME


def test_an_appended_record_reads_back_with_its_seq_and_moment(tmp_path) -> None:
    stored = append_entry(tmp_path, _entry())

    assert stored.seq == 1
    assert stored.ts.endswith("Z") and stored.ts

    assert read_journal(tmp_path) == (stored,)


def test_a_caller_that_knows_the_moment_keeps_it(tmp_path) -> None:
    stored = append_entry(tmp_path, _entry(ts="2026-09-24T10:00:00.000Z"))

    assert stored.ts == "2026-09-24T10:00:00.000Z"


def test_appending_never_rewrites_what_is_already_there(tmp_path) -> None:
    first = append_entry(tmp_path, _entry())
    second = append_entry(
        tmp_path, _entry(action=ComposedAction.ARCHIVED, justification="not needed")
    )

    assert (first.seq, second.seq) == (1, 2)
    lines = composed_journal_path(tmp_path).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["seq"] == 1
    assert json.loads(lines[0])["justification"] == _WHY
    assert read_journal(tmp_path) == (first, second)


def test_an_absent_journal_is_an_empty_one(tmp_path) -> None:
    assert read_journal(tmp_path) == ()


def test_a_line_the_schema_does_not_describe_is_reported(tmp_path) -> None:
    append_entry(tmp_path, _entry())
    with composed_journal_path(tmp_path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"seq": 2, "whatever": 1}) + "\n")

    with pytest.raises(ComposedJournalError, match="line 2"):
        read_journal(tmp_path)


def test_a_broken_line_is_reported_rather_than_skipped(tmp_path) -> None:
    composed_journal_path(tmp_path).write_text("{not json\n", encoding="utf-8")

    with pytest.raises(ComposedJournalError, match="line 1"):
        read_journal(tmp_path)


def test_a_record_round_trips_through_its_json(tmp_path) -> None:
    entry = append_entry(tmp_path, _entry())

    assert ComposedJournalEntry.from_json_dict(entry.to_json_dict()) == entry


# ── an archived role keeps its history (COM-082) ───────────────────────


def test_an_archived_role_is_out_of_select_and_still_in_the_journal(tmp_path) -> None:
    role = _role()
    append_entry(
        tmp_path,
        entry_for_role(
            role, action=ComposedAction.CREATED, author=_PM, justification=_WHY
        ),
    )
    archived = set_archived(role, True, author=Author.HUMAN)
    append_entry(
        tmp_path,
        entry_for_role(
            archived,
            action=ComposedAction.ARCHIVED,
            author=_PM,
            justification="was not used in delegation for longer than the threshold",
        ),
    )
    save_composed_roles(tmp_path, [archived])

    assert selectable_roles(load_composed_roles(tmp_path)) == {}

    history = entries_for_role(read_journal(tmp_path), "Physics Modeller")
    assert [entry.action for entry in history] == [
        ComposedAction.CREATED,
        ComposedAction.ARCHIVED,
    ]
    assert history[-1].justification.startswith("was not used")

    only_archived = entries_for_role(
        read_journal(tmp_path), "physics_modeller", actions=(ComposedAction.ARCHIVED,)
    )
    assert len(only_archived) == 1


def test_the_journal_of_another_role_is_not_mixed_in(tmp_path) -> None:
    append_entry(tmp_path, _entry())
    append_entry(tmp_path, _entry(role_name="plotter"))

    assert len(entries_for_role(read_journal(tmp_path), "plotter")) == 1


# ── the role's owner (COM-082) ─────────────────────────────────────────


def test_a_role_is_owned_by_nobody_in_particular_until_it_is_said() -> None:
    assert _role().owner == ""


def test_only_the_owner_names_the_owner() -> None:
    role = _role()

    with pytest.raises(OwnerOnlyError, match="owner"):
        set_owner(role, "vf", author=Author.AGENT)

    assert set_owner(role, " vf ", author=Author.HUMAN).owner == "vf"


def test_the_owner_survives_the_file_and_the_archiving(tmp_path) -> None:
    owned = set_owner(_role(), "vf", author=Author.HUMAN)
    archived = set_archived(owned, True, author=Author.HUMAN)

    save_composed_roles(tmp_path, [archived])
    stored = load_composed_roles(tmp_path)["physics_modeller"]

    assert stored == archived
    assert stored.owner == "vf"
    assert set_archived(stored, False, author=Author.HUMAN) == owned


# ── an older file gains archived: false and an owner ───────────────────


def test_migrating_an_older_record_gives_it_archived_false_and_an_owner(
    tmp_path,
) -> None:
    composed_roles_path(tmp_path).write_text(
        yaml.safe_dump(
            {
                COMPOSED_ROLES_KEY: {
                    "physics_modeller": {
                        "purpose": "model the physics",
                        "skills": [{"name": "physics", "tools": ["Solver"]}],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    assert migrate_composed_roles(tmp_path) == ("physics_modeller",)

    record = yaml.safe_load(composed_roles_path(tmp_path).read_text(encoding="utf-8"))[
        COMPOSED_ROLES_KEY
    ]["physics_modeller"]
    assert record["archived"] is False
    assert record["owner"] == ""

    assert migrate_composed_roles(tmp_path) == ()


# ── the task a decision was taken over (COM-081) ───────────────────────

_TASK = "model the thermal physics of the reactor vessel"


def test_a_record_carries_the_task_as_worded_and_canonically() -> None:
    entry = entry_for_role(
        _role(),
        action=ComposedAction.CREATED,
        author=_PM,
        justification=_WHY,
        task=f"  {_TASK}  ",
    )

    assert entry.task == _TASK
    assert entry.task_id == task_key(_TASK)


def test_a_task_reference_survives_the_file(tmp_path) -> None:
    stored = append_entry(tmp_path, _entry(task=_TASK))

    (read_back,) = read_journal(tmp_path)
    assert read_back == stored
    assert read_back.task_id == task_key(_TASK)

    line = json.loads(
        composed_journal_path(tmp_path).read_text(encoding="utf-8").splitlines()[0]
    )
    assert line["task"] == _TASK
    assert line["task_id"] == task_key(_TASK)


def test_a_decision_about_no_task_at_all_carries_no_reference() -> None:
    assert (_entry().task, _entry().task_id) == ("", "")


def test_the_records_about_one_task_are_found_however_it_is_worded(tmp_path) -> None:
    append_entry(tmp_path, _entry(action=ComposedAction.CREATED, task=_TASK))
    append_entry(tmp_path, _entry(action=ComposedAction.REUSED, task=_TASK.upper()))
    append_entry(tmp_path, _entry(task="something else entirely"))

    history = entries_for_task(read_journal(tmp_path), _TASK)

    assert [entry.action for entry in history] == [
        ComposedAction.CREATED,
        ComposedAction.REUSED,
    ]
    assert (
        len(
            entries_for_task(
                read_journal(tmp_path), _TASK, actions=(ComposedAction.REUSED,)
            )
        )
        == 1
    )


# ── the escalation, the record that names no role (COM-081) ────────────


def test_an_escalation_records_the_task_the_reason_and_no_role(tmp_path) -> None:
    stored = append_entry(
        tmp_path,
        entry_for_escalation(
            _TASK,
            author=_PM,
            justification="skill 'physics' blocked as dangerous",
            required_skills=("Physics", "physics"),
        ),
    )

    assert stored.action is ComposedAction.ESCALATED
    assert stored.role_name == ""
    assert stored.skills == ()
    assert stored.task_id == task_key(_TASK)
    assert stored.required_skills == ("physics",)

    (read_back,) = read_journal(tmp_path)
    assert read_back == stored


def test_an_escalation_still_needs_its_reason(tmp_path) -> None:
    with pytest.raises(ComposedJournalError, match="justification"):
        append_entry(
            tmp_path, entry_for_escalation(_TASK, author=_PM, justification=" ")
        )

    assert not composed_journal_path(tmp_path).exists()


def test_an_escalation_is_in_no_role_s_history(tmp_path) -> None:
    append_entry(tmp_path, _entry(task=_TASK))
    append_entry(
        tmp_path,
        entry_for_escalation(_TASK, author=_PM, justification="catalog holds no skill"),
    )

    assert len(entries_for_role(read_journal(tmp_path), "physics_modeller")) == 1
    assert len(entries_for_task(read_journal(tmp_path), _TASK)) == 2


# ── rotation: the journal is bounded, nothing is dropped (COM-081) ─────


def _fill(tmp_path, count: int) -> None:
    for number in range(count):
        append_entry(
            tmp_path,
            _entry(task=f"task {number}"),
            rotation_limit=10_000,
            rotation_keep=10_000,
        )


def test_a_journal_under_the_limit_is_left_alone(tmp_path) -> None:
    _fill(tmp_path, 5)

    assert rotate_journal(tmp_path, limit=5, keep=2) == 0
    assert not composed_journal_archive_path(tmp_path).exists()
    assert len(read_journal(tmp_path)) == 5


def test_rotation_moves_the_oldest_records_into_the_archive(tmp_path) -> None:
    _fill(tmp_path, 12)

    assert rotate_journal(tmp_path, limit=10, keep=4) == 8

    live = read_journal(tmp_path)
    assert [entry.seq for entry in live] == [9, 10, 11, 12]

    whole = read_journal(tmp_path, include_archived=True)
    assert [entry.seq for entry in whole] == list(range(1, 13))
    assert composed_journal_archive_path(tmp_path).name == (
        COMPOSED_JOURNAL_ARCHIVE_FILE_NAME
    )


def test_appending_rotates_the_journal_once_it_outgrows_the_limit(tmp_path) -> None:
    for number in range(6):
        append_entry(
            tmp_path, _entry(task=f"task {number}"), rotation_limit=4, rotation_keep=2
        )

    # The fifth line crossed the limit and rotated down to two; the sixth
    # fits under it again, so the live file holds the three newest records.
    assert [entry.seq for entry in read_journal(tmp_path)] == [4, 5, 6]
    assert [entry.seq for entry in read_journal(tmp_path, include_archived=True)] == [
        1,
        2,
        3,
        4,
        5,
        6,
    ]


def test_a_record_appended_after_a_rotation_keeps_the_numbering(tmp_path) -> None:
    _fill(tmp_path, 3)
    rotate_journal(tmp_path, limit=1, keep=0)

    assert read_journal(tmp_path) == ()
    assert append_entry(tmp_path, _entry()).seq == 4


def test_a_record_left_in_both_files_by_a_crash_is_read_once(tmp_path) -> None:
    _fill(tmp_path, 3)
    # The archive is written before the live file is shortened: a crash in
    # between leaves the records in both.
    composed_journal_archive_path(tmp_path).write_text(
        composed_journal_path(tmp_path).read_text(encoding="utf-8"), encoding="utf-8"
    )

    assert [entry.seq for entry in read_journal(tmp_path, include_archived=True)] == [
        1,
        2,
        3,
    ]


def test_an_archived_record_is_out_of_the_live_journal_only(tmp_path) -> None:
    _fill(tmp_path, 3)
    rotate_journal(tmp_path, limit=2, keep=1)

    assert entries_for_task(read_journal(tmp_path), "task 0") == ()
    assert (
        len(entries_for_task(read_journal(tmp_path, include_archived=True), "task 0"))
        == 1
    )


def test_a_rotation_that_keeps_nothing_at_all_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="limit"):
        rotate_journal(tmp_path, limit=0)
    with pytest.raises(ValueError, match="keep"):
        rotate_journal(tmp_path, keep=-1)


# ── the reading API a UI works from (COM-081) ──────────────────────────


def test_a_page_holds_the_newest_records_first(tmp_path) -> None:
    _fill(tmp_path, 5)

    page = read_journal_page(tmp_path, limit=2)

    assert [entry.seq for entry in page.entries] == [5, 4]
    assert (page.total, page.offset, page.limit) == (5, 0, 2)
    assert page.has_more


def test_the_next_page_continues_where_the_first_ended(tmp_path) -> None:
    _fill(tmp_path, 5)

    page = read_journal_page(tmp_path, limit=2, offset=4)

    assert [entry.seq for entry in page.entries] == [1]
    assert page.total == 5
    assert not page.has_more


def test_a_page_without_a_limit_holds_every_match(tmp_path) -> None:
    _fill(tmp_path, 3)

    assert len(read_journal_page(tmp_path, limit=0).entries) == 3


def test_a_page_is_filtered_by_role_by_task_and_by_action(tmp_path) -> None:
    append_entry(tmp_path, _entry(task=_TASK))
    append_entry(
        tmp_path, _entry(action=ComposedAction.REUSED, task=_TASK, role_name="plotter")
    )
    append_entry(
        tmp_path,
        entry_for_escalation(
            "another task", author=_PM, justification="skill is quarantined"
        ),
    )

    by_role = read_journal_page(tmp_path, role="Plotter")
    assert [entry.role_name for entry in by_role.entries] == ["plotter"]

    by_task = read_journal_page(tmp_path, task=_TASK)
    assert by_task.total == 2

    escalations = read_journal_page(tmp_path, actions=(ComposedAction.ESCALATED,))
    assert [entry.task for entry in escalations.entries] == ["another task"]

    both = read_journal_page(
        tmp_path, task=_TASK, actions=(ComposedAction.REUSED,), role="plotter"
    )
    assert both.total == 1


def test_a_page_reaches_the_archive_when_it_is_asked_to(tmp_path) -> None:
    _fill(tmp_path, 4)
    rotate_journal(tmp_path, limit=2, keep=1)

    assert read_journal_page(tmp_path).total == 1
    whole = read_journal_page(tmp_path, include_archived=True)
    assert whole.total == 4
    assert whole.include_archived


def test_a_page_of_a_journal_nobody_has_written_is_empty(tmp_path) -> None:
    page = read_journal_page(tmp_path)

    assert page.entries == () and page.total == 0 and not page.has_more


def test_a_page_outside_the_journal_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError, match="limit"):
        read_journal_page(tmp_path, limit=-1)
    with pytest.raises(ValueError, match="offset"):
        read_journal_page(tmp_path, offset=-1)


def test_the_filters_narrow_the_journal_together(tmp_path) -> None:
    entries = (
        _entry(task=_TASK),
        _entry(action=ComposedAction.REUSED, task=_TASK),
        _entry(action=ComposedAction.REUSED, task="another", role_name="plotter"),
    )

    assert len(filter_entries(entries)) == 3
    assert len(filter_entries(entries, role="physics_modeller")) == 2
    assert len(filter_entries(entries, actions=(ComposedAction.REUSED,))) == 2
    assert (
        len(
            filter_entries(
                entries, role="physics_modeller", actions=(ComposedAction.REUSED,)
            )
        )
        == 1
    )
    assert filter_entries(entries, task="nothing like it") == ()


# ── the same reading, through the tool a UI calls (COM-081) ────────────


def _read(tmp_path, **arguments) -> dict:
    return handle_system_command(
        {
            "command": "read_composed_journal",
            "project_path": str(tmp_path),
            **arguments,
        }
    )


def test_the_tool_answers_with_the_journal_newest_first(tmp_path) -> None:
    append_entry(tmp_path, _entry(task=_TASK))
    append_entry(tmp_path, _entry(action=ComposedAction.REUSED, task=_TASK))

    answer = _read(tmp_path)

    assert answer["status"] == "ok"
    assert answer["total"] == 2
    assert not answer["has_more"]
    assert [entry["action"] for entry in answer["entries"]] == ["reused", "created"]
    first = answer["entries"][0]
    assert first["task"] == _TASK
    assert first["task_id"] == task_key(_TASK)
    assert first["role_name"] == "physics_modeller"
    assert first["ref"] == f"{COMPOSED_JOURNAL_KIND}#2"
    assert first["justification"] == _WHY
    assert first["author"] == "delivery-coordinator (pm-1)"


def test_the_tool_filters_and_pages(tmp_path) -> None:
    append_entry(tmp_path, _entry(task=_TASK))
    append_entry(tmp_path, _entry(action=ComposedAction.REUSED, task=_TASK))
    append_entry(
        tmp_path,
        entry_for_escalation("another task", author=_PM, justification="no such skill"),
    )

    escalations = _read(tmp_path, action="escalated")
    assert [entry["task"] for entry in escalations["entries"]] == ["another task"]
    assert escalations["entries"][0]["role_name"] == ""

    by_role = _read(tmp_path, role_name="physics_modeller", limit=1)
    assert by_role["total"] == 2
    assert by_role["has_more"]
    assert len(by_role["entries"]) == 1

    by_task = _read(tmp_path, task=_TASK.upper(), action=["created", "reused"])
    assert by_task["total"] == 2


def test_the_tool_reaches_the_archive_only_when_asked(tmp_path) -> None:
    _fill(tmp_path, 4)
    rotate_journal(tmp_path, limit=2, keep=1)

    assert _read(tmp_path)["total"] == 1
    whole = _read(tmp_path, include_archived=True)
    assert whole["total"] == 4
    assert whole["include_archived"]


def test_the_tool_refuses_an_action_the_journal_does_not_record(tmp_path) -> None:
    answer = _read(tmp_path, action="invented")

    assert answer["status"] == "error"
    assert answer["code"] == "unknown_action"


def test_the_tool_needs_a_project(tmp_path) -> None:
    answer = handle_system_command({"command": "read_composed_journal"})

    assert answer["status"] == "error"
    assert "project_path" in answer["message"]
