""""""

import os
import time

from src.dispatcher_release import build_dir, remove_stale_partial_snapshots
from src.tracing import implements_module

implements_module("COM-1814")


def test_stale_partial_removed_fresh_and_live_kept(tmp_path):
    rev = build_dir(tmp_path, "P") / "revisions"
    for n in ("old", "fresh", "live"):
        (rev / f"{n}.partial").mkdir(parents=True)
    old = time.time() - 7200
    for n in ("old", "live"):
        os.utime(rev / f"{n}.partial", (old, old))
    (rev / "live.partial" / ".writer").write_text("42")
    removed = remove_stale_partial_snapshots(
        None, tmp_path, "P", pid_alive=lambda pid: pid == 42
    )
    assert removed == ["old.partial"]
    assert (rev / "fresh.partial").is_dir() and (rev / "live.partial").is_dir()
