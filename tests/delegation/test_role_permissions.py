"""Tests for the effective rights of a composed role: ENT-007's and COM-110's.

«Role permissions are derived automatically: a role has only the tools of its
skills and nothing more; project prohibitions are inherited by the role and cannot be
weakened at the level of RoleSpec» (ENT-007) and «role permissions are computed as the
union of the permissions granted by its skills, minus inherited prohibitions (a prohibition,
inherited from a parent role or structural type cannot be lifted by a
skill)» (COM-110) — here as the set the runtime is handed: the union of the
catalog skills' tools, less every layer that forbids one, recomputed off the
project on every launch rather than read off the record.
"""

from __future__ import annotations

import random
from pathlib import Path

from src.delegation.role_permissions import (
    STRUCTURAL_TYPE_PROHIBITIONS,
    ProhibitionSource,
    RolePermissions,
    effective_permissions,
    inherited_prohibitions,
    parent_chain,
    restrict_by_methodology,
    runtime_permissions,
)
from src.delegation.role_spec import (
    AttachedSkill,
    Author,
    RoleSpec,
    RoleStructuralType,
)
from src.delegation.role_store import save_composed_roles
from src.delegation.skill_catalog_service import SkillSecurityPolicy, save_policy


def _role(
    *skills: AttachedSkill,
    name: str = "physics_modeller",
    prohibitions: tuple[str, ...] = (),
    merged_into: str = "",
    parent: str = "",
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR,
) -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose="model the physics of the domain",
        skills=skills,
        prohibitions=prohibitions,
        merged_into=merged_into,
        parent=parent,
        structural_type=structural_type,
    )


# ── the derivation: the skills' tools and nothing beyond ───────────────


def test_rights_are_the_union_of_the_skills_tools() -> None:
    rights = effective_permissions(
        _role(
            AttachedSkill(name="physics", tools=("Solver", "Plotter")),
            AttachedSkill(name="drawing", tools=("Plotter", "Grapher")),
        )
    )

    assert rights.role == "physics_modeller"
    assert rights.allowed == ("Solver", "Plotter", "Grapher")
    assert rights.prohibited == ()
    assert rights.withheld == ()


def test_a_role_without_skills_runs_with_no_tools_at_all() -> None:
    rights = effective_permissions(_role())

    assert rights.allowed == ()
    assert not rights.allows("Solver")


def test_filter_can_only_narrow_the_runtime_tool_surface() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("read_element", "Solver")))
    )

    assert rights.filter(("read_element", "search_elements")) == ("read_element",)
    assert rights.filter(()) == ()


# ── the project's prohibitions: inherited, never weakened ──────────────


def test_a_project_prohibition_is_inherited_by_a_record_carrying_none() -> None:
    role = _role(AttachedSkill(name="physics", tools=("Solver", "Bash")))

    rights = effective_permissions(role, project_prohibitions=("Bash",))

    assert rights.allowed == ("Solver",)
    assert rights.prohibited == ("Bash",)
    assert rights.withheld == ("Bash",)
    assert not rights.allows("Bash")


def test_the_record_keeps_its_own_prohibitions_as_well() -> None:
    role = _role(
        AttachedSkill(name="physics", tools=("Solver", "Bash", "Deploy")),
        prohibitions=("Deploy",),
    )

    rights = effective_permissions(role, project_prohibitions=("Bash",))

    assert rights.allowed == ("Solver",)
    assert set(rights.prohibited) == {"Deploy", "Bash"}


def test_a_skill_granting_a_prohibited_tool_does_not_grant_it() -> None:
    role = _role(
        AttachedSkill(name="physics", tools=("Bash",)),
        AttachedSkill(name="ops", tools=("Bash", "Solver")),
    )

    rights = effective_permissions(role, project_prohibitions=("Bash",))

    assert rights.allowed == ("Solver",), "deny wins over every skill that grants it"


def test_the_justification_names_the_tools_and_who_withheld_them() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Bash"))),
        project_prohibitions=("Bash",),
    )

    assert "Solver" in rights.justification
    assert "Bash (prohibited by the project)" in rights.justification


# ── COM-110: the structural type forbids, and no skill lifts it ────────


def test_the_structural_type_takes_back_what_a_skill_granted() -> None:
    role = _role(
        AttachedSkill(name="review", tools=("Read", "Edit", "Bash")),
        structural_type=RoleStructuralType.VERIFIER,
    )

    rights = effective_permissions(role)

    # A verifier may run the work it checks and may not edit it.
    assert rights.allowed == ("Read", "Bash")
    assert rights.withheld == ("Edit",)
    assert rights.structural_type is RoleStructuralType.VERIFIER
    source = rights.source_of("Edit")
    assert source is not None
    assert source.source is ProhibitionSource.STRUCTURAL_TYPE
    assert source.origin == "verifier"


def test_an_executor_is_forbidden_nothing_by_where_it_stands() -> None:
    role = _role(AttachedSkill(name="code", tools=("Edit", "Write", "Bash")))

    assert STRUCTURAL_TYPE_PROHIBITIONS[RoleStructuralType.EXECUTOR] == ()
    assert effective_permissions(role).allowed == ("Edit", "Write", "Bash")


def test_a_project_may_place_its_structural_types_itself() -> None:
    role = _role(
        AttachedSkill(name="review", tools=("Read", "Edit")),
        structural_type=RoleStructuralType.VERIFIER,
    )

    rights = effective_permissions(
        role, structural_prohibitions={RoleStructuralType.VERIFIER: ("Read",)}
    )

    assert rights.allowed == ("Edit",)
    assert rights.withheld == ("Read",)


# ── COM-110: the parent's prohibitions come down and stay down ─────────


def _parent(
    *prohibitions: str,
    structural_type: RoleStructuralType = RoleStructuralType.EXECUTOR,
) -> RoleSpec:
    return RoleSpec(
        name="modeller",
        purpose="the role the others hang under",
        prohibitions=tuple(prohibitions),
        structural_type=structural_type,
    )


def test_a_parents_prohibition_is_not_liftable_by_a_skill() -> None:
    parent = _parent("Deploy")
    role = _role(
        AttachedSkill(name="ops", tools=("Solver", "Deploy")),
        parent="modeller",
    )

    rights = effective_permissions(role, parents=(parent,))

    assert rights.allowed == ("Solver",)
    assert rights.withheld == ("Deploy",)
    source = rights.source_of("Deploy")
    assert source is not None
    assert source.source is ProhibitionSource.PARENT
    assert source.origin == "modeller"


def test_the_parents_structural_type_comes_down_with_it() -> None:
    parent = _parent(structural_type=RoleStructuralType.VERIFIER)
    role = _role(AttachedSkill(name="code", tools=("Edit", "Read")), parent="modeller")

    rights = effective_permissions(role, parents=(parent,))

    assert rights.allowed == ("Read",)
    source = rights.source_of("Edit")
    assert source is not None
    assert source.source is ProhibitionSource.PARENT


def test_every_layer_is_recorded_with_the_one_that_named_it_first() -> None:
    parent = _parent("Deploy")
    role = _role(
        AttachedSkill(name="ops", tools=("Solver",)),
        prohibitions=("Curl",),
        parent="modeller",
        structural_type=RoleStructuralType.ANALYST,
    )

    applied = inherited_prohibitions(
        role, parents=(parent,), project_prohibitions=("Bash", "Deploy")
    )

    assert {item.tool: item.source for item in applied} == {
        "Curl": ProhibitionSource.ROLE,
        "Deploy": ProhibitionSource.PARENT,
        "Edit": ProhibitionSource.STRUCTURAL_TYPE,
        "Write": ProhibitionSource.STRUCTURAL_TYPE,
        "Bash": ProhibitionSource.STRUCTURAL_TYPE,
    }


def test_a_parent_grants_nothing_of_its_own() -> None:
    parent = RoleSpec(
        name="modeller",
        purpose="the role the others hang under",
        skills=(AttachedSkill(name="physics", tools=("Solver",)),),
    )
    role = _role(AttachedSkill(name="drawing", tools=("Plotter",)), parent="modeller")

    rights = effective_permissions(role, parents=(parent,))

    assert rights.allowed == ("Plotter",), "competences come from the role's own skills"


def test_the_chain_is_walked_to_the_top() -> None:
    top = RoleSpec(name="top", purpose="the root", prohibitions=("Deploy",))
    middle = RoleSpec(
        name="middle", purpose="between", parent="top", prohibitions=("Curl",)
    )
    leaf = _role(AttachedSkill(name="ops", tools=("Deploy", "Curl", "Solver")))
    leaf = leaf.model_copy(update={"parent": "middle"})
    roles = {"top": top, "middle": middle, "physics_modeller": leaf}

    chain = parent_chain(roles, leaf)

    assert [role.name for role in chain] == ["middle", "top"]
    assert effective_permissions(leaf, parents=chain).allowed == ("Solver",)


def test_a_parent_chain_that_closes_on_itself_stops() -> None:
    first = RoleSpec(name="first", purpose="a", parent="second")
    second = RoleSpec(name="second", purpose="b", parent="first")
    roles = {"first": first, "second": second}

    assert [role.name for role in parent_chain(roles, first)] == ["second"]


def test_a_parent_no_record_holds_ends_the_chain() -> None:
    role = _role(AttachedSkill(name="ops", tools=("Solver",)), parent="analyst")

    assert parent_chain({role.name: role}, role) == ()


# ── the set as the runtime reads it off the project ────────────────────


def _project(
    tmp_path: Path, *roles: RoleSpec, prohibitions: tuple[str, ...] = ()
) -> Path:
    save_composed_roles(tmp_path, roles, author=Author.AGENT)
    if prohibitions:
        save_policy(tmp_path, SkillSecurityPolicy(prohibitions=prohibitions))
    return tmp_path


def test_runtime_rights_come_from_the_stored_record_and_the_project(
    tmp_path: Path,
) -> None:
    _project(
        tmp_path,
        _role(AttachedSkill(name="physics", tools=("read_element", "Bash"))),
        prohibitions=("Bash",),
    )

    rights = runtime_permissions(tmp_path, "Physics Modeller")

    assert rights is not None
    assert rights.allowed == ("read_element",)
    assert rights.withheld == ("Bash",)


def test_a_record_that_dropped_a_prohibition_still_runs_narrowed(
    tmp_path: Path,
) -> None:
    # The record was stored before the project prohibited the tool (or was
    # edited to drop it): the launch applies the project's list regardless.
    _project(
        tmp_path,
        _role(AttachedSkill(name="physics", tools=("read_element", "Bash"))),
    )
    save_policy(tmp_path, SkillSecurityPolicy(prohibitions=("Bash",)))

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert rights.allowed == ("read_element",)


def test_the_launch_reads_the_parent_chain_off_the_project(tmp_path: Path) -> None:
    _project(
        tmp_path,
        RoleSpec(name="modeller", purpose="the parent", prohibitions=("Deploy",)),
        _role(
            AttachedSkill(name="ops", tools=("read_element", "Deploy")),
            parent="modeller",
        ),
    )

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert rights.allowed == ("read_element",)
    source = rights.source_of("Deploy")
    assert source is not None
    assert source.source is ProhibitionSource.PARENT


def test_the_launch_applies_the_structural_type_off_the_record(
    tmp_path: Path,
) -> None:
    _project(
        tmp_path,
        _role(
            AttachedSkill(name="review", tools=("read_element", "Edit")),
            structural_type=RoleStructuralType.VERIFIER,
        ),
    )

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert rights.allowed == ("read_element",)
    assert rights.withheld == ("Edit",)


def test_a_declared_role_derives_nothing(tmp_path: Path) -> None:
    _project(tmp_path, _role(AttachedSkill(name="physics", tools=("read_element",))))

    assert runtime_permissions(tmp_path, "analyst") is None


def test_a_project_without_composed_roles_derives_nothing(tmp_path: Path) -> None:
    assert runtime_permissions(tmp_path, "physics_modeller") is None


def test_a_slot_number_still_finds_the_role_it_runs_in(tmp_path: Path) -> None:
    _project(tmp_path, _role(AttachedSkill(name="physics", tools=("read_element",))))

    rights = runtime_permissions(tmp_path, "physics-modeller-2")

    assert rights is not None
    assert rights.allowed == ("read_element",)


def test_a_merged_role_runs_with_the_rights_of_the_point_it_became(
    tmp_path: Path,
) -> None:
    _project(
        tmp_path,
        _role(
            AttachedSkill(name="physics", tools=("read_element",)),
            merged_into="modeller",
        ),
        _role(
            AttachedSkill(name="physics", tools=("read_element", "search_elements")),
            name="modeller",
        ),
    )

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert rights.role == "modeller"
    assert rights.allowed == ("read_element", "search_elements")


# ── COM-110: the methodology's restriction, a separate layer on top ────


def test_a_restriction_of_none_passes_the_rights_through_unchanged() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Plotter")))
    )

    narrowed = restrict_by_methodology(rights, None)

    assert narrowed is rights


def test_a_methodology_restriction_narrows_the_resolved_set() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Plotter", "Grapher")))
    )

    narrowed = restrict_by_methodology(rights, ("Solver",), origin="waterfall")

    assert narrowed.allowed == ("Solver",)
    assert set(narrowed.withheld) == {"Plotter", "Grapher"}
    source = narrowed.source_of("Plotter")
    assert source is not None
    assert source.source is ProhibitionSource.METHODOLOGY
    assert source.origin == "waterfall"


def test_a_methodology_restriction_can_never_add_a_tool() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver",)))
    )

    # Naming a tool the role never held must not grant it.
    narrowed = restrict_by_methodology(rights, ("Solver", "Deploy"))

    assert narrowed.allowed == ("Solver",)
    assert set(narrowed.allowed) <= set(rights.allowed)


def test_a_methodology_restriction_composes_with_the_projects_prohibitions() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Bash", "Deploy"))),
        project_prohibitions=("Bash",),
    )

    narrowed = restrict_by_methodology(rights, ("Solver",))

    assert narrowed.allowed == ("Solver",)
    assert set(narrowed.prohibited) == {"Bash", "Deploy"}


def test_methodology_restrictions_compose_across_two_layers() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Plotter", "Grapher")))
    )

    once = restrict_by_methodology(rights, ("Solver", "Plotter"), origin="first")
    twice = restrict_by_methodology(once, ("Solver",), origin="second")

    assert twice.allowed == ("Solver",)
    assert set(twice.allowed) <= set(once.allowed) <= set(rights.allowed)


def test_reapplying_the_same_restriction_is_idempotent() -> None:
    rights = effective_permissions(
        _role(AttachedSkill(name="physics", tools=("Solver", "Plotter")))
    )

    once = restrict_by_methodology(rights, ("Solver",))
    twice = restrict_by_methodology(once, ("Solver",))

    assert once.allowed == twice.allowed == ("Solver",)


def test_runtime_permissions_applies_the_projects_methodology_restriction(
    tmp_path: Path,
) -> None:
    import yaml

    _project(
        tmp_path,
        _role(AttachedSkill(name="physics", tools=("Solver", "Deploy"))),
    )
    (tmp_path / "methodology.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "restricted",
                "version": "1.0",
                "aspects": [],
                "roles": [
                    {
                        "name": "physics_modeller",
                        "title": "Physics Modeller",
                        "restricted_tools": ["Solver"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert rights.allowed == ("Solver",)
    source = rights.source_of("Deploy")
    assert source is not None
    assert source.source is ProhibitionSource.METHODOLOGY
    assert source.origin == "restricted"


def test_runtime_permissions_with_no_methodology_restriction_is_unaffected(
    tmp_path: Path,
) -> None:
    _project(
        tmp_path,
        _role(AttachedSkill(name="physics", tools=("Solver", "Deploy"))),
    )

    rights = runtime_permissions(tmp_path, "physics_modeller")

    assert rights is not None
    assert set(rights.allowed) == {"Solver", "Deploy"}


# ── COM-110: the methodology layer narrows, for any input (fuzz) ───────


def _random_permissions(rng: random.Random) -> tuple[RolePermissions, list[str]]:
    tools = [f"Tool{i}" for i in range(rng.randint(1, 8))]

    def _sample() -> tuple[str, ...]:
        return tuple(rng.sample(tools, k=rng.randint(0, len(tools))))

    skills = tuple(
        AttachedSkill(name=f"skill{i}", tools=_sample())
        for i in range(rng.randint(0, 4))
    )
    role = _role(
        *skills,
        prohibitions=_sample(),
        structural_type=rng.choice(list(RoleStructuralType)),
    )
    parent = _parent(*_sample(), structural_type=rng.choice(list(RoleStructuralType)))

    rights = effective_permissions(
        role, parents=(parent,), project_prohibitions=_sample()
    )
    return rights, tools


def test_fuzz_a_methodology_restriction_never_widens_the_resolved_set() -> None:
    rng = random.Random(20260925)
    for _ in range(500):
        rights, tools = _random_permissions(rng)
        restriction = (
            None
            if rng.random() < 0.2
            else tuple(rng.sample(tools, k=rng.randint(0, len(tools))))
        )

        narrowed = restrict_by_methodology(rights, restriction)

        assert set(narrowed.allowed) <= set(rights.allowed)
        if restriction is not None:
            keep = {tool.strip() for tool in restriction}
            assert set(narrowed.allowed) <= keep
