"""Coalesced, batched application of element-file changes made outside the server.


notifications are debounced and handed to a single background worker that
re-reads only the changed files and applies them to the index in bounded
batches, yielding between batches and calling ``gc.freeze()`` after each, so
request threads keep reading the previous index state until a batch lands.
"""

from __future__ import annotations

import gc
import threading
import time
from pathlib import Path
from typing import Any

from src.config import get_logger
from src.tracing import implements_module

implements_module("COM-922", note="operation ``apply_external_changes``. Change")


logger = get_logger(__name__)

DEFAULT_QUIET_SECONDS = 0.5
DEFAULT_BATCH_SIZE = 50
DEFAULT_YIELD_SECONDS = 0.005


class ExternalChangeApplier:
    """Debounce + single worker in front of ``storage.apply_changed_files``."""

    def __init__(
        self,
        storage: Any,
        *,
        quiet_seconds: float = DEFAULT_QUIET_SECONDS,
        batch_size: int = DEFAULT_BATCH_SIZE,
        yield_seconds: float = DEFAULT_YIELD_SECONDS,
    ) -> None:
        self._storage = storage
        self._quiet = quiet_seconds
        self._batch_size = max(1, batch_size)
        self._yield = yield_seconds
        self._pending: dict[Path, None] = {}
        self._last_change = 0.0
        self._cond = threading.Condition()
        self._busy = False
        self._stopped = False
        self._worker = threading.Thread(
            target=self._run, name="external-changes", daemon=True
        )
        self._worker.start()

    def notify(self, path: str | Path) -> None:
        """Record one changed file; cheap, never reads or parses."""
        with self._cond:
            self._pending[Path(path)] = None
            self._last_change = time.monotonic()
            self._cond.notify_all()

    def wait_idle(self, timeout: float = 30.0) -> bool:
        """Block until nothing is pending or being applied."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._pending or self._busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(min(remaining, 0.05))
        return True

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        self._worker.join(timeout=5)

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._stopped:
                    if not self._pending:
                        self._cond.wait()
                        continue
                    wait = self._quiet - (time.monotonic() - self._last_change)
                    if wait <= 0:
                        break
                    self._cond.wait(wait)
                if self._stopped:
                    return
                paths = list(self._pending)
                self._pending.clear()
                self._busy = True
            try:
                self._apply(paths)
            except Exception:
                logger.warning("external_changes_apply_failed", exc_info=True)
            finally:
                with self._cond:
                    self._busy = False
                    self._cond.notify_all()

    def _apply(self, paths: list[Path]) -> None:
        for i in range(0, len(paths), self._batch_size):
            self._storage.apply_changed_files(paths[i : i + self._batch_size])
            gc.freeze()
            time.sleep(self._yield)
