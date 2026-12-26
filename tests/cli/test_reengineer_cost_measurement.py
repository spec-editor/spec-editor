"""Deterministic fixture-repository tests for multi-repo reengineer cost measurement."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.cli.reengineer_cost_measurement import measure_reengineer_and_docs_cost
from src.providers.base import LLMResponse, LLMUsage
from src.tracing import implements_module, verifies

implements_module("COM-3258")


def _build_fixture_repo(
    base: Path, name: str, file_count: int, lines_per_file: int
) -> Path:
    repo = base / name
    repo.mkdir(parents=True)
    for idx in range(file_count):
        lines = [
            f"def handler_{idx}_{n}(x: int) -> int:\n    return x + {idx + n}"
            for n in range(lines_per_file)
        ]
        (repo / f"svc_{idx:02d}.py").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
    return repo


class _DeterministicProvider:
    def supports_tools(self) -> bool:
        return False

    async def complete(
        self, messages, tools=None, temperature=0.7, max_tokens=4096
    ) -> LLMResponse:
        prompt_text = "\n".join(str(m.content or "") for m in messages)
        prompt_tokens = max(12, len(prompt_text) // 4)
        completion_tokens = 32
        cost_usd = round(prompt_tokens * 0.00001 + completion_tokens * 0.00002, 6)
        return LLMResponse(
            content=json.dumps(
                {
                    "elements": [
                        {
                            "aspect": "modules",
                            "element_type": "module",
                            "title": "Service Layer",
                            "content": "Fixture service layer module.",
                            "provenance_source": "svc_00.py:1",
                        }
                    ]
                }
            ),
            usage=LLMUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            cost_usd=cost_usd,
        )


@verifies("COM-3258")
def test_measure_cost_isolates_source_repos_and_runs_without_output_path(
    tmp_path, monkeypatch
):
    small = _build_fixture_repo(tmp_path, "repo_a", file_count=2, lines_per_file=4)
    medium = _build_fixture_repo(tmp_path, "repo_b", file_count=7, lines_per_file=15)

    snapshot_before = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for repo in (small, medium)
        for p in sorted(repo.rglob("*"))
        if p.is_file()
    }

    monkeypatch.setattr(
        "src.cli.reengineer_cost_measurement.select_reengineer_phase_provider",
        lambda project_path, phase: _DeterministicProvider(),
    )

    report = measure_reengineer_and_docs_cost([small, medium])

    snapshot_after = {
        str(p.relative_to(tmp_path)): p.read_bytes()
        for repo in (small, medium)
        for p in sorted(repo.rglob("*"))
        if p.is_file()
    }
    assert snapshot_after == snapshot_before
    assert report["output_path"] is None
    assert report["repo_count"] == 2

    for entry in report["repositories"]:
        assert entry["first_pass"]["cost_usd"] > entry["incremental_update"]["cost_usd"]
        assert entry["cost_ratio"] is not None and 0 < entry["cost_ratio"] < 1.0
        assert Path(entry["documentation"]["srs_path"]).is_file()
        assert Path(entry["documentation"]["html_path"]).is_file()


@verifies("COM-3258")
def test_measure_cost_validates_repo_inputs(tmp_path):
    with pytest.raises(ValueError, match="At least one repository"):
        measure_reengineer_and_docs_cost([])

    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        measure_reengineer_and_docs_cost([missing])
