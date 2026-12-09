import os
import sys as _sys
from pathlib import Path
from pathlib import Path as _Path

from src.tracing import implements, implements_module, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _observe_marked


@verifies(
    "COM-2629.run_observation_writer", note="the call path hands over the index only."
)
def test_armed_call_hands_point_index_only(
    observations, op_events, tmp_path, monkeypatch
):
    """An armed call appends one point index to the preallocated array and creates no tuple
    or other per-record object; COM-2629.run_observation_writer turns it into a record with
    element, operation and outcome names."""
    import json

    tracing = observations
    monkeypatch.setenv("SPEC_EDITOR_REVISION", "rev-test")
    monkeypatch.setenv("SPEC_EDITOR_EVENT_ORIGIN", "live")
    try:
        fn = tracing.implements("COM-9995.handed")(lambda: 9)
        index = fn.__armed_index__ + tracing._OK
        tracing.refresh_armed_state({"COM-9995.handed:ok": 1})
        observations_array = tracing._observations
        capacity = len(observations_array)

        assert fn() == 9
        # One integer in the preallocated array: no growth, no per-record object queued.
        assert tracing._observations is observations_array
        assert len(tracing._observations) == capacity == tracing._OBSERVATION_CAPACITY
        assert tracing._observations.typecode in ("H", "I")
        assert tracing._observation_count == 1
        assert tracing._observations[0] == index
        assert len(tracing._pending_errors) == 0
        assert (
            memoryview(tracing._observations).itemsize == tracing._observations.itemsize
        )
        fn()  # the live observation disarmed the point: nothing more is handed over
        assert tracing._observation_count == 1

        written: list[tuple] = []
        batch = tracing.run_observation_writer(
            tmp_path, store=lambda root, rows: written.append((root, rows))
        )
        assert tracing._observation_count == 0
        header = batch["header"]
        assert header["build_revision"] == "rev-test"
        assert header["host"] == "HOST-test"
        assert header["process"] == os.getpid()
        assert header["trace_session"] == tracing._trace_session
        record = batch["records"][0]
        assert (record["element_id"], record["operation"], record["outcome"]) == (
            "COM-9995",
            "handed",
            "ok",
        )
        assert record["point"] == index
        assert record["code_fingerprint"] == tracing._code_index[index // 4] != ""
        assert record["ts"]
        # The header is serialized once per batch, not into each record.
        decoded = json.loads(batch["serialized"])
        assert decoded["header"] == header
        assert "host" not in decoded["records"][0]
        # The event store write and the trace-storage mark consumer.
        assert written[0][0] == tmp_path
        assert [
            (r["element_id"], r["operation"], r["outcome"]) for r in written[0][1]
        ] == [("COM-9995", "handed", "ok")]
        assert tracing._trace_storage_marks == {"COM-9995.handed:ok": 0}
        assert tracing.run_observation_writer(tmp_path, store=lambda r, w: None) is None
    finally:
        tracing._operation_registry.pop("COM-9995.handed", None)


@verifies(
    "COM-2628.record_observation_marks",
    note="stand then live: two marks, live disarms.",
)
def test_observation_marks_stand_then_live(marked_point, tmp_path):
    """COM-2628.record_observation_marks: a verification_copy observation followed by a live
    one records both marks, each with its level; armed bytes refresh from live marks only."""
    from src import tracing
    from src.services.observation_marks import (
        read_observation_marks,
        record_observation_marks,
    )

    base, fingerprint = marked_point
    _observe_marked(
        tmp_path, "verification_copy", fingerprint, "t-stand", "2026-11-21T10:00:00Z"
    )
    record_observation_marks(tmp_path)
    assert tracing._armed_state[base + tracing._OK] == 1  # a stand mark never disarms

    _observe_marked(tmp_path, "live", fingerprint, "t-live", "2026-11-21T10:05:00Z")
    result = record_observation_marks(tmp_path)
    marks = [
        m for m in read_observation_marks(tmp_path) if m["element_id"] == "COM-9993"
    ]
    assert [(m["level"], m["trace_id"], m["code_fingerprint"]) for m in marks] == [
        ("verification_copy", "t-stand", fingerprint),
        ("live", "t-live", fingerprint),
    ]
    assert result["refreshed"] == {"COM-9993.marked:ok": 0}
    assert tracing._armed_state[base + tracing._OK] == 0


@verifies(
    "COM-2742.store_validation_report",
    note="journal event and op event each < 10 kB and name the stored report.",
)
def test_validation_report_stored_once(bound_project, op_events, monkeypatch):
    """COM-2742.store_validation_report: one hourly run writes its full report once under
    runtime/; the validation/continuous journal event and the run_continuous_validation
    operation event each carry the summary and the reference to that report, under 10 kB."""
    import json
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.mcp import continuous_validation as cv
    from src.mcp.continuous_validation import (
        CONTINUOUS_VALIDATION_KIND,
        run_continuous_validation,
    )

    # The heavy work runs in-process: the events under test are written by the parent.
    monkeypatch.setattr(cv, "_run_in_child", lambda work, timeout_s=None: work())

    warnings = [{"message": f"W-{i} " + "y" * 200} for i in range(500)]
    metrics = {f"m{i}": {"value": i, "note": "z" * 100} for i in range(300)}
    tick = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    payload = run_continuous_validation(
        bound_project,
        metrics=lambda: {"metrics": metrics, "breached": []},
        validate=lambda: {"errors": [], "warnings": warnings},
        tick_at=tick,
    )
    assert "failed" not in payload, payload.get("failed")
    reference = payload["report"]
    reports = list((Path(bound_project) / "runtime" / "validation_reports").iterdir())
    assert [p.relative_to(bound_project).as_posix() for p in reports] == [reference]
    stored = json.loads(reports[0].read_text(encoding="utf-8"))
    assert stored["warnings"] == warnings and stored["metrics"] == metrics
    assert len(json.dumps(stored).encode()) > 10_000

    journal = list(
        JournalReader(bound_project).iter_events(kinds=[CONTINUOUS_VALIDATION_KIND])
    )
    assert len(journal) == 1
    journal_payload = journal[0].payload
    assert journal_payload["report"] == reference
    assert journal_payload["warning_count"] == 500
    assert "warnings" not in journal_payload and "metrics" not in journal_payload
    assert len(json.dumps(journal_payload, default=str).encode()) < 10_000

    operation = [r for kind, r in op_events if kind == CONTINUOUS_VALIDATION_KIND]
    assert len(operation) == 1
    assert operation[0]["operation"] == "run_continuous_validation"
    assert operation[0]["payload"]["report"] == reference
    assert "warnings" not in operation[0]["payload"]
    assert len(json.dumps(operation[0], default=str).encode()) < 10_000


@verifies(
    "COM-2915",
    note="derive_live_evidence accepts a shipping promotion omitting element_ids.",
)
def test_derive_live_evidence_accepts_unlisted_promotion(monkeypatch):
    """A shipping promotion with revision after tested_at is accepted even when element_ids omits the element."""
    from src import tracing
    from src.storage.models import Element

    monkeypatch.setattr(tracing, "_operation_registry", {"COM-9992.run": lambda: None})
    monkeypatch.setattr(tracing, "current_code_fingerprint", lambda address: "fp")
    element = Element(
        id="COM-9992",
        aspect="modules",
        element_type="component",
        title="Runtime element",
        status="tested",
        attributes={"tested_at": "2026-11-18T11:00:00+00:00"},
    )
    live_mark = {
        "element_id": element.id,
        "operation": "run",
        "outcome": "ok",
        "code_fingerprint": "fp",
        "level": "live",
    }
    for payload in (
        {"revision": "shipped-rev", "element_ids": ["COM-other"]},
        {"revision": "shipped-rev"},
        {"to_revision": "shipped-rev"},
    ):
        promotion = {"ts": "2026-11-18T12:00:00+00:00", "payload": payload}
        evidence = tracing.derive_live_evidence(
            element, promotion, [], marks=[live_mark]
        )
        assert evidence["verdict"] == "confirmed"
        assert evidence["promotion"] == promotion

    for invalid in (
        None,
        {"ts": "2026-11-18T12:00:00+00:00", "payload": {"element_ids": [element.id]}},
        {"ts": "2026-11-18T11:00:00+00:00", "payload": {"revision": "shipped-rev"}},
        {"ts": "2026-11-18T10:00:00+00:00", "payload": {"revision": "shipped-rev"}},
    ):
        assert (
            tracing.derive_live_evidence(element, invalid, [], marks=[live_mark])[
                "verdict"
            ]
            == "waiting"
        )
