"""The restart-drain coordinator — COM-254, COM-255, COM-256, COM-257.

The regression these tests pin down is SRC-BUG-079: three server
self-restarts in nine minutes, each cutting the same coder run at the 60 s
``server.restart.drain_timeout_seconds`` while the workers kept claiming new
tasks, and no ``run/end`` for any of the killed runs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from data.restart_drain import (
    NO_MODULE_CHANGED,
    RUN_END_KIND,
    SERVER_DRAIN_DONE_KIND,
    SERVER_RESTART_REQUESTED_KIND,
    SERVER_RESTART_SKIPPED_KIND,
    RestartDrainCoordinator,
    changed_modules,
    module_hashes,
    register_drain_coordinator,
)
from data.restart_drain import unregister_drain_coordinator as _unregister
from src.mcp.restart import CONTROL_LOOP_RELEASE, ENV_SUPERVISED, RestartConfig


@pytest.fixture(autouse=True)
def _supervised(monkeypatch: pytest.MonkeyPatch):
    # These tests exercise the actual drain/exit sequence of
    # RestartController.request_restart, which only runs under a
    # supervisor (COM-171); the coordinator's own request_restart is
    # unaffected since it does not exit the process itself.
    monkeypatch.setenv(ENV_SUPERVISED, "1")


#: The cap COM-254 forbids from cutting a run — a run longer than this must
#: still be finished to completion.
OLD_DRAIN_CAP_SECONDS = 60.0

#: A coder run's own maximum (``local.yaml: coding: timeout_seconds``).
CODING_RUN_MAXIMUM_SECONDS = 1800.0

#: The only basis on which the controller restarts the process at all — the
#: control loop's own release (COM-343); a deploy's reason is refused before
#: any drain starts (see tests/delivery/test_control_loop_restart.py). The
#: coordinator itself takes any reason, and the tests that drive it directly
#: keep using the deploy's own.
RELEASE_REASON = f"{CONTROL_LOOP_RELEASE}:rev-abc123def456"


class _Clock:
    """A clock the test drives: ``sleep`` is the only thing that makes time
    pass, and ``on_sleep`` is where a run ends "while" the drain waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []
        self.on_sleep: Any = None

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep(self.now)


class _Recorder:
    """Journal stand-in: every event in order, plus a shared ordering log the
    requeue/slot-release callbacks write into, so "``run/end`` first, slot
    released last" is an assertion and not an assumption."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any], str | None]] = []
        self.order: list[str] = []

    def __call__(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        run_id: str | None = None,
        agent: str | None = None,
    ) -> None:
        self.events.append((kind, dict(payload), run_id))
        self.order.append(kind)

    @property
    def kinds(self) -> list[str]:
        return [kind for kind, _, _ in self.events]

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [payload for k, payload, _ in self.events if k == kind]

    def run_ids(self, kind: str) -> list[str | None]:
        return [run_id for k, _, run_id in self.events if k == kind]


def _fingerprint_with_an_edited_module() -> dict[str, str]:
    """A process-start fingerprint that differs from the code this process is
    running the way a deploy makes it differ: one loaded ``src/`` module's
    file was edited since the fingerprint was taken.

    A made-up module name would not do: a name this process has not loaded
    says nothing about the code on disk and is therefore no reason to restart
    (see :func:`data.restart_drain.changed_modules`).
    """
    baseline = dict(module_hashes())
    edited = next(name for name in sorted(baseline) if name.startswith("src."))
    baseline[edited] = "hash-from-before-the-deploy"
    return baseline


def _coordinator(
    project: Path,
    recorder: _Recorder,
    clock: _Clock,
    *,
    run_maximums: dict[str, float] | None = None,
    baseline_hashes: dict[str, str] | None = None,
    poll_interval: float = 10.0,
) -> RestartDrainCoordinator:
    return RestartDrainCoordinator(
        project,
        run_maximums=run_maximums or {"coding": CODING_RUN_MAXIMUM_SECONDS},
        # A fingerprint that does NOT match this process: "server code
        # changed", so the restart is not skipped (that decision has its own
        # test below).
        baseline_hashes=(
            _fingerprint_with_an_edited_module()
            if baseline_hashes is None
            else baseline_hashes
        ),
        emit=recorder,
        clock=clock,
        sleep=clock.sleep,
        poll_interval=poll_interval,
    )


class TestDrainingState:
    """COM-254: no slot claims anything, and the deadline is the role's run
    maximum — not the 60 s drain cap."""

    def test_drain_finishes_a_run_longer_than_60s_and_claims_nothing(
        self, tmp_path: Path
    ) -> None:
        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(tmp_path, rec, clock)
        run = coordinator.begin_run(
            "PLAN-COM-033::T2", "PLAN-COM-033::T2", "coding", attempt=2, slot=0
        )

        verdict = coordinator.request_restart("deploy_server_code")

        assert verdict.accepted is True
        assert verdict.busy_run_ids == ("PLAN-COM-033::T2",)
        # 1. From the request on, no slot of any role claims a new item.
        assert coordinator.draining is True
        for role in ("coding", "tester", "devops"):
            assert coordinator.claims_allowed(role) is False
        # 2. The deadline is the run maximum of the role, not the 60 s cap.
        assert coordinator.run_maximum_seconds("coding") == CODING_RUN_MAXIMUM_SECONDS
        assert coordinator.drain_deadline() == CODING_RUN_MAXIMUM_SECONDS
        assert coordinator.drain_deadline() > OLD_DRAIN_CAP_SECONDS

        # The run reaches its own end after 90 s — past the old cap, well
        # inside its role's maximum.
        def _finish_at_90(now: float) -> None:
            if now >= 90:
                coordinator.end_run(run.run_id)

        clock.on_sleep = _finish_at_90
        result = coordinator.drain()

        # 3. The exit path is taken only after the last run ended, and the
        # run ended normally rather than being cut.
        assert clock.now >= 90
        assert result.duration_seconds >= 90
        assert result.finished_normally == ("PLAN-COM-033::T2",)
        assert result.cancelled == ()
        assert result.complete is True
        assert rec.of(RUN_END_KIND) == []  # nothing was cancelled
        assert coordinator.active_runs() == ()
        # Still draining after the drain: the process is leaving, so nothing
        # may be claimed in the window before it does.
        assert coordinator.claims_allowed("coding") is False

    def test_exit_with_restart_code_waits_for_a_run_past_the_60s_cap(
        self, tmp_path: Path
    ) -> None:
        """The process exit path itself — not just the coordinator — is taken
        only after the last run ended, and the old 60 s cap does not cut it.
        """
        from src.mcp.restart import EXIT_RESTART, RestartController
        from src.mcp.restart import (
            unregister_restart_controller as _unregister_controller,
        )

        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(tmp_path, rec, clock)
        register_drain_coordinator(coordinator)
        exits: list[tuple[int, float]] = []
        try:
            run = coordinator.begin_run(
                "PLAN-D::T1", "PLAN-D::T1", "coding", attempt=1, slot=0
            )
            clock.on_sleep = lambda now: (
                coordinator.end_run(run.run_id) if now >= 300 else None
            )
            controller = RestartController(
                tmp_path,
                exit_fn=lambda code: exits.append((code, clock.now)),
                # The 60 s cap is configured and must not matter.
                config=RestartConfig(drain_timeout_seconds=OLD_DRAIN_CAP_SECONDS),
            )

            accepted = controller.request_restart(RELEASE_REASON, background=False)

            assert accepted["accepted"] is True
            # The RESTART code is used, and only after the 300 s run ended.
            assert exits == [(EXIT_RESTART, clock.now)]
            assert exits[0][1] >= 300 > OLD_DRAIN_CAP_SECONDS
            assert coordinator.active_runs() == ()
            assert rec.of(RUN_END_KIND) == []  # the run was not cut short
        finally:
            _unregister(tmp_path)
            _unregister_controller(tmp_path)


class TestRequestCoalescing:
    """COM-255.1: one pending restart, one drain, one exit."""

    def test_restart_coalesce_of_three_requests_during_one_drain(
        self, tmp_path: Path
    ) -> None:
        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(tmp_path, rec, clock)
        coordinator.begin_run("PLAN-A::T1", "PLAN-A::T1", "coding", attempt=1, slot=0)

        first = coordinator.request_restart("deploy PLAN-COM-128")
        during_drain = [
            coordinator.request_restart("deploy PLAN-COM-070"),
            coordinator.request_restart("deploy PLAN-MOD-017"),
            coordinator.request_restart("deploy PLAN-COM-033"),
        ]

        assert first.accepted is True
        assert all(v.coalesced is True for v in during_drain)
        assert all(v.accepted is False for v in during_drain)
        pending = coordinator.pending
        assert pending is not None
        # Exactly one pending restart — the first one's reason survives.
        assert pending.reason == "deploy PLAN-COM-128"
        assert pending.coalesced_requests == 4
        assert rec.kinds.count(SERVER_RESTART_REQUESTED_KIND) == 1

        clock.on_sleep = lambda now: coordinator.end_run("PLAN-A::T1")
        result = coordinator.drain()

        # One drain, one outcome event — not one per request.
        assert rec.kinds.count(SERVER_DRAIN_DONE_KIND) == 1
        assert result.coalesced_requests == 4
        assert result.cancelled == ()
        assert coordinator.pending is pending


class TestSkipWhenNothingChanged:
    """COM-255.2/3: the module fingerprint decides, not the UI bundle."""

    def test_restart_skip_unchanged_modules_and_stops_no_worker(
        self, tmp_path: Path
    ) -> None:
        clock = _Clock()
        rec = _Recorder()
        # The baseline IS this process's current fingerprint: nothing under
        # src/ or plugins/*/src/ changed since it was captured.
        baseline = module_hashes()
        assert baseline, "the test process must have imported server modules"
        coordinator = _coordinator(tmp_path, rec, clock, baseline_hashes=dict(baseline))
        coordinator.begin_run("PLAN-B::T1", "PLAN-B::T1", "coding", attempt=1, slot=0)

        # A freshly built UI bundle is no reason to restart this process.
        verdict = coordinator.request_restart(
            "deploy_server_code", bundle_hash="a-brand-new-ui-bundle"
        )

        assert verdict.skipped is True
        assert verdict.accepted is False
        assert verdict.skip_reason == NO_MODULE_CHANGED
        # The skip is journalled with its reason ...
        skipped = rec.of(SERVER_RESTART_SKIPPED_KIND)
        assert len(skipped) == 1
        assert skipped[0]["skip_reason"] == NO_MODULE_CHANGED
        assert skipped[0]["reason"] == "deploy_server_code"
        # ... and stops nothing: no drain, no pending restart, and the slots
        # keep claiming.
        assert SERVER_RESTART_REQUESTED_KIND not in rec.kinds
        assert coordinator.pending is None
        assert coordinator.draining is False
        assert coordinator.claims_allowed("coding") is True
        assert coordinator.active_runs()[0].task_id == "PLAN-B::T1"

    def test_restart_skip_unchanged_modules_despite_later_lazy_imports(
        self, tmp_path: Path
    ) -> None:
        """A module imported *after* the fingerprint was taken is not changed
        code.

        This server imports most of its modules lazily (local imports all
        over ``src/`` and the plugins), so by the time a restart is requested
        ``sys.modules`` holds modules the baseline never saw. Counting those
        as changes made the fingerprint always differ and the skip
        unreachable — three restarts in nine minutes with the same build
        (SRC-BUG-079).
        """
        clock = _Clock()
        rec = _Recorder()
        baseline = dict(module_hashes())
        lazily_imported = [n for n in sorted(baseline) if n.startswith("src.")][:5]
        assert lazily_imported, "the test process must have imported server modules"
        for name in lazily_imported:  # "not yet imported when the process came up"
            del baseline[name]

        # The files themselves are untouched, so nothing changed ...
        assert changed_modules(baseline, module_hashes()) == ()
        coordinator = _coordinator(tmp_path, rec, clock, baseline_hashes=baseline)

        verdict = coordinator.request_restart("deploy_server_code")

        # ... and the restart is skipped rather than stopping the workers.
        assert verdict.skipped is True
        assert verdict.skip_reason == NO_MODULE_CHANGED
        skipped = rec.of(SERVER_RESTART_SKIPPED_KIND)
        assert skipped[0]["skip_reason"] == NO_MODULE_CHANGED
        assert coordinator.draining is False
        assert coordinator.claims_allowed("coding") is True

    def test_changed_module_file_hash_is_what_accepts_a_restart(
        self, tmp_path: Path
    ) -> None:
        clock = _Clock()
        rec = _Recorder()
        baseline = dict(module_hashes())
        edited = next(name for name in sorted(baseline) if name.startswith("src."))
        baseline[edited] = "the-hash-before-the-edit"
        coordinator = _coordinator(tmp_path, rec, clock, baseline_hashes=baseline)

        verdict = coordinator.request_restart("deploy_server_code")

        assert verdict.accepted is True
        assert edited in verdict.changed_modules
        assert changed_modules(baseline, module_hashes()) == verdict.changed_modules

    def test_restart_skip_unchanged_no_loop(self, tmp_path: Path) -> None:
        """COM-255 AC-3: a whole burst of requests against unchanged code
        costs zero real exits — not "eventually skips", zero every time, so a
        deploy that keeps re-asking never turns into a restart loop."""
        clock = _Clock()
        rec = _Recorder()
        baseline = module_hashes()
        assert baseline, "the test process must have imported server modules"
        coordinator = _coordinator(tmp_path, rec, clock, baseline_hashes=dict(baseline))
        coordinator.begin_run("PLAN-N::T1", "PLAN-N::T1", "coding", attempt=1, slot=0)

        exits: list[str] = []
        for i in range(10):
            verdict = coordinator.request_restart(f"deploy_server_code_{i}")
            assert verdict.skipped is True
            if verdict.accepted:
                exits.append(verdict.reason)

        assert exits == []
        assert coordinator.draining is False
        assert coordinator.claims_allowed("coding") is True
        assert SERVER_RESTART_REQUESTED_KIND not in rec.kinds
        assert rec.kinds.count(SERVER_RESTART_SKIPPED_KIND) == 10

    @pytest.mark.parametrize(
        "edited_module", ["src._drain_probe", "drain_probe_plugin"]
    )
    def test_restart_skip_unchanged_no_loop_with_real_module_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edited_module: str
    ) -> None:
        """Fifteen identical deploys and lazy imports do not start a drain;
        editing either a loaded core or plugin file does.
        """
        files = {
            "src._drain_probe": tmp_path / "src/probe.py",
            "drain_probe_plugin": tmp_path / "plugins/probe/src/probe.py",
        }
        for name, path in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("VALUE = 1\n")
            monkeypatch.setitem(sys.modules, name, SimpleNamespace(__file__=str(path)))
        baseline = module_hashes()
        assert set(files) <= baseline.keys()
        clock, rec = _Clock(), _Recorder()
        coordinator = _coordinator(tmp_path, rec, clock, baseline_hashes=baseline)
        run = coordinator.begin_run("active", "task", "coding")

        lazy_file = tmp_path / "plugins/probe/src/lazy.py"
        lazy_file.write_text("VALUE = 2\n")
        monkeypatch.setitem(
            sys.modules, "drain_probe_lazy", SimpleNamespace(__file__=str(lazy_file))
        )
        ui = tmp_path / "packages/frontend/out/index.html"
        ui.parent.mkdir(parents=True)
        for deploy in range(15):
            ui.write_text(f"build {deploy}\n")
            verdict = coordinator.request_restart(
                f"deploy {deploy}", bundle_hash=f"ui-{deploy}"
            )
            assert verdict.skipped and not verdict.accepted and not verdict.coalesced
            assert coordinator.pending is None
            assert coordinator.active_runs() == (run,)
            assert coordinator.claims_allowed("delivery-coordinator")

        assert clock.slept == []
        assert rec.kinds == [SERVER_RESTART_SKIPPED_KIND] * 15
        assert all(
            p["skip_reason"] == NO_MODULE_CHANGED
            for p in rec.of(SERVER_RESTART_SKIPPED_KIND)
        )

        # A positive control ensures an empty/broken fingerprint cannot
        # make this test pass by skipping every request unconditionally.
        files[edited_module].write_text("VALUE = 3\n")
        verdict = coordinator.request_restart("changed server code")
        assert verdict.accepted
        assert verdict.changed_modules == (edited_module,)
        assert not coordinator.claims_allowed("delivery-coordinator")


class TestCutRunIsClosedAndRequeued:
    """COM-256 + COM-257: a run the drain could not wait out."""

    def test_server_restart_cancel_run_writes_run_end_and_requeue_same_attempt(
        self, tmp_path: Path
    ) -> None:
        clock = _Clock()
        rec = _Recorder()
        # A role whose run maximum runs out during the drain.
        coordinator = _coordinator(
            tmp_path, rec, clock, run_maximums={"coding": OLD_DRAIN_CAP_SECONDS}
        )
        requeued: list[tuple[str, int]] = []
        coordinator.begin_run(
            "PLAN-COM-033::T2",
            "PLAN-COM-033::T2",
            "coding",
            attempt=3,
            slot=1,
            requeue=lambda run: (
                requeued.append((run.task_id, run.attempt)),
                rec.order.append("requeue"),
            ),
            release_slot=lambda run: rec.order.append("release_slot"),
        )

        coordinator.request_restart("deploy_server_code")
        result = coordinator.drain()

        # 1. The unfinished run gets a run/end of its own.
        ends = rec.of(RUN_END_KIND)
        assert len(ends) == 1
        assert ends[0]["status"] == "cancelled"
        assert ends[0]["reason"] == "server_restart"
        assert ends[0]["task_id"] == "PLAN-COM-033::T2"
        assert rec.run_ids(RUN_END_KIND) == ["PLAN-COM-033::T2"]
        assert result.cancelled == ("PLAN-COM-033::T2",)
        assert result.finished_normally == ()
        assert result.complete is False
        # 2. The task goes back to the queue under the SAME attempt.
        assert requeued == [("PLAN-COM-033::T2", 3)]
        assert result.requeued == (
            {"task_id": "PLAN-COM-033::T2", "role": "coding", "attempt": 3},
        )
        # 3. run/end first, slot released last.
        assert rec.order.index(RUN_END_KIND) < rec.order.index("requeue")
        assert rec.order.index("requeue") < rec.order.index("release_slot")
        # The run is not "forever active" any more.
        assert coordinator.active_runs() == ()

    def test_cancelled_run_requeue_same_attempt(self, tmp_path: Path) -> None:
        """COM-256 AC-3: every cut run has its own run/end cancelled with
        reason=server_restart, and its task is visible as undelivered under
        the *same* attempt number."""
        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(
            tmp_path, rec, clock, run_maximums={"coding": OLD_DRAIN_CAP_SECONDS}
        )
        requeued: list[tuple[str, int]] = []
        coordinator.begin_run(
            "PLAN-R::T5",
            "PLAN-R::T5",
            "coding",
            attempt=4,
            slot=2,
            requeue=lambda run: requeued.append((run.task_id, run.attempt)),
            release_slot=lambda run: None,
        )

        coordinator.request_restart("deploy_server_code")
        coordinator.drain()

        ends = rec.of(RUN_END_KIND)
        assert len(ends) == 1
        assert ends[0]["status"] == "cancelled"
        assert ends[0]["reason"] == "server_restart"
        assert ends[0]["attempt"] == 4
        assert requeued == [("PLAN-R::T5", 4)]

    def test_both_drain_events_reach_the_timeline(self, tmp_path: Path) -> None:
        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(
            tmp_path, rec, clock, run_maximums={"coding": OLD_DRAIN_CAP_SECONDS}
        )
        coordinator.begin_run("PLAN-C::T1", "PLAN-C::T1", "coding", attempt=1, slot=0)
        coordinator.begin_run("PLAN-C::T2", "PLAN-C::T2", "coding", attempt=1, slot=1)

        coordinator.request_restart("deploy_server_code")
        # One run reaches its end in time, the other is cut by its maximum.
        clock.on_sleep = lambda now: coordinator.end_run("PLAN-C::T1")
        coordinator.drain()

        requested = rec.of(SERVER_RESTART_REQUESTED_KIND)
        assert len(requested) == 1
        assert requested[0]["reason"] == "deploy_server_code"
        assert requested[0]["busy_run_ids"] == ["PLAN-C::T1", "PLAN-C::T2"]

        done = rec.of(SERVER_DRAIN_DONE_KIND)
        assert len(done) == 1
        assert done[0]["finished_normally"] == ["PLAN-C::T1"]
        assert done[0]["cancelled"] == ["PLAN-C::T2"]
        assert done[0]["requeued"] == [
            {"task_id": "PLAN-C::T2", "role": "coding", "attempt": 1}
        ]
        # Both events, in this order, on the timeline.
        assert rec.kinds.index(SERVER_RESTART_REQUESTED_KIND) < rec.kinds.index(
            SERVER_DRAIN_DONE_KIND
        )

    def test_drain_done_reports_the_runs_of_this_drain_only(
        self, tmp_path: Path
    ) -> None:
        """COM-257.2: the outcome is *this* drain's outcome.

        A long-lived server finishes hundreds of runs before anybody asks it
        to restart; listing them all as "finished normally" would make the
        event useless for tying a lost run to a specific restart.
        """
        clock = _Clock()
        rec = _Recorder()
        coordinator = _coordinator(tmp_path, rec, clock)
        for i in range(3):  # runs long over by the time the restart arrives
            coordinator.begin_run(f"OLD::T{i}", f"OLD::T{i}", "coding", attempt=1)
            coordinator.end_run(f"OLD::T{i}")
        coordinator.begin_run("NOW::T1", "NOW::T1", "coding", attempt=1, slot=0)

        coordinator.request_restart("deploy_server_code")
        clock.on_sleep = lambda now: coordinator.end_run("NOW::T1")
        result = coordinator.drain()

        assert result.finished_normally == ("NOW::T1",)
        assert result.cancelled == ()
        assert rec.of(SERVER_DRAIN_DONE_KIND)[0]["finished_normally"] == ["NOW::T1"]

    def test_server_restart_puts_run_end_and_both_drain_events_in_the_journal(
        self, tmp_path: Path, bound_project: Path
    ) -> None:
        """The same sequence through the real journal — no recorder: a coder
        slot is busy, the restart is requested through the controller the
        server uses, and the timeline the owner reads afterwards carries
        ``server/restart_requested``, the cut run's ``run/end`` and
        ``server/drain_done``.
        """
        from src.journal.reader import JournalReader
        from src.mcp.restart import EXIT_RESTART, RestartController
        from src.mcp.restart import (
            unregister_restart_controller as _unregister_controller,
        )

        clock = _Clock()
        coordinator = RestartDrainCoordinator(
            tmp_path,
            # A maximum that runs out during the drain, so the run is cut and
            # the drain reports one of each outcome.
            run_maximums={"coding": OLD_DRAIN_CAP_SECONDS},
            baseline_hashes=_fingerprint_with_an_edited_module(),
            # No ``emit``: the project journal, which is the timeline.
            clock=clock,
            sleep=clock.sleep,
            poll_interval=10.0,
        )
        register_drain_coordinator(coordinator)
        exits: list[int] = []
        try:
            coordinator.begin_run(
                "PLAN-J::T1", "PLAN-J::T1", "coding", attempt=2, slot=0
            )
            coordinator.begin_run(
                "PLAN-J::T2", "PLAN-J::T2", "coding", attempt=1, slot=1
            )
            clock.on_sleep = lambda now: coordinator.end_run("PLAN-J::T2")
            controller = RestartController(
                tmp_path,
                exit_fn=exits.append,
                config=RestartConfig(drain_timeout_seconds=OLD_DRAIN_CAP_SECONDS),
            )

            controller.request_restart(RELEASE_REASON, background=False)
        finally:
            _unregister(tmp_path)
            _unregister_controller(tmp_path)

        assert exits == [EXIT_RESTART]
        events = list(JournalReader(tmp_path).iter_events())
        by_kind = {event.kind: event for event in events}
        requested = by_kind[SERVER_RESTART_REQUESTED_KIND]
        assert requested.payload["reason"] == RELEASE_REASON
        assert requested.payload["busy_run_ids"] == ["PLAN-J::T1", "PLAN-J::T2"]

        cut = by_kind[RUN_END_KIND]
        assert cut.run_id == "PLAN-J::T1"
        assert cut.payload["status"] == "cancelled"
        assert cut.payload["reason"] == "server_restart"
        assert cut.payload["attempt"] == 2

        done = by_kind[SERVER_DRAIN_DONE_KIND].payload
        assert done["finished_normally"] == ["PLAN-J::T2"]
        assert done["cancelled"] == ["PLAN-J::T1"]
        # The order the owner reads them in: request, the run it cost, outcome.
        kinds = [event.kind for event in events]
        assert kinds.index(SERVER_RESTART_REQUESTED_KIND) < kinds.index(RUN_END_KIND)
        assert kinds.index(RUN_END_KIND) < kinds.index(SERVER_DRAIN_DONE_KIND)


@pytest.mark.parametrize("outcome", ["completed", "maximum", "dead", "idle"])
def test_drain_foreign_run_not_waited(tmp_path, outcome):
    """The real exit path ignores foreign/dead runs, even with long polling."""
    from src.mcp.restart import EXIT_RESTART, RestartController

    clock, rec = _Clock(), _Recorder()
    c = RestartDrainCoordinator(
        tmp_path,
        baseline_hashes={},
        emit=rec,
        clock=clock,
        sleep=clock.sleep,
        run_maximums={"coding": 300, "devops": 9000},
        poll_interval=600,
    )
    c.begin_run("foreign", "foreign-task", "devops", owner_pid=-1)
    c.begin_run("ended", "ended-task", "devops", alive=lambda run: False)
    if outcome != "idle":
        c.begin_run(
            "own",
            "own-task",
            "coding",
            alive=lambda run: outcome != "dead" or clock.now < 120,
        )
    if outcome == "completed":
        clock.on_sleep = lambda now: c.end_run("own") if now >= 120 else None
    register_drain_coordinator(c)
    exits = []
    try:
        controller = RestartController(
            tmp_path,
            exit_fn=lambda code: exits.append((code, clock.now)),
            config=RestartConfig(drain_timeout_seconds=1),
        )
        assert controller.request_restart(RELEASE_REASON, background=False)["accepted"]
    finally:
        _unregister(tmp_path)
    ended_at = {"completed": 120, "maximum": 300, "dead": 120, "idle": 0}[outcome]
    assert exits[0][0] == EXIT_RESTART
    assert ended_at <= exits[0][1] <= ended_at + 60
    requested = rec.of(SERVER_RESTART_REQUESTED_KIND)[0]
    assert requested["busy_run_ids"] == ([] if outcome == "idle" else ["own"])
    done = rec.of(SERVER_DRAIN_DONE_KIND)[0]
    assert set(done["dropped"]) == {"foreign", "ended"} | (
        {"own"} if outcome == "dead" else set()
    )
    assert done["cancelled"] == (["own"] if outcome == "maximum" else [])
    assert done["finished_normally"] == (["own"] if outcome == "completed" else [])
    assert c.active_runs() == ()
    if outcome == "idle":
        assert clock.slept == []


@pytest.mark.parametrize("last_outcome", ["completed", "maximum"])
def test_drain_foreign_run_not_waited_after_last_of_multiple_own_runs(
    tmp_path: Path, bound_project: Path, last_outcome: str
) -> None:
    """A dead long-running role cannot hold the exit after the last live role."""
    from src.journal.reader import JournalReader
    from src.mcp.restart import (
        EXIT_RESTART,
        RestartController,
        unregister_restart_controller,
    )

    clock = _Clock()
    coordinator = RestartDrainCoordinator(
        tmp_path,
        baseline_hashes={},
        run_maximums={"coding": 600, "tester": 300, "devops": 9000},
        clock=clock,
        sleep=clock.sleep,
        poll_interval=600,
    )
    effects = []
    for run_id, options in (
        ("foreign", {"owner_pid": -1}),
        ("dead-during-drain", {"alive": lambda run: clock.now < 120}),
    ):
        coordinator.begin_run(
            run_id,
            run_id,
            "devops",
            **options,
            requeue=lambda run: effects.append(run.run_id),
            release_slot=lambda run: effects.append(run.run_id),
        )
    coordinator.begin_run("first", "first", "coding")
    coordinator.begin_run(
        "last",
        "last",
        "tester",
        attempt=3,
        requeue=lambda run: effects.append((run.task_id, run.attempt)),
    )
    clock.now = 20

    def finish_runs(now: float) -> None:
        if now >= 90:
            coordinator.end_run("first")
        if last_outcome == "completed" and now >= 151:
            coordinator.end_run("last")

    clock.on_sleep = finish_runs
    register_drain_coordinator(coordinator)
    exits = []
    try:
        controller = RestartController(
            tmp_path,
            exit_fn=lambda code: exits.append((code, clock.now)),
            config=RestartConfig(drain_timeout_seconds=1),
        )
        assert controller.request_restart(RELEASE_REASON, background=False)["accepted"]
    finally:
        _unregister(tmp_path)
        unregister_restart_controller(tmp_path)

    ended_at = 151 if last_outcome == "completed" else 300
    assert len(exits) == 1
    assert exits[0][0] == EXIT_RESTART
    assert ended_at <= exits[0][1] <= ended_at + 60
    events = list(JournalReader(tmp_path).iter_events())
    (requested,) = [
        e.payload for e in events if e.kind == SERVER_RESTART_REQUESTED_KIND
    ]
    (done,) = [e.payload for e in events if e.kind == SERVER_DRAIN_DONE_KIND]
    assert requested["busy_run_ids"] == ["dead-during-drain", "first", "last"]
    assert requested["drain_deadline_seconds"] == 8980
    assert set(done["dropped"]) == {"foreign", "dead-during-drain"}
    assert done["finished_normally"] == (
        ["first", "last"] if last_outcome == "completed" else ["first"]
    )
    assert done["cancelled"] == ([] if last_outcome == "completed" else ["last"])
    assert done["duration_seconds"] == exits[0][1] - 20
    assert done["coordinator_claims"] == 0
    assert effects == ([] if last_outcome == "completed" else [("last", 3)])
    assert events[-1].kind == SERVER_DRAIN_DONE_KIND
    assert coordinator.active_runs() == ()


@pytest.mark.parametrize(
    "role",
    [
        "coding",
        "tester",
        "testing",
        "devops",
        "delivery-coordinator",
        "analysis-coordinator",
    ],
)
def test_drain_no_coordinator_claim(tmp_path, role):
    clock, rec = _Clock(), _Recorder()
    c = _coordinator(tmp_path, rec, clock)
    assert c.claims_allowed(role)
    c.request_restart("x", skip_unchanged=False)
    assert not c.claims_allowed(role)
    c.drain()
    assert not c.claims_allowed(role)
    assert rec.of(SERVER_DRAIN_DONE_KIND)[0]["coordinator_claims"] == 0


def test_drain_done_drain_kpi(tmp_path):
    clock, rec = _Clock(), _Recorder()
    c = _coordinator(tmp_path, rec, clock, run_maximums={"coding": 120})
    clock.now = 100
    c.begin_run("completed", "T1", "coding")
    c.begin_run("cancelled", "T2", "coding", attempt=3)
    c.request_restart("x", skip_unchanged=False)
    clock.now += 30  # shutdown scheduling is part of the drain duration
    c.note_coordinator_claim()
    clock.on_sleep = lambda now: c.end_run("completed")
    result = c.drain()
    assert result.duration_seconds == 120
    (done,) = rec.of(SERVER_DRAIN_DONE_KIND)
    assert done["drain_minutes"] == 2
    assert done["coordinator_claims"] == 1
    assert done["runs"] == {"completed": ["completed"], "cancelled": ["cancelled"]}
    assert done["requeued"] == [{"task_id": "T2", "role": "coding", "attempt": 3}]


@pytest.mark.parametrize("outcome", ["completed", "maximum", "dead", "idle"])
def test_drain_done_drain_kpi_persisted_before_exit(
    tmp_path: Path, bound_project: Path, outcome: str
) -> None:
    """COM-254/257: the real exit sees the journal's final ownership and KPI
    summary, including an idle drain and a process that dies during the wait.
    """
    from src.journal.reader import JournalReader
    from src.mcp.restart import EXIT_RESTART, RestartController

    clock = _Clock()
    clock.now = 70
    coordinator = RestartDrainCoordinator(
        tmp_path,
        baseline_hashes={},
        run_maximums={"coding": 120, "devops": 9000},
        clock=clock,
        sleep=clock.sleep,
        poll_interval=600,
    )
    effects = []
    coordinator.begin_run(
        "foreign",
        "foreign-task",
        "devops",
        owner_pid=-1,
        requeue=lambda run: effects.append("foreign requeued"),
        release_slot=lambda run: effects.append("foreign released"),
    )
    if outcome != "idle":
        coordinator.begin_run(
            "own",
            "own-task",
            "coding",
            attempt=3,
            alive=lambda run: outcome != "dead" or clock.now < 160,
            requeue=lambda run: effects.append("own requeued"),
            release_slot=lambda run: effects.append("own released"),
        )
    coordinator.note_coordinator_claim()  # outside a drain, not part of its KPI
    clock.now = 100
    if outcome == "completed":
        clock.on_sleep = lambda now: coordinator.end_run("own") if now >= 160 else None
    register_drain_coordinator(coordinator)
    exits = []

    def exit_after_journal(code: int) -> None:
        events = list(JournalReader(tmp_path).iter_events())
        # Read while still on the exit path: writing this after exit would
        # leave the next process and timeline without the drain outcome.
        assert events[-1].kind == SERVER_DRAIN_DONE_KIND
        exits.append((code, clock.now, events))

    try:
        controller = RestartController(
            tmp_path,
            exit_fn=exit_after_journal,
            config=RestartConfig(drain_timeout_seconds=1),
        )
        assert controller.request_restart(RELEASE_REASON, background=False)["accepted"]
    finally:
        _unregister(tmp_path)

    ((code, exited_at, events),) = exits
    ended_at = {"completed": 160, "maximum": 190, "dead": 160, "idle": 100}[outcome]
    assert code == EXIT_RESTART
    assert ended_at <= exited_at <= ended_at + 60
    (requested,) = [
        e.payload for e in events if e.kind == SERVER_RESTART_REQUESTED_KIND
    ]
    (done,) = [e.payload for e in events if e.kind == SERVER_DRAIN_DONE_KIND]
    assert requested["busy_run_ids"] == ([] if outcome == "idle" else ["own"])
    assert requested["drain_deadline_seconds"] == (None if outcome == "idle" else 90)
    assert done["reason"] == RELEASE_REASON
    assert done["duration_seconds"] == exited_at - 100
    assert done["drain_minutes"] == pytest.approx((exited_at - 100) / 60)
    assert done["drain_minutes"] <= 2
    assert done["coordinator_claims"] == 0
    assert done["finished_normally"] == (["own"] if outcome == "completed" else [])
    assert done["cancelled"] == (["own"] if outcome == "maximum" else [])
    assert set(done["dropped"]) == {"foreign"} | (
        {"own"} if outcome == "dead" else set()
    )
    assert done["runs"] == {
        "completed": done["finished_normally"],
        "cancelled": done["cancelled"],
    }
    assert done["requeued"] == (
        [{"task_id": "own-task", "role": "coding", "attempt": 3}]
        if outcome == "maximum"
        else []
    )
    assert effects == (["own requeued", "own released"] if outcome == "maximum" else [])
    assert [e.run_id for e in events if e.kind == RUN_END_KIND] == done["cancelled"]
    assert coordinator.active_runs() == ()
    if outcome == "idle":
        assert clock.slept == []
