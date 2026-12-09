"""Tests for the public-repository commit gate."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

from src.journal.reader import JournalReader
from src.tracing import implements_module

implements_module("COM-389")


MODULE_PATH = Path(__file__).resolve().parent.parent / "scripts" / "commit_gate.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("commit_gate", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


commit_gate = _load_module()


def _init_repo(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True
    )
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True)
    return tmp_path


def _blocked_events(tmp_path: Path) -> list:
    return list(JournalReader(tmp_path).iter_events(kinds={"commit/blocked"}))


def test_owner_with_clean_tree_is_allowed(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "util.py").write_text("def add(a, b):\n    return a + b\n")
    monkeypatch.setattr(commit_gate, "ROOT", tmp_path)
    monkeypatch.delenv(commit_gate.ROLE_ENV_VAR, raising=False)

    assert commit_gate.main() == 0
    assert _blocked_events(tmp_path) == []


def test_pipeline_role_is_blocked_and_logged(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "util.py").write_text("def add(a, b):\n    return a + b\n")
    monkeypatch.setattr(commit_gate, "ROOT", tmp_path)
    monkeypatch.setenv(commit_gate.ROLE_ENV_VAR, "coder")

    assert commit_gate.main() == 1

    events = _blocked_events(tmp_path)
    assert len(events) == 1
    assert events[0].payload["reason"] == "non_owner_role"
    assert events[0].payload["actor_role"] == "coder"


def test_failed_audit_blocks_owner_and_logs_reason(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "account_pool.py").write_text(
        "class AccountPool:\n    def rotate(self):\n        pass\n"
    )
    monkeypatch.setattr(commit_gate, "ROOT", tmp_path)
    monkeypatch.delenv(commit_gate.ROLE_ENV_VAR, raising=False)

    assert commit_gate.main() == 1

    events = _blocked_events(tmp_path)
    assert len(events) == 1
    assert events[0].payload["reason"] == "audit_failed"
    assert "account_pool.py" in events[0].payload["detail"]


def test_role_check_short_circuits_before_running_audit(tmp_path, monkeypatch):
    _init_repo(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "account_pool.py").write_text(
        "class AccountPool:\n    def rotate(self):\n        pass\n"
    )
    monkeypatch.setattr(commit_gate, "ROOT", tmp_path)
    monkeypatch.setenv(commit_gate.ROLE_ENV_VAR, "manager")

    assert commit_gate.main() == 1

    events = _blocked_events(tmp_path)
    assert events[0].payload["reason"] == "non_owner_role"


@pytest.fixture(autouse=True)
def _isolate_translation_audit(monkeypatch):
    """These minimal trees exercise snapshot/commit policy; translation fixtures have their own suite."""
    load = commit_gate._load_check_public_tree

    def load_audit():
        audit = load()
        monkeypatch.setattr(audit, "translation_findings", lambda: [])
        monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
        return audit

    monkeypatch.setattr(commit_gate, "_load_check_public_tree", load_audit)
