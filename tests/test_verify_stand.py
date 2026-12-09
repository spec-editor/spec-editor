"""Stale plugin bundle rebuild and the remedy-deferral guard."""

import os
import subprocess

from src.tracing import implements_module
from src.verify_stand import guard_remedy_deferral, rebuild_stale_plugin_bundle

implements_module("COM-2333", "COM-2334")


def _repo(tmp_path, *, stale):
    atlas = tmp_path / "plugins" / "atlas"
    (atlas / "src").mkdir(parents=True)
    (atlas / "dist-plugin").mkdir()
    bundle = atlas / "dist-plugin" / "atlas.js"
    bundle.write_text("b")
    source = atlas / "src" / "a.ts"
    source.write_text("s")
    os.utime(bundle, (100, 100))
    os.utime(source, (200, 200) if stale else (50, 50))
    return tmp_path


def _runner(code, output=""):
    calls = []

    def run(cmd, **kwargs):
        calls.append((cmd, kwargs["cwd"]))
        return subprocess.CompletedProcess(cmd, code, "", output)

    run.calls = calls
    return run


def test_stale_bundle_is_rebuilt_then_verify_runs(tmp_path):
    run = _runner(0)
    result = rebuild_stale_plugin_bundle(
        _repo(tmp_path, stale=True), lambda: "verified", run=run
    )
    assert run.calls == [
        (["npm", "run", "build:plugin"], tmp_path / "plugins" / "atlas")
    ]
    assert result == {"deferred": False, "rebuilt": True, "result": "verified"}


def test_fresh_bundle_is_not_rebuilt(tmp_path):
    run = _runner(0)
    result = rebuild_stale_plugin_bundle(
        _repo(tmp_path, stale=False), lambda: "verified", run=run
    )
    assert run.calls == []
    assert result["rebuilt"] is False and result["result"] == "verified"


def test_failed_rebuild_defers_with_first_error_line(tmp_path):
    run = _runner(1, "\n> atlas build\nError: boom\n  at x\n")
    result = rebuild_stale_plugin_bundle(
        _repo(tmp_path, stale=True), lambda: "never", run=run
    )
    assert result == {"deferred": True, "rebuilt": False, "cause": "Error: boom"}


def test_remedy_deferral_stops_after_two_repeats():
    cause = "stale bundle: run npm run build:plugin"
    remedy = "npm run build:plugin"
    assert guard_remedy_deferral(cause, remedy, [])
    assert guard_remedy_deferral(cause, remedy, [cause])
    assert not guard_remedy_deferral(cause, remedy, [cause, cause])


def test_remedy_deferral_allowed_when_remedy_run_or_incident_names_it():
    cause = "stale bundle: run npm run build:plugin"
    remedy = "npm run build:plugin"
    history = [cause, cause, cause]
    assert guard_remedy_deferral(cause, remedy, history, remedy_run=True)
    assert guard_remedy_deferral(cause, remedy, history, incident_names_remedy=True)


def test_cause_without_remedy_is_not_limited():
    assert guard_remedy_deferral("disk full", "npm run build:plugin", ["disk full"] * 5)
