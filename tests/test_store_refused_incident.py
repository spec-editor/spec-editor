"""COM-2588: a refused store or a failed op event write raises one incident."""

from src.journal.reader import JournalReader
from src.runtime_stores import report_store_refused


def _incidents(project):
    return [
        e
        for e in JournalReader(project).iter_events(kinds=["delivery/incident"])
        if str(e.payload.get("signature", "")).startswith("store-refused:")
    ]


def test_one_incident_per_refused_store(tmp_path):
    store = tmp_path / "runtime" / "op_events.db"
    assert report_store_refused(tmp_path, store, "bad version") is True
    assert report_store_refused(tmp_path, store, "bad version again") is False
    found = _incidents(tmp_path)
    assert len(found) == 1
    assert found[0].payload["signature"] == "store-refused:op_events.db"
    assert "bad version" in found[0].payload["summary"]
    other = tmp_path / ".spec-editor" / "validation-requests.sqlite3"
    assert report_store_refused(tmp_path, other, "x") is True
    assert len(_incidents(tmp_path)) == 2
