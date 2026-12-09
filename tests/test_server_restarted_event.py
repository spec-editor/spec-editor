"""Tests for the ``server/restarted`` event — COM-129.


``server/restarted`` event (journal + event bus) carrying ``reason``,
``bundle_hash``, ``built_at``, ``pid``, ``started_at`` and
``previous_exit_code``. The server publishes it before any background
service starts, i.e. before a single task can be claimed (see
``src/mcp/server.py``); the payload itself is built by
:func:`src.mcp.restart.publish_server_started`.

The previous process's request goes through a :class:`RestartController`
whose ``exit_fn`` is injected, so "the process exited 87" is a recorded call
rather than a dead test run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.journal.models import is_known_kind
from src.journal.reader import JournalReader
from src.mcp.restart import (
    COLD_START,
    CONTROL_LOOP_RELEASE,
    ENV_PREVIOUS_EXIT_CODE,
    ENV_SUPERVISED,
    EXIT_RESTART,
    RestartConfig,
    RestartController,
    publish_server_started,
    reset_announced_for_tests,
)
from src.tracing import implements_module

implements_module(
    "COM-129", note="after a restart the new process publishes exactly one"
)


#: The one basis a restart is accepted on (COM-343).
RELEASE = f"{CONTROL_LOOP_RELEASE}:rev-abc123def456"


@pytest.fixture(autouse=True)
def _clean_process_state(monkeypatch: pytest.MonkeyPatch):
    reset_announced_for_tests()
    monkeypatch.delenv(ENV_PREVIOUS_EXIT_CODE, raising=False)
    # A restart request is only accepted under a supervisor (COM-171).
    monkeypatch.setenv(ENV_SUPERVISED, "1")
    yield
    reset_announced_for_tests()


class _Recorder:
    """Captures the exit code instead of exiting; time never really passes."""

    def __init__(self) -> None:
        self.exited: list[int] = []
        self.now = 0.0

    def exit(self, code: int) -> None:
        self.exited.append(code)

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def clock(self) -> float:
        return self.now


def _controller(project: Path, rec: _Recorder) -> RestartController:
    return RestartController(
        project,
        config=RestartConfig(),
        exit_fn=rec.exit,
        sleep=rec.sleep,
        clock=rec.clock,
        poll_interval=0.5,
    )


class TestServerRestartedEvent:
    def test_kind_is_known(self) -> None:
        assert is_known_kind("server/restarted")

    def test_payload_carries_reason_bundle_and_previous_exit_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        published: list[tuple[str, dict]] = []
        monkeypatch.setattr(
            "src.agents.events.get_event_bus",
            lambda p: type(
                "_Bus", (), {"publish": lambda _s, c, d: published.append((c, d))}
            )(),
        )
        rec = _Recorder()
        _controller(tmp_path, rec).request_restart(
            RELEASE,
            bundle_hash="abc123",
            built_at="2026-09-24T10:00:00Z",
            background=False,
        )

        payload = publish_server_started(tmp_path, previous_exit_code=EXIT_RESTART)

        assert payload is not None
        assert payload["reason"] == RELEASE
        assert payload["bundle_hash"] == "abc123"
        assert payload["built_at"] == "2026-09-24T10:00:00Z"
        assert payload["previous_exit_code"] == EXIT_RESTART
        assert payload["pid"] > 0
        assert payload["started_at"]
        # Onto the bus as well as the journal.
        assert published == [("server:restarted", payload)]
        events = list(JournalReader(tmp_path).iter_events(kinds=["server/restarted"]))
        # The journal adds its own project, copy and writer_id stamps (FIE-028, COM-1595).
        stored = events[-1].payload
        assert {k: stored[k] for k in payload} == payload

    def test_cold_start_has_no_reason_bundle_or_previous_code(
        self, tmp_path: Path
    ) -> None:
        payload = publish_server_started(tmp_path)

        assert payload is not None
        assert payload["reason"] == COLD_START
        assert payload["bundle_hash"] is None
        assert payload["built_at"] is None
        assert payload["previous_exit_code"] is None

    def test_previous_exit_code_read_from_the_supervisor_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(ENV_PREVIOUS_EXIT_CODE, str(EXIT_RESTART))

        payload = publish_server_started(tmp_path)

        assert payload is not None
        assert payload["previous_exit_code"] == EXIT_RESTART

    def test_published_exactly_once_per_process(self, tmp_path: Path) -> None:
        first = publish_server_started(tmp_path)
        second = publish_server_started(tmp_path)

        assert first is not None
        assert second is None
        events = list(JournalReader(tmp_path).iter_events(kinds=["server/restarted"]))
        assert len(events) == 1

    def test_bus_failure_does_not_stop_the_server_coming_up(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(_project):
            raise RuntimeError("no redis here")

        monkeypatch.setattr("src.agents.events.get_event_bus", _boom)

        payload = publish_server_started(tmp_path)

        assert payload is not None
        events = list(JournalReader(tmp_path).iter_events(kinds=["server/restarted"]))
        assert len(events) == 1
