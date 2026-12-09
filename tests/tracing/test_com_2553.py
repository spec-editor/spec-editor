import sys as _sys
from pathlib import Path as _Path

import pytest

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _two_operation_verdicts


@verifies("COM-2553", "COM-2425")
def test_derived_live_evidence(tmp_path, monkeypatch, _in_model):
    """Only live events from an element's shipped operation confirm it."""
    from src import tracing
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    monkeypatch.setattr(tracing, "_operation_registry", {"COM-9996.run": lambda: None})
    element = Element(
        id="COM-9996",
        aspect="modules",
        element_type="component",
        title="Runtime",
        status="tested",
    )
    promotion = {
        "ts": "2026-11-10T12:00:00+00:00",
        "payload": {
            "element_ids": [element.id],
            "revision": "shipped-revision",
            "host": "HOST-test",
        },
    }

    def event(ts, *, kind="op/finished", revision="shipped-revision", **overrides):
        result = {
            "ts": ts,
            "kind": kind,
            "elements": [element.id],
            "env": "live",
            "payload": {
                "build_revision": revision,
                "host": "HOST-test",
                "operation": "run",
                "origin": "live",
                "outcome": "ok",
            },
        }
        result.update(overrides)
        return result

    finished = event("2026-11-10T12:01:00+00:00")
    monkeypatch.setattr(tracing, "current_code_fingerprint", lambda address: "fp")
    live_mark = {
        "element_id": element.id,
        "operation": "run",
        "outcome": "ok",
        "code_fingerprint": "fp",
        "level": "live",
    }
    assert (
        tracing.derive_live_evidence(element, promotion, [finished], marks=[])[
            "verdict"
        ]
        == "waiting"
    )
    assert (
        tracing.derive_live_evidence(element, promotion, [finished], marks=[live_mark])[
            "verdict"
        ]
        == "confirmed"
    )
    failed = event("2026-11-10T12:02:00+00:00", kind="op/failed")
    assert (
        tracing.derive_live_evidence(element, promotion, [failed])["verdict"]
        == "finding"
    )
    for ignored in (
        event("2026-11-10T11:59:00+00:00"),
        event("2026-11-10T12:01:00+00:00", revision="old-revision"),
        event("2026-11-10T12:01:00+00:00", env="test"),
        event("2026-11-10T12:01:00+00:00", elements=["COM-other"]),
    ):
        assert (
            tracing.derive_live_evidence(element, promotion, [ignored])["verdict"]
            == "waiting"
        )
    assert tracing.derive_live_evidence(element, promotion, [])["expected_at"] is None
    history = [
        event("2026-11-10T11:40:00+00:00", revision="old"),
        event("2026-11-10T11:50:00+00:00", revision="old"),
    ]
    waiting = tracing.derive_live_evidence(element, promotion, history)
    assert waiting["verdict"] == "waiting"
    assert waiting["expected_at"] == "2026-11-10T12:10:00+00:00"
    kpi = Element(
        id="KPI-9996",
        aspect="quality",
        element_type="kpi",
        title="Threshold",
        attributes={"target": {"operation": "COM-9996.unknown", "minimum": 1}},
    )
    with pytest.raises(ValueError, match="unknown operation address"):
        FilesystemStorage(tmp_path).write_element(kpi, actor="test", intent="create")

    from click.testing import CliRunner

    from src.cli.commands_migrate import migrate_cmd
    from src.journal.reader import JournalReader

    model = tmp_path / "aspects" / "modules" / "COM-9996.md"
    model.parent.mkdir(parents=True, exist_ok=True)
    model.write_text(
        "---\nid: COM-9996\ntitle: Runtime\nelement_type: component\noperations:\n- name: run\nlive_signal:\n  name: made/up\n---\nProse.\n"
    )
    runner = CliRunner()
    preview = runner.invoke(
        migrate_cmd, ["live-evidence", "-p", str(tmp_path), "--dry-run"]
    )
    assert preview.exit_code == 0, preview.output
    assert "live_signal:" in model.read_text()
    applied = runner.invoke(
        migrate_cmd, ["live-evidence", "-p", str(tmp_path), "--yes"]
    )
    assert applied.exit_code == 0, applied.output
    assert "live_signal:" not in model.read_text() and "Prose." in model.read_text()
    assert (
        len(
            list(
                JournalReader(tmp_path).iter_events(
                    kinds=["model/live-evidence-migrated"]
                )
            )
        )
        == 1
    )
    storage = FilesystemStorage(tmp_path)
    kpi.attributes["target"]["operation"] = "COM-9996.run"
    storage.write_element(kpi, actor="test", intent="create")
    kpi.attributes = {"live_signal": {"name": "made/up"}}
    storage.write_element(kpi, actor="test", intent="update")
    assert "live_signal" not in storage.read_element(kpi.id).attributes
    assert (
        len(
            list(JournalReader(tmp_path).iter_events(kinds=["model/attribute-dropped"]))
        )
        == 1
    )


@verifies(
    "COM-2553.derive_live_evidence",
    note="only live ok marks of the current fingerprint confirm.",
)
def test_live_confirmation_needs_all_ok_marks(marked_point):
    """COM-2553.derive_live_evidence: an op/finished alone, a stand mark or a live mark of
    another fingerprint leave the element waiting; a live ok mark for the current code
    fingerprint confirms; an op/failed is a finding."""
    from src import tracing
    from src.storage.models import Element

    _, fingerprint = marked_point
    element = Element(
        id="COM-9993",
        aspect="modules",
        element_type="component",
        title="Marked",
        status="tested",
    )
    promotion = {
        "ts": "2026-11-21T09:00:00+00:00",
        "payload": {
            "element_ids": ["COM-9993"],
            "revision": "rev-1",
            "host": "HOST-test",
        },
    }

    def event(kind="op/finished"):
        return {
            "ts": "2026-11-21T10:00:00+00:00",
            "kind": kind,
            "elements": ["COM-9993"],
            "env": "live",
            "payload": {
                "operation": "marked",
                "origin": "live",
                "outcome": "ok",
                "build_revision": "rev-1",
                "host": "HOST-test",
            },
        }

    def mark(level, code_fingerprint, outcome="ok"):
        return {
            "element_id": "COM-9993",
            "operation": "marked",
            "outcome": outcome,
            "code_fingerprint": code_fingerprint,
            "level": level,
            "first_seen": "2026-11-21T10:00:00Z",
            "trace_id": "t",
        }

    def verdict(observations, marks):
        return tracing.derive_live_evidence(
            element, promotion, observations, marks=marks
        )["verdict"]

    assert verdict([event()], []) == "waiting"
    assert verdict([], [mark("verification_copy", fingerprint)]) == "waiting"
    assert verdict([], [mark("live", "another-fingerprint")]) == "waiting"
    assert verdict([], [mark("live", fingerprint, "empty")]) == "waiting"
    assert verdict([event()], [mark("live", fingerprint)]) == "confirmed"
    assert verdict([event("op/failed")], [mark("live", fingerprint)]) == "finding"


@verifies(
    "COM-2553.derive_live_evidence", note="two operations: both ok live marks needed."
)
def test_derived_live_evidence_two_operations(observations, monkeypatch):
    """COM-2553.derive_live_evidence: an element with two operations is confirmed only after
    both ok outcomes have live marks for its fingerprint; op/finished alone and a stand
    mark alone leave it unconfirmed."""
    tracing, verdict, finished, mark = _two_operation_verdicts(
        observations, monkeypatch
    )
    try:
        both = [finished("first"), finished("second")]
        assert verdict(both, []) == "waiting"
        assert (
            verdict(both, [mark("first"), mark("second", "verification_copy")])
            == "waiting"
        )
        assert verdict([], [mark("first")]) == "waiting"
        assert verdict(both, [mark("first"), mark("second")]) == "confirmed"
    finally:
        for name in ("first", "second"):
            tracing._operation_registry.pop(f"COM-9994.{name}", None)


@verifies(
    "COM-2553.derive_live_evidence", note="two operations: both ok live marks needed."
)
def test_live_confirmation_needs_ok_marks_of_both_operations(observations, monkeypatch):
    """COM-2553.derive_live_evidence: two operations; one live mark keeps the element
    waiting, a stand mark for the other never completes it, both live marks confirm."""
    tracing, verdict, finished, mark = _two_operation_verdicts(
        observations, monkeypatch
    )
    try:
        events = [finished("first"), finished("second")]
        assert verdict(events, [mark("first")]) == "waiting"
        assert verdict(events, [mark("first"), mark("second", "stand")]) == "waiting"
        assert verdict(events, [mark("first"), mark("second")]) == "confirmed"
    finally:
        for name in ("first", "second"):
            tracing._operation_registry.pop(f"COM-9994.{name}", None)
