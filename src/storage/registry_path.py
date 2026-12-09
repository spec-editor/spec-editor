"""Path of the installation project registry."""

import os
import pwd
from pathlib import Path

from src.config.process_env import is_test_process
from src.tracing import implements, implements_module

implements_module("COM-1709")


_REGISTRY_NAME = "projects.json"


@implements("COM-1709.resolve_registry_path")
def resolve_registry_path(home_dir: Path | None = None) -> Path:
    """

    The registry file under ``home_dir``; without one, under ``SPEC_EDITOR_HOME``,
    and under ``~/.spec-editor`` only when that variable is unset.
    """
    if home_dir is None:
        home_dir = Path(
            os.environ.get("SPEC_EDITOR_HOME") or Path.home() / ".spec-editor"
        )
    return Path(home_dir) / _REGISTRY_NAME


@implements(
    "COM-2789.guard_live_registry_write",
    "COM-2789",
    note="refuse and journal a test's write to the account registry.",
)
def guard_live_registry_write(registry: Path, key: str | None) -> None:
    """

    The account database identifies the live home independently of HOME and
    SPEC_EDITOR_HOME. Resolve aliases before comparing registry paths.
    """
    if not is_test_process():
        return
    path = Path(registry).resolve()
    account_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    live = (account_home / ".spec-editor" / _REGISTRY_NAME).resolve()
    if path != live:
        return

    from src.journal.models import JournalEvent, now_ts
    from src.journal.store import append_event

    message = f"test process refused write to live installation registry: {path}"
    try:
        append_event(
            live.parent,
            JournalEvent(
                seq=1,
                ts=now_ts(),
                kind="installation/live-registry-write-refused",
                payload={"key": key, "path": str(path), "pid": os.getpid()},
            ),
        )
    except Exception as exc:
        raise PermissionError(f"{message}; refusal journal failed: {exc}") from exc
    raise PermissionError(message)
