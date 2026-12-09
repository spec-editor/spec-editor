""""""

from collections import namedtuple

from src.tracing import implements_module, verifies
from src.utils import disk_guard

implements_module(
    "COM-1009", note="below 5 % free, bulk writers refuse and journal one warning."
)


Usage = namedtuple("Usage", "total used free")


def test_disk_low_bulk_writer_refuses_and_warns_once(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(
        disk_guard, "emit_op_event", lambda *a, **k: events.append(a[0])
    )
    disk_guard._warned.clear()
    monkeypatch.setattr(disk_guard.shutil, "disk_usage", lambda p: Usage(100, 97, 3))
    assert disk_guard.bulk_write_refused("code_tracker", tmp_path)
    assert disk_guard.bulk_write_refused("code_tracker", tmp_path)
    assert events == [disk_guard.WARNING_KIND]
    monkeypatch.setattr(disk_guard.shutil, "disk_usage", lambda p: Usage(100, 50, 50))
    assert not disk_guard.bulk_write_refused("code_tracker", tmp_path)


class _D:
    dispatch_paused = False

    def __init__(self):
        self.events = []

    def emit(self, kind, payload=None):
        self.events.append(kind)


def _usage(monkeypatch, free_pct):
    monkeypatch.setattr(
        disk_guard.shutil,
        "disk_usage",
        lambda p: Usage(100 * 1024**3, 0, free_pct * 1024**3),
    )


def test_reclaimers_run_before_pause_and_journal(tmp_path, monkeypatch):
    _usage(monkeypatch, 8)
    d, order = _D(), []
    assert disk_guard.disk_low_tick(
        d, tmp_path, [lambda: order.append("prune"), lambda: order.append("archive")]
    )
    assert order == ["prune", "archive"]
    assert d.dispatch_paused and d.events == [disk_guard.DISK_LOW_KIND]
    disk_guard.disk_low_tick(d, tmp_path, [])  # still low: no second entry
    assert d.events == [disk_guard.DISK_LOW_KIND]


def test_reclaimer_freeing_space_prevents_pause(tmp_path, monkeypatch):
    _usage(monkeypatch, 8)
    d = _D()
    assert not disk_guard.disk_low_tick(d, tmp_path, [lambda: _usage(monkeypatch, 40)])
    assert not d.dispatch_paused and d.events == []


def test_dispatch_resumes_above_threshold(tmp_path, monkeypatch):
    _usage(monkeypatch, 8)
    d = _D()
    disk_guard.disk_low_tick(d, tmp_path, [])
    _usage(monkeypatch, 40)
    assert not disk_guard.disk_low_tick(d, tmp_path, [])
    assert not d.dispatch_paused and d.events[-1] == "dispatcher/dispatch-resumed"


@verifies("COM-2017")
def test_prune_pinned_revisions_under_disk_pressure(tmp_path):
    """"""
    import os

    from src.dispatcher_release import prune_pinned_revisions

    class _D:
        events: list = []

        def emit(self, kind, payload):
            self.events.append((kind, payload))

    root = tmp_path / "builds" / "p" / "revisions"
    for i in range(8):
        (root / f"r{i}").mkdir(parents=True)
        (root / f"r{i}" / "f").write_bytes(b"x")
        os.utime(root / f"r{i}", (1000 + i, 1000 + i))
    (tmp_path / "builds" / "p" / "current").symlink_to(root / "r7")
    left = [5]

    def low():
        return left[0] > 0

    d = _D()
    d.events = []
    orig = d.emit

    def emit(kind, payload):
        left[0] -= 1
        orig(kind, payload)

    d.emit = emit
    removed = prune_pinned_revisions(d, tmp_path, "p", keep_revisions=6, disk_low=low)
    assert removed == ["r0", "r1", "r2", "r3"][: len(removed)]
    assert len(removed) == 4 and {p.name for p in root.iterdir()} >= {
        "r7",
        "r6",
        "r5",
        "r4",
    }
    left[0] = 99
    removed = prune_pinned_revisions(d, tmp_path, "p", keep_revisions=6, disk_low=low)
    assert {p.name for p in root.iterdir()} == {"r4", "r5", "r6", "r7"}


def _pressure_tree(tmp_path):
    import json
    import os

    root = tmp_path / "builds" / "p" / "revisions"
    for i in range(13):
        (root / f"r{i}").mkdir(parents=True)
        (root / f"r{i}" / "f").write_bytes(b"x")
        os.utime(root / f"r{i}", (1000 + i, 1000 + i))
    (tmp_path / "builds" / "p" / "current").symlink_to(root / "r12")
    # r1 is run by a live process, r2 is reported in use by the caller
    (tmp_path / "builds" / "p" / ".processes.json").write_text(
        json.dumps([{"pid": 4242, "revision": "r1"}]), encoding="utf-8"
    )
    return root


@verifies(
    "COM-2017",
    note="12 kept builds, keep_revisions 12, threshold met after 3 removals.",
)
def test_pressure_prunes_oldest_first_until_threshold_met(tmp_path):
    """"""
    from src.dispatcher_release import prune_pinned_revisions

    root = _pressure_tree(tmp_path)
    left = [3]
    events = []

    class _Disp:
        def emit(self, kind, payload):
            left[0] -= 1
            events.append((kind, payload["revision"]))

    removed = prune_pinned_revisions(
        _Disp(),
        tmp_path,
        "p",
        keep_revisions=12,
        in_use=lambda: {"r2"},
        pid_alive=lambda pid: True,
        disk_low=lambda: left[0] > 0,
    )
    assert removed == ["r0", "r3", "r4"]
    assert events == [("build/revision-pruned", r) for r in removed]
    assert {p.name for p in root.iterdir()} >= {"r1", "r2", "r12"}


@verifies(
    "COM-2017",
    note="threshold never met: only the floor, used builds and current remain.",
)
def test_pressure_stops_at_floor_of_three_previous_builds(tmp_path):
    """"""
    from src.dispatcher_release import prune_pinned_revisions

    root = _pressure_tree(tmp_path)
    events = []

    class _Disp:
        def emit(self, kind, payload):
            events.append((kind, payload["revision"]))

    removed = prune_pinned_revisions(
        _Disp(),
        tmp_path,
        "p",
        keep_revisions=12,
        in_use=lambda: {"r2"},
        pid_alive=lambda pid: True,
        disk_low=lambda: True,
    )
    assert removed == ["r0", "r3", "r4", "r5", "r6", "r7", "r8"]
    assert events == [("build/revision-pruned", r) for r in removed]
    # current r12, floor r11 r10 r9, live-process r1, in-use r2
    assert {p.name for p in root.iterdir()} == {"r12", "r11", "r10", "r9", "r1", "r2"}

    # without pressure the same call keeps current + keep_revisions: nothing more to remove
    assert (
        prune_pinned_revisions(
            _Disp(), tmp_path, "p", keep_revisions=12, pid_alive=lambda p: True
        )
        == []
    )
