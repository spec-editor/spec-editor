"""The skill-choice journal event: COM-107's account of one choice of skills.

Each choice of skills for a run writes exactly one journal event of kind
:data:`SKILL_CHOICE_KIND` — also when no skill is added because the role
already covered the requirement, and also when nothing could be chosen at all.
The payload carries the task, the required skill vector (skill and weight),
the skills the performer runs with, the skills added to reach them and the
score the choice was taken on (coverage and distance of the measured role).

:func:`run_skill_choice_e2e` is COM-2448's end-to-end step: select the
performer for the required vector and journal the choice with the task.



"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from src.delegation.required_vector import RequiredSkillVector
from src.delegation.role_selection import (
    AgentsTree,
    RoleSelection,
    SelectionOutcome,
    select_role,
)
from src.delegation.role_spec import SkillCatalog
from src.delegation.role_vector import SkillVector
from src.tracing import implements, implements_module

implements_module("COM-107", "COM-2448")


__all__ = [
    "SKILL_CHOICE_KIND",
    "SkillChoiceJournalError",
    "journal_skill_choice",
    "run_skill_choice_e2e",
    "skill_choice_payload",
]

#: The journal kind one skill choice is written under.
SKILL_CHOICE_KIND = "delegation/skill-choice"


class SkillChoiceJournalError(RuntimeError):
    """No journal is available, so the choice cannot be recorded."""


def _required_entries(
    selection: RoleSelection, vector: RequiredSkillVector | None
) -> list[dict[str, Any]]:
    if vector is not None and not vector.is_empty:
        return [
            {"skill": entry.skill, "weight": entry.weight} for entry in vector.entries
        ]
    skills = selection.required.skills
    weight = round(1.0 / len(skills), 12) if skills else 0.0
    return [{"skill": skill, "weight": weight} for skill in skills]


def _chosen_and_added(selection: RoleSelection) -> tuple[list[str], list[str]]:
    required = list(selection.required.skills)
    held = list(selection.match.held) if selection.match is not None else []
    if selection.outcome is SelectionOutcome.BLOCKED:
        return [], []
    if selection.outcome is SelectionOutcome.EXTEND_ROLE:
        added = list(selection.gap.missing) if selection.gap is not None else []
        kept = set(held) | set(added)
        return [skill for skill in required if skill in kept], added
    if selection.outcome is SelectionOutcome.COMPOSED and selection.composed:
        attached = {skill.name for skill in selection.composed.skills}
        chosen = [skill for skill in required if skill in attached]
        return chosen, [skill for skill in chosen if skill not in held]
    # matched / reused: the role already holds every required skill.
    missing = set(selection.gap.missing) if selection.gap is not None else set()
    return [skill for skill in required if skill not in missing], []


@implements("COM-107")
def skill_choice_payload(
    selection: RoleSelection, vector: RequiredSkillVector | None = None
) -> dict[str, Any]:
    """The journal payload of one skill choice."""
    chosen, added = _chosen_and_added(selection)
    match = selection.match
    return {
        "task": selection.task,
        "role": selection.role,
        "outcome": selection.outcome.value,
        "required_vector": _required_entries(selection, vector),
        "chosen_skills": chosen,
        "added_skills": added,
        "score": {
            "coverage": (
                match.coverage
                if match is not None
                else (1.0 if selection.has_performer and not added else 0.0)
            ),
            "distance": match.distance if match is not None else None,
            "metric": match.metric.value if match is not None else None,
        },
        "justification": selection.justification,
    }


@implements("COM-107")
def journal_skill_choice(
    project_path: str | Path,
    selection: RoleSelection,
    vector: RequiredSkillVector | None = None,
    *,
    agent: str | None = None,
    run_id: str | None = None,
) -> object:
    """Write one :data:`SKILL_CHOICE_KIND` event for ``selection``.

    ``vector`` is the weighted required vector when the caller computed one;
    without it the selection's unweighted requirement is written with equal
    weights.


    """
    from src.journal import get_journal

    writer = get_journal(project_path)
    if writer is None:
        raise SkillChoiceJournalError(
            f"the skill choice for task {selection.task!r} cannot be journalled: "
            f"no journal is available for {project_path}"
        )
    return writer.append(
        SKILL_CHOICE_KIND,
        skill_choice_payload(selection, vector),
        agent=agent,
        run_id=run_id,
    )


@implements("COM-2448")
def run_skill_choice_e2e(
    project_path: str | Path,
    required: RequiredSkillVector | SkillVector | Sequence[str],
    tree: AgentsTree,
    *,
    task: str,
    catalog: SkillCatalog | None = None,
) -> RoleSelection:
    """Choose the skills for ``task`` and journal the choice with the task."""
    selection = select_role(required, tree, catalog=catalog, task=task)
    vector = required if isinstance(required, RequiredSkillVector) else None
    journal_skill_choice(project_path, selection, vector)
    return selection
