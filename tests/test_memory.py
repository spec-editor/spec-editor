"""Tests for the layered agent memory system (src/memory/).

Covers: FileMemoryProvider (add/replace/remove, limits, policy
enforcement, frozen snapshot, atomic writes), EpisodicProvider
(incremental indexing, search, prefetch, FTS5-unavailable failure),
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
from src.tracing import implements_module, verifies

implements_module("COM-2817", "COM-385", "COM-609")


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

    def test_fts5_unavailable_skips_index_pass(self, tmp_path: Path, monkeypatch):
        from src.memory import episodic_index

        real_connect = episodic_index.store.connect

        class NoFTS:
            """Delegates to the cached journal connection; FTS5 scripts fail."""

            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def executescript(self, sql):
                raise sqlite3.OperationalError("no such module: fts5")

        JournalWriter(tmp_path).append("run/start", {})
        monkeypatch.setattr(
            episodic_index.store,
            "connect",
            lambda *a, **k: NoFTS(real_connect(*a, **k)),
        )
        assert EpisodicProvider(tmp_path).index_new() == 0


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
            "soul",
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

    def test_role_memory_provider_always_included(self, tmp_path: Path):
        manager = create_memory_manager(tmp_path, "a1")
        names = [p.name for p in manager._providers]
        assert "role_memory" in names

    def test_soul_glued_into_prompt_separately_from_memory(self, tmp_path: Path):
        # "coder" is a default-registry agent key whose role ("coding") has a
        # shipped SOUL.md (COM-054) — its text must land in the assembled
        # prompt as its own layer, distinct from the MEMORY-snapshot layers.
        manager = create_memory_manager(tmp_path, "coder")
        assembled = manager.assemble(persona="PERSONA", query="q")
        soul_layer = next(layer for layer in assembled.layers if layer.name == "soul")
        assert soul_layer.chars > 0
        assert "SOUL" in assembled.text
        assert "SOUL" not in (manager._providers[0].system_prompt_block("coder") or "")

    def test_unknown_role_gets_empty_soul_not_a_crash(self, tmp_path: Path):
        manager = create_memory_manager(tmp_path, "a1")
        assembled = manager.assemble(persona="PERSONA", query="q")
        soul_layer = next(layer for layer in assembled.layers if layer.name == "soul")
        assert soul_layer.chars == 0


class TestRoleMemoryReadAtTaskStart:
    @verifies("COM-2085", note="the task-start memory read carries the task id.")
    def test_role_memory_read_journaled_with_task_id(self, tmp_path: Path):
        """"""
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(provider, "add", "personal", content="The build uses Python 3.12.")
        manager = MemoryManager(tmp_path, "a1", [provider])
        manager.assemble(persona="P", query="q", task_id="TASK-7")

        events = list(JournalReader(tmp_path).iter_events(kinds=["memory/read"]))
        assert len(events) == 1
        assert events[0].payload["task_id"] == "TASK-7"
        assert events[0].payload["agent"] == "a1"

    @verifies("COM-2206", note="a task id alone is not memory use.")
    def test_empty_memory_does_not_emit_read(self, tmp_path: Path):
        """"""
        manager = MemoryManager(tmp_path, "a1", [])
        manager.assemble(persona="P", task_id="TASK-7")
        assert list(JournalReader(tmp_path).iter_events(kinds=["memory/read"])) == []


@verifies(
    "COM-2200", note="positive/negative entries, similar ones within the token bound."
)
def test_duty_memory_entries(tmp_path: Path):
    """"""
    from src.memory.duty_memory import DutyMemoryStore

    store = DutyMemoryStore(tmp_path)
    pos = store.record_duty_outcome_memory(
        "confirmed", "build fails on lint", "rerun ruff", "green"
    )
    neg = store.record_duty_outcome_memory(
        "overridden", "build fails on lint", "ignore", "fixed imports"
    )
    assert (pos.polarity, neg.polarity) == ("positive", "negative")
    store.record_duty_outcome_memory(
        "missed", "disk full on host", "none", "cleaned logs"
    )
    with pytest.raises(ValueError):
        store.record_duty_outcome_memory("weird", "p", "a", "r")

    text = store.select_duty_memory_for_prompt("build fails on lint again")
    assert "rerun ruff" in text and "fixed imports" in text
    assert "disk full" not in text
    bounded = store.select_duty_memory_for_prompt(
        "build fails on lint again", token_bound=15
    )
    assert 0 < len(bounded.splitlines()) < 2


@verifies(
    "COM-2201", note="candidate after three matching entries, accepted only by a human."
)
def test_duty_rule_candidate(tmp_path: Path):
    """"""
    from src.memory.duty_memory import DutyMemoryStore

    store = DutyMemoryStore(tmp_path)
    for _ in range(2):
        store.record_duty_outcome_memory(
            "reverted", "flaky e2e", "restart", "fixed test"
        )
    assert store.propose_duty_rule_candidate() == []
    store.record_duty_outcome_memory("reverted", "flaky e2e", "restart", "fixed test")
    (cand,) = store.propose_duty_rule_candidate()
    assert store.propose_duty_rule_candidate() == []

    with pytest.raises(PermissionError):
        store.create_soul("# core", by_human=False)
    store.create_soul("# core", by_human=True)
    with pytest.raises(PermissionError):
        store.accept_candidate(cand.id, by_human=False)
    assert "Learned rule" not in (tmp_path / "memory/duty/SOUL.md").read_text()
    store.accept_candidate(cand.id, by_human=True)
    assert "flaky e2e" in (tmp_path / "memory/duty/SOUL.md").read_text()
    assert (
        "role_config_change"
        in (tmp_path / "memory/duty/config_changes.jsonl").read_text()
    )


@verifies("COM-2206", note="every role gets every mechanism through one path.")
def test_default_all_roles(tmp_path: Path):
    """"""
    from src.roles.self_improvement import MECHANISMS, enable_mechanisms_for_role

    for role in ("analyst", "sre", "code-reviewer", "coding"):
        got = enable_mechanisms_for_role(role)
        assert got.enabled == MECHANISMS
    assert enable_mechanisms_for_role("analyst").soul_missing
    assert "COM-2074" in enable_mechanisms_for_role("analyst").reports[0]
    assert not enable_mechanisms_for_role("coding").soul_missing


@verifies("COM-2207", note="one finding per silent mechanism, none for idle roles.")
def test_daily_silent_mechanism(tmp_path: Path):
    """"""
    from src.roles.self_improvement import (
        MECHANISM_EVENTS,
        check_mechanisms_daily,
        confirm_by_live_event,
    )

    writer = JournalWriter(tmp_path)
    ts = "2026-11-09T10:00:00.000Z"
    writer.append("run/start", {}, agent="analyst", ts=ts)
    writer.append("memory/read", {"agent": "analyst"}, agent="analyst", ts=ts)
    found = check_mechanisms_daily(tmp_path, ["analyst", "sre"], "2026-11-09")
    assert {f.role for f in found} == {"analyst"}
    assert len(found) == len(MECHANISM_EVENTS) - 1
    assert "memory_read" not in {f.mechanism for f in found}

    # COM-2208: tests alone do not confirm; a live event does.
    kw = {"tests_passed": True, "prior_status": "reviewed"}
    assert (
        confirm_by_live_event(tmp_path, "COM-2085", "memory_read", **kw) == "reviewed"
    )
    writer.append(
        "memory/read", {"agent": "analyst"}, agent="analyst", elements=["COM-2085"]
    )
    assert (
        confirm_by_live_event(tmp_path, "COM-2085", "memory_read", **kw) == "confirmed"
    )
    assert (
        confirm_by_live_event(
            tmp_path,
            "COM-2085",
            "memory_read",
            tests_passed=False,
            prior_status="reviewed",
        )
        == "reviewed"
    )


def _kinds(tmp_path):
    from src.journal.reader import JournalReader

    return [e.kind for e in JournalReader(tmp_path).iter_events()]


@verifies("COM-2206")
def test_role_layer_emits_events(tmp_path: Path):
    """"""
    from src.roles.self_improvement import begin_role_run, finish_role_run

    for role in ("coding", "delivery-coordinator"):
        begin_role_run(
            tmp_path, role, run_id=f"r-{role}", soul_version="v3", memory_hits=2
        )
        finish_role_run(
            tmp_path, role, "d1", True, run_id=f"r-{role}", memory_written=True
        )
    kinds = _kinds(tmp_path)
    for k in ("config/version", "memory/read", "memory/write", "outcome/labeled"):
        assert kinds.count(k) == 2
    assert "soul/loaded" not in kinds
    begin_role_run(tmp_path, "sre", run_id="r-sre")
    finish_role_run(tmp_path, "sre", "d1", False, run_id="r-sre")
    kinds = _kinds(tmp_path)
    assert kinds.count("memory/read") == 2 and kinds.count("memory/write") == 2


@verifies("COM-2207")
def test_daily_engine_call_reopen(tmp_path: Path):
    """"""
    from src.journal.writer import JournalWriter
    from src.roles.self_improvement import run_daily_engine_check

    ts = "2026-11-09T10:00:00.000Z"
    w = JournalWriter(tmp_path)
    w.append("run/start", {}, agent="analyst", ts=ts)
    w.append("memory/read", {"agent": "analyst"}, agent="analyst", ts=ts)
    got = run_daily_engine_check(
        tmp_path,
        ["analyst"],
        "2026-11-09",
        {"COM-2085": "memory_read", "COM-101": "soul"},
    )
    assert got == ["COM-101"]


@verifies("COM-2206")
def test_shared_labeler(tmp_path: Path):
    """"""
    from src.roles.self_improvement import label_outcome

    assert label_outcome(tmp_path, "sre", "d1", False) == "negative"
    assert label_outcome(tmp_path, "sre", "d2", True) == "positive"
    assert _kinds(tmp_path).count("outcome/labeled") == 2


@verifies("COM-2369")
def test_shared_labeler_journal_outcomes(tmp_path: Path):
    """label_journal_outcome: replan with operator_review is negative with both artefacts."""
    from src.memory.role_memory import create_role_memory_store
    from src.roles.self_improvement import label_journal_outcome

    neg = label_journal_outcome(
        tmp_path,
        "planner",
        "manager_action",
        {
            "action": "replan",
            "operator_review": True,
            "decision": "p1",
            "original": "plan A",
            "corrected": "plan B",
        },
    )
    pos = label_journal_outcome(
        tmp_path,
        "planner",
        "plan/accepted",
        {"decision": "p2", "accepted_first_pass": True},
    )
    assert (neg, pos) == ("negative", "positive")
    assert (
        label_journal_outcome(
            tmp_path, "planner", "manager_action", {"action": "replan"}
        )
        is None
    )
    assert _kinds(tmp_path).count("outcome/labeled") == 2
    statements = [
        e.statement for e in create_role_memory_store(tmp_path).list("planner")
    ]
    assert (
        len(statements) == 2 and "plan A" in statements[0] and "plan B" in statements[0]
    )


@verifies("COM-2370")
def test_role_kpis(tmp_path: Path):
    """The delivery coordinator's KPIs computed on their window from journal facts:
    plan parallelism (share of plans with two or more independent FIX tasks, and
    mean concurrent coder runs) and plan lead time to confirmation."""
    from datetime import UTC, datetime, timedelta

    from src.roles.self_improvement import define_role_kpis

    now = datetime.now(UTC)

    def at(minutes_ago: float) -> str:
        return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

    w = JournalWriter(tmp_path)
    # outside the 7d window: an independent-FIX plan that must not count
    w.append(
        "plan/applied",
        {"plan_id": "P-old", "tasks": [{"id": "FIX-1"}, {"id": "FIX-2"}]},
        agent="delivery-coordinator",
        ts=at(60 * 24 * 8),
    )
    # P-1: FIX-1 and FIX-2 independent (only a shared prerequisite T1)
    w.append(
        "plan/applied",
        {
            "plan_id": "P-1",
            "tasks": [
                {"id": "T1"},
                {"id": "FIX-1", "depends_on": ["T1"]},
                {"id": "FIX-2", "depends_on": ["T1"]},
            ],
        },
        agent="delivery-coordinator",
        ts=at(100),
    )
    # P-2: FIX-2 depends on FIX-1 through T2: no independent pair
    w.append(
        "plan/applied",
        {
            "plan_id": "P-2",
            "tasks": [
                {"id": "FIX-1"},
                {"id": "T2", "depends_on": ["FIX-1"]},
                {"id": "FIX-2", "depends_on": ["T2"]},
            ],
        },
        agent="delivery-coordinator",
        ts=at(90),
    )
    # P-3: a single FIX task first, then a revision adding an independent second one
    w.append(
        "plan/applied",
        {"plan_id": "P-3", "tasks": [{"id": "FIX-1"}]},
        agent="delivery-coordinator",
        ts=at(80),
    )
    w.append(
        "plan/applied",
        {"plan_id": "P-3", "tasks": [{"id": "FIX-1"}, {"id": "FIX-2"}]},
        agent="delivery-coordinator",
        ts=at(70),
    )
    # P-4: one FIX task only
    w.append(
        "plan/applied",
        {"plan_id": "P-4", "tasks": [{"id": "A"}, {"id": "FIX-1"}]},
        agent="delivery-coordinator",
        ts=at(60),
    )
    # coder runs: r1 starts (1 open), r2 starts (2 open), r1 ends, r3 starts (2 open),
    # r2 and r3 end, r4 starts (1 open): mean (1 + 2 + 2 + 1) / 4 = 1.5
    for kind, run in (
        ("run/start", "r1"),
        ("run/start", "r2"),
        ("run/end", "r1"),
        ("run/start", "r3"),
        ("run/end", "r2"),
        ("run/end", "r3"),
        ("run/start", "r4"),
    ):
        w.append(kind, {}, agent="coding", run_id=run, ts=at(50))
    # a tester run open meanwhile is not a coder run
    w.append("run/start", {}, agent="tester", run_id="t1", ts=at(50))
    # lead time: P-1 closed done 40 min after its first plan/applied, P-3 20 min
    # after its first one; P-2 failed (not a confirmation)
    w.append("delivery/plan-closed", {"plan_id": "P-1", "outcome": "done"}, ts=at(60))
    w.append("delivery/plan-closed", {"plan_id": "P-3", "outcome": "done"}, ts=at(60))
    w.append("delivery/plan-closed", {"plan_id": "P-2", "outcome": "failed"}, ts=at(10))

    kpis = define_role_kpis(tmp_path, "delivery-coordinator")
    assert kpis["plan_parallelism"] == 2 / 4  # P-1 and P-3 of P-1..P-4
    assert kpis["coder_concurrency"] == 1.5
    assert kpis["plan_lead_time"] == (40 * 60 + 20 * 60) / 2
    values = {
        e.payload["key"]: (e.payload["value"], e.payload["window"])
        for e in JournalReader(tmp_path).iter_events(kinds=["kpi/value"])
    }
    assert values == {
        "plan_parallelism": (0.5, "7d"),
        "coder_concurrency": (1.5, "7d"),
        "plan_lead_time": (1800.0, "7d"),
    }


@verifies("COM-2370")
def test_role_kpis_every_role(tmp_path: Path):
    """Every zone's KPIs are computed from journal facts, each with formula,
    window, target, current value, daily history and trend."""
    from datetime import UTC, datetime, timedelta

    from src.roles.self_improvement import (
        _load_role_kpi_store,
        _save_role_kpi_store,
        define_role_kpis,
        role_kpi_values,
    )
    from src.storage.filesystem import shared_storage

    w = JournalWriter(tmp_path)
    w.append("engine/sweep-profile", {"cycle_s": 1.0}, agent="ops")
    w.append("engine/sweep-profile", {"cycle_s": 3.0}, agent="ops")
    w.append("task/verify", {"task_id": "T-1", "verdict": "pass"}, agent="tester")
    w.append("task/verify", {"task_id": "T-2", "verdict": "unable"}, agent="tester")
    assert define_role_kpis(tmp_path, "operator")["sweep_cycle_time"] == 2.0
    assert define_role_kpis(tmp_path, "tester")["unverifiable_share"] == 0.5
    # the tester's verifies are not of coding's tasks: no pipeline-wide value
    assert define_role_kpis(tmp_path, "coding") == {}

    # yesterday's point of the sweep KPI: today's higher value trends up
    store = _load_role_kpi_store(tmp_path)
    yesterday = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    store["KPI-operator-sweep_cycle_time"]["history"] = [
        {"day": yesterday, "value": 1.0}
    ]
    _save_role_kpi_store(tmp_path, store)

    w.append("task/done", {"task_id": "T-3"}, agent="coding")
    w.append("task/verify", {"task_id": "T-3", "verdict": "pass"}, agent="tester")
    w.append(
        "task/verify",
        {"task_id": "T-4", "verdict": "pass", "duration_s": 30.0},
        agent="tester",
    )
    w.append("llm/call-finished", {"cost_usd": 3.0}, agent="coding")
    for source, verdict in (("SRC-1", "refused"), ("SRC-2", "accept")):
        w.append(
            "analysis/validation",
            {"source_id": source, "verdict": verdict},
            agent="analyst",
        )
    assert define_role_kpis(tmp_path, "coding") == {
        "cost_per_confirmed_task": 3.0,
        "first_attempt_success": 1.0,
    }
    analyst = define_role_kpis(tmp_path, "analyst")
    assert analyst["refusal_rate"] == 0.5
    assert 0 <= analyst["open_finding_age"] < 1
    assert define_role_kpis(tmp_path, "tester")["verify_duration"] == 30.0
    operator = define_role_kpis(tmp_path, "operator")
    assert operator == {"cost_per_source": 1.5, "sweep_cycle_time": 2.0}

    stored = _load_role_kpi_store(tmp_path)
    for kpi_id, entry in stored.items():
        for attr in ("formula", "window", "target"):
            assert entry.get(attr) not in (None, ""), (kpi_id, attr)
    sweep = stored["KPI-operator-sweep_cycle_time"]
    assert [p["value"] for p in sweep["history"]] == [1.0, 2.0]
    assert sweep["trend"] == "up"
    # REQ-490: the kpis live in the tool's own store, never in the project's aspects
    assert not [
        s for s in shared_storage(tmp_path).list_all() if s.element_type == "kpi"
    ]
    assert not list(tmp_path.rglob("KPI-*.md"))
    assert (
        role_kpi_values(tmp_path, "operator")["KPI-operator-sweep_cycle_time"]["value"]
        == 2.0
    )
    # one of the three verifies the tester journaled ended unverifiable
    assert role_kpi_values(tmp_path, "tester")["KPI-tester-unverifiable_share"][
        "value"
    ] == pytest.approx(1 / 4)


@verifies("COM-2648")
def test_role_kpis_single_journal_read(tmp_path: Path, monkeypatch):
    """COM-2648.read_kpi_facts_once: all KPIs of the role share one iter_events call."""
    from src.roles.self_improvement import _KPI_EVENT_KINDS, ROLE_KPIS, define_role_kpis

    assert len(ROLE_KPIS["operator"]) == 2
    JournalWriter(tmp_path).append(
        "engine/sweep-profile", {"cycle_s": 1.0}, agent="ops"
    )
    calls = []
    real = JournalReader.iter_events

    def counting(self, **kw):
        if tuple(kw.get("kinds") or ()) == _KPI_EVENT_KINDS:
            calls.append(kw)
        return real(self, **kw)

    monkeypatch.setattr(JournalReader, "iter_events", counting)
    define_role_kpis(tmp_path, "operator")
    assert len(calls) == 1


@verifies("COM-2648")
def test_role_kpis_incremental_read(tmp_path: Path, monkeypatch):
    """COM-2648.read_kpi_facts_once: the second call reads only new events, same values."""
    from src.roles import self_improvement as si

    w = JournalWriter(tmp_path)
    w.append("engine/sweep-profile", {"cycle_s": 1.0}, agent="ops")
    w.append("engine/sweep-profile", {"cycle_s": 3.0}, agent="ops")
    assert si.define_role_kpis(tmp_path, "operator")["sweep_cycle_time"] == 2.0
    w.append("engine/sweep-profile", {"cycle_s": 8.0}, agent="ops")
    seen = []
    real = JournalReader.iter_events

    def recording(self, **kw):
        for e in real(self, **kw):
            seen.append(e.payload["cycle_s"])
            yield e

    monkeypatch.setattr(JournalReader, "iter_events", recording)
    second = si.define_role_kpis(tmp_path, "operator")
    assert seen == [8.0]
    si._KPI_FACTS.clear()
    assert si.define_role_kpis(tmp_path, "operator") == second


@verifies("COM-2370")
def test_role_kpis_called_by_loop(tmp_path: Path):
    """A role run through the loop entry journals kpi/value with no per-role code."""
    from src.roles.self_improvement import run_role

    JournalWriter(tmp_path).append(
        "engine/sweep-profile", {"cycle_s": 1.5}, agent="ops"
    )
    assert run_role(tmp_path, "operator", lambda: True)
    assert "kpi/value" in _kinds(tmp_path)


@verifies("COM-2370")
def test_sweep_kpi_gate_reads_kpi_values(tmp_path: Path):
    """The release gate reads the sweep cycle time KPI from kpi_values."""
    import json

    from src.agents.operator_on_duty import verify_sweep_kpi_gate

    assert not verify_sweep_kpi_gate(str(tmp_path))[0]
    (tmp_path / "runtime").mkdir(exist_ok=True)
    for value, ok in ((1.0, True), (2.5, False)):
        (tmp_path / "runtime" / "kpi_values.json").write_text(
            json.dumps(
                {"kpis": {"KPI-1": {"title": "Sweep cycle time", "value": value}}}
            )
        )
        assert verify_sweep_kpi_gate(str(tmp_path))[0] is ok


@verifies("COM-2206")
def test_rules_from_labels():
    """"""
    from src.roles.self_improvement import accept_rule, propose_rules_from_labels

    ok = [{"pattern": "p", "label": "positive"}] * 18 + [
        {"pattern": "p", "label": "negative"}
    ] * 2
    few = [{"pattern": "q", "label": "positive"}] * 19
    weak = [{"pattern": "r", "label": "positive"}] * 17 + [
        {"pattern": "r", "label": "negative"}
    ] * 3
    (rule,) = propose_rules_from_labels(ok + few + weak)
    assert rule["pattern"] == "p"
    assert accept_rule([], 4, rule) == (["p"], 5)


@verifies("REQ-490", note="seed the installation's role KPI store.")
def _write_kpi_values(project: Path, kpis: dict[str, dict]) -> None:
    """"""
    from src.roles.self_improvement import _save_role_kpi_store

    _save_role_kpi_store(project, kpis)


@verifies("COM-2206")
def test_planner_rule_experiment(tmp_path: Path):
    """"""
    from src.roles.self_improvement import PLANNER_RULE, run_planner_rule_experiment

    assert "disjoint" in PLANNER_RULE
    _write_kpi_values(
        tmp_path,
        {"KPI-001": {"value": 1.0, "direction": "max", "owner_role": "planner"}},
    )
    cur = {"cost": 2.0}
    assert (
        run_planner_rule_experiment(
            tmp_path, cur, {"kpis": {"KPI-001": 1.5}, "cost": 2.0}
        )
        == "variant"
    )
    assert (
        run_planner_rule_experiment(
            tmp_path, cur, {"kpis": {"KPI-001": 1.5}, "cost": 3.0}
        )
        == "current"
    )
    assert "experiment/eligible" in _kinds(tmp_path)
    assert _kinds(tmp_path).count("experiment/assigned") == 1


def _isolated_loop_project(project: Path, monkeypatch: pytest.MonkeyPatch):
    """Set up an isolated project wired to the real task queue, worker loop and engine sweep."""
    import asyncio
    import shutil
    import sys
    import threading
    import time
    from contextlib import contextmanager

    from src import tracing
    from src.mcp.system_tools import handle_system_command
    from src.providers.base import LLMResponse, Message, MessageRole
    from src.providers.factory import ProviderDecision
    from src.storage.filesystem import _shared_storage_cache, _shared_storage_lock
    from src.tracing import drain_op_events
    from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
    from tests.needs_plugin import plugin_or_skip

    worker_cls = plugin_or_skip("persistent_agent", "AgentWorker")
    file_queue_cls = plugin_or_skip("task_queue", "FileTaskQueue")
    task_cls = plugin_or_skip("task_queue", "Task")
    get_provider_fn = plugin_or_skip("providers", "get_provider")
    providers_module = sys.modules[get_provider_fn.__module__]
    set_writable = plugin_or_skip("pipeline.engine", "set_project_writable")
    engines = plugin_or_skip("pipeline.engine", "_ENGINES")
    writable_projects = plugin_or_skip("pipeline.engine", "_WRITABLE_PROJECTS")
    managers = plugin_or_skip("pipeline.workers", "_MANAGERS")

    def _join_sweep_threads() -> None:
        current = threading.current_thread()
        deadline = time.monotonic() + 5.0
        for thread in list(threading.enumerate()):
            if (
                thread is current
                or thread.name not in ("ops-tick", "idle-audit")
                or not thread.is_alive()
            ):
                continue
            thread.join(timeout=max(0.0, deadline - time.monotonic()))

    class _LoopLlmDouble:
        model = "fake/echo"

        def __init__(self) -> None:
            self.messages: list[list[Message]] = []
            self.fail = False

        def supports_tools(self) -> bool:
            return False

        async def complete(self, messages, **_kwargs):
            self.messages.append(list(messages))
            if self.fail:
                raise RuntimeError("model failed")
            return LLMResponse(content="done", cost_usd=0.0)

    llm_double = _LoopLlmDouble()
    state: dict[str, object] = {
        "worker": None,
        "current_task_id": None,
        "write_lesson": "",
    }

    class _LoopCodingBackend:
        def __init__(self, project_path: Path) -> None:
            self._project_path = Path(project_path)

        async def run(self, storage, task, model="sonnet", effort="", **_kw):
            del storage
            active_worker = state["worker"]
            active_task_id = str(state["current_task_id"] or "")
            assert active_worker is not None
            with active_worker._gateway.run(
                "coding",
                task_id=active_task_id or None,
                provider=llm_double,
            ) as gw_run:
                await gw_run.complete([Message(role=MessageRole.USER, content=task)])
            lesson = str(state["write_lesson"] or "")
            if lesson:
                assert active_worker._memory is not None
                raw = active_worker._memory.handle_tool_call(
                    "propose_memory_lesson",
                    {"statement": lesson, "source": "run_lesson"},
                )
                assert json.loads(raw)["ok"] is True
            return {
                "status": "ok",
                "output": f"Completed {model} {effort}".strip(),
                "error": "",
                "files_changed": ["checkout.py"],
            }

        def shutdown(self) -> None:
            pass

    @contextmanager
    def _activate():
        _join_sweep_threads()
        engines.clear()
        writable_projects.clear()
        managers.clear()
        project.mkdir(parents=True, exist_ok=True)
        shutil.copy(SAMPLE_METHODOLOGY_PATH, project / "methodology.yaml")
        (project / "project.yaml").write_text("key: tst\n", encoding="utf-8")
        (project / "local.yaml").write_text(
            "llm:\n  provider: fake\n  model: echo\n"
            "queue_url: file://tasks\n"
            "code:\n  snapshot_runs: false\n"
            "delivery:\n  workers:\n    auto_start: false\n",
            encoding="utf-8",
        )
        monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", f"file://{project / 'tasks'}")
        monkeypatch.setattr(tracing, "_process_project", project.resolve())
        set_writable(project, True)
        decision = ProviderDecision(
            role="coding",
            provider="claude-code",
            model="sonnet",
            provider_model="sonnet",
            effort="medium",
            account_id="test",
        )
        monkeypatch.setattr(
            worker_cls, "_provider_decision", lambda _self, _task: decision
        )
        monkeypatch.setattr(
            providers_module,
            "get_provider",
            lambda _name, path, **_kw: _LoopCodingBackend(Path(path)),
        )
        worker = worker_cls(role="coding", project_path=project)
        state["worker"] = worker

        async def _claim_and_run_once(expected_task_id: str | None = None):
            queue = file_queue_cls(f"file://{project / 'tasks'}")
            await queue.connect()
            subscription = queue.subscribe("coding")
            try:
                claimed = await asyncio.wait_for(anext(subscription), timeout=5.0)
                if expected_task_id is not None:
                    assert claimed.task_id == expected_task_id
                state["current_task_id"] = claimed.task_id
                await worker.run_manager_tick(queue, claimed)
                return claimed
            finally:
                await subscription.aclose()
                await queue.close()

        def claim_and_run(expected_task_id: str | None = None):
            claimed = asyncio.run(_claim_and_run_once(expected_task_id))
            drain_op_events()
            return claimed

        try:
            yield {
                "worker": worker,
                "task_cls": task_cls,
                "file_queue_cls": file_queue_cls,
                "llm_double": llm_double,
                "state": state,
                "claim_and_run": claim_and_run,
                "handle_system_command": handle_system_command,
                "drain_op_events": drain_op_events,
            }
        finally:
            _join_sweep_threads()
            for manager in list(managers.values()):
                manager.stop_all()
            managers.clear()
            engines.clear()
            writable_projects.clear()
            with _shared_storage_lock:
                _shared_storage_cache.pop(str(project.resolve()), None)

    return _activate()


@verifies("COM-2206", note="a real role run emits every mechanism event.")
def test_role_run_through_loop_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """"""
    from src.journal.store import last_seq
    from src.llm.gateway import _current_soul_version
    from src.memory.role_memory import MemorySource, MemoryStatus, RoleMemoryStore

    monkeypatch.delenv("SPEC_EDITOR_MEMORY", raising=False)
    project = tmp_path / "loop_project"
    with _isolated_loop_project(project, monkeypatch) as env:
        handle_cmd = env["handle_system_command"]
        expected_soul_version = _current_soul_version("coding")
        assert expected_soul_version not in (None, "", "none")

        bug = handle_cmd(
            {
                "command": "report_bug",
                "project_path": str(project),
                "title": "Checkout times out",
                "description": "Checkout fails after 10s under load.",
            }
        )
        assert bug["status"] == "draft"

        # First real role run through the loop entry point without memory use:
        # neither memory/read nor memory/write may be emitted.
        seq_before_no_mem = last_seq(project) + 1
        pushed_no_mem = handle_cmd(
            {
                "command": "run_agent",
                "project_path": str(project),
                "agent_key": "coder",
                "params": {
                    "goal": "Increase checkout timeout without memory",
                    "element_id": bug["id"],
                },
            }
        )
        claimed_no_mem = env["claim_and_run"](pushed_no_mem["task_id"])
        no_mem_events = list(
            JournalReader(project).iter_events(min_seq=seq_before_no_mem)
        )
        no_mem_kinds = [e.kind for e in no_mem_events]
        assert "soul/loaded" not in no_mem_kinds
        assert "memory/read" not in no_mem_kinds
        assert "memory/write" not in no_mem_kinds

        (cfg_no_mem,) = [e for e in no_mem_events if e.kind == "config/version"]
        assert cfg_no_mem.run_id == claimed_no_mem.task_id
        assert cfg_no_mem.payload["role"] == "coding"
        assert cfg_no_mem.payload["run_id"] == claimed_no_mem.task_id
        assert cfg_no_mem.payload["soul_version"] == expected_soul_version
        assert cfg_no_mem.payload["variant"] == "default"
        assert cfg_no_mem.payload["memory_hits"] == 0

        (out_no_mem,) = [e for e in no_mem_events if e.kind == "outcome/labeled"]
        assert out_no_mem.run_id == claimed_no_mem.task_id == cfg_no_mem.run_id
        assert out_no_mem.payload["role"] == "coding"
        assert out_no_mem.payload["run_id"] == claimed_no_mem.task_id
        assert out_no_mem.payload["label"] == "positive"

        # Seed approved role memory before the second run, then verify one real
        # role run through the loop entry point journals config/version,
        # memory/read, memory/write and outcome/labeled with full payloads.
        store = RoleMemoryStore(project)
        store.add(
            "coding",
            "Checkout tests run in foreground with pytest",
            MemorySource.ENV_FACT,
            status=MemoryStatus.APPROVED,
        )
        env["state"]["write_lesson"] = "Timeout setting lives in checkout.py"
        seq_before_mem_run = last_seq(project) + 1
        pushed_mem = handle_cmd(
            {
                "command": "run_agent",
                "project_path": str(project),
                "agent_key": "coder",
                "params": {
                    "goal": "Increase checkout timeout using memory",
                    "element_id": bug["id"],
                },
            }
        )
        claimed_mem = env["claim_and_run"](pushed_mem["task_id"])
        mem_events = list(
            JournalReader(project).iter_events(min_seq=seq_before_mem_run)
        )
        mem_kinds = [e.kind for e in mem_events]
        assert "soul/loaded" not in mem_kinds
        for required_kind in (
            "run/start",
            "config/version",
            "memory/read",
            "memory/write",
            "outcome/labeled",
        ):
            assert required_kind in mem_kinds

        (cfg_mem,) = [e for e in mem_events if e.kind == "config/version"]
        assert cfg_mem.run_id == claimed_mem.task_id
        assert cfg_mem.payload["role"] == "coding"
        assert cfg_mem.payload["run_id"] == claimed_mem.task_id
        assert cfg_mem.payload["soul_version"] == expected_soul_version
        assert cfg_mem.payload["variant"] == "default"
        assert cfg_mem.payload["memory_hits"] == 1

        reads_mem = [
            e
            for e in mem_events
            if e.kind == "memory/read" and e.run_id == claimed_mem.task_id
        ]
        assert len(reads_mem) == 1
        assert reads_mem[0].payload["role"] == "coding"
        assert reads_mem[0].payload["hits"] == 1
        prompt_sent = "\n".join(m.content or "" for m in env["llm_double"].messages[-1])
        assert "Checkout tests run in foreground with pytest" in prompt_sent

        (write_mem,) = [e for e in mem_events if e.kind == "memory/write"]
        assert write_mem.payload["role"] == "coding"
        assert write_mem.payload["entries"] == 2

        (out_mem,) = [e for e in mem_events if e.kind == "outcome/labeled"]
        assert out_mem.run_id == claimed_mem.task_id == cfg_mem.run_id
        assert out_mem.payload["role"] == "coding"
        assert out_mem.payload["run_id"] == claimed_mem.task_id
        assert out_mem.payload["label"] == "positive"


@verifies(
    "COM-2206",
    note="a gateway run inside the loop's layer adds no second config/version.",
)
def test_role_run_through_loop_entry_nested_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """"""
    import asyncio

    from src.journal.store import last_seq
    from src.llm.gateway import _current_soul_version

    monkeypatch.delenv("SPEC_EDITOR_MEMORY", raising=False)
    project = tmp_path / "nested_project"
    with _isolated_loop_project(project, monkeypatch) as env:
        expected_soul_version = _current_soul_version("coding")
        assert expected_soul_version not in (None, "", "none")
        bug = env["handle_system_command"](
            {
                "command": "report_bug",
                "project_path": str(project),
                "title": "Nested gateway check",
                "description": "Ensure nested gateway reuses active role layer.",
            }
        )
        seq_before = last_seq(project) + 1
        task = env["task_cls"](
            task_id="T-nested-1",
            role="coding",
            payload={
                "action": "implement_task",
                "goal": "Verify nested gateway reuse",
                "element_ids": [bug["id"]],
            },
        )
        env["state"]["current_task_id"] = task.task_id
        result = asyncio.run(env["worker"].handle_task(task))
        env["drain_op_events"]()
        assert result.status == "ok"
        assert len(env["llm_double"].messages) == 1

        events = list(JournalReader(project).iter_events(min_seq=seq_before))
        kinds = [e.kind for e in events]
        assert kinds.count("config/version") == 1
        assert kinds.count("outcome/labeled") == 1
        assert "memory/read" not in kinds and "memory/write" not in kinds

        (cfg,) = [e for e in events if e.kind == "config/version"]
        (out,) = [e for e in events if e.kind == "outcome/labeled"]
        assert cfg.run_id == out.run_id == "T-nested-1"
        assert cfg.payload["role"] == out.payload["role"] == "coding"
        assert cfg.payload["run_id"] == out.payload["run_id"] == "T-nested-1"
        assert cfg.payload["soul_version"] == expected_soul_version
        assert cfg.payload["variant"] == "default"
        assert cfg.payload["memory_hits"] == 0
        assert out.payload["label"] == "positive"


@verifies("COM-2208", note="an event before the promotion does not confirm.")
def test_mechanism_live_event_required(tmp_path: Path):
    """"""
    from src.roles.self_improvement import confirm_by_live_event

    kw = {
        "tests_passed": True,
        "prior_status": "reviewed",
        "promoted_at": "2026-11-09T12:00:00.000Z",
    }
    w = JournalWriter(tmp_path)
    w.append(
        "memory/read",
        {},
        agent="a",
        elements=["COM-2085"],
        ts="2026-11-09T10:00:00.000Z",
    )
    assert (
        confirm_by_live_event(tmp_path, "COM-2085", "memory_read", **kw) == "reviewed"
    )
    w.append(
        "memory/read",
        {},
        agent="a",
        elements=["COM-2085"],
        ts="2026-11-09T13:00:00.000Z",
    )
    assert (
        confirm_by_live_event(tmp_path, "COM-2085", "memory_read", **kw) == "confirmed"
    )


@verifies("COM-2207", note="advancing the day reopens a mechanism gone silent.")
def test_engine_sweep_daily_check(tmp_path: Path):
    """"""
    from src.roles.self_improvement import run_daily_engine_check

    w = JournalWriter(tmp_path)
    for day in ("2026-11-09", "2026-11-10"):
        w.append("run/start", {}, agent="analyst", ts=f"{day}T10:00:00.000Z")
    w.append("memory/read", {}, agent="analyst", ts="2026-11-09T10:00:00.000Z")
    conf = {"COM-2085": "memory_read"}
    assert run_daily_engine_check(tmp_path, ["analyst"], "2026-11-09", conf) == []
    assert run_daily_engine_check(tmp_path, ["analyst"], "2026-11-10", conf) == [
        "COM-2085"
    ]


@verifies(
    "COM-2372",
    note="run_role_experiment stays reviewed until experiment/assigned is live after promotion.",
)
def test_experiment_live_event_required(tmp_path: Path):
    """"""
    from src.roles.self_improvement import confirm_by_live_event, run_role_experiment

    promoted_at = "2026-11-09T12:00:00.000Z"
    kw = {"tests_passed": True, "prior_status": "reviewed", "promoted_at": promoted_at}

    def status() -> str:
        return confirm_by_live_event(tmp_path, "COM-2372", "experiments", **kw)

    # empty live journal: stays reviewed
    assert status() == "reviewed"
    # an experiment/assigned event dated before the promotion does not confirm
    JournalWriter(tmp_path).append(
        "experiment/assigned",
        {"role": "planner"},
        agent="planner",
        elements=["COM-2372"],
        ts="2026-11-09T10:00:00.000Z",
    )
    assert status() == "reviewed"
    _write_kpi_values(
        tmp_path,
        {"KPI-001": {"value": 1.0, "direction": "max", "owner_role": "planner"}},
    )
    # a run whose variant loses writes only experiment/eligible: still reviewed
    assert (
        run_role_experiment(
            tmp_path,
            "planner",
            {"cost": 1},
            {"name": "v", "kpis": {"KPI-001": 0.5}, "cost": 1},
        )
        == "current"
    )
    assert _kinds(tmp_path).count("experiment/eligible") == 1
    assert _kinds(tmp_path).count("experiment/assigned") == 1
    assert status() == "reviewed"
    # the winning run journals experiment/assigned after the promotion: confirmed
    assert (
        run_role_experiment(
            tmp_path,
            "planner",
            {"cost": 1},
            {"name": "v", "kpis": {"KPI-001": 2.0}, "cost": 1},
        )
        == "variant"
    )
    (live,) = [
        e
        for e in JournalReader(tmp_path).iter_events(
            kinds=["experiment/assigned"], element="COM-2372", since_ts=promoted_at
        )
        if e.ts > promoted_at
    ]
    assert live.payload["variant"] == "v"
    assert status() == "confirmed"
    # without passing tests the live event alone does not confirm
    assert (
        confirm_by_live_event(
            tmp_path,
            "COM-2372",
            "experiments",
            tests_passed=False,
            prior_status="reviewed",
            promoted_at=promoted_at,
        )
        == "reviewed"
    )


@verifies(
    "COM-2206",
    note="pushed task and engine sweep journal config/version and outcome/labeled via enable_mechanisms_for_role.",
)
def test_role_run_live_journal_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """"""
    import src.roles.self_improvement as si
    from src.journal.store import last_seq
    from src.llm.gateway import _current_soul_version

    monkeypatch.delenv("SPEC_EDITOR_MEMORY", raising=False)
    project = tmp_path / "isolated_e2e"
    real_enable = si.enable_mechanisms_for_role
    enable_calls: list[tuple[str, si.RoleMechanisms, int]] = []

    def tracked_enable(role: str, soul_roots=None, *, project_path=None):
        mech = real_enable(role, soul_roots, project_path=project_path)
        enable_calls.append((role, mech, last_seq(project)))
        return mech

    monkeypatch.setattr(si, "enable_mechanisms_for_role", tracked_enable)

    with _isolated_loop_project(project, monkeypatch) as env:
        handle_cmd = env["handle_system_command"]
        expected_soul_version = _current_soul_version("coding")
        assert expected_soul_version not in (None, "", "none")

        bug = handle_cmd(
            {
                "command": "report_bug",
                "project_path": str(project),
                "title": "Invoice rounding fails",
                "description": "Rounding drops cents on split line items.",
            }
        )
        assert bug["status"] == "draft"

        pushed = handle_cmd(
            {
                "command": "run_agent",
                "project_path": str(project),
                "agent_key": "coder",
                "params": {
                    "goal": "Fix split line item rounding",
                    "element_id": bug["id"],
                },
            }
        )
        assert pushed["role"] == "coding" and pushed["task_id"]

        claimed = env["claim_and_run"](pushed["task_id"])
        assert claimed.task_id == pushed["task_id"]

        swept = handle_cmd({"command": "engine_step", "project_path": str(project)})
        assert "fired" in swept, swept
        env["drain_op_events"]()

        events = list(JournalReader(project).iter_events())
        kinds = {e.kind for e in events}
        assert {"task/queued", "task/done", "engine/sweep-profile"} <= kinds
        assert not {"soul/loaded", "memory/read", "memory/write"} & kinds

        assert len(enable_calls) == 1
        called_role, mech, seq_at_enable = enable_calls[0]
        assert called_role == "coding"
        assert mech.enabled == si.MECHANISMS
        assert not mech.soul_missing and mech.soul_text

        (cfg,) = [e for e in events if e.kind == "config/version"]
        assert cfg.seq == seq_at_enable + 1
        assert cfg.run_id == pushed["task_id"]
        assert cfg.payload["role"] == "coding"
        assert cfg.payload["run_id"] == pushed["task_id"]
        assert cfg.payload["soul_version"] == expected_soul_version
        assert cfg.payload["variant"] == "default"
        assert cfg.payload["memory_hits"] == mech.memory_hits == 0

        (lab,) = [e for e in events if e.kind == "outcome/labeled"]
        assert lab.run_id == cfg.run_id == pushed["task_id"]
        assert lab.payload["run_id"] == cfg.payload["run_id"] == pushed["task_id"]
        assert lab.payload["role"] == "coding"
        assert lab.payload["label"] == "positive"


@verifies(
    "COM-2085",
    note="every role task start has a journaled memory read with that task id.; each default role reads its task's memory.",
)
def test_role_memory_every_role_task_start(tmp_path: Path):
    """"""
    agents = AgentRegistry.from_dict({}).list_agents()
    assert agents
    started: dict[str, str] = {}
    for agent in agents:
        provider = FileMemoryProvider(tmp_path, policy_for=_policy())
        _call(
            provider,
            "add",
            "personal",
            agent.key,
            content=f"{agent.role} learned a fact.",
        )
        manager = MemoryManager(tmp_path, agent.key, [provider])
        task_id = f"TASK-{agent.key}"
        manager.assemble(persona="P", query="q", task_id=task_id)
        started[task_id] = agent.key

    reads = [
        (e.payload.get("task_id"), e.payload.get("agent"))
        for e in JournalReader(tmp_path).iter_events(kinds=["memory/read"])
    ]
    missing = [t for t in started if (t, started[t]) not in reads]
    assert not missing, f"task starts without a journaled memory read: {missing}"


@verifies(
    "COM-2372",
    note="the variant is decided by kpi_values of the role's kpi elements and cost.",
)
def test_planner_variant_decided_by_kpi_values(tmp_path: Path):
    """"""
    from src.roles.self_improvement import run_planner_rule_experiment

    _write_kpi_values(
        tmp_path,
        {
            # planner kpis: parallelism (higher is better), lead time (lower is better)
            "KPI-001": {"value": 2.0, "direction": "max", "owner_role": "planner"},
            "KPI-002": {"value": 60.0, "direction": "min", "owner_role": "planner"},
            # another role's kpi does not take part in the planner's decision
            "KPI-003": {"value": 5.0, "direction": "max", "owner_role": "coding"},
        },
    )
    cur = {"cost": 1.0}

    def run(kpis: dict, cost: float) -> str:
        return run_planner_rule_experiment(tmp_path, cur, {"kpis": kpis, "cost": cost})

    assert run({"KPI-001": 3.0, "KPI-002": 50.0}, 1.0) == "variant"
    assert run({"KPI-001": 3.0, "KPI-002": 70.0}, 1.0) == "current"
    assert run({"KPI-001": 3.0, "KPI-002": 50.0}, 1.5) == "current"
    assert run({"KPI-001": 2.0, "KPI-002": 60.0}, 0.5) == "variant"
    assert run({"KPI-003": 9.0}, 0.5) == "current"

    won, tie = [
        e.payload
        for e in JournalReader(tmp_path).iter_events(kinds=["experiment/assigned"])
    ]
    assert won["kpis"] == {"KPI-001": 3.0, "KPI-002": 50.0}
    assert tie["current_kpis"] == {"KPI-001": 2.0, "KPI-002": 60.0}


@verifies("COM-2608", "REQ-490", note="read definitions from the installation's store.")
def test_code_size_kpis(tmp_path: Path):
    """define_code_size_kpis leaves two coder kpi elements with formula, window
    and target derived from the task records, and journals kpi/value for them.

    """

    from src.roles.self_improvement import (
        define_code_size_kpis,
        define_role_kpis,
        role_kpi_values,
    )
    from src.storage.filesystem import shared_storage

    assert define_code_size_kpis(tmp_path) == {}
    w = JournalWriter(tmp_path)
    for net, added, rework in ((30, 60, 5), (10, 20, 0), (50, 80, 20)):
        w.append(
            "task/code_size",
            {
                "product_net": net - 10,
                "tests_net": 10,
                "product_added": added - 10,
                "tests_added": 10,
                "rework_lines": rework,
            },
            agent="coding",
        )
    assert define_code_size_kpis(tmp_path) == {
        "net_lines_per_confirmed_task": 30.0,
        "rework_share": 25 / 160,
    }
    assert not list(tmp_path.rglob("KPI-*.md"))
    kpis = {
        e["title"] + f" ({e['owner_role']})": e
        for e in role_kpi_values(tmp_path, "coding").values()
    }
    assert set(kpis) == {
        "Net lines per confirmed task (coding)",
        "Rework share (coding)",
    }
    net = kpis["Net lines per confirmed task (coding)"]
    share = kpis["Rework share (coding)"]
    assert (net["window"], net["target"], net["owner_role"]) == ("7d", 30.0, "coding")
    assert share["target"] == 5 / 60 and "rework_lines" in share["formula"]
    values = [
        e.payload for e in JournalReader(tmp_path).iter_events(kinds=["kpi/value"])
    ]
    assert {v["key"]: v["target"] for v in values} == {
        "net_lines_per_confirmed_task": 30.0,
        "rework_share": 5 / 60,
    }
    # the coder zone's role KPIs carry them too, without new elements
    assert set(define_role_kpis(tmp_path, "coding")) >= {
        "net_lines_per_confirmed_task",
        "rework_share",
    }
    assert not any(s.element_type == "kpi" for s in shared_storage(tmp_path).list_all())


@verifies("COM-2623")
def test_role_kpi_values_per_role(tmp_path: Path):
    """A1: with a fixed journal of runs of two roles, scope_kpi_formula_to_role
    gives each role's per-run cost and outcome share equal to hand-computed
    values, and the two roles differ."""
    from src.roles.self_improvement import define_role_kpis

    w = JournalWriter(tmp_path)
    # planner: 2 runs, spend 1.0 + 3.0, outcomes positive + negative
    for _ in range(2):
        w.append("run/start", {}, agent="planner")
    w.append("llm/call-finished", {"cost_usd": 1.0}, agent="planner")
    w.append("llm/call-finished", {"cost_usd": 3.0}, agent="planner")
    w.append("outcome/labeled", {"label": "positive"}, agent="planner")
    w.append("outcome/labeled", {"label": "negative"}, agent="planner")
    # reviewer: 4 runs, spend 2.0, outcomes 3 positive of 4
    for _ in range(4):
        w.append("run/start", {}, agent="reviewer")
    w.append("llm/call-finished", {"cost_usd": 2.0}, agent="reviewer")
    for label in ("positive", "positive", "positive", "negative"):
        w.append("outcome/labeled", {"label": label}, agent="reviewer")
    # spend and outcomes of other roles never leak into either
    w.append("llm/call-finished", {"cost_usd": 100.0}, agent="coding")
    w.append("outcome/labeled", {"label": "negative"}, agent="coding")

    planner = define_role_kpis(tmp_path, "planner")
    reviewer = define_role_kpis(tmp_path, "reviewer")
    assert planner == {"cost_per_run": 4.0 / 2, "positive_outcome_share": 1 / 2}
    assert reviewer == {"cost_per_run": 2.0 / 4, "positive_outcome_share": 3 / 4}
    assert planner["cost_per_run"] != reviewer["cost_per_run"]
    assert planner["positive_outcome_share"] != reviewer["positive_outcome_share"]


@verifies("COM-2623", "REQ-490", note="role KPIs never become project KPI elements.")
def test_role_kpi_no_value_when_not_per_role(tmp_path: Path):
    """E2: a kpi whose formula cannot be computed per role has no value and
    raises no breach question."""
    from src.agents.questions import QuestionList
    from src.mcp.kpi import materialize_kpi_values, raise_kpi_breach
    from src.roles.self_improvement import _load_role_kpi_store, define_role_kpis

    w = JournalWriter(tmp_path)
    # verifies of tasks the coding role never did: a pipeline-wide ratio of 0.0
    w.append("task/verify", {"task_id": "T-1", "verdict": "fail"}, agent="tester")
    w.append("task/verify", {"task_id": "T-2", "verdict": "fail"}, agent="tester")
    assert define_role_kpis(tmp_path, "coding") == {}
    values = {
        e.payload["key"]: e.payload["value"]
        for e in JournalReader(tmp_path).iter_events(kinds=["kpi/value"])
    }
    assert values == {"first_attempt_success": None, "cost_per_confirmed_task": None}
    stored = _load_role_kpi_store(tmp_path)
    assert stored and all(k["value"] is None for k in stored.values())
    kpis = materialize_kpi_values(tmp_path)
    assert kpis == {}
    assert raise_kpi_breach(tmp_path, stored) == []
    assert raise_kpi_breach(tmp_path, kpis) == []
    assert QuestionList(tmp_path).list_open() == []


@verifies(
    "COM-2370",
    "REQ-490",
    note="role KPI definitions stay in the tool's store.; each zone has formula, window and target, defined",
)
def test_role_kpi_elements_in_model(tmp_path: Path):
    """

    once; the loop entry journals kpi/value.
    """
    from src.roles.self_improvement import (
        ROLE_KPIS,
        _load_role_kpi_store,
        define_role_kpis,
        run_role,
    )
    from src.storage.filesystem import shared_storage

    roles = ["delivery-coordinator", "analyst", "coding", "tester", "operator"]
    assert set(roles) <= set(ROLE_KPIS)
    for role in roles:
        define_role_kpis(tmp_path, role)
    storage = shared_storage(tmp_path)
    kpis = _load_role_kpi_store(tmp_path)
    owners = {}
    for kpi_id, attrs in kpis.items():
        for attr in ("formula", "window", "target"):
            assert attrs.get(attr) not in (None, ""), (kpi_id, attr)
        owners.setdefault(attrs["owner_role"], []).append(kpi_id)
    assert set(roles) <= set(owners)
    # a second run creates no duplicates, and the loop entry journals kpi/value
    assert run_role(tmp_path, "tester", lambda: True)
    assert set(_load_role_kpi_store(tmp_path)) == set(kpis)
    assert not any(s.element_type == "kpi" for s in storage.list_all())
    assert not list(tmp_path.rglob("KPI-*.md"))
    assert "kpi/value" in _kinds(tmp_path)


@verifies(
    "COM-2748.write_product_kpi",
    "COM-2748",
    "REQ-490",
    note="every product kpi spec passes the lint.; stored role KPI formulas pass the lint.; definitions are stored outside project aspects.",
)
def test_role_kpi_specs_pass_lint(tmp_path: Path):
    """"""
    from src.mcp.kpi import lint_kpi_formula
    from src.roles import self_improvement as si
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    # The code-size targets are measured at definition time; any number will do.
    code_size = [{**spec, "target": 1.0} for spec, _ in si.CODE_SIZE_KPIS]
    sets = [
        *si.ROLE_KPIS.items(),
        ("reengineer", si._GENERIC_KPIS),  # a role without its own set
        (si.CODE_SIZE_ROLE, code_size),
    ]
    assert si.ROLE_KPIS and si._GENERIC_KPIS and code_size
    assert "reengineer" not in si.ROLE_KPIS

    refused = {}
    for role, specs in sets:
        for spec in specs:
            element = Element(
                aspect="metrics",
                element_type="kpi",
                id="KPI-901",
                title=spec["title"],
                attributes={"formula": spec["formula"]},
            )
            if errors := lint_kpi_formula(element):
                refused[role, spec["key"]] = errors
    assert refused == {}

    # The role's own writing path persists every definition in the tool store.
    written: list[str] = []
    for role, specs in sets:
        ids = si._ensure_kpi_elements(tmp_path, role, specs)
        assert set(ids) == {spec["key"] for spec in specs}, role
        written += ids.values()
    storage = shared_storage(tmp_path)
    assert len(set(written)) == sum(len(specs) for _, specs in sets)
    stored = si._load_role_kpi_store(tmp_path)
    assert set(stored) == set(written)
    for kpi_id in written:
        element = Element(
            aspect="metrics",
            element_type="kpi",
            id=kpi_id,
            title=stored[kpi_id]["title"],
            attributes=stored[kpi_id],
        )
        assert lint_kpi_formula(element) == [], kpi_id
    assert not any(s.element_type == "kpi" for s in storage.list_all())
