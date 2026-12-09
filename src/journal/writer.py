"""Validate and append journal events to the single SQLite WAL store."""

from __future__ import annotations

import contextvars
import fcntl
import json
import os
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.journal import continuity, store
from src.journal.models import JournalEvent, check_privacy, now_ts
from src.journal.rotation import file_key_for_ts
from src.tracing import implements, implements_module

implements_module("COM-2136", "COM-2137")


#: Marker count at this process's last passing continuity judgement, per project.
#: Only an archive step lowers the marker count, so a lower count re-judges (COM-1401).
_continuity_checked: dict[Path, int] = {}


_CONTINUITY_RECHECK_S = 0.2
_CONTINUITY_RETRIES = 1


@implements("COM-2427")
def _continuity_retry_config() -> tuple[int, float]:
    """Retries and pause (s) between them; env overrides the defaults."""
    try:
        retries = max(0, int(os.environ["SPEC_EDITOR_JOURNAL_CONTINUITY_RETRIES"]))
    except (KeyError, ValueError):
        retries = _CONTINUITY_RETRIES
    try:
        pause = max(0.0, float(os.environ["SPEC_EDITOR_JOURNAL_CONTINUITY_PAUSE_S"]))
    except (KeyError, ValueError):
        pause = _CONTINUITY_RECHECK_S
    return retries, pause


class JournalContinuityError(RuntimeError):
    """The journal is shorter than the saved marker; writes are refused (COM-603)."""


#: The worker task whose writes are in progress. While set, a refused write is
#: spilled and journaled as an error naming the task, never raised (COM-2427).
worker_task: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "journal_worker_task", default=None
)

_refusal_reported: set[Path] = set()
_refusal_error_journaled: set[tuple[Path, str | None]] = set()


@implements("COM-1246", "MOD-001.report_journal_write_refused")
def report_journal_write_refused(project_path: str | Path, exc: BaseException) -> bool:
    """Raise ``incident/journal-write-refused`` outside the journal; never raises.

    The journal refused the write, so the incident goes to three places that
    need no journal: the Ops report source
    ``runtime/incidents/journal-write-refused.jsonl``, the supervisor log
    ``runtime/supervisor.log`` and the delivery report banner
    ``runtime/delivery_report_banner.json``; once per project and process.
    Returns True when this call recorded it.



    """
    try:
        root = Path(project_path)
        key = root.resolve()
        if key in _refusal_reported:
            return False
        _refusal_reported.add(key)
        path = root / "runtime" / "incidents" / "journal-write-refused.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "kind": "incident/journal-write-refused",
            "ts": now_ts(),
            "pid": os.getpid(),
            "error": str(exc),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
        with (root / "runtime" / "supervisor.log").open("a", encoding="utf-8") as fh:
            fh.write(
                f"{record['ts']} ERROR incident/journal-write-refused pid={record['pid']}: {exc}\n"
            )
        (root / "runtime" / "delivery_report_banner.json").write_text(
            json.dumps(
                {"incident": record["kind"], "ts": record["ts"], "message": str(exc)}
            ),
            encoding="utf-8",
        )
        return True
    except Exception:
        return False


@implements("COM-1246")
def clear_journal_write_refused(project_path: str | Path) -> None:
    """Withdraw ``incident/journal-write-refused`` from its three runtime surfaces.

    Called once the continuity check passes: a project whose writes are not
    refused shows the incident on the Ops report, supervisor log and delivery
    report banner on none of them. Never raises.


    """
    try:
        root = Path(project_path)
        _refusal_reported.discard(root.resolve())
        runtime = root / "runtime"
        (runtime / "incidents" / "journal-write-refused.jsonl").unlink(missing_ok=True)
        (runtime / "delivery_report_banner.json").unlink(missing_ok=True)
        log = runtime / "supervisor.log"
        if log.is_file():
            lines = log.read_text(encoding="utf-8").splitlines(keepends=True)
            kept = [ln for ln in lines if "incident/journal-write-refused" not in ln]
            if len(kept) != len(lines):
                log.write_text("".join(kept), encoding="utf-8")
    except Exception:
        pass


class JournalWriter:
    """Appends :class:`JournalEvent` records to the project's journal."""

    def __init__(
        self,
        project_path: str | Path,
        *,
        fsync: bool = False,
        check_continuity: bool = True,
        on_first_append: Callable[[JournalWriter], None] | None = None,
    ) -> None:
        """
        Args:
            project_path: the project whose ``journal/`` directory to append to.
            fsync: fsync after every write.
            on_first_append: called once, with this writer, immediately before
                the first event it writes — and never if it writes none. Used
                by :func:`src.journal.get_journal` to put the plugin-set
                fingerprint at the head of a journal without making the mere
                act of *obtaining* a writer touch the file. That distinction
                matters: a read-only server resolves a writer it then never
                uses, and must leave the journal untouched.
        """
        self._project_path = Path(project_path)
        self._journal_dir = self._project_path / "journal"
        self._lock_path = self._journal_dir / ".lock"
        self._fsync = fsync
        self._check_continuity = check_continuity
        self._on_first_append = on_first_append

    # ── Public API ──

    @implements(
        "MOD-004.append_event",
        "COM-551",
        "COM-727",
        "COM-1401",
        "COM-1146",
        "COM-2427",
        "ENT-008",
        note="(marker update after the stored write is best-effort); (a refused write goes to the spill file, never lost); (the caller is told it is spilled, so it is stored once); (inside a worker task the refusal never leaves the writer); normalize once for every run event and producer.",
        storage_level=True,
    )  # COM-1060
    def append(
        self,
        kind: str,
        payload: dict[str, Any] | None = None,
        *,
        run_id: str | None = None,
        parent_run_id: str | None = None,
        agent: str | None = None,
        elements: Iterable[str] = (),
        env: str | None = None,
        ts: str | None = None,
    ) -> JournalEvent:
        """Validate, stamp, and append one event. Returns the written event."""

        from src.agents.role_alias import fold_role
        from src.providers.model_registry_service import canonical_model_id

        payload = dict(payload) if payload else {}
        agent = fold_role(agent) if agent else agent
        for key in ("role", "agent"):
            if isinstance(payload.get(key), str):
                payload[key] = fold_role(payload[key])
        if kind == "run/start" and agent and "role" not in payload:
            payload["role"] = agent
        if "model" in payload:
            payload["model"] = canonical_model_id(
                payload["model"], self._project_path, provider=payload.get("provider")
            )
        if isinstance(payload.get("arm"), dict) and "model" in payload["arm"]:
            arm = dict(payload["arm"])
            arm["model"] = canonical_model_id(
                arm["model"], self._project_path, provider=arm.get("provider")
            )
            payload["arm"] = arm

        def build() -> JournalEvent:
            stamped = dict(payload) if payload else {}
            stamped["project"] = self.stamp_project()
            # Validate before touching any file or consuming a sequence number.
            check_privacy(kind, stamped)
            return JournalEvent(
                seq=1,
                ts=ts or now_ts(),
                kind=kind,
                run_id=run_id,
                parent_run_id=parent_run_id,
                agent=agent,
                elements=list(elements),
                env=env,
                payload=stamped,
            )

        try:
            self._ensure_continuity()
        except JournalContinuityError:
            store.record_refused_write()  # COM-1403
            spilled: JournalEvent | None = None
            try:
                spilled = build()
                store.spill_event(
                    self._project_path, spilled
                )  # drained later (COM-1146)
                store.refused_spilled.set(True)
            except Exception:
                pass  # an event that cannot be built could not be written either
            if spilled is not None and worker_task.get() is not None:
                return spilled  # COM-2427: the worker's task keeps running
            raise
        # One-shot, and cleared *before* the callback runs: the callback
        # appends through this same writer, so leaving it armed would recurse.
        hook, self._on_first_append = self._on_first_append, None
        if hook is not None:
            hook(self)

        trial_event = build()

        # COM-556/COM-897: the one event store is the only write path.
        result_token = store.append_stored.set(False)
        try:
            stored = store.append_event(self._project_path, trial_event)
            if store.append_stored.get():
                continuity.record_write(self._project_path, stored.seq)
        finally:
            store.append_stored.reset(result_token)
        return stored

    @implements("FIE-028")
    def stamp_project(self) -> str:
        """The project key every record carries as ``project`` (COM-530)."""
        from src.config.project_identity import load_project_identity

        return load_project_identity(self._project_path, store_id=False).key

    @implements(
        "COM-603",
        "COM-1401",
        "COM-2384",
        "COM-728",
        note="a journal that is behind its marker may",
    )
    def _ensure_continuity(self) -> None:
        """Compare the journal with the marker before the first write in this
        process and again after any archive step.

        The marker is re-read before every write; a pass is remembered only
        until the marker count drops, which only an archive step does.




        """
        if not self._check_continuity:
            return
        key = self._project_path.resolve()
        marker = continuity.read_marker(self._project_path)
        count_now = marker["count"] if marker is not None else 0
        seen = _continuity_checked.get(key)
        if seen is not None and count_now >= seen:
            _continuity_checked[key] = count_now
            return
        ok, marker_seen, count, last_seq = continuity.continuity_judgement(
            self._project_path
        )
        if not ok:
            # only be mid-write of another process: wait once, re-read the
            # marker and judge again before refusing.
            retries, pause = _continuity_retry_config()  # COM-2427
            for _ in range(retries):
                time.sleep(pause)
                ok, marker_seen, count, last_seq = continuity.continuity_judgement(
                    self._project_path
                )
                if ok:
                    break
        if not ok:
            source = "store"
            error = JournalContinuityError(
                f"journal at {self._project_path} (source {source}: count={count}, "
                f"last_seq={last_seq}) is shorter than its marker "
                f"{marker_seen}; write refused"
            )
            report_journal_write_refused(self._project_path, error)  # COM-1246
            self._journal_refusal_error(count, marker_seen)
            raise error
        clear_journal_write_refused(self._project_path)  # COM-1246
        _continuity_checked[key] = count_now

    @implements("COM-2427", "COM-603")
    def _journal_refusal_error(
        self, store_count: int, marker: dict[str, int] | None
    ) -> None:
        """Journal one error event naming the task, the store and marker counts;
        never raises.

        Written straight to the store, since the checked path refuses. One per
        project and worker task (one per project outside a task). The marker
        counts the stored record too, so it never fills the store's shortfall
        and later writes stay refused (COM-603).


        """
        task_id = worker_task.get()
        key = (self._project_path.resolve(), task_id)
        if key in _refusal_error_journaled:
            return
        _refusal_error_journaled.add(key)
        try:
            payload: dict[str, Any] = {
                "store_count": store_count,
                "marker_count": marker["count"] if marker else 0,
                "project": self.stamp_project(),
            }
            if task_id is not None:
                payload["task_id"] = task_id
            event = JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="error/journal-continuity",
                payload=payload,
            )
            token = store.append_stored.set(False)
            try:
                stored = store.append_event(self._project_path, event)
                if store.append_stored.get():
                    continuity.record_write(self._project_path, stored.seq)
            finally:
                store.append_stored.reset(token)
        except Exception:
            pass

    def close(self) -> None:
        """Save the continuity marker on stop (COM-603)."""
        if self._project_path.is_dir():
            continuity.save_marker(self._project_path)

    def __enter__(self) -> JournalWriter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ── Internals ──

    def _month_file_for_ts(self, ts: str) -> Path:
        # ts is always a UTC ISO-8601 string; layout is monthly until `migrate`
        return self._journal_dir / f"{file_key_for_ts(self._journal_dir, ts)}.jsonl"

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._journal_dir.mkdir(parents=True, exist_ok=True)
        with open(self._lock_path, "a+") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
