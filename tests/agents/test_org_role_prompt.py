"""Deterministic unit tests for the lean OrgRole prompt instruction compiler."""

from __future__ import annotations

import pytest

from src.agents.org_governance_dsl import Circle, OrgRole, OrgSection
from src.agents.org_role_prompt import (
    compile_org_role_instructions,
    compile_role_instructions,
)
from src.tracing import verifies


@verifies("COM-3143")
def test_compile_role_instructions() -> None:
    """Verify lean, non-overlapping compilation of OrgRole instructions."""
    role = OrgRole(
        id="sample-builder",
        circle="sample-delivery",
        purpose="  Build and verify   scoped module changes. ",
        domains=[
            "src/sample/**",
            "./src/sample/**",
            "tests/sample/**",
            "src\\sample\\**",
        ],
        accountabilities=[
            "Build and verify scoped module changes.",
            "Keep unit tests passing before handoff",
            "  keep unit tests passing before handoff. ",
            "Never bypass forbid guardrails",
            "Document interface changes clearly",
        ],
        constraints=[
            "Never bypass forbid guardrails.",
            "never bypass forbid guardrails",
            "Do not touch production secrets",
        ],
    )

    compiled = compile_role_instructions(role)
    assert compiled == (
        "Role: sample-builder (circle: sample-delivery)\n"
        "Purpose: Build and verify scoped module changes.\n"
        "\n"
        "Domains:\n"
        "- src/sample/**\n"
        "- tests/sample/**\n"
        "\n"
        "Accountabilities:\n"
        "- Keep unit tests passing before handoff\n"
        "- Document interface changes clearly\n"
        "\n"
        "Constraints:\n"
        "- Never bypass forbid guardrails.\n"
        "- Do not touch production secrets"
    )
    # Deterministic and does not mutate the OrgRole lists.
    assert compile_role_instructions(role) == compiled
    assert len(role.domains) == 4
    assert len(role.accountabilities) == 5
    assert len(role.constraints) == 3

    # Empty optional sections are omitted completely.
    minimal_role = OrgRole(
        id="sample-observer",
        circle="sample-delivery",
        purpose="Classify incoming alerts by severity.",
    )
    minimal_compiled = compile_role_instructions(minimal_role)
    assert minimal_compiled == (
        "Role: sample-observer (circle: sample-delivery)\n"
        "Purpose: Classify incoming alerts by severity."
    )
    assert "Domains:" not in minimal_compiled
    assert "Accountabilities:" not in minimal_compiled
    assert "Constraints:" not in minimal_compiled

    # Accountabilities fully shadowed by purpose/constraints omit the section.
    shadowed_role = OrgRole(
        id="sample-guard",
        circle="sample-delivery",
        purpose="Enforce safety invariants",
        accountabilities=[
            "Enforce safety invariants.",
            "Do not approve self-authored merges",
        ],
        constraints=["Do not approve self-authored merges."],
    )
    shadowed_compiled = compile_role_instructions(shadowed_role)
    assert "Accountabilities:" not in shadowed_compiled
    assert "Constraints:\n- Do not approve self-authored merges." in shadowed_compiled

    # Resolution via OrgSection.get_role compiles the exact same instructions.
    org = OrgSection(
        circles=[
            Circle(
                id="sample-delivery",
                team_type="stream-aligned",
                driver="Deliver verified increments",
            )
        ],
        roles=[role, minimal_role],
    )
    resolved = org.get_role("sample-builder")
    assert resolved is not None
    assert compile_role_instructions(resolved) == compiled
    assert compile_org_role_instructions(org, "sample-builder") == compiled
    assert compile_org_role_instructions(org, "sample-observer") == minimal_compiled

    with pytest.raises(KeyError, match="unknown org role"):
        compile_org_role_instructions(org, "missing-role")

    with pytest.raises(TypeError, match="OrgRole"):
        compile_role_instructions("not-a-role")  # type: ignore[arg-type]

    with pytest.raises(TypeError, match="OrgSection"):
        compile_org_role_instructions("not-an-org", "sample-builder")  # type: ignore[arg-type]
