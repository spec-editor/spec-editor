"""The one role-pause state gate — :mod:`data.role_pause`.

The state a provider limit leaves behind answers two questions, and it has
to answer them the same way: "may this role's slots claim?" (COM-263) and
"what does the operator see for this role?" (COM-265). Here both are asked
of the same written state, with the clock passed in, so the whole life of a
pause — standing, running out, gone — is exercised without sleeping.



"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from data.role_pause import (
    PAUSE_STATE_FILE,
    active_role_pause,
    claims_allowed,
    load_role_pauses,
    pause_status,
    pause_status_by_role,
)
from src.tracing import implements_module

implements_module("COM-263", "COM-265")


NOW = datetime(2026, 9, 24, 13, 40, tzinfo=UTC)
RESET_AT = datetime(2026, 9, 24, 14, 20, tzinfo=UTC)
# reset_at + the 60-second guard margin of COM-088.
RESUME_AT = RESET_AT + timedelta(seconds=60)


def _write_pause(
    project: Path,
    role: str = "coding",
    *,
    reset_at: datetime = RESET_AT,
    resume_at: datetime = RESUME_AT,
    extra: dict | None = None,
) -> None:
    """The pause exactly as the manager writes it."""
    path = project / PAUSE_STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    state = json.loads(path.read_text()) if path.exists() else {}
    state[role] = {
        "role": role,
        "provider": "claude-code",
        "model": "opus",
        "reason": "session_limit",
        "reset_at": reset_at.isoformat(),
        "resume_at": resume_at.isoformat(),
        "task_id": "TASK-1",
        "element_ids": [],
        "deferred": [],
        **(extra or {}),
    }
    path.write_text(json.dumps(state), encoding="utf-8")


# ── the gate (COM-263) ────────────────────────────────────────────────


def test_provider_pause_blocks_claims_while_it_stands(tmp_path: Path) -> None:
    _write_pause(tmp_path)
    assert claims_allowed(tmp_path, "coding", NOW) is False
    # One second before the guard margin runs out is still a pause.
    assert claims_allowed(tmp_path, "coding", RESUME_AT - timedelta(seconds=1)) is False


def test_provider_pause_lets_other_roles_claim(tmp_path: Path) -> None:
    """The pause is the coder's; nothing parks tester or analyst-manager."""
    _write_pause(tmp_path)
    assert claims_allowed(tmp_path, "tester", NOW) is True
    assert claims_allowed(tmp_path, "analyst-manager", NOW) is True


def test_provider_pause_resumes_claims_by_the_clock(tmp_path: Path) -> None:
    """COM-263 clause 3: at reset_at + guard the gate opens by itself —
    no operator command, no restart, nothing rewrites the state."""
    _write_pause(tmp_path)
    assert claims_allowed(tmp_path, "coding", RESUME_AT - timedelta(seconds=1)) is False
    assert claims_allowed(tmp_path, "coding", RESUME_AT) is True
    assert claims_allowed(tmp_path, "coding", RESUME_AT + timedelta(hours=1)) is True
    # The record itself is still there (the manager owns its removal); it
    # is simply no longer active.
    assert "coding" in load_role_pauses(tmp_path)
    assert active_role_pause(tmp_path, "coding", RESUME_AT) is None


def test_no_pause_state_never_parks_a_slot(tmp_path: Path) -> None:
    """A missing or unreadable state is no pause: a worker that cannot
    read it keeps working rather than parking forever."""
    assert claims_allowed(tmp_path, "coding", NOW) is True

    path = tmp_path / PAUSE_STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json", encoding="utf-8")
    assert claims_allowed(tmp_path, "coding", NOW) is True

    path.write_text(json.dumps({"coding": {"provider": "claude-code"}}), "utf-8")
    assert claims_allowed(tmp_path, "coding", NOW) is True


# ── the same state, as delivery_status shows it (COM-265) ─────────────


def test_provider_pause_status_carries_provider_model_reason_reset_at(
    tmp_path: Path,
) -> None:
    _write_pause(tmp_path)
    status = pause_status(tmp_path, "coding", NOW)
    assert status is not None
    assert status["paused"] is True
    assert status["provider"] == "claude-code"
    assert status["model"] == "opus"
    assert status["reason"] == "session_limit"
    # UTC, and recognisably so.
    assert status["reset_at"] == "2026-09-24T14:20:00.000Z"
    assert status["resume_at"] == "2026-09-24T14:21:00.000Z"
    assert status["remaining_seconds"] == 2460.0  # 41 minutes


def test_provider_pause_status_counts_down_and_then_goes_away(
    tmp_path: Path,
) -> None:
    """The remaining time decreases between calls, and once the role has
    resumed the pause is reported as ``None`` — which a reader can tell
    apart from a countdown of zero."""
    _write_pause(tmp_path)
    first = pause_status(tmp_path, "coding", NOW)
    second = pause_status(tmp_path, "coding", NOW + timedelta(minutes=10))
    assert first is not None and second is not None
    assert second["remaining_seconds"] < first["remaining_seconds"]
    assert second["remaining_seconds"] > 0

    assert pause_status(tmp_path, "coding", RESUME_AT) is None


def test_provider_pause_status_by_role_is_one_read_for_every_role(
    tmp_path: Path,
) -> None:
    """Paused role -> the pause; every other role -> ``None``, including a
    role whose own pause has already run out."""
    _write_pause(tmp_path, "coding")
    _write_pause(
        tmp_path,
        "tester",
        reset_at=NOW - timedelta(hours=2),
        resume_at=NOW - timedelta(hours=1),
    )
    statuses = pause_status_by_role(tmp_path, ["coding", "tester", "devops"], NOW)
    assert set(statuses) == {"coding", "tester", "devops"}
    assert statuses["coding"] is not None
    assert statuses["coding"]["provider"] == "claude-code"
    assert statuses["tester"] is None
    assert statuses["devops"] is None


def test_provider_pause_status_and_gate_agree(tmp_path: Path) -> None:
    """COM-265: the shown pause and the parked slot are the same state —
    never two counts that can drift apart."""
    _write_pause(tmp_path)
    for moment in (NOW, RESUME_AT - timedelta(seconds=1), RESUME_AT):
        shown = pause_status(tmp_path, "coding", moment)
        parked = not claims_allowed(tmp_path, "coding", moment)
        assert parked is (shown is not None)


def test_naive_timestamps_are_read_as_utc(tmp_path: Path) -> None:
    """A state written without an offset is UTC, not local time — the
    pause must not shift by the operator's timezone."""
    _write_pause(
        tmp_path,
        extra={
            "reset_at": RESET_AT.replace(tzinfo=None).isoformat(),
            "resume_at": RESUME_AT.replace(tzinfo=None).isoformat(),
        },
    )
    status = pause_status(tmp_path, "coding", NOW)
    assert status is not None
    assert status["reset_at"] == "2026-09-24T14:20:00.000Z"
    assert claims_allowed(tmp_path, "coding", RESUME_AT) is True
