"""Project Manager: the role it composes for one task, and the handover.

Where the Product Manager's decisions are about the *team*
(:mod:`src.agents.product_manager`), the Project Manager's are about one task
at a time: COM-081 has it compose a specialised role for the subject-matter
specifics of a task no active role has the competence for, store it in
``agents.composed.yaml`` with its justification in ``team/composed``, and
delegate the task to it.

:mod:`src.agents.project_manager.task_role` is that operation end to end — the
competence gap, the purpose derived from the task's own wording, the skills
picked from the catalog, the ``llm``/``memory``/``delegation`` of a role built
to execute one task, the idempotent reuse of a role already composed for the
same competence signature, and the escalation that leaves the project untouched
when a required skill is absent from the catalog or blocked as dangerous.


"""

from __future__ import annotations

from src.agents.project_manager.task_role import (
    COMPOSED_ROLE_PREFIX,
    PROJECT_MANAGER,
    PURPOSE_LIMIT,
    SUGGESTED_SKILL_LIMIT,
    TASK_ROLE_DELEGATION,
    TASK_ROLE_LLM,
    TASK_ROLE_MEMORY,
    TaskRoleComposition,
    TaskRoleOutcome,
    competence_signature,
    compose_role_for_task,
    delegate_to_task_role,
    derive_purpose,
    find_role_by_competence,
)
from src.tracing import implements_module

implements_module("COM-081")


__all__ = [
    "COMPOSED_ROLE_PREFIX",
    "PROJECT_MANAGER",
    "PURPOSE_LIMIT",
    "SUGGESTED_SKILL_LIMIT",
    "TASK_ROLE_DELEGATION",
    "TASK_ROLE_LLM",
    "TASK_ROLE_MEMORY",
    "TaskRoleComposition",
    "TaskRoleOutcome",
    "competence_signature",
    "compose_role_for_task",
    "delegate_to_task_role",
    "derive_purpose",
    "find_role_by_competence",
]
