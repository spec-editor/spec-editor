"""COM-569: MOD-004.set_trace writes host trace config to tracestorage,
requires ttl below info, and drops the record once ttl expires.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from src.config.project_runtime_paths import project_runtime_dir
from src.storage import trace_config as tc
from src.tracing import verifies


def test_host_trace_config_set_and_get(tmp_path: Path) -> None:
    result = tc.set_trace(tmp_path, element="COM-1", host="dev", level="warn")
    assert result["level"] == "warn"

    got = tc.get_trace(tmp_path, element="COM-1", host="dev")
    assert got == {"element": "COM-1", "host": "dev", "level": "warn", "flag": True}


def test_host_trace_config_does_not_touch_element_file(tmp_path: Path) -> None:
    element_file = tmp_path / "COM-1.yaml"
    element_file.write_text("trace: warn\n", encoding="utf-8")

    tc.set_trace(tmp_path, element="COM-1", host="dev", level="warn")

    assert element_file.read_text(encoding="utf-8") == "trace: warn\n"


def test_host_trace_config_rejects_below_info_without_ttl(tmp_path: Path) -> None:
    result = tc.set_trace(tmp_path, element="COM-1", host="dev", level="debug")
    assert "error" in result

    assert tc.get_trace(tmp_path, element="COM-1", host="dev") == {
        "element": "COM-1",
        "host": "dev",
        "level": None,
        "flag": None,
    }


def test_host_trace_config_accepts_below_info_with_ttl(tmp_path: Path) -> None:
    result = tc.set_trace(tmp_path, element="COM-1", host="dev", level="debug", ttl=60)
    assert result["level"] == "debug"

    got = tc.get_trace(tmp_path, element="COM-1", host="dev")
    assert got["level"] == "debug"


def test_host_trace_config_expires_after_ttl(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="trace", ttl=0.05)
    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] == "trace"

    time.sleep(0.1)

    assert tc.get_trace(tmp_path, element="COM-1", host="dev") == {
        "element": "COM-1",
        "host": "dev",
        "level": None,
        "flag": None,
    }


def test_host_trace_config_replaces_on_repeat_set(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="warn")
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="error", flag=False)

    got = tc.get_trace(tmp_path, element="COM-1", host="dev")
    assert got == {"element": "COM-1", "host": "dev", "level": "error", "flag": False}


def test_host_trace_config_get_does_not_inherit(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="error")
    assert tc.get_trace(tmp_path, element="COM-1.child", host="dev")["level"] is None


def test_host_trace_config_unavailable_storage(tmp_path: Path) -> None:
    # The bound project already holds a runtime folder; replace it by a file.
    rt = project_runtime_dir(tmp_path)
    __import__("shutil").rmtree(rt, ignore_errors=True)
    rt.parent.mkdir(parents=True, exist_ok=True)
    rt.write_text("not a dir", encoding="utf-8")

    with pytest.raises(tc.TraceStorageUnavailableError):
        tc.set_trace(tmp_path, element="COM-1", host="dev", level="warn")

    corrupt = tmp_path / "bad"
    corrupt_rt = project_runtime_dir(corrupt)
    corrupt_rt.mkdir(parents=True)
    (corrupt_rt / "events.db").write_bytes(b"garbage" * 200)
    with pytest.raises(tc.TraceStorageUnavailableError):
        tc.get_trace(corrupt, element="COM-1", host="dev")


def test_host_trace_config_creates_table_on_first_set(tmp_path: Path) -> None:
    import sqlite3

    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None
    assert not (project_runtime_dir(tmp_path) / "events.db").exists()

    tc.set_trace(tmp_path, element="COM-1", host="dev", level="info")

    conn = sqlite3.connect(project_runtime_dir(tmp_path) / "events.db")
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        conn.close()
    assert "host_trace_config" in tables


def test_host_trace_config_rejects_unknown_level_without_write(tmp_path: Path) -> None:
    result = tc.set_trace(tmp_path, element="COM-1", host="dev", level="verbose")
    assert "error" in result
    assert not (project_runtime_dir(tmp_path) / "events.db").exists()


def test_host_trace_config_get_without_table_reports_no_record(tmp_path: Path) -> None:
    import sqlite3

    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    sqlite3.connect(rt / "events.db").close()

    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None


def test_host_trace_config_expired_record_hidden_before_physical_delete(
    tmp_path: Path,
) -> None:
    import sqlite3

    tc.set_trace(tmp_path, element="COM-1", host="dev", level="debug", ttl=60)
    conn = sqlite3.connect(project_runtime_dir(tmp_path) / "events.db")
    with conn:
        conn.execute("UPDATE host_trace_config SET ttl_expires_ms = 1")
    conn.close()

    assert tc.get_trace(tmp_path, element="COM-1", host="dev")["level"] is None


def test_host_trace_config_repeat_set_replaces_ttl(tmp_path: Path) -> None:
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="debug", ttl=60)
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="info")

    got = tc.get_trace(tmp_path, element="COM-1", host="dev")
    assert got["level"] == "info"
    assert "ttl_expires_ms" not in got


@verifies("COM-569", note="the record is stored and looked up by the HOST-* id.")
def test_trace_config_keyed_by_host_id(tmp_path: Path) -> None:
    """"""
    tc.set_trace(tmp_path, element="COM-1", host="HOST-local", level="warn")

    got = tc.get_trace(tmp_path, element="COM-1", host="HOST-local")
    assert got == {
        "element": "COM-1",
        "host": "HOST-local",
        "level": "warn",
        "flag": True,
    }

    assert tc.get_trace(tmp_path, element="COM-1", host="HOST-other")["level"] is None


@verifies("COM-569", note="a rejected call neither writes nor replaces.")
def test_rejected_set_keeps_existing_record(tmp_path: Path) -> None:
    """"""
    tc.set_trace(tmp_path, element="COM-1", host="HOST-local", level="info")

    assert "error" in tc.set_trace(
        tmp_path, element="COM-1", host="HOST-local", level="debug"
    )
    assert "error" in tc.set_trace(
        tmp_path, element="COM-1", host="HOST-local", level="verbose"
    )

    assert tc.get_trace(tmp_path, element="COM-1", host="HOST-local")["level"] == "info"


@verifies("COM-569", note="failed set_trace leaves no events.db behind.")
def test_unavailable_set_leaves_no_partial_write(tmp_path: Path) -> None:
    """"""
    # The bound project already holds a runtime folder; replace it by a file.
    rt = project_runtime_dir(tmp_path)
    __import__("shutil").rmtree(rt, ignore_errors=True)
    rt.parent.mkdir(parents=True, exist_ok=True)
    rt.write_text("not a dir", encoding="utf-8")

    with pytest.raises(tc.TraceStorageUnavailableError):
        tc.set_trace(tmp_path, element="COM-1", host="HOST-local", level="warn")

    assert not rt.is_dir()


def test_list_trace_filters_host_and_hides_expired(tmp_path: Path) -> None:
    """COM-1327"""
    assert tc.list_trace(tmp_path) == []
    tc.set_trace(tmp_path, element="COM-1", host="dev", level="warn")
    tc.set_trace(tmp_path, element="COM-2", host="prod", level="debug", ttl=60)
    tc.set_trace(tmp_path, element="COM-3", host="dev", level="debug", ttl=0.001)
    time.sleep(0.01)

    assert [(r["element"], r["host"]) for r in tc.list_trace(tmp_path)] == [
        ("COM-1", "dev"),
        ("COM-2", "prod"),
    ]
    only_dev = tc.list_trace(tmp_path, host="dev")
    assert [r["element"] for r in only_dev] == ["COM-1"]
    assert only_dev[0]["ttl_expires_ms"] is None


def test_list_trace_unavailable_raises(tmp_path: Path) -> None:
    """COM-1327"""
    rt = project_runtime_dir(tmp_path)
    rt.mkdir(parents=True, exist_ok=True)
    (rt / "events.db").write_bytes(b"not a sqlite database" * 50)
    with pytest.raises(tc.TraceStorageUnavailableError):
        tc.list_trace(tmp_path)
