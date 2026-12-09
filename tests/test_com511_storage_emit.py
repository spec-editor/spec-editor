"""COM-511: FilesystemStorage writes journal events through ``emit`` only."""

from pathlib import Path

import pytest

from src.storage import filesystem
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies


def _el(status: ElementStatus) -> Element:
    return Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="T",
        status=status,
    )


def test_journal_append_removed() -> None:
    assert not hasattr(filesystem, "_journal_append")


def test_write_and_delete_emit_events_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, dict, dict]] = []

    def fake_emit(kind, payload=None, **kw):
        if kind in {"element/changed", "status/transition"}:
            calls.append((kind, payload or {}, kw))

    monkeypatch.setattr(filesystem, "_emit_event", fake_emit)
    store = FilesystemStorage(tmp_path)

    store.write_element(_el(ElementStatus.DRAFT))
    # COM-702: status changes name their actor and originating run.
    store.write_element(_el(ElementStatus.CONFIRMED), actor="owner", run_id="run-1")
    store.delete_element("MOD-001")

    kinds = [c[0] for c in calls]
    assert kinds == [
        "element/changed",
        "status/transition",
        "element/changed",
        "element/changed",
    ]
    created = calls[0][1]
    assert created["action"] == "created"
    assert set(created) == {
        "element_id",
        "action",
        "aspect",
        "element_type",
        "status",
        "before_hash",
        "after_hash",
        "path",
    }
    assert calls[0][2]["elements"] == ["MOD-001"]
    assert calls[0][2]["project_path"] == str(tmp_path)
    assert calls[1][1] == {
        "element_id": "MOD-001",
        "old_status": "draft",
        "new_status": "confirmed",
        "by": "owner",
        "run_id": "run-1",
    }
    assert calls[2][1]["action"] == "updated"
    assert calls[3][1]["action"] == "deleted"


@verifies("REQ-376", note="COM-2136: migrated history lives in the event store.")
def test_migrate_rewrites_storage_events_into_emit_shape(tmp_path: Path) -> None:
    import json

    from click.testing import CliRunner

    from src.cli.commands import cli
    from src.journal.reader import JournalReader

    jd = tmp_path / "journal"
    jd.mkdir()
    old = {
        "seq": 1,
        "ts": "2026-09-01T00:00:00.000Z",
        "kind": "status/transition",
        "payload": {"element_id": "MOD-001", "old_status": "draft", "extra": 1},
        "elements": [],
    }
    (jd / "2026-09-01.jsonl").write_text(json.dumps(old) + "\n")
    args = ["migrate", "-p", str(tmp_path), "--yes"]
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 0, result.output
    out = result.output
    assert "journal events — 1 storage event(s) rewritten" in out, out

    [first] = [
        e
        for e in JournalReader(tmp_path).iter_events()
        if e.kind == "status/transition"
    ]
    assert first.payload == {
        "element_id": "MOD-001",
        "old_status": "draft",
        "new_status": None,
        "by": None,
    }
    assert first.elements == ["MOD-001"]
    result2 = CliRunner().invoke(cli, args)
    assert result2.exit_code == 0, result2.output
    out2 = result2.output
    assert "storage events already in the emit shape" in out2, out2
