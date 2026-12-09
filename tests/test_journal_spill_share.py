""" """

import threading

from src.journal import store
from src.journal.models import JournalEvent, now_ts
from src.tracing import implements_module

implements_module("COM-1403", "MOD-004")


def test_append_event_three_writers_lock_rate(tmp_path):
    """Three writers at 100 events/min each (scaled down) spill under 1 % of writes."""
    (tmp_path / "project.yaml").write_text("key: demo\nid: demo-id\n")
    store._spilled_ts.clear()
    store._stored_ts.clear()
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(50):
                store.append_event(
                    tmp_path,
                    JournalEvent(
                        seq=1, ts=now_ts(), kind="t/e", payload={"w": n, "i": i}
                    ),
                )
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    assert store.journal_spill_share() < 1.0
    assert len(store.load_events(tmp_path, kinds=["t/e"])) == 150
