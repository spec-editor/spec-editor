"""Tests for effective trace level re-reading host config without restart (COM-570)."""

import src.tracing as tracing
from src.storage.trace_config import set_trace


def _write_element(aspects_dir, element_id, parent=None, trace=None):
    lines = ["---", f"id: {element_id}", "aspect: modules"]
    if parent is not None:
        lines.append(f"parent: {parent}")
    if trace is not None:
        lines.append(f"trace: {trace}")
    lines += ["---", ""]
    (aspects_dir / f"{element_id}.md").write_text("\n".join(lines))


def test_trace_config_poll_picks_up_set_trace_without_restart(tmp_path, monkeypatch):
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-100", trace="warn")

    monkeypatch.chdir(tmp_path)
    tracing._host_trace_cache.clear()
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    assert tracing.get_trace("MOD-100", host="dev", project_path=tmp_path) == "warn"

    set_trace(tmp_path, element="MOD-100", host="dev", level="debug", ttl=60)

    assert tracing.get_trace("MOD-100", host="dev", project_path=tmp_path) == "debug"


def test_trace_config_poll_defers_reread_within_interval(tmp_path, monkeypatch):
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-101", trace="warn")

    monkeypatch.chdir(tmp_path)
    tracing._host_trace_cache.clear()
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 60.0)

    assert tracing.get_trace("MOD-101", host="dev", project_path=tmp_path) == "warn"

    set_trace(tmp_path, element="MOD-101", host="dev", level="debug", ttl=60)

    # Within the poll interval, the cached (stale) config is still used.
    assert tracing.get_trace("MOD-101", host="dev", project_path=tmp_path) == "warn"


def test_span_events_carry_polled_level_after_set_trace(tmp_path, monkeypatch):
    aspects_dir = tmp_path / "aspects" / "modules"
    aspects_dir.mkdir(parents=True)
    _write_element(aspects_dir, "MOD-102", trace="warn")
    monkeypatch.chdir(tmp_path)
    tracing._host_trace_cache.clear()
    monkeypatch.setattr(tracing, "_TRACE_CONFIG_POLL_INTERVAL_S", 0.0)

    seen = []
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    monkeypatch.setattr(
        tracing,
        "emit_op_event",
        lambda *a, **f: (
            seen.append(f.get("trace_level"))
            if f.get("address") == "MOD-102.run"
            else None
        ),
    )
    with tracing.start_span("MOD-102.run"):
        pass
    set_trace(tmp_path, element="MOD-102", host="default", level="debug", ttl=60)
    with tracing.start_span("MOD-102.run"):
        pass
    # begin carries the polled level; end events are always recorded (COM-838)
    assert seen == ["warn", "trace", "debug", "trace"]
