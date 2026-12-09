"""The e2e fixture project defaults to the file queue backend and refuses a
shared queue address inherited only from the environment.


"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.agents.events import get_queue_url
from src.tracing import implements_module

implements_module("COM-529")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "local.yaml").write_text("llm:\n  provider: fake\n  model: echo\n")
    return tmp_path


def test_fixture_queue_backend_defaults_to_file(project: Path, monkeypatch) -> None:
    monkeypatch.setenv("E2E_PROJECT_DIR", str(project))
    monkeypatch.delenv("SPEC_EDITOR_QUEUE_URL", raising=False)

    url = get_queue_url(project)

    assert url == f"file://{project / 'tasks'}"


def test_fixture_queue_backend_rejects_inherited_shared_address(
    project: Path, monkeypatch
) -> None:
    monkeypatch.setenv("E2E_PROJECT_DIR", str(project))
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", "redis://localhost:6379")

    with pytest.raises(RuntimeError, match="redis://localhost:6379"):
        get_queue_url(project)


def test_fixture_queue_backend_accepts_explicit_param(
    project: Path, monkeypatch
) -> None:
    monkeypatch.setenv("E2E_PROJECT_DIR", str(project))
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", "redis://localhost:6379")

    url = get_queue_url(project, explicit_queue_url="redis://localhost:6390")

    assert url.startswith("redis://localhost:6390")


def test_non_fixture_queue_backend_unaffected(project: Path, monkeypatch) -> None:
    monkeypatch.delenv("E2E_PROJECT_DIR", raising=False)
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", "redis://localhost:6379")

    url = get_queue_url(project)

    assert url.startswith("redis://localhost:6379")
