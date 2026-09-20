"""Tests for the layered agent memory system (src/memory/).

Covers: FileMemoryProvider (add/replace/remove, limits, policy
enforcement, frozen snapshot, atomic writes), EpisodicProvider
(incremental indexing, search, prefetch, FTS5-unavailable fallback),
MemoryManager (layer order, stable hashes, journal privacy), and the
create_memory_manager factory (kill switch, backend: none).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from src.agents.registry import AgentRegistry, MemoryPolicy
from src.journal import reset_journal_cache
from src.journal.models import LLM_FORBIDDEN_PAYLOAD_KEYS
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.memory import create_memory_manager, resolve_agent_key
from src.memory.episodic import EpisodicProvider
from src.memory.file_provider import (
    FileMemoryProvider,
    _parse_entries,
    _serialize_entries,
)
from src.memory.manager import MemoryManager


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


def _policy(personal=True, customer="write", episodic=True):
    def _for(agent_key: str) -> MemoryPolicy:
        return MemoryPolicy(personal=personal, customer=customer, episodic=episodic)

    return _for


def _call(provider, action, target, agent_key="a1", *, content=None, old=None):
    """Call the ``memory`` tool on a provider and parse its JSON result."""
    args: dict = {"action": action, "target": target}
    if content is not None:
        args["content"] = content
    if old is not None:
        args["old"] = old
    return json.loads(provider.handle_tool_call("memory", args, agent_key))


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — entries parsing
# ──────────────────────────────────────────────────────────────────


class TestEntryParsing:
    def test_round_trip_single_entry(self):
        entries = ["one entry"]
        assert _parse_entries(_serialize_entries(entries)) == entries

    def test_round_trip_multiline_entries(self):
        entries = ["line1\nline2", "another\nmultiline\nentry", "simple"]
        text = _serialize_entries(entries)
        assert _parse_entries(text) == entries

    def test_empty_text_has_no_entries(self):
        assert _parse_entries("") == []
        assert _parse_entries("   \n  ") == []


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — add / replace / remove
# ──────────────────────────────────────────────────────────────────


class TestFileMemoryProviderWrites:
    def test_add_creates_file_and_journals(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        result = _call(provider, "add", "personal", content="note A")
        assert result["ok"] is True
        assert result["chars"] == len("note A")

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert path.read_text(encoding="utf-8") == "note A"

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["memory/write"]))
        assert len(events) == 1
        payload = events[0].payload
        assert payload["target"] == "personal"
        assert payload["action"] == "add"
        assert payload["chars_before"] == 0
        assert payload["chars_after"] == len("note A")
        assert len(payload["entry_hash"]) == 16
        # Never the text.
        assert not (set(payload.keys()) & LLM_FORBIDDEN_PAYLOAD_KEYS)
        assert "note A" not in json.dumps(payload)

    def test_add_second_entry_appends(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="first")
        _call(provider, "add", "personal", content="second")
        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert _parse_entries(path.read_text(encoding="utf-8")) == ["first", "second"]

    def test_replace_by_unique_substring(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="alpha entry")
        _call(provider, "add", "personal", content="beta entry")
        result = _call(
            provider, "replace", "personal", old="alpha", content="ALPHA replaced"
        )
        assert result["ok"] is True
        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert _parse_entries(path.read_text(encoding="utf-8")) == [
            "ALPHA replaced",
            "beta entry",
        ]

    def test_remove_by_unique_substring(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="keep me")
        _call(provider, "add", "personal", content="drop me")
        result = _call(provider, "remove", "personal", old="drop")
        assert result["ok"] is True
        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert _parse_entries(path.read_text(encoding="utf-8")) == ["keep me"]

    def test_ambiguous_substring_rejected(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="entry one")
        _call(provider, "add", "personal", content="entry two")
        result = _call(provider, "remove", "personal", old="entry")
        assert "error" in result
        assert "2 entries" in result["error"]

    def test_no_match_rejected(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        result = _call(provider, "remove", "personal", old="nope")
        assert "error" in result
        assert "No entry" in result["error"]

    def test_write_is_atomic_no_tmp_leftover(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="note")
        agent_dir = tmp_path / "memory" / "agents" / "a1"
        names = [p.name for p in agent_dir.iterdir()]
        assert names == ["MEMORY.md"]


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — limits
# ──────────────────────────────────────────────────────────────────


class TestFileMemoryProviderLimits:
    def test_add_over_limit_rejected_with_hint(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, personal_limit=10, policy_for=_policy())
        result = _call(
            provider, "add", "personal", content="way too long for the limit"
        )
        assert "error" in result
        assert "10" in result["error"]
        assert "curate" in result["error"].lower()
        # Rejected write must not touch disk.
        assert not (tmp_path / "memory" / "agents" / "a1" / "MEMORY.md").exists()

    def test_customer_and_personal_limits_are_independent(self, tmp_path: Path):
        provider = FileMemoryProvider(
            tmp_path, customer_limit=5, personal_limit=500, policy_for=_policy()
        )
        customer_result = _call(provider, "add", "customer", content="too long")
        assert "error" in customer_result

        personal_result = _call(
            provider, "add", "personal", content="plenty of room here"
        )
        assert personal_result["ok"] is True


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — policy enforcement
# ──────────────────────────────────────────────────────────────────


class TestFileMemoryProviderPolicy:
    def test_customer_none_excludes_layer(self, tmp_path: Path):
        (tmp_path / "memory").mkdir()
        (tmp_path / "memory" / "CUSTOMER.md").write_text(
            "shared note", encoding="utf-8"
        )
        provider = FileMemoryProvider(tmp_path, policy_for=_policy(customer="none"))
        provider.initialize("a1")
        assert provider.customer_block("a1") == ""

    def test_customer_read_can_read_but_not_write(self, tmp_path: Path):
        (tmp_path / "memory").mkdir()
        (tmp_path / "memory" / "CUSTOMER.md").write_text(
            "shared note", encoding="utf-8"
        )
        provider = FileMemoryProvider(tmp_path, policy_for=_policy(customer="read"))
        provider.initialize("a1")
        assert "shared note" in provider.customer_block("a1")

        result = _call(provider, "add", "customer", content="x")
        assert "error" in result
        assert "read-only" in result["error"]

    def test_customer_write_can_write(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy(customer="write"))
        result = _call(provider, "add", "customer", content="x")
        assert result["ok"] is True

    def test_personal_false_disables_layer_and_tool_target(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy(personal=False))
        provider.initialize("a1")
        assert provider.system_prompt_block("a1") == ""
        result = _call(provider, "add", "personal", content="x")
        assert "error" in result


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — snapshot is frozen at initialize()
# ──────────────────────────────────────────────────────────────────


class TestFileMemoryProviderSnapshot:
    def test_snapshot_not_refreshed_after_initialize(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        provider.initialize("a1")
        assert provider.system_prompt_block("a1") == ""

        # Write directly to disk (simulating another process/session).
        _call(provider, "add", "personal", content="fresh note")

        # Still frozen — the write landed on disk but the snapshot didn't move.
        assert provider.system_prompt_block("a1") == ""

        # A brand new provider instance picks up the on-disk state.
        fresh_provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        fresh_provider.initialize("a1")
        assert "fresh note" in fresh_provider.system_prompt_block("a1")

    def test_customer_snapshot_shared_across_agent_keys(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "customer", content="shared note")
        fresh = FileMemoryProvider(tmp_path, policy_for=_policy())
        fresh.initialize("a1")
        fresh.initialize("a2")
        assert "shared note" in fresh.customer_block("a1")
        assert "shared note" in fresh.customer_block("a2")


# ──────────────────────────────────────────────────────────────────
# FileMemoryProvider — delegation ledger (on_delegation)
# ──────────────────────────────────────────────────────────────────


class TestDelegationLedger:
    def test_ledger_entry_appended_and_journaled(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        provider.on_delegation("do the thing", "done", "a1", "coder-1", status="ok")

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        text = path.read_text(encoding="utf-8")
        assert "## Delegations" in text
        assert "child=coder-1" in text
        assert "status=ok" in text
        assert 'task="do the thing"' in text

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["memory/write"]))
        assert len(events) == 1
        payload = events[0].payload
        assert payload["target"] == "personal"
        assert payload["action"] == "ledger"
        assert not (set(payload.keys()) & LLM_FORBIDDEN_PAYLOAD_KEYS)

    def test_ledger_task_excerpt_truncated_to_60_chars(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        long_task = "x" * 200
        provider.on_delegation(long_task, "done", "a1", "coder-1", status="failed")
        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        text = path.read_text(encoding="utf-8")
        assert f'task="{"x" * 60}"' in text
        assert "x" * 61 not in text

    def test_ledger_capped_at_20_lines_oldest_dropped(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        # Deliberately tiny child/task strings so the 800-char cap doesn't
        # kick in first — isolates the "keep last 20" rule.
        for i in range(25):
            provider.on_delegation(str(i), "done", "a1", "c", status="ok")

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        entries = _parse_entries(path.read_text(encoding="utf-8"))
        ledger = next(e for e in entries if e.startswith("## Delegations"))
        lines = [ln for ln in ledger.split("\n")[1:] if ln.strip()]
        assert len(lines) == 20
        assert 'task="0"' not in ledger  # oldest 5 dropped
        assert 'task="24"' in ledger  # newest kept

    def test_ledger_capped_at_800_chars(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        for i in range(20):
            provider.on_delegation(
                f"a very long task description number {i} " * 2,
                "done",
                "a1",
                "coder-1",
                status="ok",
            )
        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        entries = _parse_entries(path.read_text(encoding="utf-8"))
        ledger = next(e for e in entries if e.startswith("## Delegations"))
        assert len(ledger) <= 800
        # The cap forced fewer than 20 lines given how long each line is.
        lines = [ln for ln in ledger.split("\n")[1:] if ln.strip()]
        assert len(lines) < 20

    def test_ledger_coexists_with_other_personal_entries(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="a manual note")
        provider.on_delegation("task x", "done", "a1", "coder-1", status="ok")

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        entries = _parse_entries(path.read_text(encoding="utf-8"))
        assert "a manual note" in entries
        assert any(e.startswith("## Delegations") for e in entries)

    def test_manager_on_delegation_passes_status_through(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        manager.on_delegation("task y", "done", "coder-2", status="rejected")

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        text = path.read_text(encoding="utf-8")
        assert "status=rejected" in text
        assert "child=coder-2" in text

    def test_manager_on_delegation_defaults_status_to_ok(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        manager.on_delegation("task z", "done", "coder-3")  # no status kwarg

        path = tmp_path / "memory" / "agents" / "a1" / "MEMORY.md"
        assert "status=ok" in path.read_text(encoding="utf-8")


# ──────────────────────────────────────────────────────────────────
# EpisodicProvider
# ──────────────────────────────────────────────────────────────────


class TestEpisodicProvider:
    def test_index_new_is_incremental(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append("run/start", {"label": "one"}, agent="pm")
        provider = EpisodicProvider(tmp_path)
        assert provider.index_new() == 1
        assert provider.index_new() == 0  # nothing new

        writer.append("run/end", {"status": "ok"}, agent="pm")
        assert provider.index_new() == 1

    def test_search_finds_by_kind_and_payload(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append(
            "delegation/end",
            {"status": "ok", "cost_usd": 0.42},
            agent="coder-1",
            elements=["IMP-207"],
        )
        writer.append("run/start", {"label": "unrelated"}, agent="pm")

        provider = EpisodicProvider(tmp_path)
        provider.index_new()
        results = provider.search("delegation", k=5)
        assert len(results) == 1
        assert results[0]["kind"] == "delegation/end"
        assert results[0]["elements"] == ["IMP-207"]
        assert results[0]["payload"]["cost_usd"] == 0.42

    def test_prefetch_returns_compact_lines(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append(
            "delegation/end",
            {"status": "ok", "cost_usd": 0.42},
            agent="coder-1",
            elements=["IMP-207"],
        )
        provider = EpisodicProvider(tmp_path)
        line = provider.prefetch("delegation", "coder-1")
        assert "delegation/end" in line
        assert "coder-1" in line
        assert "cost=0.42" in line
        assert "IMP-207" in line

    def test_prefetch_empty_query_returns_recent(self, tmp_path: Path):
        writer = JournalWriter(tmp_path)
        writer.append("run/start", {"label": "a"}, agent="pm")
        writer.append("run/end", {"status": "ok"}, agent="pm")
        provider = EpisodicProvider(tmp_path)
        line = provider.prefetch("", "pm")
        assert "run/end" in line
        assert "run/start" in line

    def test_fts5_unavailable_falls_back_to_like_scan(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        import src.memory.episodic as episodic_module

        monkeypatch.setattr(episodic_module, "_fts5_available", lambda: False)

        writer = JournalWriter(tmp_path)
        writer.append(
            "delegation/end", {"status": "ok"}, agent="coder-1", elements=["IMP-1"]
        )

        provider = episodic_module.EpisodicProvider(tmp_path)
        assert provider._fts5 is False
        assert provider.index_new() == 1

        results = provider.search("delegation")
        assert len(results) == 1
        assert results[0]["kind"] == "delegation/end"

        # Table is a plain table, not a virtual FTS5 one.
        conn = sqlite3.connect(str(tmp_path / "journal" / "fts.sqlite"))
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='events'"
        ).fetchone()
        assert "VIRTUAL TABLE" not in row[0]

    def test_fts5_fallback_warns_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
    ):
        import src.memory.episodic as episodic_module

        monkeypatch.setattr(episodic_module, "_fts5_available", lambda: False)
        provider = episodic_module.EpisodicProvider(tmp_path)
        assert provider._warned_fallback is False
        provider._get_conn()
        assert provider._warned_fallback is True
        # Calling again must not flip any state / re-create the table.
        provider._get_conn()
        assert provider._warned_fallback is True


# ──────────────────────────────────────────────────────────────────
# MemoryManager — assembly
# ──────────────────────────────────────────────────────────────────


class TestMemoryManagerAssemble:
    def test_layer_order_and_names(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        assembled = manager.assemble(persona="PERSONA", task_context="TASK", query="q")
        assert [layer.name for layer in assembled.layers] == [
            "persona",
            "customer",
            "personal",
            "episodic",
            "task",
        ]
        assert assembled.text.startswith("PERSONA")
        assert assembled.text.endswith("TASK")

    def test_hashes_stable_across_two_assembles(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        first = manager.assemble(persona="PERSONA", task_context="TASK", query="q")
        second = manager.assemble(persona="PERSONA", task_context="TASK", query="q")
        assert first.layers == second.layers
        assert first.prefix_hash == second.prefix_hash

    def test_prefix_hash_ignores_task_layer(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        first = manager.assemble(persona="PERSONA", task_context="TASK A", query="q")
        second = manager.assemble(persona="PERSONA", task_context="TASK B", query="q")
        assert first.prefix_hash == second.prefix_hash

    def test_prompt_assembled_payload_has_no_text_keys(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        manager.assemble(persona="PERSONA", task_context="TASK", query="q")

        reader = JournalReader(tmp_path)
        events = list(reader.iter_events(kinds=["prompt/assembled"]))
        assert len(events) == 1
        payload = events[0].payload
        assert not (set(payload.keys()) & LLM_FORBIDDEN_PAYLOAD_KEYS)
        assert payload["agent"] == "a1"
        assert payload["total_chars"] == len("PERSONA\n\nTASK")
        assert len(payload["prefix_hash"]) == 16
        for layer in payload["layers"]:
            assert set(layer.keys()) == {"name", "chars", "hash16"}

    def test_tool_schemas_and_dispatch_round_trip(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        tools = manager.tool_schemas()
        assert [t.name for t in tools] == ["memory"]

        result = json.loads(
            manager.handle_tool_call(
                "memory", {"action": "add", "target": "personal", "content": "hi"}
            )
        )
        assert result["ok"] is True

    def test_unknown_tool_call_errors(self, tmp_path: Path):
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider])
        result = json.loads(manager.handle_tool_call("nonexistent", {}))
        assert "error" in result

    def test_on_pre_compress_fanout_survives_provider_error(self, tmp_path: Path):
        class BoomProvider:
            name = "boom"

            def initialize(self, agent_key):
                pass

            def on_pre_compress(self, messages, agent_key):
                raise RuntimeError("boom")

            def customer_block(self, agent_key):
                return ""

            def system_prompt_block(self, agent_key):
                return ""

            def prefetch(self, query, agent_key):
                return ""

            def tool_schemas(self):
                return []

        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        manager = MemoryManager(tmp_path, "a1", [provider, BoomProvider()])
        # Must not raise even though BoomProvider.on_pre_compress explodes.
        note = manager.on_pre_compress([])
        assert note == ""


# ──────────────────────────────────────────────────────────────────
# create_memory_manager factory
# ──────────────────────────────────────────────────────────────────


class TestCreateMemoryManager:
    def test_default_backend_is_file_and_on(self, tmp_path: Path):
        manager = create_memory_manager(tmp_path, "a1")
        assert isinstance(manager, MemoryManager)

    def test_kill_switch_disables_memory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("SPEC_EDITOR_MEMORY", "0")
        assert create_memory_manager(tmp_path, "a1") is None

    def test_backend_none_disables_memory(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "memory:\n  backend: none\n", encoding="utf-8"
        )
        assert create_memory_manager(tmp_path, "a1") is None

    def test_custom_limits_from_local_yaml(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "memory:\n  backend: file\n  customer_limit: 42\n  personal_limit: 99\n",
            encoding="utf-8",
        )
        manager = create_memory_manager(tmp_path, "a1")
        assert isinstance(manager, MemoryManager)
        # Providers list carries a FileMemoryProvider with the configured limits.
        file_provider = manager._providers[0]
        assert file_provider._customer_limit == 42
        assert file_provider._personal_limit == 99

    def test_episodic_false_omits_episodic_provider(self, tmp_path: Path):
        (tmp_path / "local.yaml").write_text(
            "memory:\n  backend: file\n  episodic: false\n", encoding="utf-8"
        )
        manager = create_memory_manager(tmp_path, "a1")
        names = [p.name for p in manager._providers]
        assert "episodic" not in names

    def test_resolve_agent_key_matches_role(self, tmp_path: Path):
        (tmp_path / "agents.yaml").write_text(
            "version: 2\nagents:\n  coder-1:\n    name: Coder 1\n    role: coding\n",
            encoding="utf-8",
        )
        registry = AgentRegistry.load(tmp_path)
        assert resolve_agent_key(registry, "coding") == "coder-1"

    def test_resolve_agent_key_falls_back_to_role(self, tmp_path: Path):
        registry = AgentRegistry.load(tmp_path)  # default registry, no "made-up-role"
        assert resolve_agent_key(registry, "made-up-role") == "made-up-role"
