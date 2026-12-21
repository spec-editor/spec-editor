"""COM-1327: MOD-004.list_trace lists active host trace records."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.storage import trace_config as tc


def test_list_trace_storage_all_and_by_host(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="HOST-1", level="warn")
    tc.set_trace(tmp_path, element="COM-2", host="HOST-2", level="debug", ttl=60)

    assert [r["element"] for r in tc.list_trace(tmp_path)] == ["COM-1", "COM-2"]
    only = tc.list_trace(tmp_path, host="HOST-2")
    assert [r["element"] for r in only] == ["COM-2"]
    assert only[0]["ttl_expires_ms"] is not None
    assert tc.list_trace(tmp_path)[0]["ttl_expires_ms"] is None


def test_list_trace_storage_omits_expired(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="HOST-1", level="debug", ttl=60)
    with sqlite3.connect(project_runtime_dir(tmp_path) / "events.db") as conn:
        conn.execute(
            "UPDATE host_trace_config SET ttl_expires_ms = ?",
            (int(time.time() * 1000) - 1,),
        )
    assert tc.list_trace(tmp_path) == []


def test_list_trace_storage_empty_without_table(tmp_path: Path) -> None:
    assert tc.list_trace(tmp_path) == []
    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(rt / "events.db").close()
    assert tc.list_trace(tmp_path) == []


def test_list_trace_storage_unavailable(tmp_path: Path) -> None:
    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "events.db").write_text("not a database" * 100)
    with pytest.raises(tc.TraceStorageUnavailableError):
        tc.list_trace(tmp_path)
