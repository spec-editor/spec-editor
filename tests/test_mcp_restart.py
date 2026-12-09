"""Tests for the in-process half of the graceful-restart protocol
(``src/mcp/restart.py``) — COM-128.

Covered here: the single entry point and its one-way-door semantics, the
drain-then-stop-then-exit sequence (including what happens when a run
refuses to reach a safe point before the timeout), the configurable drain
timeout. The ``server/restarted`` event the next process publishes lives
in tests/test_server_restarted_event.py (COM-129).

Nothing in this file may take the interpreter down: the controller's
``exit_fn``/``sleep``/``clock`` are injected, so "the process exited 87"
is observed as a recorded call rather than as a dead test run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.mcp.restart import (
    CONTROL_LOOP_RELEASE,
    DEFAULT_DRAIN_TIMEOUT_SECONDS,
    ENV_PREVIOUS_EXIT_CODE,
    ENV_SUPERVISED,
    EXIT_OK,
    EXIT_RESTART,
    HANDOFF_PATH,
    RestartConfig,
    RestartController,
    get_restart_controller,
    load_restart_config,
    read_handoff,
    request_restart,
    reset_announced_for_tests,
    set_restart_controller,
    unregister_restart_controller,
)

#: COM-343 leaves exactly one basis for a restart: the control loop's own
#: release. Every request below therefore carries it — the mechanics under
#: test (drain, stop, exit, handoff) are the same whatever the release's
#: revision is, and an execution-loop reason is refused before any of them
#: (see tests/delivery/test_control_loop_restart.py).
RELEASE = f"{CONTROL_LOOP_RELEASE}:rev-abc123def456"


@pytest.fixture(autouse=True)
def _clean_process_state(monkeypatch: pytest.MonkeyPatch):
    reset_announced_for_tests()
    monkeypatch.delenv(ENV_PREVIOUS_EXIT_CODE, raising=False)
    # These tests exercise the drain/stop/exit sequence, which only ever
    # runs under a supervisor (COM-171); the fallback itself is covered by
    # TestUnsupervisedFallback in tests/test_server_supervisor.py.
    monkeypatch.setenv(ENV_SUPERVISED, "1")
    yield
    reset_announced_for_tests()


class _Recorder:
    """Captures the exit code instead of exiting, and lets the test drive
    the clock without sleeping."""

    def __init__(self) -> None:
        self.exited: list[int] = []
        self.slept: list[float] = []
        self.now = 0.0

    def exit(self, code: int) -> None:
        self.exited.append(code)

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now


def _controller(project: Path, rec: _Recorder, **cfg) -> RestartController:
    return RestartController(
        project,
        config=RestartConfig(**cfg) if cfg else RestartConfig(),
        exit_fn=rec.exit,
        sleep=rec.sleep,
        clock=rec.clock,
        poll_interval=0.5,
    )


class TestExitCodeProtocol:
    def test_restart_code_is_87_and_distinct_from_ok(self) -> None:
        assert EXIT_RESTART == 87
        assert EXIT_OK == 0
        assert EXIT_RESTART != EXIT_OK


class TestRequestRestart:
    def test_accepted_request_drains_stops_and_exits_with_restart_code(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        order: list[str] = []
        controller.register_drain("worker", lambda: False)
        controller.register_stop("worker", lambda: order.append("stopped"))

        result = controller.request_restart(
            RELEASE, bundle_hash="abc123", background=False
        )

        assert result["accepted"] is True
        assert result["exit_code"] == EXIT_RESTART
        assert result["reason"] == RELEASE
        assert result["bundle_hash"] == "abc123"
        assert order == ["stopped"]
        assert rec.exited == [EXIT_RESTART]

    def test_waits_for_a_run_in_flight_before_exiting(self, tmp_path: Path) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec, drain_timeout_seconds=60.0)
        stopped_while_busy: list[bool] = []
        polls = {"n": 0}

        def _busy() -> bool:
            polls["n"] += 1
            return polls["n"] < 3  # the run reaches its safe point on poll 3

        controller.register_drain("coding", _busy)
        controller.register_stop("coding", lambda: stopped_while_busy.append(_busy()))

        controller.request_restart(RELEASE, background=False)

        # Two polls found the run busy -> two waits, and the workers were
        # only stopped once nothing was in flight any more.
        assert rec.slept == [0.5, 0.5]
        assert stopped_while_busy == [False]
        assert rec.exited == [EXIT_RESTART]

    def test_run_that_never_drains_does_not_pin_the_process(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec, drain_timeout_seconds=2.0)
        controller.register_drain("stuck", lambda: True)
        stopped: list[str] = []
        controller.register_stop("stuck", lambda: stopped.append("stopped"))

        controller.request_restart(RELEASE, background=False)

        assert sum(rec.slept) >= 2.0  # waited out the whole timeout
        assert stopped == ["stopped"]  # ... and still stopped and left
        assert rec.exited == [EXIT_RESTART]

    def test_drain_hook_that_raises_is_not_busy(self, tmp_path: Path) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)

        def _broken() -> bool:
            raise RuntimeError("probe is broken")

        controller.register_drain("broken", _broken)
        controller.request_restart(RELEASE, background=False)

        assert rec.slept == []
        assert rec.exited == [EXIT_RESTART]

    def test_stop_hook_that_raises_does_not_block_the_exit(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        ran: list[str] = []

        def _broken() -> None:
            raise RuntimeError("stop failed")

        controller.register_stop("broken", _broken)
        controller.register_stop("other", lambda: ran.append("other"))

        controller.request_restart(RELEASE, background=False)

        assert ran == ["other"]
        assert rec.exited == [EXIT_RESTART]

    def test_second_request_while_one_is_in_flight_is_rejected(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        controller.request_restart(RELEASE, bundle_hash="aaa", background=False)

        second = controller.request_restart(RELEASE, bundle_hash="bbb")

        assert second["accepted"] is False
        assert second["already_requested"] is True
        assert second["reason"] == RELEASE
        assert second["bundle_hash"] == "aaa"  # the first request still wins
        assert rec.exited == [EXIT_RESTART]  # not twice

    def test_hooks_are_replaced_by_name_not_stacked(self, tmp_path: Path) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        calls: list[str] = []
        controller.register_stop("workers", lambda: calls.append("first"))
        controller.register_stop("workers", lambda: calls.append("second"))

        controller.request_restart(RELEASE, background=False)

        assert calls == ["second"]

    def test_module_level_entry_point_uses_the_project_controller(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        set_restart_controller(controller)
        try:
            result = request_restart(tmp_path, RELEASE, "abc123")
        finally:
            unregister_restart_controller(tmp_path)

        assert result["accepted"] is True
        assert controller.requested is not None
        assert controller.requested.reason == RELEASE

    def test_registry_returns_one_controller_per_project(self, tmp_path: Path) -> None:
        try:
            assert get_restart_controller(tmp_path) is get_restart_controller(
                str(tmp_path) + "/."
            )
        finally:
            unregister_restart_controller(tmp_path)


class TestHandoff:
    def test_request_writes_the_reason_and_bundle_for_the_next_process(
        self, tmp_path: Path
    ) -> None:
        rec = _Recorder()
        controller = _controller(tmp_path, rec)
        controller.request_restart(
            RELEASE, bundle_hash="abc123", built_at="2026-09-24T10:00:00Z"
        )
        controller._thread.join(timeout=5)  # type: ignore[union-attr]

        data = json.loads((tmp_path / HANDOFF_PATH).read_text(encoding="utf-8"))
        assert data["reason"] == RELEASE
        assert data["bundle_hash"] == "abc123"
        assert data["built_at"] == "2026-09-24T10:00:00Z"
        assert data["pid"] > 0

    def test_reading_the_handoff_consumes_it(self, tmp_path: Path) -> None:
        rec = _Recorder()
        _controller(tmp_path, rec).request_restart(RELEASE, background=False)

        first = read_handoff(tmp_path)
        second = read_handoff(tmp_path)

        assert first is not None and first.reason == RELEASE
        assert second is None  # the NEXT start is not a restart
        assert not (tmp_path / HANDOFF_PATH).exists()

    def test_corrupt_handoff_reads_as_no_handoff(self, tmp_path: Path) -> None:
        path = tmp_path / HANDOFF_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")

        assert read_handoff(tmp_path) is None


class TestConfig:
    def test_default_drain_timeout_is_at_least_a_minute(self) -> None:
        assert DEFAULT_DRAIN_TIMEOUT_SECONDS >= 60
        assert load_restart_config(None).drain_timeout_seconds >= 60

    def test_drain_timeout_is_configurable(self, tmp_path: Path) -> None:
        (tmp_path / "local.yaml").write_text(
            "server:\n  restart:\n    drain_timeout_seconds: 120\n", encoding="utf-8"
        )
        assert load_restart_config(tmp_path).drain_timeout_seconds == 120.0

    @pytest.mark.parametrize(
        "body",
        [
            "server:\n  restart:\n    drain_timeout_seconds: not-a-number\n",
            "server:\n  restart:\n    drain_timeout_seconds: 0\n",
            "server: []\n",
            ": : :\n",
        ],
    )
    def test_unusable_config_falls_back_to_defaults(
        self, tmp_path: Path, body: str
    ) -> None:
        (tmp_path / "local.yaml").write_text(body, encoding="utf-8")
        assert (
            load_restart_config(tmp_path).drain_timeout_seconds
            == DEFAULT_DRAIN_TIMEOUT_SECONDS
        )


def test_drain_exits_even_when_a_stop_hook_stalls(tmp_path, monkeypatch):
    import threading
    import time

    monkeypatch.setattr("src.mcp.restart.STOP_HOOK_TIMEOUT_SECONDS", 0.02)
    release = threading.Event()
    entered = threading.Event()
    exits = []
    controller = RestartController(tmp_path, exit_fn=exits.append)

    def stalled():
        entered.set()
        release.wait(5)

    controller.register_stop("stalled", stalled)
    started = time.monotonic()
    try:
        controller.request_operator_restart(background=False)
        assert entered.is_set()
        assert exits == [EXIT_RESTART]
        assert time.monotonic() - started < 1
    finally:
        release.set()


def test_startup_recovery_holds_background_walkers_until_it_ends(tmp_path):
    """COM-2695: a walker waits while the engine's start-up recovery runs."""
    import threading

    from src.mcp.restart import (
        begin_startup_recovery,
        finish_startup_recovery,
        hold_until_startup_recovery,
    )

    assert hold_until_startup_recovery(tmp_path, timeout=0.01) is True  # no recovery
    begin_startup_recovery(tmp_path)
    assert hold_until_startup_recovery(tmp_path, timeout=0.05) is False  # still running
    released: list[bool] = []
    waiter = threading.Thread(
        target=lambda: released.append(hold_until_startup_recovery(tmp_path, timeout=5))
    )
    waiter.start()
    finish_startup_recovery(tmp_path)
    waiter.join(5)
    assert released == [True]


def test_startup_step_over_budget_is_journaled_once_with_what_it_waited_on(
    tmp_path, monkeypatch
):
    """COM-2694: a step over its budget journals once: step name and the wait."""
    import time

    from src.mcp.restart import startup_step_budget

    events: list[tuple] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event",
        lambda event, level, message, payload=None, **kw: events.append(
            (event, payload)
        ),
    )
    with startup_step_budget(
        tmp_path, "reconcile_claims", 0.05, lambda: "model walk lock held by walker-1"
    ):
        time.sleep(0.3)
    over_budget = [e for e in events if e[0] == "engine/startup-step-over-budget"]
    assert len(over_budget) == 1
    name, payload = over_budget[0]
    assert name == "engine/startup-step-over-budget"
    assert payload["step"] == "reconcile_claims"
    assert payload["waiting_on"] == "model walk lock held by walker-1"

    events.clear()
    with startup_step_budget(tmp_path, "fast_step", 5, lambda: "nothing"):
        pass
    time.sleep(0.1)
    assert [e for e in events if e[0] == "engine/startup-step-over-budget"] == []
