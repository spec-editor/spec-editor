""""""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from src.dispatcher_release import export_frontend
from src.journal import JournalReader
from src.tracing import implements_module, verifies

implements_module(
    "REQ-218",
    note="a promotion re-exports the frontend and writes the promoted revision marker.",
)


@verifies("REQ-218", note="each export journals its promoted revision.")
def test_served_frontend_revision_matches_promoted(tmp_path):
    """"""
    frontend = tmp_path / "packages" / "frontend"
    (frontend / "out").mkdir(parents=True)
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw["env"]["SPEC_NEXT_BUILD_ID"]))

    out = export_frontend(tmp_path, "abc123", run=run)
    assert calls == [(["npm", "run", "export"], "abc123")]
    assert (out / "revision.txt").read_text() == "abc123"
    events = list(JournalReader(tmp_path).iter_events(kinds=["frontend/exported"]))
    assert len(events) == 1
    assert events[0].payload["revision"] == "abc123"
    assert events[0].payload["frontend"] == str(frontend)


@pytest.mark.parametrize("command", ["build", "export"])
@verifies("REQ-218", note="npm export and make's build use the promoted ID.")
def test_static_export_hooks_stamp_the_promoted_build(tmp_path, command):
    """"""
    repo = Path(__file__).resolve().parents[1]
    frontend = tmp_path / "packages/frontend"
    frontend.mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    for name in ("package.json", "next.config.js"):
        shutil.copyfile(repo / "packages/frontend" / name, frontend / name)
    shutil.copyfile(
        repo / "scripts/stamp-frontend-revision.mjs",
        tmp_path / "scripts/stamp-frontend-revision.mjs",
    )
    revision = "promoted-snapshot-1328"
    (tmp_path / ".blue-revision.json").write_text(json.dumps({"revision": revision}))
    env = dict(os.environ)
    for key in ("SPEC_NEXT_BUILD_ID", "DEPLOY_SNAPSHOT_REVISION_ID", "STATIC_EXPORT"):
        env.pop(key, None)
    env["SPEC_NEXT_DIST_DIR"] = "build-cache"
    if command == "build":
        env["STATIC_EXPORT"] = "1"  # make build-frontend
    script = (
        "const c = require('./next.config.js');"
        "c.generateBuildId().then(id => process.stdout.write(JSON.stringify("
        "{id, revision: c.env.NEXT_PUBLIC_BUILD_REVISION})))"
    )
    result = subprocess.run(
        ["node", "-e", script],
        cwd=frontend,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    built = json.loads(result.stdout)
    assert built == {"id": revision, "revision": revision}
    (frontend / "build-cache").mkdir()
    (frontend / ".next").mkdir()
    (frontend / ".next/BUILD_ID").write_text(built["id"] + "\n")
    (frontend / "build-cache/revision.txt").write_text("previous-revision")
    subprocess.run(
        ["npm", "run", f"post{command}"],
        cwd=frontend,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert (frontend / "build-cache/revision.txt").read_text() == revision


@pytest.mark.parametrize("fails", [False, True], ids=["success", "build-failure"])
@verifies("REQ-218", note="a changed frontend is exported within the promotion.")
def test_promotion_exports_before_restarting_the_loop(tmp_path, fails):
    """"""
    from src.dispatcher import Dispatcher, ProcessOps, PromotionState, apply_promotion

    frontend = tmp_path / "packages/frontend"
    (frontend / "out").mkdir(parents=True)
    (frontend / "src").mkdir()
    (frontend / "src/index.tsx").write_text("promoted frontend")
    (frontend / "out/revision.txt").write_text("previous-revision")
    actions = []

    def run(cmd, **kw):
        assert (kw["cwd"] / "src/index.tsx").read_text() == "promoted frontend"
        assert kw["env"]["SPEC_NEXT_BUILD_ID"] == "promoted-1328"
        actions.append("export")
        if fails:
            raise subprocess.CalledProcessError(1, cmd)

    def start(kind):
        assert (frontend / "out/revision.txt").read_text() == "promoted-1328"
        actions.append("start")
        return 123

    dispatcher = Dispatcher(
        ProcessOps(lambda kind: 1, start, lambda kind: actions.append("stop")),
        lambda event, payload: None,
    )
    state = PromotionState()

    def promote():
        return apply_promotion(
            dispatcher,
            state,
            released=True,
            loop_idle=True,
            export_frontend=lambda: export_frontend(tmp_path, "promoted-1328", run=run),
        )

    if fails:
        with pytest.raises(subprocess.CalledProcessError) as failure:
            promote()
        assert actions == ["export"]
        assert (frontend / "out/revision.txt").read_text() == "previous-revision"
    else:
        assert promote()
        assert actions == ["export", "stop", "start"]
    events = list(
        JournalReader(tmp_path).iter_events(
            kinds=["frontend/exported", "frontend/export_failed"]
        )
    )
    assert len(events) == 1
    assert events[0].kind == (
        "frontend/export_failed" if fails else "frontend/exported"
    )
    assert events[0].payload["revision"] == "promoted-1328"
    if fails:
        assert events[0].payload["cause"] == str(failure.value)


@pytest.mark.parametrize("failure", ["missing-npm", "marker-write"])
@verifies("REQ-218", note="launch and marker failures retain their cause.")
def test_export_journals_filesystem_failure(tmp_path, failure):
    """"""
    frontend = tmp_path / "packages/frontend"
    (frontend / "out/revision.txt").mkdir(parents=True)

    def run(cmd, **kwargs):
        if failure == "missing-npm":
            raise FileNotFoundError("npm is unavailable")

    with pytest.raises(OSError) as error:
        export_frontend(tmp_path, "promoted-snapshot", run=run)
    events = list(
        JournalReader(tmp_path).iter_events(
            kinds=["frontend/exported", "frontend/export_failed"]
        )
    )
    assert len(events) == 1
    assert events[0].kind == "frontend/export_failed"
    assert events[0].payload["revision"] == "promoted-snapshot"
    assert events[0].payload["cause"] == str(error.value)


@verifies("REQ-218", note="the UI serves the new export after each promotion.")
def test_ui_serves_the_promoted_revision_marker(tmp_path):
    """"""
    from io import BytesIO
    from types import SimpleNamespace

    from src.cli.commands_ui import _UiHandler

    frontend = tmp_path / "packages/frontend"
    out = frontend / "out"
    out.mkdir(parents=True)

    def run(cmd, **kwargs):
        revision = kwargs["env"]["SPEC_NEXT_BUILD_ID"]
        (out / "index.html").write_text(
            '<html><head></head><body><script id="__NEXT_DATA__" '
            f'type="application/json">{json.dumps({"buildId": revision})}</script>'
            "</body></html>"
        )

    def get(path):
        # Exercise HTTP parsing and serving without requiring a listening port.
        response = BytesIO()
        connection = SimpleNamespace(
            makefile=lambda *args: BytesIO(f"GET {path} HTTP/1.0\r\n\r\n".encode()),
            sendall=response.write,
        )
        _UiHandler(connection, ("127.0.0.1", 0), None, directory=str(out))
        headers, _, body = response.getvalue().partition(b"\r\n\r\n")
        assert headers.startswith(b"HTTP/1.0 200 OK")
        return body.decode()

    for revision in ("promoted-snapshot-1328", "promoted-snapshot-1329"):
        export_frontend(tmp_path, revision, run=run)
        assert get("/revision.txt") == revision
        assert json.dumps({"buildId": revision}) in get("/")


@verifies("REQ-218", note="real child import and export selection across promotion.")
def test_live_ui_loads_each_promoted_build_from_a_working_checkout(
    tmp_path, monkeypatch
):
    """"""
    from types import SimpleNamespace

    from src.cli import frontend_bundle
    from src.config.project_registry import project_ports
    from src.mcp import supervisor

    probe = tmp_path / "launch.json"
    monkeypatch.setenv("UI_LAUNCH_PROBE", str(probe))
    launcher = """
import json, os, sys
from pathlib import Path
from src.cli.frontend_bundle import locate_frontend_bundle
Path(os.environ["UI_LAUNCH_PROBE"]).write_text(json.dumps({
    "source": str(Path(__file__).resolve().parents[1]),
    "bundle": str(locate_frontend_bundle()),
    "project": sys.argv[sys.argv.index("-p") + 1],
}))
"""
    roots = [tmp_path / name for name in ("checkout", "before", "promoted")]
    for root in roots:
        (root / "src" / "cli").mkdir(parents=True)
        (root / "src" / "__init__.py").touch()
        (root / "src" / "tracing.py").write_text(
            "def implements(*_a, **_kw):\n"
            "    return lambda fn: fn\n"
            "def implements_module(*_a, **_kw):\n"
            "    return None\n"
        )
        (root / "src" / "cli" / "__init__.py").touch()
        (root / "src" / "main.py").write_text(launcher)
        shutil.copyfile(
            frontend_bundle.__file__, root / "src" / "cli" / "frontend_bundle.py"
        )
        bundle = root / "packages" / "frontend" / "out"
        bundle.mkdir(parents=True)
        (bundle / "index.html").write_text(root.name)

    checkout, *builds = roots
    shutil.copyfile(tmp_path / "project.yaml", checkout / "project.yaml")
    mcp_port = project_ports(checkout)["mcp"]
    monkeypatch.chdir(checkout)
    monkeypatch.setenv(frontend_bundle.ENV_VAR, str(checkout / "packages/frontend/out"))
    for build in builds:
        env = {"SPEC_EDITOR_BLUE_ROOT": str(build), "PYTHONPATH": str(build)}
        monkeypatch.setattr(
            "src.extensions.registry.get_extension",
            lambda name: SimpleNamespace(blue_launch_env=lambda project: env),
        )
        child = supervisor.spawn_live_ui(".", mcp_port)
        assert child.wait(timeout=15) == 0
        assert json.loads(probe.read_text()) == {
            "source": str(build),
            "bundle": str(build / "packages/frontend/out"),
            "project": str(checkout),
        }


@verifies(
    "COM-1980",
    "REQ-218",
    note="skips static export when frontend inputs are unchanged and output is valid.",
)
def test_export_frontend_skips_when_inputs_unchanged(tmp_path):
    frontend = tmp_path / "packages" / "frontend"
    (frontend / "src").mkdir(parents=True)
    (frontend / "src" / "index.tsx").write_text(
        "export default function App() { return null; }\n"
    )
    (frontend / "package.json").write_text('{"name": "frontend"}\n')
    (tmp_path / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "ui-presentation.json").write_text('{"theme": "default"}\n')
    out = frontend / "out"

    calls = []

    def run(cmd, **kw):
        revision = kw["env"]["SPEC_NEXT_BUILD_ID"]
        calls.append((cmd, revision))
        out.mkdir(parents=True, exist_ok=True)
        (out / "index.html").write_text(f"<html><body>{revision}</body></html>")

    # First build runs static export.
    result = export_frontend(tmp_path, "rev-1", run=run)
    assert result == out
    assert calls == [(["npm", "run", "export"], "rev-1")]
    assert (out / "revision.txt").read_text() == "rev-1"

    # Touching excluded build cache does not invalidate frontend inputs.
    (frontend / ".next").mkdir(exist_ok=True)
    (frontend / ".next" / "trace").write_text("cache")

    # Unchanged inputs with valid output skips rebuild and updates revision.txt.
    result = export_frontend(tmp_path, "rev-2", run=run)
    assert result == out
    assert calls == [(["npm", "run", "export"], "rev-1")]
    assert (out / "revision.txt").read_text() == "rev-2"

    skipped = list(
        JournalReader(tmp_path).iter_events(kinds=["frontend/export_skipped"])
    )
    assert len(skipped) == 1
    assert skipped[0].payload["revision"] == "rev-2"
    assert skipped[0].payload["reused"] is True
    assert skipped[0].payload["input_hash"]

    # Changing a frontend input forces a rebuild.
    (frontend / "src" / "index.tsx").write_text(
        "export default function App() { return 'v2'; }\n"
    )
    result = export_frontend(tmp_path, "rev-3", run=run)
    assert result == out
    assert calls == [
        (["npm", "run", "export"], "rev-1"),
        (["npm", "run", "export"], "rev-3"),
    ]
    assert (out / "revision.txt").read_text() == "rev-3"

    # Missing/invalid output forces a rebuild even when inputs are unchanged.
    (out / "index.html").unlink()
    result = export_frontend(tmp_path, "rev-4", run=run)
    assert result == out
    assert calls == [
        (["npm", "run", "export"], "rev-1"),
        (["npm", "run", "export"], "rev-3"),
        (["npm", "run", "export"], "rev-4"),
    ]
    assert (out / "revision.txt").read_text() == "rev-4"

    exported = list(JournalReader(tmp_path).iter_events(kinds=["frontend/exported"]))
    assert [e.payload["revision"] for e in exported] == ["rev-1", "rev-3", "rev-4"]
    assert all(e.payload["reused"] is False for e in exported)
