"""Task-queue keys are namespaced by the project key from project.yaml (never a path hash),
so two projects sharing one queue address never share streams, consumer
groups or claim_at marks (COM-530).


"""

from __future__ import annotations

from pathlib import Path

from src.agents.events import get_queue_url, queue_key_prefix
from src.tracing import implements_module

implements_module("COM-530")


def _write_project(path: Path, key: str, extra: str = "") -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "project.yaml").write_text(f"key: {key}\n", encoding="utf-8")
    (path / "local.yaml").write_text(
        f"queue_url: redis://localhost:6379\n{extra}", encoding="utf-8"
    )


def test_queue_key_prefix_is_the_project_key(tmp_path: Path) -> None:
    project = tmp_path / "a" / "project"
    _write_project(project, "alpha")

    assert queue_key_prefix(project) == "alpha"


def test_queue_key_prefix_survives_a_moved_folder(tmp_path: Path) -> None:
    old = tmp_path / "old"
    new = tmp_path / "new"
    _write_project(old, "alpha")
    _write_project(new, "alpha")

    assert queue_key_prefix(old) == queue_key_prefix(new)


def test_get_queue_url_carries_the_project_key_prefix(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("SPEC_EDITOR_QUEUE_URL", raising=False)
    project = tmp_path / "project"
    _write_project(project, "alpha")

    assert get_queue_url(project).endswith("?prefix=alpha")


def test_get_queue_url_ignores_project_slug_for_the_prefix(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("SPEC_EDITOR_QUEUE_URL", raising=False)
    project_a = tmp_path / "a" / "project"
    project_b = tmp_path / "b" / "project"
    _write_project(project_a, "alpha", extra="project_slug: shared\n")
    _write_project(project_b, "beta", extra="project_slug: shared\n")

    assert get_queue_url(project_a) != get_queue_url(project_b)
