"""COM-2000: the core off/on benchmark verdict and the core-off measurement."""

import importlib.util
import shutil
from pathlib import Path

from src.tracing import implements_module

implements_module("COM-2000")


ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "benchmark_core", ROOT / "scripts" / "benchmark_core.py"
)
bench = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bench)


def _row(rss, load, read):
    return {"rss_mb": rss, "cold_load_s": load, "read_all_s": read}


def test_judge_accepts_lower_memory_and_not_slower():
    assert bench.judge(_row(300, 1.0, 2.0), _row(190, 0.9, 2.0)) == []


def test_judge_rejects_higher_memory_and_slower_read():
    failures = bench.judge(_row(300, 1.0, 2.0), _row(310, 1.0, 3.0))
    assert len(failures) == 2


def test_core_off_measurement_runs_on_an_isolated_copy(tmp_path):
    live = ROOT
    if not (live / "aspects").is_dir():
        return
    copy = tmp_path / "model"
    copy.mkdir()
    bench._copy_model(live, copy)
    (copy / "local.yaml").write_text("native_core: []\n", encoding="utf-8")
    row = bench._run_child(copy, "off")
    assert row["mode"] == "off" and row["elements"] > 0 and row["rss_mb"] > 0
    shutil.rmtree(copy)
