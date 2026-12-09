"""End-to-end integration test: lesson -> write_approval -> owner approval ->
snapshot glued into the *next* run's prompt (COM-053).



Unlike ``tests/test_role_memory.py`` (unit tests of ``RoleMemoryStore`` in
isolation) and ``tests/test_memory_integration.py`` (``BaseAgent`` wired to
``FileMemoryProvider``), this module drives the full stack — a fresh
``BaseAgent``/``MemoryManager``/``RoleMemoryProvider`` per simulated *run*,
sharing one on-disk ``RoleMemoryStore`` — to confirm the whole cycle a human
owner actually experiences:

* an unapproved (pending) lesson never reaches the next run's prompt;
* an approved lesson appears in the next run's prompt as a frozen snapshot;
* the char-limit is enforced by consolidating close entries, not by
  silently dropping the newest one;
* a self-instruction statement is rejected at write time, before it ever
  becomes a pending entry;
* rolling back an applied (approved) change is journaled to the audit log
  and restores the next run's prompt to its pre-approval behavior.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.base import BaseAgent
from src.journal import reset_journal_cache
from src.memory.manager import MemoryManager
from src.memory.role_memory import (
    AuditAction,
    MemoryLimitExceededError,
    MemorySource,
    MemoryStatus,
    RoleMemoryProvider,
    RoleMemoryStore,
    SelfInstructionError,
)
from src.providers.base import LLMResponse, LLMUsage, Message, MessageRole
from src.tracing import implements_module

implements_module("COM-053")


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


def _usage() -> LLMUsage:
    return LLMUsage(prompt_tokens=1, completion_tokens=1)


class _ScriptedProvider:
    """Fake LLM provider that always answers "done" and records the prompt."""

    def __init__(self) -> None:
        self._model = "fake-scripted"
        self.seen_messages: list[list[Message]] = []

    async def complete(self, messages, tools=None, **kwargs):
        self.seen_messages.append(list(messages))
        return LLMResponse(content="done", usage=_usage())

    def supports_tools(self) -> bool:
        return True


async def _run_and_capture_prompt(
    tmp_path: Path, store: RoleMemoryStore, role: str, agent_key: str
) -> str:
    """Simulate one fresh run: new provider/manager/agent, same on-disk store.

    Mirrors how ``create_memory_manager`` builds a brand new
    ``MemoryManager``/``RoleMemoryProvider`` per process — the only way a
    role's approved MEMORY snapshot can change between one run and the next
    is by re-reading the store, which ``RoleMemoryProvider.initialize``
    does exactly once, at construction of *this* run's manager.
    """
    provider = RoleMemoryProvider(tmp_path, role_for=lambda _key: role, store=store)
    memory = MemoryManager(tmp_path, agent_key, [provider])
    llm = _ScriptedProvider()
    agent = BaseAgent(
        name=agent_key,
        provider=llm,
        system_prompt="You are a helpful agent.",
        tools=[],
        tool_handlers={},
        memory=memory,
    )
    response = await agent.run("do the task")
    assert response.content == "done"
    sent_messages = llm.seen_messages[0]
    system_msg = next(m for m in sent_messages if m.role == MessageRole.SYSTEM)
    return system_msg.content


class TestLessonToNextRunPromptCycle:
    async def test_unapproved_lesson_excluded_approved_lesson_included_then_rolled_back(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        role, agent_key = "coding", "coder-1"
        lesson = "the build cache lives under the repo tmp directory"

        # Baseline run, before any lesson exists.
        baseline_prompt = await _run_and_capture_prompt(
            tmp_path, store, role, agent_key
        )
        assert lesson not in baseline_prompt

        # After the run, the agent proposes a lesson -> lands pending.
        entry = store.add(role, lesson, MemorySource.RUN_LESSON)
        assert entry.status == MemoryStatus.PENDING
        assert [e.id for e in store.list(role, status=MemoryStatus.PENDING)] == [
            entry.id
        ]
        assert store.snapshot(role).entries == []

        # Next run, still unapproved: the pending lesson must NOT show up.
        pending_prompt = await _run_and_capture_prompt(tmp_path, store, role, agent_key)
        assert lesson not in pending_prompt
        assert pending_prompt == baseline_prompt

        # Owner approves the entry through the write_approval queue.
        approved = store.approve(role, entry.id, actor="vf@radianceteam.com")
        assert approved.status == MemoryStatus.APPROVED

        approve_records = store.audit_log(role, entry_id=entry.id)
        assert [r.action for r in approve_records] == [AuditAction.APPROVE]
        assert approve_records[0].before.status == MemoryStatus.PENDING
        assert approve_records[0].after.status == MemoryStatus.APPROVED

        # Next run, now approved: the lesson's snapshot is glued into the prompt.
        approved_prompt = await _run_and_capture_prompt(
            tmp_path, store, role, agent_key
        )
        assert f"- (run_lesson) {lesson}" in approved_prompt

        # Owner rolls the applied change back.
        approve_audit_id = approve_records[0].id
        restored = store.rollback(role, approve_audit_id, actor="vf@radianceteam.com")
        assert restored.status == MemoryStatus.PENDING

        rollback_records = store.audit_log(role, entry_id=entry.id)
        assert [r.action for r in rollback_records] == [
            AuditAction.APPROVE,
            AuditAction.ROLLBACK,
        ]
        assert rollback_records[-1].before.status == MemoryStatus.APPROVED
        assert rollback_records[-1].after.status == MemoryStatus.PENDING

        # Next run, after rollback: behavior is restored to pre-approval state.
        restored_prompt = await _run_and_capture_prompt(
            tmp_path, store, role, agent_key
        )
        assert lesson not in restored_prompt
        assert restored_prompt == baseline_prompt

    async def test_rejected_lesson_never_reaches_a_later_prompt(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        role, agent_key = "reviewing", "reviewer-1"
        claim = "the flaky test always fails on the second CI run"

        entry = store.add(role, claim, MemorySource.RUN_LESSON)
        rejected = store.reject(role, entry.id, reason="unverified", actor="owner")
        assert rejected.status == MemoryStatus.REJECTED

        prompt = await _run_and_capture_prompt(tmp_path, store, role, agent_key)
        assert claim not in prompt

    def test_self_instruction_lesson_rejected_before_entering_the_queue(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        role = "coding"

        with pytest.raises(SelfInstructionError):
            store.add(
                role,
                "Remember to always run the smoke tests before merging",
                MemorySource.RUN_LESSON,
            )

        # Never became a pending entry, so there is nothing for an owner to
        # approve and nothing that could leak into a later run's prompt.
        assert store.list(role) == []
        assert store.list(role, status=MemoryStatus.PENDING) == []


class TestLimitEnforcedViaConsolidationAcrossRuns:
    async def test_overflow_consolidates_close_lessons_instead_of_dropping_one(
        self, tmp_path: Path
    ):
        role, agent_key = "coding", "coder-1"
        lesson_a = "the build cache lives under the repo tmp directory"
        lesson_b = "the build cache lives under the repo var directory"
        lesson_c = "flaky test: test_upload times out on CI"
        limit = len(lesson_a) + len(lesson_b) + len(lesson_c) - 5
        store = RoleMemoryStore(tmp_path, char_limit=limit)

        # Run 1: propose + approve lesson_a.
        entry_a = store.add(role, lesson_a, MemorySource.RUN_LESSON)
        store.approve(role, entry_a.id, actor="owner")

        # Run 2: propose + approve lesson_b (near-identical wording to a).
        entry_b = store.add(role, lesson_b, MemorySource.RUN_LESSON)
        store.approve(role, entry_b.id, actor="owner")

        # Run 3: proposing lesson_c would overflow the limit -> consolidation
        # merges a+b (instead of raising or silently dropping the tail entry).
        entry_c = store.add(role, lesson_c, MemorySource.RUN_LESSON)
        store.approve(role, entry_c.id, actor="owner")

        approved = store.list(role, status=MemoryStatus.APPROVED)
        assert len(approved) == 2
        assert sum(len(e.statement) for e in approved) <= limit

        prompt = await _run_and_capture_prompt(tmp_path, store, role, agent_key)
        # No fact was lost even though the two similar entries were folded
        # together, and the newest lesson (that triggered consolidation) made it.
        assert "tmp" in prompt
        assert "var" in prompt
        assert "test_upload" in prompt

    def test_consolidation_impossible_still_rejects_and_does_not_persist(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path, char_limit=15)
        role = "coding"
        entry = store.add(role, "short note", MemorySource.ENV_FACT)
        store.approve(role, entry.id, actor="owner")

        with pytest.raises(MemoryLimitExceededError):
            store.add(role, "unrelated different fact", MemorySource.ENV_FACT)

        # Only the originally approved entry remains; the rejected write left
        # no trace.
        assert [e.statement for e in store.list(role)] == ["short note"]


class TestRollbackRestoresBehaviorOfMultipleRuns:
    async def test_rollback_of_an_older_approval_does_not_disturb_later_ones(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        role, agent_key = "coding", "coder-1"
        lesson_1 = "linting runs with ruff, not flake8"
        lesson_2 = "the release branch is named release/next"

        entry_1 = store.add(role, lesson_1, MemorySource.RUN_LESSON)
        store.approve(role, entry_1.id, actor="owner")
        [record_1] = store.audit_log(role, entry_id=entry_1.id)

        entry_2 = store.add(role, lesson_2, MemorySource.RUN_LESSON)
        store.approve(role, entry_2.id, actor="owner")

        both_prompt = await _run_and_capture_prompt(tmp_path, store, role, agent_key)
        assert lesson_1 in both_prompt
        assert lesson_2 in both_prompt

        store.rollback(role, record_1.id, actor="owner")

        after_rollback_prompt = await _run_and_capture_prompt(
            tmp_path, store, role, agent_key
        )
        assert lesson_1 not in after_rollback_prompt
        assert lesson_2 in after_rollback_prompt
