"""One signature on N tasks inside M minutes — the environment incident.

The qualification of COM-336, asked of the state :mod:`data.role_pause`
writes, with the clock passed in: the window and the threshold decide
whether there is an incident at all, one signature gets one incident and one
escalation however many tasks it goes on to fail, the attempts of the tasks
it holds are not spent, and the confirmed repair both resumes the handing out
of tasks and hands the held tasks back for an automatic retry.


"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from data.role_pause import (
    EnvironmentIncidentConfig,
    EnvironmentIncidentStore,
    attempt_chargeable,
    claim_environment_escalation,
    claims_allowed,
    environment_incident_for_task,
    load_environment_incident_config,
    open_environment_incidents,
    paused_environment_incident,
    record_signature_failure,
    resolve_environment_incident,
)
from src.tracing import implements_module

implements_module("COM-336")


NOW = datetime(2026, 9, 27, 11, 0, tzinfo=UTC)
SIGNATURE = "sig-0123456789abcdef"
OTHER_SIGNATURE = "sig-fedcba9876543210"

#: N = 3 tasks inside M = 5 minutes — small enough to write out task by task.
CONFIG = EnvironmentIncidentConfig(min_tasks=3, window_minutes=5)


def _burst(
    project: Path,
    *,
    signature: str = SIGNATURE,
    tasks: tuple[str, ...] = ("T-1", "T-2", "T-3"),
    step: timedelta = timedelta(minutes=1),
    start: datetime = NOW,
):
    """One task after another failing with ``signature``, ``step`` apart."""
    updates = []
    for index, task_id in enumerate(tasks):
        updates.append(
            record_signature_failure(
                signature,
                task_id,
                project_path=project,
                config=CONFIG,
                now=start + step * index,
            )
        )
    return updates


def test_environment_incident_same_signature_below_threshold_leaves_no_pause(
    tmp_path: Path,
) -> None:
    """N - 1 tasks are still N - 1 failed tasks: nothing is paused."""
    updates = _burst(tmp_path, tasks=("T-1", "T-2"))

    assert [update.incident for update in updates] == [None, None]
    assert updates[-1].tasks_in_window == 2
    assert open_environment_incidents(tmp_path) == ()
    assert paused_environment_incident(tmp_path) is None
    assert claims_allowed(tmp_path, "coding", NOW) is True
    # No incident, so the failures are the tasks' own and cost an attempt.
    assert attempt_chargeable("T-1", tmp_path) is True


def test_environment_incident_same_signature_outside_window_leaves_no_pause(
    tmp_path: Path,
) -> None:
    """N tasks spread wider than M minutes never meet in one window."""
    updates = _burst(tmp_path, step=timedelta(minutes=4))

    assert [update.incident for update in updates] == [None, None, None]
    # By the third sighting the first one is 8 minutes old and has fallen out
    # of the 5-minute window, so two tasks meet there — one short of N.
    assert updates[-1].tasks_in_window == 2
    assert open_environment_incidents(tmp_path) == ()
    assert claims_allowed(tmp_path, "coding", NOW) is True


def test_environment_incident_same_signature_threshold_in_window_pauses_delivery(
    tmp_path: Path,
) -> None:
    """N tasks inside M minutes: one incident, and the handing out pauses."""
    updates = _burst(tmp_path)

    assert [update.created for update in updates] == [False, False, True]
    incident = updates[-1].incident
    assert incident is not None
    assert incident.signature == SIGNATURE
    assert incident.task_ids == ("T-1", "T-2", "T-3")
    assert incident.first_seen == NOW
    assert incident.last_seen == NOW + timedelta(minutes=2)
    assert incident.open is True

    # The pause is on every role's claims, not on the failed tasks alone.
    assert paused_environment_incident(tmp_path) == incident
    for role in ("coding", "tester", "devops"):
        assert claims_allowed(tmp_path, role, NOW) is False


def test_environment_incident_same_signature_one_incident_and_one_escalation_pause(
    tmp_path: Path,
) -> None:
    """However many tasks the breakage fails, there is one of each."""
    _burst(tmp_path)
    # Two more tasks hit the same breakage while it stands.
    later = record_signature_failure(
        SIGNATURE,
        "T-4",
        project_path=tmp_path,
        config=CONFIG,
        now=NOW + timedelta(minutes=3),
    )
    last = record_signature_failure(
        SIGNATURE,
        "T-5",
        project_path=tmp_path,
        config=CONFIG,
        now=NOW + timedelta(minutes=9),
    )

    assert later.created is False
    assert last.created is False
    incidents = open_environment_incidents(tmp_path)
    assert len(incidents) == 1
    incident = incidents[0]
    assert incident.task_ids == ("T-1", "T-2", "T-3", "T-4", "T-5")
    # The window moved with the last appearance; the first one is kept.
    assert incident.first_seen == NOW
    assert incident.last_seen == NOW + timedelta(minutes=9)

    first = claim_environment_escalation(
        SIGNATURE, project_path=tmp_path, now=NOW + timedelta(minutes=2)
    )
    assert first is not None and first.granted is True
    assert incident.signature in first.escalation_text
    assert "T-5" in first.escalation_text

    for _ in range(3):
        again = claim_environment_escalation(SIGNATURE, project_path=tmp_path)
        assert again is not None
        assert again.granted is False
        assert again.escalation_text == ""
    assert again.incident.escalated_at == NOW + timedelta(minutes=2)


def test_environment_incident_same_signature_pause_spends_no_attempt(
    tmp_path: Path,
) -> None:
    """The environment failed, not the task: no attempt of it is spent."""
    _burst(tmp_path)

    for task_id in ("T-1", "T-2", "T-3"):
        assert environment_incident_for_task(task_id, tmp_path) is not None
        assert attempt_chargeable(task_id, tmp_path) is False
    # A task the breakage never touched is unaffected by it.
    assert attempt_chargeable("T-9", tmp_path) is True


def test_environment_incident_same_signature_resume_retries_held_tasks(
    tmp_path: Path,
) -> None:
    """The confirmed repair resumes the handing out and retries the tasks."""
    _burst(tmp_path)
    claim_environment_escalation(SIGNATURE, project_path=tmp_path, now=NOW)

    resolution = resolve_environment_incident(
        SIGNATURE,
        project_path=tmp_path,
        confirmed_by="owner",
        now=NOW + timedelta(minutes=30),
    )

    assert resolution.resumed is True
    assert resolution.requeue_task_ids == ("T-1", "T-2", "T-3")
    assert resolution.incident is not None
    assert resolution.incident.open is False
    assert resolution.incident.resolved_by == "owner"

    assert open_environment_incidents(tmp_path) == ()
    assert paused_environment_incident(tmp_path) is None
    assert claims_allowed(tmp_path, "coding", NOW + timedelta(minutes=30)) is True
    # The tasks are no longer held, so their next failure is their own again.
    assert attempt_chargeable("T-1", tmp_path) is True

    # A repair confirmed twice retries nothing twice and escalates nothing.
    again = resolve_environment_incident(SIGNATURE, project_path=tmp_path)
    assert again.resumed is False
    assert again.requeue_task_ids == ()
    assert claim_environment_escalation(SIGNATURE, project_path=tmp_path) is None


def test_environment_incident_same_signature_resume_reopens_on_a_fresh_burst(
    tmp_path: Path,
) -> None:
    """After the repair the next burst needs N fresh tasks of its own."""
    _burst(tmp_path)
    resolve_environment_incident(
        SIGNATURE, project_path=tmp_path, now=NOW + timedelta(minutes=30)
    )

    reopened = _burst(
        tmp_path, tasks=("T-7", "T-8", "T-9"), start=NOW + timedelta(hours=1)
    )
    assert [update.created for update in reopened] == [False, False, True]
    incident = reopened[-1].incident
    assert incident is not None
    assert incident.task_ids == ("T-7", "T-8", "T-9")
    assert incident.escalated_at is None
    assert claims_allowed(tmp_path, "coding", NOW + timedelta(hours=1)) is False


def test_environment_incident_same_signature_pause_is_per_signature(
    tmp_path: Path,
) -> None:
    """Different signatures never add up to one incident."""
    for index, task_id in enumerate(("T-1", "T-2")):
        record_signature_failure(
            SIGNATURE,
            task_id,
            project_path=tmp_path,
            config=CONFIG,
            now=NOW + timedelta(minutes=index),
        )
    update = record_signature_failure(
        OTHER_SIGNATURE,
        "T-3",
        project_path=tmp_path,
        config=CONFIG,
        now=NOW + timedelta(minutes=2),
    )

    assert update.incident is None
    assert open_environment_incidents(tmp_path) == ()


def test_environment_incident_same_signature_pause_survives_a_restart(
    tmp_path: Path,
) -> None:
    """The state is on disk, so a new process sees the same one incident."""
    _burst(tmp_path)

    fresh = EnvironmentIncidentStore(tmp_path, CONFIG)
    assert len(fresh.open_incidents()) == 1
    assert fresh.incident_of(SIGNATURE) is not None
    assert fresh.incident_for_task("T-2") is not None

    # An unreadable state file is no incident rather than a stopped pipeline.
    fresh.path.write_text("{not json", encoding="utf-8")
    assert EnvironmentIncidentStore(tmp_path, CONFIG).open_incidents() == ()
    assert claims_allowed(tmp_path, "coding", NOW) is True


def test_environment_incident_same_signature_n_and_m_come_from_config(
    tmp_path: Path,
) -> None:
    """N and M are read from ``local.yaml``, not compiled in."""
    (tmp_path / "local.yaml").write_text(
        "delivery:\n"
        "  environment_incident:\n"
        "    min_tasks: 2\n"
        "    window_minutes: 60\n",
        encoding="utf-8",
    )
    config = load_environment_incident_config(tmp_path)
    assert (config.min_tasks, config.window_minutes) == (2, 60)

    # Two tasks half an hour apart are an incident under this config, and
    # would be neither under the defaults nor under CONFIG.
    record_signature_failure(SIGNATURE, "T-1", project_path=tmp_path, now=NOW)
    update = record_signature_failure(
        SIGNATURE, "T-2", project_path=tmp_path, now=NOW + timedelta(minutes=30)
    )
    assert update.created is True
    assert claims_allowed(tmp_path, "coding", NOW + timedelta(minutes=30)) is False

    # An invalid section leaves the defaults rather than raising.
    (tmp_path / "local.yaml").write_text(
        "delivery:\n  environment_incident: broken\n", encoding="utf-8"
    )
    assert load_environment_incident_config(tmp_path) == EnvironmentIncidentConfig()
