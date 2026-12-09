"""Tests for ENT-007's RoleSpec: its four rules and its round trip (COM-080).

The composed role's own two fields — ``provenance`` and ``owner_enabled`` —
the schema the stored record is read back under, and the reuse lookup that
keeps the same task from composing a second role, are COM-081's.

The ``composed`` mark, the ``team/composed`` link, the owner's switch as a
state (never a deletion), the archive flag and the defaults an older file
gains are WID-042's.
"""

from __future__ import annotations

import pytest
import yaml

from src.delegation import role_store
from src.delegation.role_spec import (
    SOUL_WRITE_REJECTED_KIND,
    AttachedSkill,
    Author,
    OwnerOnlyError,
    RightsWidenedError,
    RoleDelegation,
    RoleJournalRef,
    RoleLLM,
    RoleMemory,
    RoleOrigin,
    RoleProvenance,
    RoleSchemaError,
    RoleSpec,
    RoleStructuralType,
    SkillBlockReason,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    SoulWriteAction,
    SoulWriteError,
    check_skill,
    normalise_skill,
    set_archived,
    set_identity,
    set_owner_enabled,
    task_key,
)
from src.delegation.role_store import (
    COMPOSED_ROLES_KEY,
    composed_roles_path,
    find_role_for_task,
    load_composed_roles,
    migrate_composed_roles,
    save_composed_roles,
    selectable_roles,
    visible_roles,
)
from src.journal import JournalReader


def _entry(
    name: str,
    *tools: str,
    verdict: SkillScanVerdict = SkillScanVerdict.SAFE,
    quarantined: bool = False,
    approved: bool = False,
) -> SkillCatalogEntry:
    return SkillCatalogEntry(
        name=name,
        tools=tools,
        verdict=verdict,
        quarantined=quarantined,
        approved=approved,
    )


def _role(*skills: AttachedSkill, prohibitions: tuple[str, ...] = ()) -> RoleSpec:
    return RoleSpec(
        name="physics_modeller",
        purpose="model the physics of the domain",
        skills=skills,
        prohibitions=prohibitions,
    )


# ── the entity ─────────────────────────────────────────────────────────


def test_skill_names_are_canonical() -> None:
    assert normalise_skill("System Analyst") == "system_analyst"
    assert normalise_skill("  system-analyst ") == "system_analyst"
    assert normalise_skill("   ") == ""


def test_role_needs_a_name() -> None:
    with pytest.raises(ValueError):
        RoleSpec(name="   ")


def test_role_keeps_one_entry_per_skill() -> None:
    role = _role(
        AttachedSkill(name="physics", tools=("Solver",)),
        AttachedSkill(name="Physics", tools=("Other",)),
    )

    assert role.skill_names == ("physics",)
    assert role.granted_tools == ("Solver",)


def test_identity_is_flagged_human_only() -> None:
    assert RoleSpec.HUMAN_ONLY_FIELDS == ("identity",)
    field = RoleSpec.model_fields["identity"]
    assert field.json_schema_extra == {"human_only": True}


# ── rule 1: the SOUL field is written by a human only ──────────────────


def test_agent_write_to_soul_is_rejected() -> None:
    role = _role()

    with pytest.raises(PermissionError) as excinfo:
        set_identity(role, "patient and exact", author=Author.AGENT)

    assert "human only" in str(excinfo.value)
    assert role.identity == ""


def test_human_write_to_soul_is_accepted() -> None:
    role = _role()

    edited = set_identity(role, "patient and exact", author=Author.HUMAN)

    assert edited.identity == "patient and exact"
    assert role.identity == "", "the record is frozen, the edit is a new one"


# ── rule 1, over the whole write path (ENT-007) ────────────────────────


def _souled(identity: str) -> RoleSpec:
    """The role carrying ``identity``, however it was put there."""
    return _role().model_copy(update={"identity": identity})


def _stored_identity(tmp_path) -> str:
    return load_composed_roles(tmp_path)["physics_modeller"].identity


def test_an_agent_save_that_creates_a_soul_description_is_rejected(tmp_path) -> None:
    with pytest.raises(SoulWriteError) as excinfo:
        save_composed_roles(
            tmp_path, [_souled("patient and exact")], author=Author.AGENT
        )

    assert excinfo.value.action is SoulWriteAction.CREATE
    assert excinfo.value.role_name == "physics_modeller"
    assert excinfo.value.author is Author.AGENT
    assert load_composed_roles(tmp_path) == {}, "the record never reached the file"


def test_an_agent_save_that_changes_a_human_soul_description_is_rejected(
    tmp_path,
) -> None:
    save_composed_roles(tmp_path, [_souled("patient and exact")], author=Author.HUMAN)

    with pytest.raises(SoulWriteError) as excinfo:
        save_composed_roles(tmp_path, [_souled("eager and loud")], author=Author.AGENT)

    assert excinfo.value.action is SoulWriteAction.MODIFY
    assert _stored_identity(tmp_path) == "patient and exact"


def test_an_agent_save_may_not_empty_a_soul_description(tmp_path) -> None:
    save_composed_roles(tmp_path, [_souled("patient and exact")], author=Author.HUMAN)

    with pytest.raises(SoulWriteError):
        save_composed_roles(tmp_path, [_role()], author=Author.AGENT)

    assert _stored_identity(tmp_path) == "patient and exact"


def test_an_agent_save_that_leaves_the_soul_alone_is_accepted(tmp_path) -> None:
    save_composed_roles(tmp_path, [_souled("patient and exact")], author=Author.HUMAN)
    extended = _souled("patient and exact").model_copy(
        update={"skills": (AttachedSkill(name="physics", tools=("Solver",)),)}
    )

    save_composed_roles(tmp_path, [extended], author=Author.AGENT)

    stored = load_composed_roles(tmp_path)["physics_modeller"]
    assert stored.identity == "patient and exact"
    assert stored.skill_names == ("physics",)


def test_a_human_save_writes_the_soul_description(tmp_path) -> None:
    save_composed_roles(
        tmp_path,
        [set_identity(_role(), "patient and exact", author=Author.HUMAN)],
        author=Author.HUMAN,
    )

    assert _stored_identity(tmp_path) == "patient and exact"


def test_a_refused_soul_write_lets_no_record_of_the_batch_through(tmp_path) -> None:
    innocent = _role().model_copy(update={"name": "thermal_modeller"})

    with pytest.raises(SoulWriteError):
        save_composed_roles(
            tmp_path,
            [innocent, _souled("patient and exact")],
            author=Author.AGENT,
        )

    assert load_composed_roles(tmp_path) == {}


def test_a_refused_soul_write_is_audited(tmp_path) -> None:
    with pytest.raises(SoulWriteError):
        save_composed_roles(
            tmp_path, [_souled("patient and exact")], author=Author.AGENT
        )

    events = list(JournalReader(tmp_path).iter_events(kinds=[SOUL_WRITE_REJECTED_KIND]))

    assert len(events) == 1
    assert events[0].payload["role"] == "physics_modeller"
    assert events[0].payload["action"] == "create"
    assert events[0].payload["author"] == "agent"
    assert "patient and exact" not in events[0].payload["reason"]
    assert events[0].elements == ["ENT-007"]


def test_an_accepted_save_is_not_audited(tmp_path) -> None:
    save_composed_roles(tmp_path, [_souled("patient and exact")], author=Author.HUMAN)

    reader = JournalReader(tmp_path)
    assert list(reader.iter_events(kinds=[SOUL_WRITE_REJECTED_KIND])) == []


# ── rule 2: skills come from the catalog, through quarantine and scan ──


def test_skill_outside_the_catalog_is_blocked() -> None:
    blocked = check_skill("astro_navigation", SkillCatalog.of(_entry("physics")))

    assert blocked is not None
    assert blocked.reason is SkillBlockReason.NOT_IN_CATALOG
    assert "catalog" in blocked.detail


def test_dangerous_skill_is_blocked_even_when_approved() -> None:
    catalog = SkillCatalog.of(
        _entry(
            "shell_runner",
            "Bash",
            verdict=SkillScanVerdict.DANGEROUS,
            quarantined=True,
            approved=True,
        )
    )

    blocked = check_skill("shell_runner", catalog)

    assert blocked is not None
    assert blocked.reason is SkillBlockReason.DANGEROUS
    assert "no approval lifts" in blocked.detail


def test_quarantined_skill_needs_a_human_approval() -> None:
    quarantined = _entry("exporter", "Write", quarantined=True)
    catalog = SkillCatalog.of(quarantined)

    blocked = check_skill("exporter", catalog)
    assert blocked is not None
    assert blocked.reason is SkillBlockReason.QUARANTINED

    approved = SkillCatalog.of(quarantined.model_copy(update={"approved": True}))
    assert check_skill("exporter", approved) is None


def test_unscanned_skill_is_blocked() -> None:
    catalog = SkillCatalog.of(
        _entry("physics", "Solver", verdict=SkillScanVerdict.UNSCANNED)
    )

    blocked = check_skill("physics", catalog)

    assert blocked is not None
    assert blocked.reason is SkillBlockReason.UNSCANNED


def test_skill_whose_every_tool_is_prohibited_is_blocked() -> None:
    catalog = SkillCatalog.of(_entry("deployer", "Bash", "Deploy"))

    blocked = check_skill("deployer", catalog, prohibitions=("Bash", "Deploy"))

    assert blocked is not None
    assert blocked.reason is SkillBlockReason.PROHIBITED_TOOLS

    assert check_skill("deployer", catalog, prohibitions=("Bash",)) is None


def test_prompt_only_skill_passes_the_gate() -> None:
    catalog = SkillCatalog.of(_entry("reviewer"))

    assert check_skill("reviewer", catalog, prohibitions=("Bash",)) is None


# ── rule 3: the rights are exactly the tools of the skills ─────────────


def test_permissions_are_the_union_of_the_skills_tools() -> None:
    role = _role(
        AttachedSkill(name="physics", tools=("Solver", "Read")),
        AttachedSkill(name="plotting", tools=("Plot", "Read")),
    )

    assert role.permissions == ("Solver", "Read", "Plot")
    assert role.may_use("Plot")
    assert not role.may_use("Bash")


def test_permissions_cannot_be_widened_by_editing_the_file() -> None:
    role = _role(AttachedSkill(name="physics", tools=("Solver",)))
    data = role.to_yaml_dict()
    data["permissions"] = ["Solver", "Bash"]

    with pytest.raises(RightsWidenedError) as excinfo:
        RoleSpec.from_yaml_dict(data)

    assert "Bash" in str(excinfo.value)


# ── rule 4: project prohibitions are inherited, never weakened ─────────


def test_prohibited_tool_never_reaches_the_permissions() -> None:
    role = _role(AttachedSkill(name="deployer", tools=("Deploy", "Bash")))

    inherited = role.inherit(("Bash",))

    assert inherited.prohibitions == ("Bash",)
    assert inherited.permissions == ("Deploy",)
    assert inherited.withheld_tools == ("Bash",)
    assert not inherited.may_use("Bash")


def test_inheriting_only_ever_adds_prohibitions() -> None:
    role = _role(prohibitions=("Bash",))

    inherited = role.inherit(("Deploy", "Bash"))

    assert inherited.prohibitions == ("Bash", "Deploy")


def test_role_that_dropped_a_project_prohibition_is_refused() -> None:
    role = _role(prohibitions=("Bash",))

    role.assert_inherits(("Bash",))  # carries it — no complaint

    with pytest.raises(RightsWidenedError) as excinfo:
        role.assert_inherits(("Bash", "Deploy"))

    assert "Deploy" in str(excinfo.value)


# ── serialisation ──────────────────────────────────────────────────────


def _full_role() -> RoleSpec:
    return RoleSpec(
        name="physics_modeller",
        purpose="model the physics of the domain",
        identity="patient and exact",
        skills=(
            AttachedSkill(name="physics", tools=("Solver", "Read")),
            AttachedSkill(name="plotting", tools=("Plot",)),
        ),
        llm=RoleLLM(model="claude-sonnet-5", params={"temperature": 0.2}),
        memory=RoleMemory(personal=True, customer="none", episodic=False),
        delegation=RoleDelegation(
            may_delegate_to=("coder-1",), max_depth=2, max_children=3
        ),
        prohibitions=("Bash",),
        provenance=RoleProvenance(
            composed_by="project-manager",
            task="\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430",
            composed_at="2026-09-24T10:00:00Z",
        ),
    )


def test_round_trip_through_a_yaml_dict_keeps_every_field() -> None:
    role = _full_role()

    restored = RoleSpec.from_yaml_dict(role.to_yaml_dict())

    assert restored == role


def test_round_trip_survives_real_yaml() -> None:
    role = _full_role()

    restored = RoleSpec.from_yaml_dict(
        yaml.safe_load(yaml.safe_dump(role.to_yaml_dict(), allow_unicode=True))
    )

    assert restored == role
    assert restored.permissions == ("Solver", "Read", "Plot")


def test_yaml_dict_writes_the_derived_rights_out() -> None:
    data = _full_role().to_yaml_dict()

    assert data["permissions"] == ["Solver", "Read", "Plot"]
    assert data["prohibitions"] == ["Bash"]
    assert data["skills"][0] == {"name": "physics", "tools": ["Solver", "Read"]}


# ── persistence in agents.composed.yaml ────────────────────────────────


def test_save_and_load_round_trip_through_the_composed_file(tmp_path) -> None:
    role = _full_role()

    path = save_composed_roles(tmp_path, [role])

    assert path == composed_roles_path(tmp_path)
    assert load_composed_roles(tmp_path) == {"physics_modeller": role}


def test_saving_keeps_the_agents_section_of_the_file(tmp_path) -> None:
    path = composed_roles_path(tmp_path)
    path.write_text(
        yaml.safe_dump({"agents": {"developer-1": {"name": "Developer"}}}),
        encoding="utf-8",
    )

    save_composed_roles(tmp_path, [_full_role()])

    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["agents"] == {"developer-1": {"name": "Developer"}}
    assert set(data[COMPOSED_ROLES_KEY]) == {"physics_modeller"}


def test_loading_an_absent_file_yields_no_roles(tmp_path) -> None:
    assert load_composed_roles(tmp_path) == {}


def test_loading_refuses_a_record_that_dropped_a_prohibition(tmp_path) -> None:
    save_composed_roles(tmp_path, [_full_role()])

    with pytest.raises(RightsWidenedError):
        load_composed_roles(tmp_path, project_prohibitions=("Bash", "Deploy"))


# ── the composed role's own fields (COM-081) ───────────────────────────


def test_id_and_inherited_prohibitions_name_the_stored_fields() -> None:
    role = _full_role()

    assert role.id == role.name == "physics_modeller"
    assert role.inherited_prohibitions == role.prohibitions == ("Bash",)


def test_provenance_records_who_composed_the_role_for_what_and_when() -> None:
    role = _full_role()

    assert role.provenance.composed_by == "project-manager"
    assert role.provenance.composed_at == "2026-09-24T10:00:00Z"
    assert role.provenance.task == task_key(
        "\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430"
    )


def test_a_role_is_found_again_however_the_task_is_spelled() -> None:
    role = _full_role()

    assert role.composed_for(
        "\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430"
    )
    assert role.composed_for(
        "  \u0441\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c-\u0414\u0412\u0418\u0416\u0415\u041d\u0418\u0415_\u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430  "
    )
    assert not role.composed_for(
        "\u043d\u0430\u0440\u0438\u0441\u043e\u0432\u0430\u0442\u044c \u043e\u0431\u043b\u043e\u0436\u043a\u0443 \u0430\u043b\u044c\u0431\u043e\u043c\u0430"
    )


def test_a_role_composed_for_no_task_is_never_matched_by_one() -> None:
    role = RoleSpec(name="physics_modeller")

    assert not role.composed_for(
        "\u0441\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430"
    )
    assert not role.composed_for("")


def test_the_owner_switch_is_on_until_the_owner_turns_it_off() -> None:
    assert RoleSpec(name="physics_modeller").owner_enabled is True
    assert _full_role().model_copy(update={"owner_enabled": False}).owner_enabled is (
        False
    )


# ── reuse rather than a duplicate (COM-081) ────────────────────────────


def test_the_same_task_finds_the_role_already_composed_for_it() -> None:
    roles = {"physics_modeller": _full_role()}

    found = find_role_for_task(
        roles,
        "\u0441\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0414\u0412\u0418\u0416\u0415\u041d\u0418\u0415 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430",
    )

    assert found is not None
    assert found.name == "physics_modeller"


def test_a_task_no_role_was_composed_for_finds_nothing() -> None:
    roles = {"physics_modeller": _full_role()}

    assert (
        find_role_for_task(
            roles,
            "\u043d\u0430\u043f\u0438\u0441\u0430\u0442\u044c \u043c\u0443\u0437\u044b\u043a\u0443 \u043a \u0440\u043e\u043b\u0438\u043a\u0443",
        )
        is None
    )


def test_a_role_the_owner_switched_off_is_not_reused() -> None:
    role = _full_role().model_copy(update={"owner_enabled": False})
    roles = {"physics_modeller": role}

    assert (
        find_role_for_task(
            roles,
            "\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430",
        )
        is None
    )
    assert (
        find_role_for_task(
            roles,
            "\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430",
            enabled_only=False,
        )
        == role
    )


def test_composing_again_for_the_same_name_replaces_the_record(tmp_path) -> None:
    save_composed_roles(tmp_path, [_full_role()])
    save_composed_roles(
        tmp_path, [_full_role().model_copy(update={"purpose": "model the pendulum"})]
    )

    roles = load_composed_roles(tmp_path)

    assert list(roles) == ["physics_modeller"]
    assert roles["physics_modeller"].purpose == "model the pendulum"


# ── the schema the record is read back under (COM-081) ─────────────────


def _record(**fields) -> dict:
    """A minimal valid record, with ``fields`` laid over it."""
    return {"name": "physics_modeller", "purpose": "model the physics", **fields}


@pytest.mark.parametrize(
    ("record", "label"),
    [
        (_record(oops=1), "unknown key"),
        (_record(skills="physics"), "skills not a list"),
        (_record(skills=["physics"]), "skill not a mapping"),
        (_record(llm=["claude"]), "llm not a mapping"),
        (_record(memory="all"), "memory not a mapping"),
        (_record(purpose=123), "purpose not a string"),
        (_record(memory={"customer": "all"}), "bad enum"),
        (_record(llm={"nope": 1}), "unknown llm key"),
        (_record(provenance={"nope": 1}), "unknown key"),
        (_record(delegation=["coder-1"]), "delegation not a mapping"),
        (_record(delegation={"max_depth": -1}), "negative depth"),
        (_record(delegation={"max_children": -1}), "negative fan-out"),
        (_record(delegation={"nope": 1}), "unknown delegation key"),
        (_record(name=""), "no name"),
        (_record(purpose="   "), "blank purpose"),
        ({"name": "physics_modeller"}, "no purpose"),
    ],
)
def test_a_record_that_does_not_match_the_schema_is_refused(record, label) -> None:
    with pytest.raises(RoleSchemaError):
        RoleSpec.from_yaml_dict(record)


@pytest.mark.parametrize("field", ["name", "purpose"])
def test_a_missing_required_field_is_named_in_the_error(field) -> None:
    record = _record()
    record.pop(field)

    with pytest.raises(RoleSchemaError) as excinfo:
        RoleSpec.from_yaml_dict(record, name=None if field == "name" else "physics")

    assert field in str(excinfo.value)


def test_an_unknown_key_error_lists_the_schema() -> None:
    with pytest.raises(RoleSchemaError) as excinfo:
        RoleSpec.from_yaml_dict(_record(oops=1))

    message = str(excinfo.value)
    assert "oops" in message
    assert "delegation" in message  # the schema is quoted back


def test_delegation_keeps_its_targets_and_drops_the_blanks() -> None:
    delegation = RoleDelegation(
        may_delegate_to=("coder-1", "  ", "coder-1", " reviewer "), max_depth=0
    )

    assert delegation.may_delegate_to == ("coder-1", "reviewer")
    assert delegation.max_depth == 0


def test_a_role_that_cannot_be_stored_is_never_written(tmp_path) -> None:
    purposeless = RoleSpec(name="physics_modeller")

    with pytest.raises(RoleSchemaError):
        save_composed_roles(tmp_path, [_full_role(), purposeless])

    assert not composed_roles_path(tmp_path).exists()


def test_two_records_naming_the_same_role_are_refused(tmp_path) -> None:
    composed_roles_path(tmp_path).write_text(
        yaml.safe_dump(
            {
                COMPOSED_ROLES_KEY: {
                    "physics_modeller": {"purpose": "model the physics"},
                    "Physics Modeller": {"purpose": "model it again"},
                }
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RoleSchemaError, match="unique"):
        load_composed_roles(tmp_path)


def test_a_record_that_is_not_a_mapping_is_refused(tmp_path) -> None:
    composed_roles_path(tmp_path).write_text(
        yaml.safe_dump({COMPOSED_ROLES_KEY: {"physics_modeller": None}}),
        encoding="utf-8",
    )

    with pytest.raises(RoleSchemaError):
        load_composed_roles(tmp_path)


def test_a_roles_section_of_the_wrong_shape_is_refused(tmp_path) -> None:
    composed_roles_path(tmp_path).write_text(
        yaml.safe_dump({COMPOSED_ROLES_KEY: ["physics_modeller"]}), encoding="utf-8"
    )

    with pytest.raises(RoleSchemaError):
        load_composed_roles(tmp_path)


def test_the_mapping_key_names_the_role_whatever_the_record_says() -> None:
    role = RoleSpec.from_yaml_dict(
        {"name": "ignored", "purpose": "model the physics"}, name="physics_modeller"
    )

    assert role.name == "physics_modeller"


# ── the write survives an interruption (COM-081) ───────────────────────


def test_provenance_and_the_owner_switch_survive_the_file(tmp_path) -> None:
    role = _full_role().model_copy(update={"owner_enabled": False})

    save_composed_roles(tmp_path, [role])

    assert load_composed_roles(tmp_path)["physics_modeller"] == role


def test_a_failed_rewrite_leaves_the_previous_file_intact(
    tmp_path, monkeypatch
) -> None:
    save_composed_roles(tmp_path, [_full_role()])
    path = composed_roles_path(tmp_path)
    before = path.read_text(encoding="utf-8")
    existing_files = {p.name for p in tmp_path.iterdir()}

    def boom(src, dst):  # noqa: ANN001 - stands in for os.replace
        raise OSError("interrupted mid-write")

    monkeypatch.setattr(role_store.os, "replace", boom)
    with pytest.raises(OSError, match="interrupted mid-write"):
        save_composed_roles(
            tmp_path, [_full_role().model_copy(update={"purpose": "other"})]
        )

    assert path.read_text(encoding="utf-8") == before
    lock_name = path.name + ".lock"
    leftovers = [
        p.name for p in tmp_path.iterdir() if p.name not in existing_files | {lock_name}
    ]
    assert leftovers == []


def test_the_registry_reads_the_composed_roles_at_startup(tmp_path) -> None:
    from src.agents.registry import AgentRegistry

    save_composed_roles(tmp_path, [_full_role()])

    registry = AgentRegistry.load(tmp_path)

    assert registry.composed_roles["physics_modeller"] == _full_role()


# ── the mark, the journal link and the two owner flags (WID-042) ───────


def test_a_stored_role_carries_the_composed_mark() -> None:
    role = _full_role()

    assert role.origin is RoleOrigin.COMPOSED
    assert role.is_composed
    assert role.to_yaml_dict()["origin"] == "composed"


def test_a_record_claiming_another_origin_is_refused() -> None:
    with pytest.raises(RoleSchemaError, match="composed"):
        RoleSpec.from_yaml_dict(_record(origin="declared"))


def test_the_journal_link_names_the_team_composed_record() -> None:
    role = _full_role().model_copy(update={"journal": RoleJournalRef(seq=12)})

    assert role.journal_ref == "team/composed#12"
    assert RoleSpec.from_yaml_dict(role.to_yaml_dict()) == role


def test_a_role_without_a_journal_link_reads_back_as_no_link() -> None:
    role = _full_role()

    assert role.journal.is_set is False
    assert role.journal_ref == ""


def test_a_role_is_selectable_until_it_is_switched_off_or_archived() -> None:
    role = _full_role()

    assert role.selectable
    assert not role.model_copy(update={"owner_enabled": False}).selectable
    assert not role.model_copy(update={"archived": True}).selectable


def test_only_the_owner_flips_the_switch_and_the_archive_flag() -> None:
    role = _full_role()

    with pytest.raises(OwnerOnlyError, match="switch"):
        set_owner_enabled(role, False, author=Author.AGENT)
    with pytest.raises(OwnerOnlyError, match="archive"):
        set_archived(role, True, author=Author.AGENT)

    assert role.owner_enabled is True
    assert role.archived is False


def test_switching_a_role_off_keeps_the_rest_of_the_record() -> None:
    role = _full_role()

    off = set_owner_enabled(role, False, author=Author.HUMAN)

    assert off.owner_enabled is False
    assert off.model_copy(update={"owner_enabled": True}) == role
    assert set_owner_enabled(off, True, author=Author.HUMAN) == role


def test_a_switched_off_role_stays_in_the_file_and_comes_back_on(tmp_path) -> None:
    save_composed_roles(
        tmp_path, [set_owner_enabled(_full_role(), False, author=Author.HUMAN)]
    )

    stored = load_composed_roles(tmp_path)["physics_modeller"]
    assert stored.owner_enabled is False
    assert stored.purpose == _full_role().purpose
    assert stored.skill_names == _full_role().skill_names

    back_on = set_owner_enabled(stored, True, author=Author.HUMAN)
    save_composed_roles(tmp_path, [back_on])

    assert load_composed_roles(tmp_path) == {"physics_modeller": _full_role()}


def test_archiving_survives_the_file(tmp_path) -> None:
    archived = set_archived(_full_role(), True, author=Author.HUMAN)

    save_composed_roles(tmp_path, [archived])

    assert load_composed_roles(tmp_path)["physics_modeller"] == archived


# ── the tree's view and the select step's (WID-042) ────────────────────


def _two_roles() -> dict[str, RoleSpec]:
    disabled = set_owner_enabled(
        _full_role().model_copy(update={"name": "plotter"}), False, author=Author.HUMAN
    )
    archived = set_archived(
        _full_role().model_copy(update={"name": "old_solver"}),
        True,
        author=Author.HUMAN,
    )
    return {
        "physics_modeller": _full_role(),
        "plotter": disabled,
        "old_solver": archived,
    }


def test_the_tree_hides_the_archived_roles_until_the_filter_asks() -> None:
    roles = _two_roles()

    assert list(visible_roles(roles)) == ["physics_modeller", "plotter"]
    assert list(visible_roles(roles, include_archived=True)) == list(roles)


def test_select_is_offered_neither_a_disabled_nor_an_archived_role() -> None:
    assert list(selectable_roles(_two_roles())) == ["physics_modeller"]


def test_an_archived_role_is_not_reused_for_its_task() -> None:
    roles = {"physics_modeller": set_archived(_full_role(), True, author=Author.HUMAN)}

    assert (
        find_role_for_task(
            roles,
            "\u0421\u043c\u043e\u0434\u0435\u043b\u0438\u0440\u043e\u0432\u0430\u0442\u044c \u0434\u0432\u0438\u0436\u0435\u043d\u0438\u0435 \u043c\u0430\u044f\u0442\u043d\u0438\u043a\u0430",
        )
        is None
    )


# ── an older file keeps loading, and gains the defaults (WID-042) ──────


def _legacy_file(tmp_path) -> dict:
    record = {
        "purpose": "model the physics",
        "skills": [{"name": "physics", "tools": ["Solver"]}],
        "owner_enabled": False,
    }
    composed_roles_path(tmp_path).write_text(
        yaml.safe_dump({COMPOSED_ROLES_KEY: {"physics_modeller": record}}),
        encoding="utf-8",
    )
    return record


def test_a_file_written_before_the_new_fields_loads_with_their_defaults(
    tmp_path,
) -> None:
    _legacy_file(tmp_path)

    role = load_composed_roles(tmp_path)["physics_modeller"]

    assert role.origin is RoleOrigin.COMPOSED
    assert role.archived is False
    assert role.journal_ref == ""
    assert role.owner_enabled is False  # the stored state is not defaulted away


def test_migrating_writes_the_defaults_into_an_older_file(tmp_path) -> None:
    _legacy_file(tmp_path)

    assert migrate_composed_roles(tmp_path) == ("physics_modeller",)

    stored = yaml.safe_load(composed_roles_path(tmp_path).read_text(encoding="utf-8"))
    record = stored[COMPOSED_ROLES_KEY]["physics_modeller"]
    assert record["origin"] == "composed"
    assert record["archived"] is False
    assert record["journal"] == {"kind": "team/composed", "seq": None}
    assert record["owner_enabled"] is False


def test_migrating_a_current_or_an_absent_file_changes_nothing(tmp_path) -> None:
    assert migrate_composed_roles(tmp_path) == ()
    assert not composed_roles_path(tmp_path).exists()

    save_composed_roles(tmp_path, [_full_role()])
    before = composed_roles_path(tmp_path).read_text(encoding="utf-8")

    assert migrate_composed_roles(tmp_path) == ()
    assert composed_roles_path(tmp_path).read_text(encoding="utf-8") == before


# ── the structural type: stored, and never a coordinate (COM-110) ──────


def test_the_four_structural_types_are_the_ones_the_graph_knows() -> None:
    assert tuple(RoleStructuralType) == (
        RoleStructuralType.QUEUE_MANAGER,
        RoleStructuralType.EXECUTOR,
        RoleStructuralType.VERIFIER,
        RoleStructuralType.ANALYST,
    )
    assert [item.value for item in RoleStructuralType] == [
        "queue-manager",
        "executor",
        "verifier",
        "analyst",
    ]


def test_a_role_stands_in_the_graph_as_an_executor_unless_it_is_told_otherwise() -> (
    None
):
    assert _role().structural_type is RoleStructuralType.EXECUTOR
    assert _role().parent == ""
    assert RoleSpec.NON_COORDINATE_FIELDS == ("structural_type", "parent")


def test_the_structural_type_survives_the_file() -> None:
    role = _full_role().model_copy(
        update={"structural_type": RoleStructuralType.VERIFIER}
    )

    stored = role.to_yaml_dict()

    assert stored["structural_type"] == "verifier"
    assert RoleSpec.from_yaml_dict(stored) == role


def test_a_record_naming_no_structural_type_is_refused() -> None:
    record = _full_role().to_yaml_dict()
    record["structural_type"] = "supervisor"

    with pytest.raises(RoleSchemaError):
        RoleSpec.from_yaml_dict(record)


def test_the_parent_edge_survives_the_file() -> None:
    role = _full_role().model_copy(update={"parent": "modeller"})

    stored = role.to_yaml_dict()

    assert stored["parent"] == "modeller"
    assert RoleSpec.from_yaml_dict(stored) == role


def test_a_role_cannot_hang_under_itself() -> None:
    record = _full_role().to_yaml_dict()
    record["parent"] = "Physics Modeller"

    with pytest.raises(RoleSchemaError):
        RoleSpec.from_yaml_dict(record)


def test_the_soul_core_is_folded_from_the_identity_alone() -> None:
    analyst = _full_role().model_copy(
        update={"structural_type": RoleStructuralType.ANALYST}
    )
    verifier = analyst.model_copy(
        update={"structural_type": RoleStructuralType.VERIFIER}
    )

    assert analyst.soul_core_source == analyst.identity
    assert verifier.soul_core_source == analyst.soul_core_source


def test_the_structural_type_is_no_skill_of_the_role() -> None:
    manager = _full_role().model_copy(
        update={"structural_type": RoleStructuralType.QUEUE_MANAGER}
    )

    assert manager.skill_names == ("physics", "plotting")
    assert manager.permissions == _full_role().permissions


def test_a_file_written_before_the_structural_type_reads_and_migrates(
    tmp_path,
) -> None:
    _legacy_file(tmp_path)

    assert (
        load_composed_roles(tmp_path)["physics_modeller"].structural_type
        is RoleStructuralType.EXECUTOR
    )
    assert migrate_composed_roles(tmp_path) == ("physics_modeller",)

    stored = yaml.safe_load(composed_roles_path(tmp_path).read_text(encoding="utf-8"))
    assert stored[COMPOSED_ROLES_KEY]["physics_modeller"]["structural_type"] == (
        "executor"
    )
