"""CLI ``trace`` group (list/get/set) and ``log`` command."""

from __future__ import annotations

import json
import types

import pytest
from click.testing import CliRunner

from src.cli import commands_trace as ct
from src.cli.commands import cli
from src.tracing import implements_module

implements_module("COM-857", "COM-1329", "COM-1331")


def test_cli_trace_group_set_get_list(tmp_path):
    runner = CliRunner()
    p = str(tmp_path)
    res = runner.invoke(
        cli, ["ops", "trace", "set", "COM-1", "HOST-1", "warn", "-p", p]
    )
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["level"] == "warn"

    res = runner.invoke(cli, ["ops", "trace", "list", "--host", "HOST-1", "-p", p])
    assert res.exit_code == 0, res.output
    entries = json.loads(res.output)["entries"]
    assert [(e["element"], e["origin"]) for e in entries] == [("COM-1", "own")]

    res = runner.invoke(cli, ["ops", "trace", "get", "COM-1", "HOST-1", "-p", p])
    assert res.exit_code == 0, res.output
    assert "origin" in json.loads(res.output)


def test_cli_trace_group_set_rejects_missing_ttl(tmp_path):
    res = CliRunner().invoke(
        cli, ["trace", "set", "COM-1", "HOST-1", "debug", "-p", str(tmp_path)]
    )
    assert res.exit_code == 1


def test_cli_trace_group_two_levels_listed(tmp_path):
    runner = CliRunner()
    p = str(tmp_path)
    for args in (
        ["COM-1", "HOST-1", "warn"],
        ["COM-2", "HOST-1", "debug", "--ttl", "60"],
    ):
        assert (
            runner.invoke(cli, ["ops", "trace", "set", *args, "-p", p]).exit_code == 0
        )
    res = runner.invoke(cli, ["ops", "trace", "list", "--host", "HOST-1", "-p", p])
    assert res.exit_code == 0, res.output
    entries = {e["element"]: e for e in json.loads(res.output)["entries"]}
    assert entries["COM-1"]["level"] == "warn"
    assert entries["COM-2"]["level"] == "debug"
    assert entries["COM-2"]["origin"] == "own"
    assert entries["COM-2"]["expires_ms"]
    res = runner.invoke(cli, ["ops", "trace", "get", "COM-2", "HOST-1", "-p", p])
    got = json.loads(res.output)
    assert "level" in got and "origin" in got


def test_cli_set_trace_removed_without_alias(tmp_path):
    res = CliRunner().invoke(
        cli, ["set-trace", "COM-1", "HOST-1", "warn", "-p", str(tmp_path)]
    )
    assert res.exit_code != 0
    assert "No such command" in res.output
    assert not (tmp_path / "journal").exists()


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_QUIET", "1")


def _events():
    base = {"element_id": "COM-1", "event": "e", "message": "m"}
    return [
        {"seq": 1, "ts": "2026-01-01T00:00:00", "level": "info", "host": "h1", **base},
        {"seq": 2, "ts": "2026-01-01T00:00:01", "level": "warn", "host": "h2", **base},
    ]


def test_cli_element_log_filters_host_and_json(tmp_path, monkeypatch):
    seen = {}

    def fake(path, **kw):
        seen.update(kw)
        return {"events": _events(), "count": 2, "next_cursor": None}

    monkeypatch.setattr(ct, "query_runtime", fake)
    res = CliRunner().invoke(
        cli,
        [
            "log",
            "COM-1",
            "--host",
            "h2",
            "--level",
            "warn",
            "--since",
            "2026",
            "--json",
            "-p",
            str(tmp_path),
        ],
    )
    assert res.exit_code == 0, res.output
    lines = [json.loads(x) for x in res.output.splitlines()]
    assert [e["seq"] for e in lines] == [2]
    assert seen == {"element": "COM-1", "level": "warn", "since": "2026"}


def test_cli_element_log_follow_prints_each_event_once(tmp_path, monkeypatch):
    calls = {"n": 0}

    def fake(path, **kw):
        calls["n"] += 1
        return {"events": _events(), "count": 2, "next_cursor": None}

    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(ct, "query_runtime", fake)
    # Replace the module reference, not time.sleep itself: patching the shared
    # time module raised KeyboardInterrupt inside the xdist worker.
    monkeypatch.setattr(ct, "time", types.SimpleNamespace(sleep=stop))
    res = CliRunner().invoke(cli, ["ops", "log", "--follow", "-p", str(tmp_path)])
    assert res.exit_code == 0
    assert len(res.output.splitlines()) == 2
