"""Shared helper exposing the minimal synthetic OSS test methodology fixture."""

from __future__ import annotations

from pathlib import Path

SAMPLE_METHODOLOGY_PATH: Path = (
    Path(__file__).resolve().parent / "fixtures" / "oss_sample_methodology.yaml"
)


def sample_methodology_path() -> Path:
    """Return the path to the synthetic multi-aspect OSS test methodology."""
    return SAMPLE_METHODOLOGY_PATH
