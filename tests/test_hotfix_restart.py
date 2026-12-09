""""""

import json
import subprocess
import sys

import psutil
from click.testing import CliRunner

from src.hotfix_restart import (
    HotfixProcess,
    discover_hotfix_processes,
    import_closure,
    restart_hotfix_processes,
)
from src.tracing import implements_module, verifies

implements_module(
    "COM-2542", note="restart_hotfix_processes restarts only affected processes."
)


PROCS = [
    HotfixProcess("mcp", 11, frozenset({"src.mcp.server", "src.storage"})),
    HotfixProcess("loop", 22, frozenset({"src.dispatcher"})),
    HotfixProcess("ui", 33, frozenset({"src.ui.app"})),
]


def test_restarts_only_processes_loading_changed_modules():
    restarted, events = [], []
    names = restart_hotfix_processes(
        PROCS,
        ["src.storage"],
        True,
        restarted.append,
        lambda k, p: events.append((k, p)),
    )
    assert names == ["mcp"]
    assert [p.pid for p in restarted] == [11]
    assert events == [
        ("build/hotfix-restarted", {"processes": ["mcp"], "modules": ["src.storage"]})
    ]


@verifies(
    "COM-2542",
    note="real processes: the affected one gets a new pid, others keep theirs.",
)
def test_only_affected_live_processes_restart_and_others_keep_their_pids():
    """"""
    loads = {
        "mcp": {"src.mcp.server", "src.storage"},
        "loop": {"src.dispatcher"},
        "ui": {"src.ui.app"},
    }
    spawn = lambda: subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"]
    )
    live = {name: spawn() for name in loads}
    try:
        before = {name: p.pid for name, p in live.items()}
        procs = [HotfixProcess(n, live[n].pid, frozenset(m)) for n, m in loads.items()]

        def restart(proc):
            live[proc.name].terminate()
            live[proc.name].wait(timeout=10)
            live[proc.name] = spawn()

        names = restart_hotfix_processes(procs, ["src.storage"], True, restart)
        assert names == ["mcp"]
        after = {name: p.pid for name, p in live.items()}
        assert after["mcp"] != before["mcp"]
        assert {n: after[n] for n in ("loop", "ui")} == {
            n: before[n] for n in ("loop", "ui")
        }
        assert all(p.poll() is None for p in live.values())
    finally:
        for p in live.values():
            p.kill()
            p.wait(timeout=10)


def test_failed_self_check_restarts_nothing():
    restarted, events = [], []
    names = restart_hotfix_processes(
        PROCS,
        ["src.storage", "src.dispatcher"],
        False,
        restarted.append,
        lambda k, p: events.append(k),
    )
    assert names == [] and restarted == [] and events == []


def test_no_matching_process_restarts_nothing():
    restarted = []
    assert restart_hotfix_processes(PROCS, ["src.other"], True, restarted.append) == []
    assert restarted == []


_SOURCES = {
    "pkg/__init__.py": "",
    "pkg/storage.py": "VALUE = 1\n",
    "pkg/dispatcher.py": "X = 1\n",
    "pkg/server.py": "import time\n\n\ndef main():\n    from pkg import storage\n\n\nwhile True:\n    time.sleep(1)\n",
    "pkg/loop.py": "import time\nimport pkg.dispatcher\n\nwhile True:\n    time.sleep(1)\n",
}


def _tree(root):
    for rel, text in _SOURCES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return root


def test_import_closure_includes_lazy_imports_and_parent_packages(tmp_path):
    root = _tree(tmp_path)
    assert import_closure(root, "pkg.server") == {"pkg", "pkg.server", "pkg.storage"}
    assert import_closure(root, "pkg.loop") == {"pkg", "pkg.loop", "pkg.dispatcher"}


@verifies(
    "COM-2542", note="`spec-editor build hotfix` with real processes: after a green"
)
def test_cli_hotfix_restarts_only_live_processes_loading_the_changed_module(
    tmp_path, monkeypatch
):
    """
    self-check the process loading the patched module gets a new pid, the other keeps its pid."""
    from src.cli.commands import cli

    build, tree = _tree(tmp_path / "build"), _tree(tmp_path / "tree")
    patch = tmp_path / "fix.patch"
    patch.write_text(
        "--- a/pkg/storage.py\n+++ b/pkg/storage.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n"
    )
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"roles": ["owner"], "paths": ["pkg"]}))
    events = []
    monkeypatch.setattr(
        "src.journal.context.emit",
        lambda kind, payload, **kw: events.append((kind, payload)),
    )
    spawn = lambda mod: subprocess.Popen([sys.executable, "-m", mod], cwd=build)
    server, loop = spawn("pkg.server"), spawn("pkg.loop")
    try:
        before = {p.name: p.pid for p in discover_hotfix_processes(build)}
        assert before == {"pkg.server": server.pid, "pkg.loop": loop.pid}
        result = CliRunner().invoke(
            cli,
            [
                "build",
                "hotfix",
                str(patch),
                "--role",
                "owner",
                "--policy",
                str(policy),
                "--build",
                str(build),
                "--tree",
                str(tree),
                "--module",
                "pkg.storage",
                "--path",
                str(tmp_path),
            ],
        )
        assert result.exit_code == 0, result.output
        assert "restarted: pkg.server" in result.output
        after = {p.name: p.pid for p in discover_hotfix_processes(build)}
        assert after["pkg.server"] != server.pid and server.wait(timeout=10) is not None
        assert after["pkg.loop"] == loop.pid and loop.poll() is None
        assert [k for k, _ in events] == [
            "build/hotfix-applied",
            "build/hotfix-restarted",
        ]
        restarted = {k: v for k, v in events[1][1].items() if k != "build_revision"}
        assert restarted == {"processes": ["pkg.server"], "modules": ["pkg.storage"]}
    finally:
        for proc in discover_hotfix_processes(build):
            live = psutil.Process(proc.pid)
            live.kill()
            live.wait(timeout=10)
        for proc in (server, loop):
            proc.kill()
            proc.wait(timeout=10)
