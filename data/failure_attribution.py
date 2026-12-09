"""Deterministic attribution of one failed attempt to prompt, skill or unknown.

A pure classifier: it reads the trace of a failed attempt together with its
textual feedback (validators, judge, user review — see
:func:`data.contrastive_reflection.failure_feedback`) and answers which of
:class:`~data.contrastive_reflection.FailureAttribution` the failure belongs
to. It proposes nothing; :func:`attribute_record` only writes the verdict into
:attr:`~data.task_record.TaskRecord.attribution` (ENT-009).

A failure is blamed on a side only when the evidence names it. Evidence for
both sides, or for neither, is ``unknown`` — never a guess.

@implements COM-103
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from data.contrastive_reflection import FailureAttribution, failure_feedback
from data.task_record import Outcome, TaskRecord

__all__ = ["attribute_record", "classify_failure"]

# Matches "skill", or the Russian stem "навык" (skill).
_SKILL = re.compile(r"\bskills?\b|навык", re.IGNORECASE)
# Matches prompt/brief/soul/learned/instruction, or the Russian stems
# "промпт" (prompt), "бриф" (brief), "инструкц" (instruction).
_PROMPT = re.compile(
    r"\b(prompt|brief|soul|learned|instruction)s?\b|промпт|бриф|инструкц",
    re.IGNORECASE,
)


def classify_failure(
    record: TaskRecord, feedback: Sequence[str] = ()
) -> FailureAttribution:
    """Attribute one failed attempt from its trace and feedback.

    ``feedback`` is appended to what the record itself carries. Pure and
    deterministic; a record that did not fail is ``unknown``.
    """

    if record.outcome is not Outcome.FAILED:
        return FailureAttribution.UNKNOWN
    text = "\n".join(failure_feedback(record, feedback))
    blames_skill = bool(_SKILL.search(text))
    blames_prompt = bool(_PROMPT.search(text))
    if blames_skill == blames_prompt:
        return FailureAttribution.UNKNOWN
    return FailureAttribution.SKILL if blames_skill else FailureAttribution.PROMPT


def attribute_record(
    record: TaskRecord, feedback: Sequence[str] = ()
) -> FailureAttribution:
    """Classify ``record`` and write the verdict into ``record.attribution``."""

    verdict = classify_failure(record, feedback)
    record.attribution = verdict.value
    return verdict
