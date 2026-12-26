"""Tests for the role MEMORY store (src/memory/role_memory.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.journal.writer import JournalWriter
from src.memory.role_memory import (
    DEFAULT_CHAR_LIMIT,
    AuditAction,
    MemoryAuditError,
    MemoryLimitExceededError,
    MemorySource,
    MemoryStatus,
    RoleMemoryEntry,
    RoleMemoryProvider,
    RoleMemoryStore,
    SelfInstructionError,
    StatementFormatError,
    create_role_memory_store,
    reject_self_instruction,
    validate_statement,
)
from src.tracing import implements_module, verifies

implements_module("COM-053")


class TestValidateStatement:
    def test_valid_statement_is_normalized(self):
        assert validate_statement("  the   build   is slow  ") == "the build is slow"

    def test_empty_statement_rejected(self):
        with pytest.raises(StatementFormatError):
            validate_statement("   ")

    def test_multiline_statement_rejected(self):
        with pytest.raises(StatementFormatError):
            validate_statement("line one\nline two")

    def test_too_long_statement_rejected(self):
        with pytest.raises(StatementFormatError):
            validate_statement("x" * 241)

    def test_quoted_statement_rejected(self):
        with pytest.raises(StatementFormatError):
            validate_statement('"do this every time"')


class TestRoleMemoryStoreWrites:
    def test_add_persists_entry_with_all_fields(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)

        assert isinstance(entry, RoleMemoryEntry)
        assert entry.role == "coder"
        assert entry.statement == "CI runs on Python 3.12"
        assert entry.source == MemorySource.ENV_FACT
        assert entry.status == MemoryStatus.PENDING
        assert entry.timestamp is not None

        path = tmp_path / "memory" / "roles" / "coder.json"
        assert path.exists()

    def test_add_accepts_string_source_and_status(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add(
            "coder", "prefer small diffs", "run_lesson", status="approved"
        )
        assert entry.source == MemorySource.RUN_LESSON
        assert entry.status == MemoryStatus.APPROVED

    def test_add_invalid_statement_raises_and_does_not_persist(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        with pytest.raises(StatementFormatError):
            store.add("coder", "bad\nstatement", MemorySource.ENV_FACT)
        assert store.list("coder") == []

    def test_add_over_limit_raises_and_does_not_persist(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path, char_limit=10)
        with pytest.raises(MemoryLimitExceededError) as exc_info:
            store.add("coder", "way too long for the limit", MemorySource.ENV_FACT)
        assert exc_info.value.limit == 10
        assert store.list("coder") == []

    def test_add_second_entry_over_cumulative_limit_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path, char_limit=20)
        store.add("coder", "short one", MemorySource.ENV_FACT)
        with pytest.raises(MemoryLimitExceededError):
            store.add("coder", "another short one", MemorySource.ENV_FACT)

    def test_char_limit_can_be_per_role_callable(self, tmp_path: Path):
        store = RoleMemoryStore(
            tmp_path, char_limit=lambda role: 5 if role == "tiny" else 1000
        )
        assert store.char_limit_for("tiny") == 5
        assert store.char_limit_for("other") == 1000
        with pytest.raises(MemoryLimitExceededError):
            store.add("tiny", "too long for tiny role", MemorySource.ENV_FACT)


class TestRejectSelfInstruction:
    @pytest.mark.parametrize(
        "statement",
        [
            "Remember to run the full test suite before merging",
            "Don't forget to update the changelog next time",
            "Next time, make sure to check the lockfile first",
            "Always remember to double-check migrations before running them",
            "You must verify the deploy before closing the ticket",
        ],
    )
    def test_self_instruction_text_is_rejected(self, statement):
        with pytest.raises(SelfInstructionError):
            reject_self_instruction(statement)

    def test_factual_statement_is_not_rejected(self):
        reject_self_instruction("prefer small diffs")
        reject_self_instruction("CI runs on Python 3.12")

    def test_add_self_instruction_raises_and_does_not_persist(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        with pytest.raises(SelfInstructionError):
            store.add(
                "coder",
                "Remember to always run tests first",
                MemorySource.RUN_LESSON,
            )
        assert store.list("coder") == []

    def test_add_factual_lesson_still_accepted(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add(
            "coder", "prefer small diffs", MemorySource.RUN_LESSON, status="approved"
        )
        assert entry.statement == "prefer small diffs"


class TestConsolidationOnOverflow:
    def test_add_over_limit_consolidates_close_entries_instead_of_rejecting(
        self, tmp_path: Path
    ):
        a = "the build cache lives under the repo tmp directory"
        b = "the build cache lives under the repo var directory"
        c = "flaky test: test_upload times out on CI"
        limit = len(a) + len(b) + len(c) - 5

        store = RoleMemoryStore(tmp_path, char_limit=limit)
        store.add("coder", a, MemorySource.ENV_FACT, status="approved")
        store.add("coder", b, MemorySource.ENV_FACT, status="approved")
        entry_c = store.add("coder", c, MemorySource.ENV_FACT, status="approved")

        entries = store.list("coder", status=MemoryStatus.APPROVED)
        total_chars = sum(len(e.statement) for e in entries)
        assert total_chars <= limit
        # a and b (near-identical) merged into one entry; c stayed separate.
        assert len(entries) == 2
        assert entry_c.id in [e.id for e in entries]

        combined_text = " ".join(e.statement for e in entries)
        # tail fact (the new entry that triggered consolidation) is present.
        assert "test_upload" in combined_text
        # no fact lost from the merged pair, even though wording was folded.
        assert "tmp" in combined_text
        assert "var" in combined_text

    def test_consolidation_impossible_still_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path, char_limit=15)
        store.add("coder", "short note", MemorySource.ENV_FACT)
        with pytest.raises(MemoryLimitExceededError):
            store.add("coder", "different fact", MemorySource.ENV_FACT)


class TestRoleMemoryStoreReads:
    def test_read_returns_entry_by_id(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        added = store.add("coder", "note one", MemorySource.ENV_FACT)
        found = store.read("coder", added.id)
        assert found is not None
        assert found.statement == "note one"

    def test_read_missing_id_returns_none(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        assert store.read("coder", "does-not-exist") is None

    def test_read_missing_role_returns_none(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        assert store.read("nobody", "anything") is None

    def test_list_returns_entries_in_insertion_order(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "first", MemorySource.ENV_FACT)
        store.add("coder", "second", MemorySource.RUN_LESSON)
        entries = store.list("coder")
        assert [e.statement for e in entries] == ["first", "second"]

    def test_list_filters_by_status(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "pending one", MemorySource.ENV_FACT)
        store.add("coder", "approved one", MemorySource.RUN_LESSON, status="approved")
        approved = store.list("coder", status=MemoryStatus.APPROVED)
        assert [e.statement for e in approved] == ["approved one"]

    def test_list_filters_by_source(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "env note", MemorySource.ENV_FACT)
        store.add("coder", "lesson note", MemorySource.RUN_LESSON)
        env_entries = store.list("coder", source=MemorySource.ENV_FACT)
        assert [e.statement for e in env_entries] == ["env note"]

    def test_list_unknown_role_is_empty(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        assert store.list("nobody") == []


class TestRoleMemoryStoreSnapshot:
    def test_snapshot_only_includes_approved_entries(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "still pending", MemorySource.ENV_FACT)
        store.add("coder", "vetted fact", MemorySource.ENV_FACT, status="approved")
        snapshot = store.snapshot("coder")
        assert [e.statement for e in snapshot.entries] == ["vetted fact"]
        assert snapshot.chars_used == len("vetted fact")
        assert snapshot.char_limit == DEFAULT_CHAR_LIMIT

    def test_snapshot_as_text_formats_entries(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "vetted fact", MemorySource.ENV_FACT, status="approved")
        snapshot = store.snapshot("coder")
        assert snapshot.as_text() == "- (env_fact) vetted fact"

    def test_snapshot_empty_role_has_empty_text(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        snapshot = store.snapshot("nobody")
        assert snapshot.entries == []
        assert snapshot.as_text() == ""


class TestCreateRoleMemoryStore:
    def test_default_limit_when_no_config(self, tmp_path: Path):
        store = create_role_memory_store(tmp_path)
        assert store.char_limit_for("coder") == DEFAULT_CHAR_LIMIT

    def test_role_memory_limit_from_local_yaml(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "memory:\n  role_memory_limit: 500\n", encoding="utf-8"
        )
        store = create_role_memory_store(tmp_path)
        assert store.char_limit_for("coder") == 500

    def test_per_role_override_from_local_yaml(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "memory:\n"
            "  role_memory_limit: 500\n"
            "  role_memory_limits:\n"
            "    coding: 3000\n",
            encoding="utf-8",
        )
        store = create_role_memory_store(tmp_path)
        assert store.char_limit_for("coding") == 3000
        assert store.char_limit_for("other") == 500


class TestWriteApprovalQueue:
    def test_agent_write_defaults_to_pending_and_excluded_from_snapshot(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        assert store.snapshot("coder").entries == []

    def test_approve_moves_entry_into_snapshot(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        approved = store.approve("coder", entry.id, actor="owner@example.com")
        assert approved.status == MemoryStatus.APPROVED
        assert [e.statement for e in store.snapshot("coder").entries] == [
            "CI runs on Python 3.12"
        ]

    def test_reject_keeps_entry_out_of_snapshot(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "flaky claim", MemorySource.RUN_LESSON)
        rejected = store.reject("coder", entry.id, reason="unverified")
        assert rejected.status == MemoryStatus.REJECTED
        assert store.snapshot("coder").entries == []

    def test_approve_unknown_entry_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        with pytest.raises(MemoryAuditError):
            store.approve("coder", "does-not-exist")

    def test_approve_already_approved_entry_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add(
            "coder", "vetted fact", MemorySource.ENV_FACT, status="approved"
        )
        with pytest.raises(MemoryAuditError):
            store.approve("coder", entry.id)

    def test_reject_already_rejected_entry_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "claim", MemorySource.RUN_LESSON)
        store.reject("coder", entry.id)
        with pytest.raises(MemoryAuditError):
            store.reject("coder", entry.id)


class TestAuditLog:
    def test_approve_appends_audit_record_with_before_after(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        store.approve("coder", entry.id, actor="owner@example.com")

        records = store.audit_log("coder")
        assert len(records) == 1
        record = records[0]
        assert record.action == AuditAction.APPROVE
        assert record.entry_id == entry.id
        assert record.actor == "owner@example.com"
        assert record.before.status == MemoryStatus.PENDING
        assert record.after.status == MemoryStatus.APPROVED

    def test_audit_log_is_append_only_across_multiple_actions(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        a = store.add("coder", "fact a", MemorySource.ENV_FACT)
        b = store.add("coder", "fact b", MemorySource.ENV_FACT)
        store.approve("coder", a.id)
        store.reject("coder", b.id, reason="not useful")

        records = store.audit_log("coder")
        assert [r.action for r in records] == [AuditAction.APPROVE, AuditAction.REJECT]

    def test_audit_log_filters_by_entry_id(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        a = store.add("coder", "fact a", MemorySource.ENV_FACT)
        b = store.add("coder", "fact b", MemorySource.ENV_FACT)
        store.approve("coder", a.id)
        store.approve("coder", b.id)

        records = store.audit_log("coder", entry_id=a.id)
        assert len(records) == 1
        assert records[0].entry_id == a.id

    def test_audit_log_empty_for_unknown_role(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        assert store.audit_log("nobody") == []


class TestRollback:
    def test_rollback_approve_restores_pending_and_removes_from_snapshot(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        store.approve("coder", entry.id)
        assert store.snapshot("coder").entries != []

        [approve_record] = store.audit_log("coder")
        restored = store.rollback("coder", approve_record.id, actor="owner@example.com")

        assert restored.status == MemoryStatus.PENDING
        assert store.snapshot("coder").entries == []

    def test_rollback_appends_new_audit_record_without_rewriting_history(
        self, tmp_path: Path
    ):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coder", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        store.approve("coder", entry.id)
        [approve_record] = store.audit_log("coder")

        store.rollback("coder", approve_record.id)

        records = store.audit_log("coder")
        assert len(records) == 2
        assert records[0].action == AuditAction.APPROVE
        assert records[1].action == AuditAction.ROLLBACK
        assert records[1].before.status == MemoryStatus.APPROVED
        assert records[1].after.status == MemoryStatus.PENDING

    def test_rollback_unknown_audit_id_raises(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        with pytest.raises(MemoryAuditError):
            store.rollback("coder", "does-not-exist")


class TestRoleMemoryProvider:
    def test_snapshot_glued_into_prompt_at_run_start(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coding", "CI runs on Python 3.12", MemorySource.ENV_FACT)
        store.approve("coding", entry.id)

        provider = RoleMemoryProvider(
            tmp_path, role_for=lambda key: "coding", store=store
        )
        provider.initialize("coder-1")
        assert provider.system_prompt_block("coder-1") == (
            "- (env_fact) CI runs on Python 3.12"
        )

    def test_snapshot_frozen_at_initialize_not_refreshed(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        provider = RoleMemoryProvider(
            tmp_path, role_for=lambda key: "coding", store=store
        )
        provider.initialize("coder-1")
        assert provider.system_prompt_block("coder-1") == ""

        entry = store.add("coding", "fresh fact", MemorySource.ENV_FACT)
        store.approve("coding", entry.id)
        assert provider.system_prompt_block("coder-1") == ""

    def test_role_for_maps_agent_key_to_role(self, tmp_path: Path):
        store = RoleMemoryStore(tmp_path)
        entry = store.add("coding", "shared role fact", MemorySource.ENV_FACT)
        store.approve("coding", entry.id)

        provider = RoleMemoryProvider(
            tmp_path, role_for=lambda key: "coding", store=store
        )
        provider.initialize("coder-1")
        provider.initialize("coder-2")
        assert "shared role fact" in provider.system_prompt_block("coder-1")
        assert "shared role fact" in provider.system_prompt_block("coder-2")

    def test_search_finds_journaled_run_transcript(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append(
            "run/transcript",
            {"summary": "coder-1 fixed IMP-207"},
            agent="coder-1",
            elements=["IMP-207"],
        )
        provider = RoleMemoryProvider(tmp_path, role_for=lambda key: "coding")
        results = provider.search("IMP-207", k=5)
        assert len(results) == 1
        assert results[0]["kind"] == "run/transcript"

    def test_prefetch_delegates_to_episodic_search(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append("run/start", {"label": "one"}, agent="pm")
        provider = RoleMemoryProvider(tmp_path, role_for=lambda key: "pm")
        provider.initialize("pm")
        line = provider.prefetch("", "pm")
        assert "run/start" in line


@verifies("COM-2206")
def test_role_memory_store_emits_read_and_write_events(tmp_path: Path, monkeypatch):
    from src.journal.reader import JournalReader
    from src.roles.self_improvement import begin_role_run, finish_role_run

    monkeypatch.delenv("SPEC_EDITOR_MEMORY", raising=False)
    store = RoleMemoryStore(tmp_path)
    store.add(
        "coding",
        "CI runs on Python 3.12",
        MemorySource.ENV_FACT,
        status=MemoryStatus.APPROVED,
    )

    writes = list(JournalReader(tmp_path).iter_events(kinds=["memory/write"]))
    assert len(writes) == 1
    assert writes[0].payload["role"] == "coding"
    assert writes[0].payload["entries"] == 1

    mech = begin_role_run(tmp_path, "coding", run_id="r-mem")
    assert mech.memory_hits == 1
    assert "CI runs on Python 3.12" in mech.memory_text
    finish_role_run(tmp_path, "coding", "d1", True, run_id="r-mem")

    events = list(JournalReader(tmp_path).iter_events())
    (config,) = [e for e in events if e.kind == "config/version"]
    assert config.payload["role"] == "coding"
    assert config.payload["run_id"] == "r-mem"
    assert config.payload["memory_hits"] == 1

    reads = [e for e in events if e.kind == "memory/read"]
    assert len(reads) == 1
    assert reads[0].payload["role"] == "coding"
    assert reads[0].payload["hits"] == 1
    assert reads[0].run_id == "r-mem"

    (outcome,) = [e for e in events if e.kind == "outcome/labeled"]
    assert outcome.payload["role"] == "coding"
    assert outcome.payload["run_id"] == "r-mem"
    assert outcome.payload["label"] == "positive"

    begin_role_run(tmp_path, "empty-role", run_id="r-empty")
    assert len(list(JournalReader(tmp_path).iter_events(kinds=["memory/read"]))) == 1
