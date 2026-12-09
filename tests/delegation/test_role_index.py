"""The stored role vector, its invalidation and the nearest-role index (COM-107)."""

from __future__ import annotations

import pytest
import yaml
from pydantic import ValidationError

from src.delegation.role_index import (
    RoleIndex,
    RoleIndexError,
    SkillSpace,
    build_role_index,
    build_role_vector,
    is_role_vector_stale,
    recompute_role_vector,
    role_vector_fingerprint,
    stale_roles,
    vector_distance,
)
from src.delegation.role_spec import (
    AttachedSkill,
    RoleSpec,
    StoredRoleVector,
)
from src.delegation.role_store import load_composed_roles, save_composed_roles
from src.delegation.role_vector import RoleVector, SkillVector

SPACE = SkillSpace.of("python", "pytest", "frontend")


def _point(*skills: str, soul: tuple[float, ...] = ()) -> RoleVector:
    return RoleVector(name="role", skills=SkillVector(skills=skills), soul_core=soul)


def _role(*skills: str, name: str = "coder") -> RoleSpec:
    return RoleSpec(
        name=name,
        purpose="does the work",
        skills=tuple(AttachedSkill(name=skill) for skill in skills),
    )


# ── assembling the vector ──────────────────────────────────────────────


def test_vector_is_the_skill_vector_concatenated_with_the_soul_core() -> None:
    vector = build_role_vector(_point("python", "frontend", soul=(0.5, -0.25)), SPACE)

    assert vector.skill_part == (1.0, 0.0, 1.0)
    assert vector.soul_part == (0.5, -0.25)
    assert vector.values == (1.0, 0.0, 1.0, 0.5, -0.25)
    assert (vector.skill_dim, vector.soul_dim, vector.dimension) == (3, 2, 5)
    assert not vector.is_empty


def test_a_role_without_a_soul_core_is_a_point_on_its_skills_alone() -> None:
    vector = build_role_vector(_point("pytest"), SPACE)

    assert vector.values == (0.0, 1.0, 0.0)
    assert vector.soul_dim == 0
    assert vector.soul_part == ()


def test_a_skill_the_space_has_no_axis_for_is_carried_not_dropped() -> None:
    vector = build_role_vector(_point("python", "Thermal Physics"), SPACE)

    assert vector.skill_part == (1.0, 0.0, 0.0)
    assert vector.off_space_skills == ("thermal_physics",)


def test_the_vector_is_a_set_so_the_order_of_the_skills_does_not_change_it() -> None:
    one = build_role_vector(_point("pytest", "python", soul=(1.0,)), SPACE)
    other = build_role_vector(_point("Python", "PyTest", soul=(1.0,)), SPACE)

    assert one.values == other.values
    assert one.fingerprint == other.fingerprint


def test_the_fingerprint_covers_the_space_the_skills_and_the_core() -> None:
    base = role_vector_fingerprint(("python",), (1.0,), SPACE)

    assert role_vector_fingerprint(("python", "pytest"), (1.0,), SPACE) != base
    assert role_vector_fingerprint(("python",), (0.0,), SPACE) != base
    assert role_vector_fingerprint(("python",), (1.0,), SkillSpace.of("python")) != base
    assert role_vector_fingerprint(("  PYTHON ",), (1.0,), SPACE) == base


def test_a_vector_whose_halves_do_not_add_up_is_refused() -> None:
    with pytest.raises(ValidationError):
        StoredRoleVector(values=(1.0, 2.0), skill_dim=1, soul_dim=0, fingerprint="x")


def test_a_space_built_from_roles_does_not_depend_on_their_order() -> None:
    roles = [_role("pytest", name="tester"), _role("python", name="coder")]

    assert SkillSpace.from_roles(roles) == SkillSpace.from_roles(reversed(roles))
    assert SkillSpace.from_roles(roles).skills == ("pytest", "python")


# ── invalidation ───────────────────────────────────────────────────────


def test_a_role_that_never_had_a_vector_is_stale() -> None:
    role = _role("python")

    assert role.vector.is_empty
    assert is_role_vector_stale(role, SPACE)


def test_recomputing_a_fresh_vector_returns_the_very_same_record() -> None:
    role = recompute_role_vector(_role("python"), SPACE, soul_core=(1.0,))

    assert not is_role_vector_stale(role, SPACE, soul_core=(1.0,))
    assert recompute_role_vector(role, SPACE, soul_core=(1.0,)) is role


def test_changing_the_skill_set_invalidates_and_rebuilds_the_vector() -> None:
    role = recompute_role_vector(_role("python"), SPACE, soul_core=(1.0,))
    extended = role.model_copy(
        update={
            "skills": (AttachedSkill(name="python"), AttachedSkill(name="pytest")),
        }
    )

    assert is_role_vector_stale(extended, SPACE, soul_core=(1.0,))

    rebuilt = recompute_role_vector(extended, SPACE, soul_core=(1.0,))
    assert rebuilt is not extended
    assert rebuilt.vector.skill_part == (1.0, 1.0, 0.0)
    assert rebuilt.vector.fingerprint != role.vector.fingerprint


def test_changing_the_soul_core_invalidates_and_rebuilds_the_vector() -> None:
    role = recompute_role_vector(_role("python"), SPACE, soul_core=(1.0, 0.0))

    assert is_role_vector_stale(role, SPACE, soul_core=(0.0, 1.0))

    rebuilt = recompute_role_vector(role, SPACE, soul_core=(0.0, 1.0))
    assert rebuilt.vector.soul_part == (0.0, 1.0)
    assert rebuilt.vector.skill_part == role.vector.skill_part


def test_reordering_the_skills_invalidates_nothing() -> None:
    role = recompute_role_vector(_role("python", "pytest"), SPACE)
    reordered = role.model_copy(
        update={
            "skills": (AttachedSkill(name="pytest"), AttachedSkill(name="python")),
        }
    )

    assert not is_role_vector_stale(reordered, SPACE)
    assert recompute_role_vector(reordered, SPACE) is reordered


def test_widening_the_space_invalidates_every_vector_built_over_the_old_one() -> None:
    role = recompute_role_vector(_role("python"), SPACE)
    wider = SkillSpace.of(*SPACE.skills, "security_review")

    assert is_role_vector_stale(role, wider)
    assert recompute_role_vector(role, wider).vector.skill_dim == 4


def test_stale_roles_names_only_the_ones_that_have_to_be_rebuilt() -> None:
    fresh = recompute_role_vector(_role("python"), SPACE, soul_core=(1.0,))
    moved = recompute_role_vector(_role("pytest", name="tester"), SPACE)
    roles = {"coder": fresh, "tester": moved, "new": _role("frontend", name="new")}

    assert stale_roles(roles, SPACE, soul_cores={"coder": (1.0,)}) == ("new",)
    # The SOUL core of 'coder' is no longer the one its vector was built from.
    assert stale_roles(roles, SPACE) == ("coder", "new")


# ── the store keeps the field ──────────────────────────────────────────


def test_the_vector_survives_a_round_trip_through_the_composed_file(tmp_path) -> None:
    role = recompute_role_vector(_role("python"), SPACE, soul_core=(0.5, 0.5))
    save_composed_roles(tmp_path, [role])

    stored = load_composed_roles(tmp_path)["coder"]
    assert stored.vector == role.vector
    assert not is_role_vector_stale(stored, SPACE, soul_core=(0.5, 0.5))


def test_a_record_stored_without_a_vector_loads_with_an_empty_one(tmp_path) -> None:
    path = tmp_path / "agents.composed.yaml"
    path.write_text(
        yaml.safe_dump({"roles": {"coder": {"purpose": "does the work"}}}),
        encoding="utf-8",
    )

    assert load_composed_roles(tmp_path)["coder"].vector.is_empty


# ── the index ──────────────────────────────────────────────────────────


def test_distance_is_zero_at_one_point_and_symmetric() -> None:
    left = build_role_vector(_point("python", soul=(1.0,)), SPACE)
    right = build_role_vector(_point("frontend", soul=(-1.0,)), SPACE)

    assert vector_distance(left, left) == 0.0
    assert vector_distance(left, right) == vector_distance(right, left)
    assert 0.0 <= vector_distance(left, right) <= 1.0


def test_vectors_of_different_spaces_are_not_compared() -> None:
    left = build_role_vector(_point("python"), SPACE)
    right = build_role_vector(_point("python"), SkillSpace.of("python"))

    with pytest.raises(RoleIndexError):
        vector_distance(left, right)


def test_the_index_ranks_the_roles_by_distance_to_the_query() -> None:
    index = build_role_index(
        {
            "coder": _role("python", "pytest", name="coder"),
            "designer": _role("frontend", name="designer"),
        },
        SPACE,
    )
    query = build_role_vector(_point("python", "pytest"), SPACE)

    nearest = index.nearest(query, limit=2)
    assert [item.name for item in nearest] == ["coder", "designer"]
    assert nearest[0].distance == 0.0
    assert nearest[1].distance > nearest[0].distance


def test_the_index_can_leave_the_query_s_own_role_out() -> None:
    index = build_role_index(
        {
            "coder": _role("python", name="coder"),
            "tester": _role("pytest", name="tester"),
        },
        SPACE,
    )

    query = index.get("coder")
    assert query is not None
    assert index.nearest(query, exclude=("coder",))[0].name == "tester"


def test_the_index_holds_one_entry_per_role_and_refuses_another_space() -> None:
    index = RoleIndex().add("coder", build_role_vector(_point("python"), SPACE))
    again = index.add("Coder", build_role_vector(_point("pytest"), SPACE))

    assert again.names == ("coder",)
    assert again.get("coder") is not None
    assert again.get("coder").skill_part == (0.0, 1.0, 0.0)  # type: ignore[union-attr]
    assert again.remove("coder").names == ()

    with pytest.raises(RoleIndexError):
        index.add("other", build_role_vector(_point("python"), SkillSpace.of("python")))


def test_building_the_index_recomputes_the_vectors_that_went_stale() -> None:
    roles = {"coder": _role("python"), "tester": _role("pytest", name="tester")}
    cores = {"coder": (1.0, 0.0), "tester": (0.0, 1.0)}

    index = build_role_index(roles, SPACE, soul_cores=cores)

    assert index.names == ("coder", "tester")
    assert index.get("coder").soul_part == (1.0, 0.0)  # type: ignore[union-attr]
    # The records themselves are left alone: persisting is the store's work.
    assert roles["coder"].vector.is_empty


def test_points_of_different_dimensions_cannot_sit_in_one_index() -> None:
    roles = {"coder": _role("python"), "tester": _role("pytest", name="tester")}

    with pytest.raises(RoleIndexError):
        # 'coder' carries a SOUL core and 'tester' does not, so the two points
        # have different numbers of coordinates.
        build_role_index(roles, SPACE, soul_cores={"coder": (1.0,)})
