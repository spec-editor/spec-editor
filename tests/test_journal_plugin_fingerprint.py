"""Tests for the plugin-set fingerprint (``src/journal/fingerprint.py``).

Projections and event kinds can come from plugins, so "replay this journal"
means nothing unless the journal says which plugins wrote it. One
``plugins/loaded`` event per process per project is that record.

The tests below pin three things: the payload says enough to identify the
plugin set, it says nothing machine-specific, and recording it can never
break the caller that was only trying to write an ordinary event.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.hooks import PROFILE_ENV_VAR
from src.journal import get_journal, reset_journal_cache
from src.journal.fingerprint import (
    PLUGIN_SET_KIND,
    plugin_fingerprint,
    record_plugin_set,
)
from src.journal.models import KNOWN_KINDS, is_known_kind


@pytest.fixture(autouse=True)
def _clean_journal_cache():
    reset_journal_cache()
    yield
    reset_journal_cache()


def _events(project: Path) -> list[dict]:
    # COM-556: JSONL is an export; writers append to the event store.
    from src.journal.reader import JournalReader

    return [e.model_dump(mode="json") for e in JournalReader(project).iter_events()]


# ── The kind ──


class TestKind:
    def test_is_a_core_known_kind(self):
        # Core's, not a plugin's: the event's whole value is being there
        # even when no plugin is.
        assert PLUGIN_SET_KIND in KNOWN_KINDS
        assert is_known_kind(PLUGIN_SET_KIND)


# ── The payload ──


class TestFingerprintPayload:
    def test_shape(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        fp = plugin_fingerprint()
        assert set(fp) == {"profile", "core_version", "plugins"}
        assert isinstance(fp["plugins"], list)
        assert fp["profile"] == ""

    def test_every_plugin_gets_an_entry_with_an_id(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        for entry in plugin_fingerprint()["plugins"]:
            assert entry["id"]
            assert entry["source"] in {
                "builtin",
                "entry_point",
                "directory",
                "test",
            }

    def test_records_the_active_profile(self, monkeypatch):
        monkeypatch.setenv(PROFILE_ENV_VAR, "oss")
        fp = plugin_fingerprint()
        assert fp["profile"] == "oss"
        # Under `oss` the list is core's built-ins and nothing installed
        # alongside — which is itself the useful statement to have recorded.
        assert {p["source"] for p in fp["plugins"]} == {"builtin"}

    def test_carries_no_filesystem_paths(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        # A deliberate omission, not an oversight: a plugin's location on
        # disk is the field that would age worst in a file people copy
        # between machines and attach to bug reports. Id and version
        # identify a plugin; a path identifies a laptop.
        blob = json.dumps(plugin_fingerprint())
        assert str(Path.cwd()) not in blob
        assert str(Path.home()) not in blob

    def test_is_json_serialisable(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        json.dumps(plugin_fingerprint())


# ── Writing it ──


class TestRecording:
    def test_first_event_in_a_fresh_journal(self, tmp_path):
        writer = get_journal(tmp_path)
        assert writer is not None
        writer.append("run/start", {"mode": "spec"})

        events = _events(tmp_path)
        assert [e["kind"] for e in events] == [PLUGIN_SET_KIND, "run/start"]
        assert events[0]["seq"] == 1

    def test_obtaining_a_writer_writes_nothing(self, tmp_path):
        writer = get_journal(tmp_path)
        assert writer is not None
        # The read-only guarantee, and the reason the fingerprint is armed
        # rather than fired: a server serving a project read-only resolves a
        # writer and never uses it, and must leave the journal untouched —
        # including not creating the directory.
        assert not (tmp_path / "journal").exists()

    def test_recorded_once_per_project_per_process(self, tmp_path):
        first = get_journal(tmp_path)
        first.append("run/start", {})
        second = get_journal(tmp_path)
        second.append("run/end", {})
        # The cached writer is the same object, and the second event does not
        # drag a second fingerprint in with it.
        assert first is second
        kinds = [e["kind"] for e in _events(tmp_path)]
        assert kinds == [PLUGIN_SET_KIND, "run/start", "run/end"]

    def test_reset_cache_re_arms(self, tmp_path):
        get_journal(tmp_path).append("run/start", {})
        reset_journal_cache()
        get_journal(tmp_path).append("run/end", {})
        kinds = [e["kind"] for e in _events(tmp_path)]
        assert kinds == [
            PLUGIN_SET_KIND,
            "run/start",
            PLUGIN_SET_KIND,
            "run/end",
        ]

    def test_separate_projects_each_get_one(self, tmp_path):
        a, b = tmp_path / "a", tmp_path / "b"
        a.mkdir()
        b.mkdir()
        for project in (a, b):
            (project / "project.yaml").write_text(f"key: {project.name}\n")
        get_journal(a).append("run/start", {})
        get_journal(b).append("run/start", {})
        assert [e["kind"] for e in _events(a)] == [PLUGIN_SET_KIND, "run/start"]
        assert [e["kind"] for e in _events(b)] == [PLUGIN_SET_KIND, "run/start"]

    def test_a_directly_constructed_writer_is_unaffected(self, tmp_path):
        # Only writers handed out by get_journal() carry the hook. Code and
        # tests that build a JournalWriter themselves get exactly the journal
        # they wrote, which is what the existing suite assumes.
        from src.journal import JournalWriter

        JournalWriter(tmp_path).append("run/start", {})
        assert [e["kind"] for e in _events(tmp_path)] == ["run/start"]

    def test_kill_switch_still_wins(self, tmp_path, monkeypatch):
        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
        assert get_journal(tmp_path) is None
        assert not (tmp_path / "journal").exists()


# ── Failure must not reach the caller ──


class TestBestEffort:
    def test_a_failing_writer_is_swallowed(self):
        class Exploding:
            def append(self, *_args, **_kwargs):
                raise RuntimeError("disk gone")

        # A journal missing its fingerprint is a smaller problem than a
        # command that crashed while recording one.
        record_plugin_set(Exploding())

    def test_a_failing_capabilities_does_not_break_the_payload(self, monkeypatch):
        import src.hooks as hooks_mod

        class Broken(hooks_mod.SpecEditorPlugin):
            def capabilities(self):
                raise RuntimeError("no")

        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        hooks_mod.register_test_plugin(Broken())
        try:
            entries = plugin_fingerprint()["plugins"]
            assert any(e["source"] == "test" for e in entries)
        finally:
            hooks_mod.clear_test_plugins()
