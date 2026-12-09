import sqlite3
import sys
import types

import pytest

from src.storage.store_ops import StoreTargetError, install_store, rollback_store
from src.tracing import verifies


def _store(path):
    path.mkdir(parents=True)
    with sqlite3.connect(path / "events.sqlite") as db:
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, body TEXT)")
        db.execute("INSERT INTO events VALUES(1, 'preserved')")
    return path


def _assert_store(path):
    with sqlite3.connect(
        (path / "events.sqlite").as_uri() + "?mode=ro", uri=True
    ) as db:
        assert db.execute("SELECT body FROM events").fetchall() == [("preserved",)]


def test_install_store_foreign_target(tmp_path):
    src = _store(tmp_path / "src")
    proj = tmp_path / "p"
    foreign = proj / "runtime/tracestorage"
    foreign.mkdir(parents=True)
    (foreign / "junk").write_text("x")
    with pytest.raises(StoreTargetError, match="tracestorage"):
        install_store(src, proj)
    assert not (foreign / "events.sqlite").exists()
    assert sorted(p.name for p in foreign.iterdir()) == ["junk"]


@pytest.mark.parametrize("empty_target", [False, True])
def test_install_store_foreign_target_absent_or_empty(tmp_path, empty_target):
    src = _store(tmp_path / "src")
    if empty_target:
        (tmp_path / "p/runtime/tracestorage").mkdir(parents=True)
    install_store(src, tmp_path / "p")
    _assert_store(tmp_path / "p/runtime/tracestorage")
    _assert_store(src)


def test_install_store_replaces_store_without_nesting(tmp_path):
    src = _store(tmp_path / "src")
    target = _store(tmp_path / "p/runtime/tracestorage")
    (target / "obsolete").touch()
    install_store(src, tmp_path / "p")
    _assert_store(target)
    assert sorted(p.name for p in target.iterdir()) == ["events.sqlite"]


@pytest.mark.parametrize("existing_store", [False, True])
def test_install_store_failed_copy_preserves_target(
    tmp_path, monkeypatch, existing_store
):
    from src.storage import store_ops

    src = _store(tmp_path / "src")
    project = tmp_path / "p"
    target = project / "runtime/tracestorage"
    if existing_store:
        _store(target)
        (target / "keep").write_text("original")

    def failed_copy(source, destination):
        destination.mkdir()
        (destination / "partial").touch()
        raise OSError("copy failed")

    monkeypatch.setattr(store_ops.shutil, "copytree", failed_copy)
    with pytest.raises(OSError, match="copy failed"):
        install_store(src, project)
    if existing_store:
        _assert_store(target)
        assert (target / "keep").read_text() == "original"
    else:
        assert not target.exists()
    assert sorted(p.name for p in target.parent.iterdir()) == (
        ["tracestorage"] if existing_store else []
    )
    _assert_store(src)


@pytest.mark.parametrize("relative_source", [".", "backup"])
def test_install_store_refuses_overlapping_source(tmp_path, relative_source):
    target = _store(tmp_path / "p/runtime/tracestorage")
    source = target if relative_source == "." else _store(target / relative_source)
    with pytest.raises(StoreTargetError, match="overlap"):
        install_store(source, tmp_path / "p")
    _assert_store(source)
    _assert_store(target)


@pytest.mark.parametrize("empty_destination", [False, True])
def test_rollback_store_moves_out(tmp_path, empty_destination):
    proj = tmp_path / "p"
    _store(proj / "runtime/tracestorage")
    destination = tmp_path / "out"
    if empty_destination:
        destination.mkdir()
    out = rollback_store(proj, destination)
    _assert_store(out)
    assert not (proj / "runtime/tracestorage").exists()


def test_rollback_store_refuses_foreign_destination(tmp_path):
    proj = tmp_path / "p"
    _store(proj / "runtime/tracestorage")
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "other").write_text("x")
    with pytest.raises(StoreTargetError):
        rollback_store(proj, dest)
    assert (proj / "runtime/tracestorage/events.sqlite").is_file()
    assert sorted(p.name for p in dest.iterdir()) == ["other"]


def test_rollback_store_refuses_destination_inside_project(tmp_path):
    proj = tmp_path / "p"
    _store(proj / "runtime/tracestorage")
    with pytest.raises(StoreTargetError, match="inside the project"):
        rollback_store(proj, proj / "saved-store")
    _assert_store(proj / "runtime/tracestorage")


def test_rollback_store_missing_is_noop(tmp_path):
    assert rollback_store(tmp_path / "p", tmp_path / "out") is None
    assert not (tmp_path / "out").exists()


@verifies("REQ-215", "COM-2817", note="only the own not-migrated event is captured.")
def test_pause_lift_no_store_dir(tmp_path, monkeypatch, capture_op_events):
    """"""
    from src.mcp.system_tools import _receiver_pause_lift_refusal

    emitted = capture_op_events
    bridge = types.ModuleType("spec_editor_core_bridge")
    receiver = types.ModuleType("spec_editor_core_bridge.receiver")
    receiver.receiver_status = lambda _: {  # type: ignore[attr-defined]
        "mode": "inactive",
        "since": None,
        "reason": "Storage has not been migrated",
    }
    bridge.receiver = receiver  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "spec_editor_core_bridge", bridge)
    monkeypatch.setitem(sys.modules, "spec_editor_core_bridge.receiver", receiver)

    assert _receiver_pause_lift_refusal(str(tmp_path)) == ""
    assert _receiver_pause_lift_refusal(str(tmp_path)) == ""
    assert not (tmp_path / "runtime/tracestorage").exists()
    assert (tmp_path / "runtime/.tracestorage-not-migrated-journaled").is_file()
    assert [kind for kind, _payload in emitted] == ["tracestorage/not-migrated"]


@verifies("REQ-215", note="a marked function adds no span events to the capture.")
def test_capture_helper_ignores_span_events(capture_op_events):
    """"""
    from src import tracing

    @tracing.implements("REQ-215")
    def marked():
        tracing.emit_op_event(
            "probe/emitted",
            "warn",
            "own event",
            element_id="REQ-215",
            operation="probe",
        )

    marked()
    assert [kind for kind, _payload in capture_op_events] == ["probe/emitted"]
