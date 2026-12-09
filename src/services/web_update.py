"""The update the local web UI starts: guard, wait for running work, update, restart."""

from __future__ import annotations

import secrets
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.services import self_update
from src.services.release_check import read_release_status
from src.tracing import implements, implements_module

implements_module("COM-2853")

SESSION_HEADER = "X-Spec-Editor-Session"
_ACTIVE = ("waiting", "updating", "restarting")


def list_running_work(project: Path) -> list[str]:
    """The work a restart would interrupt, one line each."""
    from src.release_in_flight import pid_alive

    work = []
    try:
        pid = int((project / ".spec-editor-running").read_text().strip())
    except (OSError, ValueError):
        pid = 0
    if pid_alive(pid):
        work.append(f"Spec Editor run (pid {pid})")
    from src.cli.commands_agents import _call, _roles_of, agent_runtime_present

    if agent_runtime_present():
        status = _call("agents_status_read", str(project))
        for role, info in _roles_of(status).items():
            info = info if isinstance(info, dict) else {}
            count = info.get("in_progress", info.get("running"))
            if isinstance(count, int) and count > 0:
                work.append(f"{role}: {count} task(s) in progress")
    return work


def _supervised(project: Path) -> bool:
    for _kind, proc in self_update.project_servers(project):
        try:
            if "--supervised" in proc.cmdline():  # type: ignore[attr-defined]
                return True
        except Exception:  # noqa: BLE001 -- the process ended meanwhile
            continue
    return False


class WebUpdate:
    """The update state of one web UI process; ``session`` is what its page holds."""

    def __init__(
        self,
        project: Path,
        restart: Callable[[], None],
        *,
        running_work: Callable[[Path], list[str]] = list_running_work,
        poll_s: float = 2.0,
    ) -> None:
        self.project = project
        self.session = secrets.token_urlsafe(32)
        self._restart = restart
        self._running_work = running_work
        self._poll_s = poll_s
        self._lock = threading.Lock()
        self._now = threading.Event()
        self._progress: dict[str, Any] = {"state": "idle"}
        self.thread: threading.Thread | None = None

    def status(self) -> dict[str, Any]:
        """The release result and the progress of the update, for the page."""
        release = read_release_status(self.project)
        with self._lock:
            body = {
                "installed": release.installed,
                "newer": release.newer,
                "notes_url": release.notes_url,
                "running_work": [],
                "message": "",
                "output": "",
                "commands": [],
                **self._progress,
            }
        if release.newer and body["state"] == "idle":
            install = self_update.detect_install()
            reason = self._blocker(install)
            if reason:
                body["message"] = f"Cannot update: {reason}"
                body["commands"] = list(
                    self_update.manual_commands(install, release.newer)
                )
            else:
                body["running_work"] = self._running_work(self.project)
        return body

    @implements("COM-2853.start_web_update")
    def start(
        self, session: str | None, package: Any, version: Any, now: bool = False
    ) -> tuple[int, dict[str, Any]]:
        """Start the update in the background; ``(HTTP status, answer)``.

        Only this UI's session may start it, only for the spec-editor package and
        the version the check found. Running work delays it unless ``now``.
        """
        if not session or not secrets.compare_digest(
            session.encode(), self.session.encode()
        ):
            return 403, {"state": "refused", "message": "No session of this web UI."}
        if package != self_update.PACKAGE:
            return 400, {
                "state": "refused",
                "message": f"Only {self_update.PACKAGE} can be updated.",
            }
        newer = read_release_status(self.project).newer
        if not newer or version != newer:
            return 409, {
                "state": "refused",
                "message": "That is not the newer version the release check found.",
            }
        with self._lock:
            state = self._progress["state"]
            if state in _ACTIVE:
                if state == "waiting" and now:
                    self._now.set()
                    return 202, dict(self._progress)
                return 409, {"state": state, "message": "An update is under way."}
            install = self_update.detect_install()
            reason = self._blocker(install)
            if reason:
                self._progress = {
                    "state": "refused",
                    "message": f"Cannot update: {reason}",
                    "commands": list(self_update.manual_commands(install, newer)),
                }
                return 409, dict(self._progress)
            self._now.clear()
            if now:
                self._now.set()
            work = [] if now else self._running_work(self.project)
            self._progress = {
                "state": "waiting" if work else "updating",
                "running_work": work,
            }
            answer = dict(self._progress)
            self.thread = threading.Thread(
                target=self._work, args=(newer, install), daemon=True
            )
            self.thread.start()
        return 202, answer

    def _blocker(self, install: self_update.Install) -> str | None:
        reason = self_update.update_blocker(install, self.project)
        if reason is None and _supervised(self.project):
            return "a server of this project runs under a supervisor."
        return reason

    def _set(self, **progress: Any) -> None:
        with self._lock:
            self._progress = progress

    def _work(self, version: str, install: self_update.Install) -> None:
        try:
            while not self._now.is_set():
                work = self._running_work(self.project)
                if not work:
                    break
                self._set(state="waiting", running_work=work)
                self._now.wait(self._poll_s)
            self._set(state="updating")
            result = self_update.apply_update(
                version, project_path=self.project, install=install
            )
            if result.status != "updated":
                self._set(
                    state=result.status,
                    message=result.message,
                    output=result.output,
                    commands=list(result.commands),
                )
                return
            self._set(state="restarting", message=result.message, output=result.output)
            self._restart()
        except Exception as exc:  # noqa: BLE001 -- shown to the user; the server stays
            self._set(state="failed", message="The update failed.", output=str(exc))
