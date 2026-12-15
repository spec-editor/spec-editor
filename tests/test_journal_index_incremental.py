"""Incremental journal index on a grown file, daily rotation, cold-build timing."""

import json
import time

import pytest

from src.journal import index as idx
from src.journal import store
from src.tracing import implements_module, verifies

implements_module("COM-382", "COM-383")


def _line(seq: int, day: str = "2026-09-01") -> str:
    return (
        json.dumps(
            {"seq": seq, "ts": f"{day}T00:00:00.000Z", "kind": "x/y", "payload": {}}
        )
        + "\n"
    )


def _write(path, seqs, day="2026-09-01", mode="w"):
    with open(path, mode, encoding="utf-8") as f:
        f.write("".join(_line(s, day) for s in seqs))


def test_journal_cache_fingerprint_growth_does_not_reread(tmp_path, monkeypatch):
    jd = tmp_path / "journal"
    jd.mkdir()
    day = jd / "2026-09-01.jsonl"
    _write(day, range(1, 2001))
    first = idx.load_or_build_index(jd, day)
    assert first.last_seq == 2000 and first.line_count == 2000

    _write(day, range(2001, 2011), mode="a")

    def boom(*a, **k):
        raise AssertionError("full _build on a merely grown file")

    monkeypatch.setattr(idx, "_build", boom)
    parsed = []
    real_loads = json.loads
    monkeypatch.setattr(
        idx.json, "loads", lambda s, *a, **k: parsed.append(1) or real_loads(s, *a, **k)
    )

    grown = idx.load_or_build_index(jd, day)
    assert grown.last_seq == 2010 and grown.first_seq == 1
    assert grown.line_count == 2010
    assert len(parsed) == 11  # 10 new lines + the cached index file itself


def test_shrunk_file_is_rebuilt_fully(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    day = jd / "2026-09-01.jsonl"
    _write(day, range(1, 101))
    idx.load_or_build_index(jd, day)
    _write(day, range(1, 11))
    rebuilt = idx.load_or_build_index(jd, day)
    assert rebuilt.last_seq == 10 and rebuilt.line_count == 10


@verifies("REQ-376", note="COM-2137: only migration reads file history.")
def test_daily_files_are_indexed_independently(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    d1, d2 = jd / "2026-09-01.jsonl", jd / "2026-09-02.jsonl"
    _write(d1, range(1, 51), "2026-09-01")
    _write(d2, range(51, 101), "2026-09-02")
    idx.load_or_build_index(jd, d1)
    idx.load_or_build_index(jd, d2)
    assert (jd / ".index" / "2026-09-01.json").is_file()
    assert (jd / ".index" / "2026-09-02.json").is_file()

    _write(d2, [101], "2026-09-02", mode="a")
    stamp = (jd / ".index" / "2026-09-01.json").stat().st_mtime_ns
    assert idx.load_or_build_index(jd, d1).last_seq == 50
    assert (
        jd / ".index" / "2026-09-01.json"
    ).stat().st_mtime_ns == stamp  # untouched day
    assert idx.load_or_build_index(jd, d2).last_seq == 101

    assert (
        max(
            event.seq
            for _, events in store._input_events_by_file(tmp_path)
            for event in events
        )
        == 101
    )


@pytest.mark.perf
def test_cold_build_timing(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    day = jd / "2026-09-01.jsonl"
    _write(day, range(1, 20001))
    t0 = time.perf_counter()
    built = idx.load_or_build_index(jd, day)
    assert time.perf_counter() - t0 < 2.0
    assert built.line_count == 20000

    _write(day, range(20001, 20011), mode="a")
    t0 = time.perf_counter()
    idx.load_or_build_index(jd, day)
    assert time.perf_counter() - t0 < 0.2
