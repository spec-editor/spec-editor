"""Acceptance criteria of COM-458 and COM-459 under the root test suite.

The isolation and the control-loop start live in the cycle plugin; they are
reached through :func:`plugin_symbol`, so a checkout without the plugin skips
these tests instead of failing collection.



"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal.reader import JournalReader
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-458", "COM-459")


def _symbol(module: str, name: str):
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from src import tracing

    root = tmp_path / "repo"
    root.mkdir()
    # Journal writes go to the bound process project (COM-1371), so bind the repo.
    monkeypatch.setattr(tracing, "_process_project", root.resolve())
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "coder@example.com")
    git(root, "config", "user.name", "Coder")
    (root / "app.py").write_text("BASE = True\n")
    # The journal stamps every record with the manifest key (FIE-028).
    (root / "project.yaml").write_text("key: t\nid: verify-isolation\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    # A started project reads its journal from the enabled store (COM-602).
    from src.journal.store import migrate_journal_store

    migrate_journal_store(root)
    return root


def _merge_task(repo: Path) -> str:
    git(repo, "checkout", "-q", "-b", "task/WID-001")
    (repo / "app.py").write_text("BASE = True\nBROKEN = True\n")
    git(repo, "commit", "-q", "-am", "task WID-001")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--no-ff", "-m", "merge task/WID-001", "task/WID-001")
    return git(repo, "rev-parse", "HEAD")


def _isolated_events(repo: Path) -> list:
    kind = _symbol("delivery.verify_isolation", "TASK_VERIFY_ISOLATED_KIND")
    return list(JournalReader(repo).iter_events(kinds=[kind]))


def _no_done_event(repo: Path) -> bool:
    return not [e for e in JournalReader(repo).iter_events() if "done" in e.kind]


# --- COM-459: isolate writes one journal event; the task stays open ---------


@verifies("COM-459")
def test_isolate_writes_journal_event_task_stays_open_on_revert(repo: Path) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    merge_sha = _merge_task(repo)

    isolate(
        repo,
        task_id="WID-001",
        merge_sha=merge_sha,
        plan_id="PLAN-1",
        project_path=repo,
    )

    events = _isolated_events(repo)
    assert len(events) == 1
    payload = events[0].payload
    assert payload["task_id"] == "WID-001"
    assert payload["plan_id"] == "PLAN-1"
    assert payload["method"] == "revert"
    assert payload["quarantine_branch"] is None
    assert payload["files"] == ["app.py"]
    assert _no_done_event(repo)


@verifies("COM-459")
def test_isolate_writes_journal_event_task_stays_open_on_quarantine(repo: Path) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    prefix = _symbol("delivery.verify_isolation", "QUARANTINE_BRANCH_PREFIX")
    merge_sha = _merge_task(repo)
    (repo / "app.py").write_text("BASE = True\nBROKEN = True\nAFTER = True\n")
    git(repo, "commit", "-q", "-am", "unrelated follow-up")

    isolate(
        repo,
        task_id="WID-001",
        merge_sha=merge_sha,
        plan_id="PLAN-1",
        project_path=repo,
    )

    events = _isolated_events(repo)
    assert len(events) == 1
    payload = events[0].payload
    assert payload["method"] == "quarantine"
    assert payload["quarantine_branch"] == f"{prefix}/WID-001"
    assert payload["plan_id"] == "PLAN-1"
    assert payload["files"] == ["app.py"]
    assert _no_done_event(repo)


@verifies("COM-459")
def test_isolate_writes_journal_event_task_stays_open_when_isolation_fails(
    repo: Path,
) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    error = _symbol("delivery.verify_isolation", "VerifyIsolationError")

    with pytest.raises(error):
        isolate(
            repo,
            task_id="WID-001",
            merge_sha="0" * 40,
            plan_id="PLAN-1",
            project_path=repo,
        )

    events = _isolated_events(repo)
    assert len(events) == 1
    assert events[0].payload["task_id"] == "WID-001"
    assert events[0].payload["method"] is None
    assert events[0].payload["error"]
    assert _no_done_event(repo)


# --- COM-458: control loop start refuses a tree with an isolated task diff ---


def _journal_isolation(repo: Path, merge_sha: str) -> None:
    kind = _symbol("delivery.verify_isolation", "TASK_VERIFY_ISOLATED_KIND")
    JournalWriter(repo).append(
        kind,
        payload={
            "task_id": "WID-001",
            "plan_id": "PLAN-1",
            "method": "quarantine",
            "merge_sha": merge_sha,
            "files": ["app.py"],
            "quarantine_branch": "quarantine/WID-001",
        },
    )


@verifies("COM-458")
def test_control_loop_start_refuses_isolated_task_diff(repo: Path) -> None:
    """"""
    acquire = _symbol("delivery.loop_topology", "acquire_control_loop")
    refused = _symbol("delivery.loop_topology", "LoopTopologyError")
    reason = _symbol("delivery.failure_classification", "ISOLATED_TASK_DIFF_IN_TREE")
    _journal_isolation(repo, _merge_task(repo))

    with pytest.raises(refused) as exc:
        acquire(project_path=repo, state_dir=repo.parent / "state")

    assert exc.value.refusal.reason == reason
    message = str(exc.value)
    for part in ("WID-001", "PLAN-1", "quarantine", "quarantine/WID-001"):
        assert part in message


@verifies("COM-458")
def test_control_loop_start_passes_without_isolated_task_diff(repo: Path) -> None:
    """"""
    acquire = _symbol("delivery.loop_topology", "acquire_control_loop")
    merge_sha = _merge_task(repo)
    _journal_isolation(repo, merge_sha)
    git(repo, "revert", "--no-edit", "-m", "1", merge_sha)

    acquire(project_path=repo, state_dir=repo.parent / "state")


# --- COM-458: a restart after a failed verify comes up without that code -----


@verifies("COM-458")
def test_restart_skips_failed_verify_code_after_revert(repo: Path) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    acquire = _symbol("delivery.loop_topology", "acquire_control_loop")
    merge_sha = _merge_task(repo)

    isolate(
        repo,
        task_id="WID-001",
        merge_sha=merge_sha,
        plan_id="PLAN-1",
        project_path=repo,
    )
    acquire(project_path=repo, state_dir=repo.parent / "state")

    assert "BROKEN" not in (repo / "app.py").read_text()


@verifies("COM-458")
def test_restart_skips_failed_verify_code_after_quarantine(repo: Path) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    acquire = _symbol("delivery.loop_topology", "acquire_control_loop")
    merge_sha = _merge_task(repo)
    (repo / "app.py").write_text("BASE = True\nBROKEN = True\nAFTER = True\n")
    git(repo, "commit", "-q", "-am", "unrelated follow-up")

    isolate(
        repo,
        task_id="WID-001",
        merge_sha=merge_sha,
        plan_id="PLAN-1",
        project_path=repo,
    )
    acquire(project_path=repo, state_dir=repo.parent / "state")

    assert "BROKEN" not in (repo / "app.py").read_text()


@verifies("COM-458")
def test_restart_skips_failed_verify_code_refuses_reapplied_diff(repo: Path) -> None:
    """"""
    isolate = _symbol("delivery.verify_isolation", "isolate_failed_verify")
    acquire = _symbol("delivery.loop_topology", "acquire_control_loop")
    refused = _symbol("delivery.loop_topology", "LoopTopologyError")
    merge_sha = _merge_task(repo)
    isolate(
        repo,
        task_id="WID-001",
        merge_sha=merge_sha,
        plan_id="PLAN-1",
        project_path=repo,
    )
    (repo / "app.py").write_text("BASE = True\nBROKEN = True\n")
    git(repo, "commit", "-q", "-am", "isolated code brought back")

    with pytest.raises(refused) as exc:
        acquire(project_path=repo, state_dir=repo.parent / "state")

    assert "WID-001" in str(exc.value)
