"""The shared cross-process record of releases in flight.

One file in the revisions directory, ``.releases-in-flight.json``, lists the
``{release, revision, pid}`` entry of every release in flight, so any process that
prunes that directory can read it. Changes are atomic and serialised by an
``fcntl.flock`` on the revisions directory itself, so a prune adds no file to it.
An entry whose process is gone is ignored, and the next change drops it.

:func:`release_ended`, :func:`recorded_revisions`.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-2761.keep_in_flight_candidates", note="func:`register_release`,")


RECORD_NAME = ".releases-in-flight.json"


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def _locked(revisions: Path) -> Iterator[None]:
    handle = os.open(revisions, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)  # closing the descriptor releases the lock


def _live_entries(
    revisions: Path, alive: Callable[[int], bool]
) -> list[dict[str, Any]]:
    """An unreadable record raises: a prune must not take it for an empty one."""
    try:
        text = (revisions / RECORD_NAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [e for e in json.loads(text) if alive(int(e["pid"]))]


def _write(revisions: Path, entries: list[dict[str, Any]]) -> None:
    tmp = revisions / f"{RECORD_NAME}.tmp"
    tmp.write_text(json.dumps(entries, indent=2), encoding="utf-8")
    os.replace(tmp, revisions / RECORD_NAME)


@implements("COM-2761", "COM-2761.keep_in_flight_candidates")
def register_release(
    revisions_dir: str | Path,
    release: str,
    revision: str,
    *,
    pid: int | None = None,
    alive: Callable[[int], bool] = pid_alive,
) -> None:
    """Record that ``release`` of process ``pid`` (default: this one) is in flight on
    ``revision``. Call it before the candidate directory appears: once it returns, no
    prune removes that directory. Registering the same release again replaces its entry.
    """
    revisions = Path(revisions_dir)
    revisions.mkdir(parents=True, exist_ok=True)
    own = os.getpid() if pid is None else pid
    with _locked(revisions):
        entries = [
            e
            for e in _live_entries(revisions, alive)
            if (e["release"], e["pid"]) != (release, own)
        ]
        entries.append({"release": release, "revision": revision, "pid": own})
        _write(revisions, entries)


@implements("COM-2761")
def release_ended(
    revisions_dir: str | Path,
    release: str,
    *,
    pid: int | None = None,
    alive: Callable[[int], bool] = pid_alive,
) -> None:
    """Drop the entry of ``release`` of process ``pid`` (default: this one): it ended."""
    revisions = Path(revisions_dir)
    if not revisions.is_dir():
        return
    own = os.getpid() if pid is None else pid
    with _locked(revisions):
        _write(
            revisions,
            [
                e
                for e in _live_entries(revisions, alive)
                if (e["release"], e["pid"]) != (release, own)
            ],
        )


@implements("COM-2761")
@contextmanager
def recorded_revisions(
    revisions_dir: str | Path, *, alive: Callable[[int], bool] = pid_alive
) -> Iterator[frozenset[str]]:
    """The revisions of the releases in flight, held unchanged for the ``with`` block:
    no release registers or ends meanwhile, so a prune checks and removes a directory
    in one step. ``revisions_dir`` must exist.
    """
    revisions = Path(revisions_dir)
    with _locked(revisions):
        yield frozenset(str(e["revision"]) for e in _live_entries(revisions, alive))
