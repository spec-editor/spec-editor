""""""

import hashlib
import json
import os
import subprocess
import sys

import pytest

from src.build_hotfix import apply_build_hotfix
from src.hotfix_restart import HotfixProcess, restart_hotfix_processes
from src.tracing import implements_module, verifies

implements_module(
    "COM-2541", note="apply_build_hotfix applies, self-checks, rolls back, journals."
)


POLICY = {"roles": ["owner"], "paths": ["pkg"]}


def _patch(old, new):
    return f"--- a/pkg/mod.py\n+++ b/pkg/mod.py\n@@ -1 +1 @@\n-{old}\n+{new}\n"


@pytest.fixture
def roots(tmp_path):
    out = []
    for name in ("build", "tree"):
        d = tmp_path / name / "pkg"
        d.mkdir(parents=True)
        (d / "mod.py").write_bytes(b"VALUE = 1\n")
        (d / "__init__.py").write_bytes(b"")
        out.append(tmp_path / name)
    return out


def _run(roots, patch, role="owner", modules=("pkg.mod",)):
    events = []
    res = apply_build_hotfix(
        patch,
        role=role,
        policy=POLICY,
        build_root=roots[0],
        tree_root=roots[1],
        modules=modules,
        emit=lambda k, p: events.append((k, dict(p))),
    )
    return res, events


def _bytes(roots):
    return [(r / "pkg/mod.py").read_bytes() for r in roots]


@verifies(
    "COM-2541", note="E1: real import + named tests in a subprocess, one applied event."
)
def test_success_self_check_runs_in_subprocess_and_journals_hashes(roots, tmp_path):
    """"""
    marker = tmp_path / "selfcheck.json"
    (roots[0] / "test_selfcheck.py").write_text(
        "import json, os\n"
        "from pkg.mod import VALUE\n"
        "def test_value():\n"
        "    assert VALUE == 2\n"
        f"    open({str(marker)!r}, 'w').write(json.dumps({{'pid': os.getpid(), 'value': VALUE}}))\n"
    )
    commands, events = [], []

    def run(cmd, **kw):
        commands.append(list(cmd))
        return subprocess.run(cmd, **kw)

    res = apply_build_hotfix(
        _patch("VALUE = 1", "VALUE = 2"),
        role="owner",
        policy=POLICY,
        build_root=roots[0],
        tree_root=roots[1],
        modules=["pkg.mod"],
        tests=["test_selfcheck.py"],
        emit=lambda k, p: events.append((k, dict(p))),
        run=run,
    )
    assert res.status == "applied"
    assert _bytes(roots) == [b"VALUE = 2\n"] * 2
    # A real import of the patched module and the named tests ran as subprocesses.
    import_cmd = next(c for c in commands if c[:2] == [sys.executable, "-c"])
    assert "importlib" in import_cmd[2] and import_cmd[3:] == ["pkg.mod"]
    assert [sys.executable, "-m", "pytest", "-q", "test_selfcheck.py"] in commands
    ran = json.loads(marker.read_text())
    assert ran["value"] == 2 and ran["pid"] != os.getpid()
    # Exactly one build/hotfix-applied event carries the files and their hashes.
    assert events == [
        (
            "build/hotfix-applied",
            {
                "files": ["pkg/mod.py"],
                "hashes": {"pkg/mod.py": hashlib.sha256(b"VALUE = 2\n").hexdigest()},
            },
        )
    ]
    assert res.hashes == events[0][1]["hashes"]


@verifies("COM-2541", note="A1: byte-exact rollback, no restart, one failure event.")
def test_failed_self_check_restores_bytes_restarts_nothing_and_journals_once(roots):
    """"""
    before = {
        p: p.read_bytes() for r in roots for p in sorted(r.rglob("*")) if p.is_file()
    }
    procs = [HotfixProcess("mcp", 11, frozenset({"pkg.mod"}))]
    restarted, events = [], []
    res = apply_build_hotfix(
        _patch("VALUE = 1", "VALUE = ("),
        role="owner",
        policy=POLICY,
        build_root=roots[0],
        tree_root=roots[1],
        modules=["pkg.mod"],
        emit=lambda k, p: events.append((k, dict(p))),
        restart=lambda mods, ok: restart_hotfix_processes(
            procs, mods, ok, restarted.append
        ),
    )
    assert res.status == "failed"
    after = {
        p: p.read_bytes() for r in roots for p in sorted(r.rglob("*")) if p.is_file()
    }
    assert after == before
    assert restarted == [] and res.restarted == []
    assert len(events) == 1
    kind, payload = events[0]
    assert kind == "build/hotfix-failed"
    assert payload["files"] == ["pkg/mod.py"]
    assert "SyntaxError" in payload["error"]


def test_failed_apply_changes_nothing(roots):
    res, events = _run(roots, _patch("VALUE = 9", "VALUE = 2"))
    assert res.status == "failed"
    assert _bytes(roots) == [b"VALUE = 1\n"] * 2
    assert [k for k, _ in events] == ["build/hotfix-failed"]


def test_refused_role_touches_nothing(roots):
    res, events = _run(roots, _patch("VALUE = 1", "VALUE = 2"), role="coder")
    assert res.status == "refused"
    assert _bytes(roots) == [b"VALUE = 1\n"] * 2
    assert [k for k, _ in events] == ["build/hotfix-refused"]


def test_restart_gets_self_check_verdict(roots):
    calls = []
    apply_build_hotfix(
        _patch("VALUE = 1", "VALUE = ("),
        role="owner",
        policy=POLICY,
        build_root=roots[0],
        tree_root=roots[1],
        modules=["pkg.mod"],
        emit=lambda k, p: None,
        restart=lambda m, ok: calls.append((m, ok)) or [],
    )
    assert calls == [(["pkg.mod"], False)]
