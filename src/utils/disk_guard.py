"""Free-disk guard for bulk-data writers.


data (code tracker, verify copies, run transcripts) refuses to write and journals one
warning per signature (SRC-128).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from src.tracing import emit_op_event, implements, implements_module

implements_module(
    "COM-1009", note="below :data:`HARD_FREE_FRACTION` (5 %) free, every writer of bulk"
)


HARD_FREE_FRACTION = 0.05
WARNING_KIND = "host/disk_full_write_refused"

#: signatures already journaled in this process: one warning per (writer, volume).
_warned: set[tuple[str, int]] = set()


def free_fraction(path: str | Path) -> float | None:
    """Free share of the volume holding ``path`` (nearest existing parent), or None."""
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return None
    return usage.free / usage.total if usage.total else None


@implements("COM-1009")
def bulk_write_refused(writer: str, path: str | Path, **fields: Any) -> bool:
    """True when ``writer`` must not write to ``path``: the volume is below 5 % free.

    Journals one warning per ``writer`` and volume; recovery re-arms the warning.


    """
    fraction = free_fraction(path)
    try:
        dev = _device(path)
    except OSError:
        dev = 0
    key = (writer, dev)
    if fraction is None or fraction >= HARD_FREE_FRACTION:
        _warned.discard(key)
        return False
    if key not in _warned:
        _warned.add(key)
        emit_op_event(
            WARNING_KIND,
            "warning",
            WARNING_KIND,
            {
                "level": "warning",
                "writer": writer,
                "path": str(path),
                "free_fraction": round(fraction, 4),
                "signature": f"{WARNING_KIND}:{writer}",
                **fields,
            },
            element_id="COM-1009",
            operation=WARNING_KIND,
        )
    return True


def _device(path: str | Path) -> int:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return probe.stat().st_dev


DISK_LOW_KIND = "host/disk_low"
LOW_FREE_BYTES = 20 * 1024**3


@implements("COM-1009")
def disk_low_tick(
    d: Any, path: str | Path, reclaimers: list[Any], *, low_fraction: float = 0.10
) -> bool:
    """Ops tick: below the threshold run ``reclaimers`` first, then pause dispatch if still low.

    Journals ``host/disk_low`` once per low episode; dispatch resumes (``d.dispatch_paused``
    cleared) once free space is above the threshold. Returns True while paused.


    """

    def low() -> bool:
        probe = Path(path)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
        return usage.free < LOW_FREE_BYTES and usage.free / usage.total < low_fraction

    if low():
        for reclaim in reclaimers:
            reclaim()
    if not low():
        if d.dispatch_paused:
            d.dispatch_paused = False
            d.emit("dispatcher/dispatch-resumed", {"reason": "disk-recovered"})
        return False
    if not d.dispatch_paused:
        d.dispatch_paused = True
        d.emit(DISK_LOW_KIND, {"path": str(path)})
    return True
