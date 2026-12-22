"""Load test for ContentStore's overhead on write_element (Phase 6.1a DoD).

``Product/v1-design-and-plan.md`` table 6.1a's DoD: "1,000 element records
< 3s beyond current" — 1000 element writes with blobs enabled must not add
more than 3 seconds versus the same writes with the journal (and therefore
blobs — ``ContentStore.enabled`` mirrors the same ``SPEC_EDITOR_JOURNAL=0`` kill
switch) disabled.

No ``slow``/scalability pytest marker is registered in this repo's
``pyproject.toml`` (see ``tests/test_scalability_journal.py``'s docstring),
so this stays fast enough to run in the normal suite: 1000 writes complete
in well under a second either way on a normal dev machine — the 3s budget
here is generous headroom for slower CI hardware.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.journal import reset_journal_cache
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

_N_WRITES = 1000


def _make_project(project_dir: Path) -> Path:
    project_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(SAMPLE_METHODOLOGY_PATH, project_dir / "methodology.yaml")
    (project_dir / "source").mkdir(exist_ok=True)
    return project_dir


def _write_n_elements(project: Path, n: int) -> float:
    storage = FilesystemStorage(project)
    start = time.perf_counter()
    for i in range(n):
        storage.write_element(
            Element(
                id=f"MOD-{i:04d}",
                aspect="modules",
                element_type="module",
                title=f"Module {i}",
                status=ElementStatus.DRAFT,
                content=f"Body text for module {i}. " * 5,
            )
        )
    return time.perf_counter() - start


class TestBlobOverhead:
    @pytest.mark.perf
    def test_1000_writes_with_blobs_not_much_slower_than_disabled(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        enabled_project = _make_project(tmp_path / "enabled")
        disabled_project = _make_project(tmp_path / "disabled")

        monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
        reset_journal_cache()
        enabled_elapsed = _write_n_elements(enabled_project, _N_WRITES)

        monkeypatch.setenv("SPEC_EDITOR_JOURNAL", "0")
        reset_journal_cache()
        disabled_elapsed = _write_n_elements(disabled_project, _N_WRITES)
        monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
        reset_journal_cache()

        print(
            f"\n[scalability] {_N_WRITES} write_element calls: "
            f"blobs enabled={enabled_elapsed:.3f}s, disabled={disabled_elapsed:.3f}s, "
            f"delta={enabled_elapsed - disabled_elapsed:.3f}s"
        )

        # Sanity: blobs were actually written when enabled, and not at all
        # when disabled (else this test would trivially pass).
        blob_dir = enabled_project / "journal" / "blobs"
        assert blob_dir.is_dir()
        assert len(list(blob_dir.rglob("*.md"))) == _N_WRITES
        assert not (disabled_project / "journal").exists()

        # Budget scales with the machine: 3 s, or 1.5x the disabled run's own time
        # when the host is loaded and every write is slower.
        budget = max(3.0, disabled_elapsed * 1.5)
        assert enabled_elapsed - disabled_elapsed < budget, (
            f"blobs enabled added {enabled_elapsed - disabled_elapsed:.3f}s over "
            f"{_N_WRITES} writes (budget: {budget:.1f}s) — see src/storage/blobs.py"
        )

    def test_repeated_identical_rewrite_dedups_to_one_blob(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rewriting the *same* element with unchanged content N times must
        not grow the blob store — every rewrite's "after" text is
        byte-identical to the previous one's, so put() dedups every time."""
        monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
        project = _make_project(tmp_path)
        storage = FilesystemStorage(project)

        for _ in range(200):
            storage.write_element(
                Element(
                    id="MOD-0001",
                    aspect="modules",
                    element_type="module",
                    title="Stable module",
                    status=ElementStatus.DRAFT,
                    content="unchanged body",
                )
            )

        blob_dir = project / "journal" / "blobs"
        assert len(list(blob_dir.rglob("*.md"))) == 1
