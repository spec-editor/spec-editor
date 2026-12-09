"""Unit tests for the failure text of a failed criterion."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from src.tracing import implements_module

implements_module("REQ-408")


_PATH = (
    Path(__file__).resolve().parent.parent / "scripts" / "record_criterion_result.py"
)
_spec = importlib.util.spec_from_file_location("record_criterion_result", _PATH)
mod = importlib.util.module_from_spec(_spec)
sys.modules["record_criterion_result"] = mod
_spec.loader.exec_module(mod)


def _playwright_output() -> str:
    noise = "\n".join(f"  passed line {i} " + "x" * 60 for i in range(80))
    blocks = []
    for n, name in ((1, "alpha opens panel"), (2, "beta saves item")):
        blocks.append(
            f"  {n}) [chromium] › tests/s0{n}.spec.ts:1{n}:5 › {name} ──────\n\n"
            f"    Error: expect(received).toBe(expected)\n\n"
            f'    Expected: "open{n}"\n    Received: "closed{n}"\n\n'
            f"      > 1{n} |   await expect(x).toBe('open{n}')\n\n"
            f"    attachment #1: screenshot (image/png) ──────\n"
            f"    test-results/s0{n}/test-failed-1.png\n"
        )
    return noise + "\n" + "\n".join(blocks) + "\n  2 failed\n  1 passed (3s)\n"


def test_playwright_keeps_each_title_and_assertion_lines() -> None:
    out = _playwright_output() + "\n".join("pad" * 30 for _ in range(100))
    text = mod.build_failure_text(out, limit=1500)
    assert len(text) <= 1500
    assert "alpha opens panel" in text and "beta saves item" in text
    assert 'Expected: "open1"' in text and 'Received: "closed2"' in text
    assert "test-failed-1.png" not in text


def test_pytest_keeps_assertion_lines_and_summary() -> None:
    noise = "\n".join(f"tests/test_x.py::t{i} PASSED" + " " * 60 for i in range(100))
    body = (
        "=== FAILURES ===\n"
        "___ test_total ___\n\n"
        "    def test_total():\n"
        ">       assert total() == 3\n"
        "E       assert 2 == 3\n"
        "tests/test_x.py:12: AssertionError\n"
        "=== short test summary info ===\n"
        "FAILED tests/test_x.py::test_total - assert 2 == 3\n"
        "=== 1 failed, 100 passed in 1.2s ===\n"
    )
    text = mod.build_failure_text(noise + "\n" + body, limit=600)
    assert len(text) <= 600
    assert "___ test_total ___" in text
    assert "E       assert 2 == 3" in text
    assert "FAILED tests/test_x.py::test_total" in text
    assert "1 failed, 100 passed" in text


def test_no_tests_ran_summary_kept() -> None:
    out = (
        "collecting ...\n"
        + "\n".join("noise" * 20 for _ in range(100))
        + "\n=== no tests ran in 0.01s ===\n"
    )
    text = mod.build_failure_text(out, limit=500)
    assert text.rstrip().endswith("no tests ran in 0.01s ===")
    assert len(text) <= 500


def test_short_output_unchanged_and_bytes_safe() -> None:
    assert mod.build_failure_text("ok\n") == "ok\n"
    raw = ("é" * 3000).encode()[:-1]
    res = mod.build_result(1, "r1", "cmd", raw)
    assert res["exit_code"] == 1 and len(res["output_tail"]) <= 4000
