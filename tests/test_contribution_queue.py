"""Acceptance tests for the pre-approved contribution task queue (COM-2988).

Covers the ``claim_contribution_task`` operation of
``src/mcp/session_tasks.py``: approved-only queue, excluded task kinds,
one-at-a-time claim coordination over the shared claims file, plugin licence
gating, and the public contributor list.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.cli.commands_contribution import (
    save_contribution_config,
)
from src.mcp.session_tasks import (
    SESSION_TASK_HANDLERS,
    claim_contribution_task,
    session_task_schemas,
)
from src.tracing import implements_module, verifies

implements_module("COM-2988")


QUEUE_TASKS = [
    {
        "id": "T-BUG",
        "kind": "bugfix",
        "title": "Fix parser crash",
        "approved": True,
        "acceptance": ["pytest green", "regression test added"],
        "paths": ["src/parser.py"],
    },
    {
        "id": "T-DOC",
        "kind": "docs",
        "title": "Document the queue",
        "approved": True,
        "acceptance": ["docs build passes"],
    },
    {
        "id": "T-REF",
        "kind": "refactor",
        "title": "Extract helper",
        "approved": True,
        "acceptance": ["no behaviour change"],
    },
    {
        "id": "T-DRAFT",
        "kind": "bugfix",
        "title": "Unapproved draft",
        "approved": False,
        "acceptance": [],
    },
    {
        "id": "T-PLUGIN",
        "kind": "plugin",
        "title": "Tighten the delivery gate",
        "approved": True,
        "requires_license": True,
        "acceptance": ["gate suite green"],
    },
]


def _enable(monkeypatch, tmp_path: Path, excluded_kinds: list[str]) -> Path:
    """Point the installation home at ``tmp_path``, switch contribution mode
    on with the given excluded kinds, and return the project directory."""
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "install-home"))
    save_contribution_config(
        {
            "enabled": True,
            "limits": {},
            "excluded_kinds": excluded_kinds,
        }
    )
    project = tmp_path / "project"
    (project / ".spec-editor").mkdir(parents=True)
    (project / ".spec-editor" / "contribution-queue.json").write_text(
        json.dumps({"tasks": QUEUE_TASKS}), encoding="utf-8"
    )
    return project


def _claims_of(project: Path) -> dict:
    return json.loads((project / ".spec-editor" / "session-claims.json").read_text())


def _events_of(project: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in (project / ".spec-editor" / "session-events.jsonl")
        .read_text()
        .splitlines()
        if line.strip()
    ]


@verifies("COM-2988")
def test_contribution_queue_approved_filter_and_public_list(
    tmp_path: Path, monkeypatch
) -> None:
    # Registered alongside the session operations.
    assert SESSION_TASK_HANDLERS["claim_contribution_task"] is claim_contribution_task
    assert any(s["name"] == "claim_contribution_task" for s in session_task_schemas())

    project = tmp_path / "probe"
    project.mkdir()

    # 1. Contribution mode off: nothing is claimed.
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "install-home"))
    refused = claim_contribution_task(str(project), "member-alice")
    assert refused == {"status": "refused", "reason": "contribution mode is off"}

    # 2. On, excluding the docs kind: the queue shows only approved, non-excluded tasks.
    project = _enable(monkeypatch, tmp_path, excluded_kinds=["docs"])
    viewed = claim_contribution_task(str(project), "member-alice")
    assert viewed["status"] == "ok"
    assert viewed["excluded_kinds"] == ["docs"]
    assert viewed["held"] == ""
    assert [t["id"] for t in viewed["tasks"]] == ["T-BUG", "T-REF", "T-PLUGIN"]
    assert viewed["tasks"][0]["acceptance"] == ["pytest green", "regression test added"]
    assert viewed["tasks"][2]["requires_license"] is True

    # 3. An excluded kind is never claimed, even named directly.
    excluded_claim = claim_contribution_task(str(project), "member-alice", "T-DOC")
    assert excluded_claim["status"] == "refused"
    assert "excluded" in excluded_claim["reason"]

    # 4. A task nobody approved is never claimed.
    draft = claim_contribution_task(str(project), "member-alice", "T-DRAFT")
    assert draft["status"] == "refused"
    assert "unapproved" in draft["reason"]

    # 5. Plugin code asks for a valid plugin licence.
    no_key = claim_contribution_task(str(project), "member-alice", "T-PLUGIN")
    assert no_key["status"] == "refused"
    assert "plugin license" in no_key["reason"]
    stale = claim_contribution_task(
        str(project), "member-alice", "T-PLUGIN", license_checker=lambda _: False
    )
    assert stale["status"] == "refused"
    licensed = claim_contribution_task(
        str(project),
        "member-alice",
        "T-PLUGIN",
        license_key="STALE-9",
        license_checker=lambda k: k == "PAID-1",
    )
    assert licensed["status"] == "refused"  # wrong key
    claimed = claim_contribution_task(
        str(project),
        "member-alice",
        "T-PLUGIN",
        license_key="PAID-1",
        license_checker=lambda k: k == "PAID-1",
    )
    assert claimed["status"] == "claimed"
    assert claimed["task"] == "T-PLUGIN"
    assert claimed["acceptance"] == ["gate suite green"]
    assert "contribution::T-PLUGIN" in _claims_of(project)

    # 6. One task at a time: a second claim is refused until the first closes.
    second = claim_contribution_task(str(project), "member-alice", "T-BUG")
    assert second["status"] == "refused"
    assert "already holds T-PLUGIN" in second["reason"]

    # 7. Closing the claimed task records it on the public contributor list.
    closed = claim_contribution_task(
        str(project),
        "member-alice",
        "T-PLUGIN",
        report="Gate tightened, suite green.",
        minutes_spent=30.0,
    )
    assert closed["status"] == "closed"
    entry = closed["entry"]
    assert entry["task"] == "T-PLUGIN"
    assert entry["kind"] == "plugin"
    assert entry["contributor"] == "member-alice"
    assert entry["minutes_spent"] == 30.0
    assert entry["wall_clock_seconds"] >= 0.0
    assert entry["accepted_by_review"] is True
    assert "contribution::T-PLUGIN" not in _claims_of(project)

    # 8. The freed slot takes the next eligible task; the list keeps both facts.
    taken = claim_contribution_task(str(project), "member-alice", "T-BUG")
    assert taken["status"] == "claimed"
    listed = json.loads(
        (project / ".spec-editor" / "contributors.json").read_text(encoding="utf-8")
    )
    assert [e["task"] for e in listed] == ["T-PLUGIN"]
    events = _events_of(project)
    assert [(e["task"], e["kind"]) for e in events[:2]] == [
        ("contribution::T-PLUGIN", "claimed"),
        ("contribution::T-PLUGIN", "closed"),
    ]
