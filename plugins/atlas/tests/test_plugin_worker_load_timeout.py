"""The Atlas shell turns a silent or failing viz-core worker into its error state (COM-1893)."""

from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "plugin"


def test_worker_load_timeout_error_state():
    """@implements COM-1893"""
    index = (SRC / "index.tsx").read_text()
    helper = (SRC / "load-timeout.ts").read_text()
    assert 'data-state="error"' in index
    assert "withLoadTimeout(created.snapshot())" in index
    assert "gave no answer" in helper
    assert "stopped loading at" in helper
    assert "setTimeout" in helper and "clearTimeout" in helper
