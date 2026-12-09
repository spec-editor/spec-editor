"""COM-080's automatic team revision: a coverage gap at ``select``, closed.

The second paragraph of COM-080 — «Team revision runs automatically
when a coverage gap is found: if, at the ``select`` step of the skill delegate no
existing role covers the required skill, Product Manager the Product Manager extends
the team with a new role or widens the skills of an existing one».

Three paths are held here, and the third is as much the requirement as the
other two: a new role is composed when the gap is too large, an existing role
gains the missing skills when it is not, and a requirement the tree already
covers changes nothing at all — no record written, no journal line appended.
Beside them: the owner is never asked (nothing reads stdin, and the revision
lands before anybody could answer), and every decision that did change the team
carries its justification in ``team/composed``.


"""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import Any

import pytest

from src.agents.product_manager.team_revision import (
    TeamRevisionAction,
    revise_team_on_gap,
    select_with_team_revision,
)
from src.delegation import (
    AgentsTree,
    RoleCandidate,
    SelectionOutcome,
    Subtask,
    decompose,
    select_role,
)
from src.delegation.composed_journal import (
    ComposedAction,
    ComposedTrigger,
    ManagerRole,
    read_journal,
)
from src.delegation.role_composer import (
    CompositionAction,
    CompositionCondition,
    RoleComposerConfig,
    compose_role,
)
from src.delegation.role_spec import (
    Author,
    RoleProvenance,
    RoleSpec,
    SkillCatalog,
    SkillCatalogEntry,
    SkillScanVerdict,
    set_identity,
)
from src.delegation.role_store import (
    composed_roles_path,
    load_composed_roles,
    save_composed_roles,
)
from src.delegation.selection_record import read_selection_records
from src.providers.composed_role_llm import MODEL_NOT_ALLOWED_REASON
from src.tracing import implements_module

implements_module("COM-080")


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


CATALOG = SkillCatalog.of(
    _entry("physics", "Solver", "Read"),
    _entry("thermal", "Solver"),
    _entry("plotting", "Plot"),
    _entry("optics", "Solver"),
    _entry("deployer", "Bash", "Deploy"),
    _entry("shell_runner", "Bash", verdict=SkillScanVerdict.DANGEROUS, approved=True),
    _entry("scraper", "Fetch", quarantined=True),
)

#: The Agents tree the search runs against: one generalist and one specialist.
TREE = AgentsTree.of(
    RoleCandidate.declared("analyst", ("physics", "thermal", "plotting", "deployer")),
    RoleCandidate.declared("Physics Modeller", ("physics", "thermal")),
)

FIRST = Subtask(
    id="ST-1",
    goal="compute the thermal regime",
    readiness_criteria=("the regime is computed", "the chart is attached"),
)

#: Thresholds that make any gap a new role, so the "new role" branch can be
#: reached over a tree that does hold a near role.
NEW_ROLE = RoleComposerConfig(max_missing_skills=0, max_missing_share=0.0)


def _composed(name: str, *skills: str, task: str = "") -> RoleSpec:
    """A composed record, built the way the composer builds one."""
    result = compose_role(
        skills,
        CATALOG,
        name=name,
        purpose="composed for the task",
        provenance=RoleProvenance(composed_by="product-manager", task=task),
    )
    assert result.role is not None
    return result.role


def _untouched(project: Path) -> bool:
    """Whether the revision left both the record file and the journal alone."""
    return not composed_roles_path(project).exists() and read_journal(project) == ()


# ── no gap: nothing is composed, nothing is extended, nothing is written ──


def test_a_covered_requirement_leaves_the_team_exactly_as_it_was(
    tmp_path: Path,
) -> None:
    selection = select_role(("physics", "thermal"), TREE)
    assert selection.outcome is SelectionOutcome.MATCHED

    revision = revise_team_on_gap(tmp_path, selection, TREE, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.NONE
    assert not revision.changed
    assert revision.role is None
    assert revision.entry is None
    assert revision.role_name == "physics_modeller"
    assert "no coverage gap" in revision.justification
    assert _untouched(tmp_path)


def test_a_role_reused_for_the_same_task_is_not_revised_either(
    tmp_path: Path,
) -> None:
    composed = _composed("thermal_modeller", "physics", "thermal", task=FIRST.goal)
    tree = AgentsTree(
        candidates=(*TREE.candidates, RoleCandidate.from_composed(composed))
    )

    selection = select_role(("physics", "thermal"), tree, task=FIRST.goal)
    assert selection.outcome is SelectionOutcome.REUSED

    revision = revise_team_on_gap(tmp_path, selection, tree, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.NONE
    assert _untouched(tmp_path)


# ── the gap is too large: a new role joins the team ────────────────────


def test_a_gap_too_large_composes_a_new_role_into_the_team(tmp_path: Path) -> None:
    narrow = AgentsTree.of(RoleCandidate.declared("plotter", ("plotting",)))
    selection = select_role(
        ("physics", "thermal", "deployer"),
        narrow,
        catalog=CATALOG,
        task=FIRST.goal,
        composed_by=ManagerRole.PRODUCT_MANAGER.value,
        config=NEW_ROLE,
    )
    assert selection.outcome is SelectionOutcome.COMPOSED

    revision = revise_team_on_gap(tmp_path, selection, narrow, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.ROLE_COMPOSED
    assert revision.changed
    role = revision.role
    assert role is not None
    assert role.name == "composed_physics_thermal_deployer"
    assert role.skill_names == ("physics", "thermal", "deployer")
    # The SOUL field is nobody's but the human's, even on a role composed
    # without asking anybody.
    assert role.identity == ""

    stored = load_composed_roles(tmp_path)
    assert stored[role.name] == role
    # The role the tree already held was not rewritten to close the gap.
    assert "plotter" not in stored


def test_the_composed_role_is_justified_in_the_team_composed_journal(
    tmp_path: Path,
) -> None:
    selection = select_role(
        ("physics", "thermal"),
        AgentsTree(),
        catalog=CATALOG,
        task=FIRST.goal,
        composed_by=ManagerRole.PRODUCT_MANAGER.value,
    )

    revision = revise_team_on_gap(tmp_path, selection, AgentsTree(), catalog=CATALOG)

    entries = read_journal(tmp_path)
    assert len(entries) == 1
    entry = entries[0]
    assert revision.entry == entry
    assert entry.action is ComposedAction.CREATED
    assert entry.author is not None
    assert entry.author.role is ManagerRole.PRODUCT_MANAGER
    assert entry.role_name == revision.role_name
    assert entry.skills == ("physics", "thermal")
    assert "coverage gap" in entry.justification
    assert "physics" in entry.justification
    # The record points back at the line that justifies it.
    assert revision.role is not None
    assert revision.role.journal.seq == entry.seq
    assert load_composed_roles(tmp_path)[entry.role_name].journal.seq == entry.seq


def test_the_composition_records_the_gap_it_was_taken_on(tmp_path: Path) -> None:
    selection = select_role(
        ("physics", "thermal"),
        AgentsTree(),
        catalog=CATALOG,
        task=FIRST.goal,
        composed_by=ManagerRole.PRODUCT_MANAGER.value,
    )

    revision = revise_team_on_gap(tmp_path, selection, AgentsTree(), catalog=CATALOG)

    entry = revision.entry
    assert entry is not None
    # The revision is the coverage-gap path, never ``init``.
    assert entry.trigger is ComposedTrigger.COVERAGE_GAP
    assert entry.required_skills == ("physics", "thermal")
    # Composed for the gap, so the whole role is what the decision added.
    assert entry.diff.added == ("physics", "thermal")
    assert entry.diff.removed == ()
    assert entry.ts.endswith("Z")
    # An empty tree has no nearest role, so COM-108's rule never ran and the
    # record claims no condition rather than inventing one.
    assert entry.decision is None


# ── the gap is small: the nearest role gains the missing skills ────────


def test_a_small_gap_extends_the_nearest_role_instead_of_composing_one(
    tmp_path: Path,
) -> None:
    selection = select_role(("physics", "thermal", "optics"), TREE, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE
    assert selection.role == "analyst"

    revision = revise_team_on_gap(tmp_path, selection, TREE, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.SKILLS_EXTENDED
    assert revision.changed
    role = revision.role
    assert role is not None
    assert role.name == "analyst"
    # Exactly the missing skill was added; the role keeps everything it held.
    assert role.skill_names == (
        "physics",
        "thermal",
        "plotting",
        "deployer",
        "optics",
    )
    # The rights follow the skills: the new skill's tool came with it.
    assert "Solver" in role.permissions

    stored = load_composed_roles(tmp_path)
    assert stored["analyst"] == role
    # No second record was composed for the same competences.
    assert list(stored) == ["analyst"]

    entry = revision.entry
    assert entry is not None
    assert entry.action is ComposedAction.UPDATED
    assert entry.author is not None
    assert entry.author.role is ManagerRole.PRODUCT_MANAGER
    assert "optics" in entry.justification
    assert entry.skills == role.skill_names
    # The rationale as structure: the gap, what it required, what it changed.
    assert entry.trigger is ComposedTrigger.COVERAGE_GAP
    assert entry.required_skills == ("physics", "thermal", "optics")
    # The role kept everything it held, so the diff is the missing skill alone.
    assert entry.diff.added == ("optics",)
    assert entry.diff.removed == ()
    assert entry.ts.endswith("Z")
    # COM-108's applied rule reached the journal with the numbers it fired on.
    assert entry.decision == selection.rationale
    assert entry.decision is not None
    assert entry.decision.action is CompositionAction.ADD_SKILL_TO_ROLE
    assert entry.decision.condition is CompositionCondition.WITHIN_THRESHOLDS
    assert entry.decision.missing == ("optics",)
    assert entry.decision.max_missing_skills == 3
    assert entry.decision.proximity > 0.0


def test_extending_a_composed_record_keeps_everything_but_its_skills(
    tmp_path: Path,
) -> None:
    modeller = set_identity(
        _composed("modeller", "physics", "thermal", task=FIRST.goal),
        "thinks in regimes, not formulas",
        author=Author.HUMAN,
    )
    save_composed_roles(tmp_path, [modeller])
    tree = AgentsTree.from_roles(composed={"modeller": modeller})

    selection = select_role(("physics", "thermal", "optics"), tree, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE

    revision = revise_team_on_gap(tmp_path, selection, tree, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.SKILLS_EXTENDED
    stored = load_composed_roles(tmp_path)["modeller"]
    assert stored.skill_names == ("physics", "thermal", "optics")
    # The human's SOUL, the record's purpose and its provenance survive a
    # revision taken by a machine.
    assert stored.identity == modeller.identity
    assert stored.purpose == modeller.purpose
    assert stored.provenance == modeller.provenance
    assert stored.owner_enabled is modeller.owner_enabled
    assert stored.archived is modeller.archived


def test_an_extension_inherits_the_projects_prohibitions(tmp_path: Path) -> None:
    tree = AgentsTree.of(RoleCandidate.declared("modeller", ("physics", "thermal")))

    selection = select_role(("physics", "thermal", "deployer"), tree, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE

    revision = revise_team_on_gap(
        tmp_path,
        selection,
        tree,
        catalog=CATALOG,
        project_prohibitions=("Bash",),
    )

    assert revision.action is TeamRevisionAction.SKILLS_EXTENDED
    role = revision.role
    assert role is not None
    assert role.prohibitions == ("Bash",)
    assert role.withheld_tools == ("Bash",)
    assert "Bash" not in role.permissions


# ── a refused competence: the team is not revised, and says so ─────────


def test_a_refused_competence_blocks_the_revision_and_writes_nothing(
    tmp_path: Path,
) -> None:
    selection = select_role(("physics", "shell_runner"), AgentsTree(), catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.BLOCKED

    revision = revise_team_on_gap(tmp_path, selection, AgentsTree(), catalog=CATALOG)

    assert revision.action is TeamRevisionAction.BLOCKED
    assert not revision.changed
    assert [item.skill for item in revision.blocked] == ["shell_runner"]
    assert _untouched(tmp_path)


def test_a_refused_skill_stops_an_extension_rather_than_landing_on_the_role(
    tmp_path: Path,
) -> None:
    tree = AgentsTree.of(RoleCandidate.declared("modeller", ("physics", "thermal")))

    selection = select_role(("physics", "thermal", "scraper"), tree, catalog=CATALOG)
    assert selection.outcome is SelectionOutcome.EXTEND_ROLE

    revision = revise_team_on_gap(tmp_path, selection, tree, catalog=CATALOG)

    assert revision.action is TeamRevisionAction.BLOCKED
    assert [item.skill for item in revision.blocked] == ["scraper"]
    assert "modeller" in revision.justification
    assert _untouched(tmp_path)


# ── the step and the revision, tied together ───────────────────────────


def test_select_revises_the_team_on_the_gap_it_just_found(tmp_path: Path) -> None:
    cycle, selection, revision = select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics", "thermal"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    assert selection.outcome is SelectionOutcome.COMPOSED
    assert revision.action is TeamRevisionAction.ROLE_COMPOSED
    assert revision.role is not None
    # The performer the cycle recorded is the role the team now holds.
    assert cycle.current is not None
    assert cycle.current.role == selection.role == revision.role.name
    assert revision.role.provenance.composed_by == ManagerRole.PRODUCT_MANAGER.value
    assert revision.role.composed_for(FIRST.goal)


def test_the_revised_role_is_selectable_at_once_and_composed_only_once(
    tmp_path: Path,
) -> None:
    select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics", "thermal"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    # The next cycle reads the team off disk: the role is already there.
    tree = AgentsTree.from_roles(composed=load_composed_roles(tmp_path))
    _, again, second = select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        tree,
        ("physics", "thermal"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    assert again.outcome is SelectionOutcome.REUSED
    assert second.action is TeamRevisionAction.NONE
    assert list(load_composed_roles(tmp_path)) == [again.role]
    assert len(read_journal(tmp_path)) == 1


# ── COM-221: the composed role's LLM profile, recorded on the selection ─


def test_a_composed_role_with_no_allowed_model_is_recorded_but_not_blocked(
    tmp_path: Path,
) -> None:
    """No ``composed_role_llm`` fallback is configured: COM-221 refuses every
    profile, and the record carries COM-220's reason — but the team is still
    revised, since composing the role (COM-080) is not gated on it.
    """
    cycle, selection, revision = select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics", "thermal"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    assert revision.action is TeamRevisionAction.ROLE_COMPOSED
    assert cycle.current is not None and cycle.current.role == selection.role

    records = read_selection_records(tmp_path)
    assert len(records) == 1
    assert records[0].role == selection.role
    assert records[0].llm_model == ""
    assert records[0].escalation_reason == MODEL_NOT_ALLOWED_REASON


def test_a_composed_role_s_allowed_profile_is_recorded_on_the_selection(
    tmp_path: Path,
) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(
        """
version: 1
providers:
  pool: {}
models:
  - id: open-cheap
    provider: pool
    model: small-1
    price: {input_per_m: 0.30, output_per_m: 1.50}
    efforts: {low: 1.0}
    allowed_roles: [composed_physics_thermal]
    vision: true
    max_cost_usd: 0.50
""",
        encoding="utf-8",
    )
    (tmp_path / "local.yaml").write_text(
        """
delegation:
  composed_role_llm:
    fallback: {model: open-cheap, effort: low}
""",
        encoding="utf-8",
    )

    select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        AgentsTree(),
        ("physics", "thermal"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    records = read_selection_records(tmp_path)
    assert len(records) == 1
    assert records[0].llm_model == "open-cheap"
    assert records[0].llm_effort == "low"
    assert records[0].llm_fallback is True
    assert records[0].escalation_reason == ""


def test_the_revision_never_asks_the_owner_to_confirm_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _asked(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("the team revision asked the owner to confirm it")

    monkeypatch.setattr(builtins, "input", _asked)
    monkeypatch.setattr("click.confirm", _asked)
    monkeypatch.setattr("click.prompt", _asked)

    _, _, revision = select_with_team_revision(
        decompose("compute the regime", (FIRST,)),
        TREE,
        ("physics", "thermal", "optics"),
        project_path=tmp_path,
        catalog=CATALOG,
    )

    assert revision.action is TeamRevisionAction.SKILLS_EXTENDED
    assert load_composed_roles(tmp_path)["analyst"].skill_names[-1] == "optics"
