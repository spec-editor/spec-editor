"""Journal continuity marker and start-up check (COM-603).

After every journal write and on stop the marker ``runtime/journal_marker.json``
records the event count and last ``seq``. At start, before the engine runs,
:func:`check_journal_continuity` compares the journal (read from its active
source) with the marker; a journal that is shorter than the marker blocks the
start and is reported in a ``journal/continuity_violation`` event.



"""

from __future__ import annotations

from src.journal.native_streams import source_policy as _native_source_policy
from src.tracing import implements, implements_module

implements_module("COM-603", "COM-727")


try:
    from spec_editor_core_bridge import receiver as _native_receiver
except ImportError:
    _native_receiver = None


import fcntl
import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from src.journal import store
from src.storage.atomic_write import atomic_write_text

logger = logging.getLogger(__name__)
_record_failure_logged = False


def marker_path(project_path: str | Path) -> Path:
    from src.config.project_runtime_paths import DOT_SPEC_EDITOR_DIR

    root = Path(project_path)
    consolidated = root / DOT_SPEC_EDITOR_DIR / "runtime"
    if consolidated.is_dir():
        return consolidated / "journal_marker.json"
    return root / "runtime" / "journal_marker.json"


def read_marker(project_path: str | Path) -> dict[str, int] | None:
    state = _read_marker_state(project_path)
    if state is None:
        return None
    return {"count": state["count"], "last_seq": state["last_seq"]}


@implements("COM-2383")
def _read_marker_state(project_path: str | Path) -> dict[str, int] | None:
    """The marker plus ``counted_to``: the store's last seq when :func:`save_marker`
    last raised the count from the store, so every row up to it is counted.


    """
    try:
        data = json.loads(marker_path(project_path).read_text(encoding="utf-8"))
        return {
            "count": int(data["count"]),
            "last_seq": int(data["last_seq"]),
            "counted_to": int(data.get("counted_to", 0)),
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _write_marker(
    project_path: str | Path, count: int, last_seq: int, counted_to: int = 0
) -> None:
    path = marker_path(project_path)
    data = {"count": count, "last_seq": last_seq}
    if counted_to:
        data["counted_to"] = counted_to
    atomic_write_text(
        path,
        json.dumps(data),
        prefix=f"{path.stem}.",
        suffix=".tmp",
    )


@contextmanager
def _marker_lock(project_path: str | Path) -> Iterator[None]:
    """Exclusive cross-process lock around the marker read-modify-write."""
    path = marker_path(project_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_name(f"{path.stem}.lock"), "a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@implements("COM-727", "COM-2383")
def record_write(project_path: str | Path, seq: int) -> None:
    """Update the marker after one appended event; it never decreases.

    Best-effort: the event is already stored, so a marker failure is logged
    once per process and never propagates. The read-modify-write runs under a
    cross-process lock so concurrent writers do not lose updates. A row that
    :func:`save_marker` already counted (``seq <= counted_to``) is not counted
    again, so the marker never passes the store (COM-2383).



    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        return  # Native transaction already committed continuity.
    global _record_failure_logged
    try:
        with _marker_lock(project_path):
            prev = _read_marker_state(project_path) or {
                "count": 0,
                "last_seq": 0,
                "counted_to": 0,
            }
            counted = seq <= prev["counted_to"]
            _write_marker(
                project_path,
                prev["count"] + (0 if counted else 1),
                max(prev["last_seq"], seq),
                prev["counted_to"],
            )
    except Exception as exc:
        if not _record_failure_logged:
            _record_failure_logged = True
            logger.warning("journal marker update failed (write kept): %s", exc)


@implements("COM-603", "COM-2137", note="continuity uses the same store reader.")
def journal_size(project_path: str | Path) -> tuple[int, int]:
    """Active event count and sequence watermark from the one journal reader.

    SQL aggregates avoid decoding the event payloads during continuity checks.


    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        value = _native_receiver.continuity(project_path)
        return value["count"], value["last_seq"]
    from src.journal.reader import JournalReader

    return JournalReader(project_path).size()


@implements("COM-727", "COM-2383")
def save_marker(project_path: str | Path) -> None:
    """Save the marker from the journal's current state (used on stop).

    Best-effort like :func:`record_write`: a failure is logged once per process.

    The store is counted under the marker lock, so an archive batch is never
    half-seen. A raised count covers every row up to the store's last seq,
    including a row whose ``record_write`` is still waiting for the lock; that
    seq is kept as ``counted_to`` so the waiting update does not count it again.



    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        _native_receiver.continuity(project_path)
        return
    global _record_failure_logged
    try:
        with _marker_lock(project_path):
            count, last = journal_size(project_path)
            prev = _read_marker_state(project_path) or {
                "count": 0,
                "last_seq": 0,
                "counted_to": 0,
            }
            counted_to = (
                max(prev["counted_to"], last)
                if count > prev["count"]
                else prev["counted_to"]
            )
            _write_marker(
                project_path,
                max(prev["count"], count),
                max(prev["last_seq"], last),
                counted_to,
            )
    except Exception as exc:
        if not _record_failure_logged:
            _record_failure_logged = True
            logger.warning("journal marker save failed: %s", exc)


@implements("COM-2383", "COM-2384")
def continuity_judgement(
    project_path: str | Path,
) -> tuple[bool, dict[str, int] | None, int, int]:
    """One judgement: (matches, marker, count, last_seq) read under the marker lock.

    Native and Python stores are judged the same way: the marker is read and
    the store counted under the same lock, and the verdict is compared from
    exactly the numbers returned, so a refusal can report what it decided on.



    """
    with _marker_lock(project_path):
        marker = read_marker(project_path)
        if marker is None:
            return True, None, 0, 0
        count, last_seq = journal_size(project_path)
    ok = count >= marker["count"] and last_seq >= marker["last_seq"]
    return ok, marker, count, last_seq


@implements("COM-1401", "COM-2383")
def journal_matches_marker(project_path: str | Path) -> bool:
    """False if the journal (active source) is shorter than the saved marker.

    The marker is re-read and the journal counted under the marker lock, which
    every archive batch holds while it removes rows and rewrites the marker
    (COM-1229): a judgement never sees a store shortened by a batch next to
    the marker from before it. The native and the Python path share it.



    """
    return continuity_judgement(project_path)[0]


def _store_ts_range(project_path: str | Path) -> tuple[str | None, str | None]:
    conn = store.connect(project_path, create=False)
    if conn is None:
        return None, None
    try:
        first, last = conn.execute(
            "SELECT MIN(ts), MAX(ts) FROM journal_events"
        ).fetchone()
    finally:
        conn.close()
    return first, last


@implements("COM-906")
def _report_history_missing(project_path: str | Path) -> None:
    """Record the incident when readers cannot see the pre-migration history."""
    from src.journal.writer import JournalWriter

    if store.is_enabled(project_path):
        return
    first_ts, last_ts = _store_ts_range(project_path)
    try:
        JournalWriter(project_path, check_continuity=False).append(
            "delivery/journal-history-missing",
            {
                "first_ts": first_ts,
                "last_ts": last_ts,
                "migration": "migrate_journal_store",
            },
        )
    except Exception:  # source unavailable: report on stderr instead
        print(
            f"journal history missing (store covers {first_ts}..{last_ts}); "
            "run migrate_journal_store",
            file=sys.stderr,
        )


@implements("COM-603", "COM-906", "COM-1401")
def check_journal_continuity(project_path: str | Path) -> bool:
    """True if the engine may start; False if the journal is shorter than the marker.

    On failure a ``journal/continuity_violation`` event with both values and the
    source is written, and the caller must not start the engine or issue tasks.

    While the store is not enabled, one ``delivery/journal-history-missing``
    incident per call (i.e. per start) names the ts range the store covers.




    """
    if _native_receiver is not None and _native_receiver.enabled(project_path):
        return bool(_native_receiver.continuity(project_path))
    from src.journal.writer import JournalWriter

    # Re-read with the store under the marker lock: an archive batch is never half-seen.
    with _marker_lock(project_path):
        marker = read_marker(project_path)
        count, last_seq = journal_size(project_path) if marker is not None else (0, 0)
    # Compare before reporting: the incident event itself advances the marker.
    if marker is None:
        _report_history_missing(project_path)
        return True
    if count >= marker["count"] and last_seq >= marker["last_seq"]:
        _report_history_missing(project_path)
        return True
    _report_history_missing(project_path)
    source = "store"
    payload = {
        "source": source,
        "journal": {"count": count, "last_seq": last_seq},
        "marker": marker,
    }
    try:
        JournalWriter(project_path, check_continuity=False).append(
            "journal/continuity_violation", payload
        )
    except Exception:  # source unavailable: report on stderr instead
        print(
            f"journal continuity violated (event not written): {payload}",
            file=sys.stderr,
        )
    return False


_native_source_policy(
    check_journal_continuity,
    "f1428f143a1c021c4b7e4959b29487275ca1837fc99ec6501a72c0a95bd566d3",
    "ec6ffc5982d68e7c1da6258b8aab814067133532dd89b71ff2ffac4d468f54db",
)

_native_source_policy(
    journal_matches_marker,
    "476ddbe8159baf7a87d185b8556950b2e061b10c6b601985f2dd76b3c1d5143e",
    "61e11af9093faf520f5ccb6e97f3c161acae642197bb560f4469aa1c457bff08",
)

_native_source_policy(
    journal_size,
    "062282ceb178c92835219ab3d0c7256cceacf2d862b6a4cad90da90f36efec53",
    "686ffb3cd65339021576148e4b124d29d4db1203a041ddc2175ceb238869e9e2",
)

_native_source_policy(
    record_write,
    "012e60fa059c5d7816f7fdb6c17f70b4dd1778db35205ad106cee6c2b3c9927a",
    "57cb63e099fcdf5baa4cf8ea2a6b6fc1d015aae2522a6806b12ce7b56cde19a7",
)

_native_source_policy(
    save_marker,
    "1d4e9dbe7eb51f294f518596e210ad6bee4451ee6cc72ac90f7df1cf942d7857",
    "74822fe9644f36ce56fc18b2f260a350b7fe08526b18e11a4837f24f91a5ae44",
)
