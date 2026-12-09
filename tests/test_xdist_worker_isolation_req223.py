"""Exercise the actual xdist scheduler and worker interpreters."""

import json
import os
import re
import subprocess
import sys
from importlib.util import cache_from_source
from pathlib import Path
from xml.etree import ElementTree

import pytest

from src.tracing import implements_module, verifies
from tests import installation_isolation as isolation
from tests.installation_isolation import installation_snapshot

implements_module("REQ-223")


pytest_plugins = ["pytester"]
_REPO = Path(__file__).resolve().parents[1]
_CODEX_RUNTIME_FILES = (
    "codex/account/coder-policy-123-session.json",
    "codex/account/coder-policy-123-session.audit",
    "codex/account/sessions/2026/10/25/rollout-session.jsonl",
    "codex/account/shell_snapshots/session.123.sh",
    "codex/account/thread-writer-locks/session.lock",
    "codex/account/tmp/arg0-macos/codex-arg0session/.lock",
    "codex/account/.tmp/git-ignR4c/HEAD",
)
_REVISION_ROOT = f"builds/spec-editor2/revisions/{'4f' * 32}"
_BUILD_SOURCES = (
    f"{_REVISION_ROOT}/src/req202_core_probe.py",
    f"{_REVISION_ROOT}/plugins/example/src/req202_plugin_probe.py",
)
_BUILD_BYTECODE_FILES = tuple(cache_from_source(path) for path in _BUILD_SOURCES)
_STAND_QUEUE_FILES = tuple(
    f"stands/spec-editor2-7c622417264b/green/queue/coding-smoke/{state}/"
    f"coding-deploy-smoke-{'35' * 16}{suffix}.json"
    for state, suffix in (("pending", ""), ("in_progress", ""), ("done", ".result"))
)
_INSTALLATION_RUNTIME_FILES = (
    *_CODEX_RUNTIME_FILES,
    *_BUILD_BYTECODE_FILES,
    *_STAND_QUEUE_FILES,
)

_BOOTSTRAP_PROBE = """
import json
import os
import sys
from pathlib import Path

class SourceImportProbe:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "src":
            worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
            record = Path(os.environ["ISOLATION_RECORDS"]) / f"bootstrap-{worker}.json"
            keys = ("SPEC_EDITOR_HOME", "SPEC_EDITOR_LOOP_STATE_DIR", "SPEC_EDITOR_PROJECT", "TMPDIR", "npm_config_cache")
            observed = {key: os.environ.get(key) for key in keys}
            observed["project_manifest"] = (Path(observed["SPEC_EDITOR_PROJECT"]) / "project.yaml").read_text()
            record.write_text(json.dumps(observed))
        return None

sys.meta_path.insert(0, SourceImportProbe())
"""

_PROBES = """
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests import installation_isolation as isolation

# Isolation must already be active during collection, before any fixture.
assert os.environ["SPEC_EDITOR_HOME"] == isolation._ENV["SPEC_EDITOR_HOME"]

@pytest.mark.parametrize("n", range(12))
def test_worker_state(n, tmp_path, tmp_path_factory, _session_project, worker_port):
    from src.storage import filesystem
    from tests.test_e2e_views import _free_port as browser_port

    records = Path(os.environ["ISOLATION_RECORDS"])
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    pid = os.getpid()
    root = Path(isolation._ROOT).resolve()
    storage = filesystem.shared_storage(_session_project)
    assert filesystem.shared_storage(_session_project) is storage
    assert filesystem._shared_storage_lock.acquire(timeout=2)
    try:
        # Hold the singleton lock across a rendezvous of all four processes.
        # A lock shared between workers would prevent the rendezvous.
        (records / f"ready-{worker}").touch()
        expected = 4 if worker != "main" else 1
        deadline = time.monotonic() + 30
        while len(list(records.glob("ready-*"))) < expected:
            assert time.monotonic() < deadline, "workers share a lock or cannot start"
            time.sleep(0.02)

        paths = [Path(os.environ[key]).resolve() for key in
                 ("SPEC_EDITOR_HOME", "SPEC_EDITOR_LOOP_STATE_DIR")]
        paths += [Path(os.environ["SPEC_EDITOR_QUEUE_URL"].removeprefix("file://")).resolve(),
                  Path(os.environ["SPEC_EDITOR_PROJECT"]).resolve(),
                  _session_project.resolve(), tmp_path.resolve(), Path(tempfile.gettempdir()).resolve(),
                  # Not "frontend": it skips without its npm dependencies.
                  isolation.package_workspace("e2e-kit").resolve()]
        assert Path(os.environ["SPEC_EDITOR_PROJECT"]).resolve() == tmp_path.resolve()
        assert Path.cwd() == tmp_path.resolve()
        child_project = subprocess.check_output(
            [sys.executable, "-c",
             "import os; from src.tracing import bind_from_args_or_env; "
             "print(bind_from_args_or_env(env=os.environ))"],
            text=True,
        ).strip()
        assert child_project == str(tmp_path.resolve())
        for path in paths:
            # pytester explicitly supplies --basetemp in the serial run.
            # The bound installation home is created under the same basetemp.
            basetemp = tmp_path_factory.getbasetemp().resolve()
            assert path.is_relative_to(root) or (worker == "main" and path.is_relative_to(basetemp))
            path.mkdir(parents=True, exist_ok=True)
            sentinel = path / "worker-owner"
            if sentinel.exists():
                assert sentinel.read_text() == str(pid)
            sentinel.write_text(str(pid))
        ports = [worker_port(), isolation.allocate_worker_port(), browser_port()]
        (records / f"probe-{worker}-{n}.json").write_text(json.dumps({
            "worker": worker, "pid": pid, "root": str(root),
            "paths": [str(path) for path in paths], "ports": ports,
            "storage": id(storage), "lock": id(filesystem._shared_storage_lock),
        }))
    finally:
        filesystem._shared_storage_lock.release()
"""

_SERIAL = """
import os
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.serial

@pytest.mark.parametrize("n", range(6))
def test_serial_group(n):
    records = Path(os.environ["ISOLATION_RECORDS"])
    # Exclusive creation fails if any marked tests overlap across suites.
    lock = records / "serial-running"
    with lock.open("x"):
        try:
            time.sleep(0.01)
            with (records / "serial-workers").open("a") as stream:
                stream.write(os.environ.get("PYTEST_XDIST_WORKER", "main") + "\\n")
        finally:
            lock.unlink()
"""


def _prepare(pytester, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(_REPO))
    # An outer xdist worker must not masquerade as an inner serial worker.
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    pytester.makeconftest((_REPO / "conftest.py").read_text())
    pytester.makeini("[pytest]\naddopts = --dist=loadgroup\nasyncio_mode = auto\n")


def _outcomes(path):
    cases = ElementTree.parse(path).findall(".//testcase")
    return {
        (
            case.attrib["classname"],
            # pytest 9.2 closes a bracket after the group: ``test[0]@serial]``.
            re.sub(r"@serial\]?$", "", case.attrib["name"]),
        ): "failed"
        if case.find("failure") is not None
        else "error"
        if case.find("error") is not None
        else "skipped"
        if case.find("skipped") is not None
        else "passed"
        for case in cases
    }


@pytest.mark.parametrize("workers", [0, 2])
def test_isolation_precedes_application_imports(pytester, monkeypatch, workers):
    import yaml

    _prepare(pytester, monkeypatch)
    monkeypatch.setenv("ISOLATION_RECORDS", str(pytester.path))
    inherited = pytester.path / "inherited-installation"
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(inherited / "home"))
    monkeypatch.setenv("SPEC_EDITOR_PROJECT", str(inherited / "project"))
    pytester.makeconftest(_BOOTSTRAP_PROBE + (_REPO / "conftest.py").read_text())
    pytester.makepyfile("def test_bootstrap(): pass\n")
    result = pytester.runpytest_subprocess(
        "-n", str(workers), "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(passed=1)
    records = sorted(pytester.path.glob("bootstrap-*.json"))
    assert len(records) == workers + 1
    for record in records:
        env = json.loads(record.read_text())
        root = Path(env["SPEC_EDITOR_HOME"]).parent.resolve()
        assert root != inherited.resolve()
        for key in (
            "SPEC_EDITOR_HOME",
            "SPEC_EDITOR_LOOP_STATE_DIR",
            "SPEC_EDITOR_PROJECT",
            "TMPDIR",
            "npm_config_cache",
        ):
            assert Path(env[key]).resolve().is_relative_to(root)
        # Session cleanup removes the root before the parent resumes. Inspect
        # the manifest captured by the child before application imports.
        manifest = yaml.safe_load(env["project_manifest"])
        worker = record.stem.removeprefix("bootstrap-")
        assert manifest["key"] == f"t-{worker}"
        assert manifest["id"]


@pytest.mark.parametrize("workers", [0, 2])
def test_imports_leave_shared_sources_untouched(pytester, monkeypatch, workers):
    _prepare(pytester, monkeypatch)
    source = pytester.path / "shared-source"
    source.mkdir()
    (source / "isolation_import_probe.py").write_text("VALUE = 223\n")
    child = (
        f"import sys; sys.path.insert(0, {str(source)!r}); "
        "import isolation_import_probe"
    )
    pytester.makepyfile(
        "import sys\n"
        f"sys.path.insert(0, {str(source)!r})\n"
        "import isolation_import_probe\n"
        "import subprocess\n"
        "def test_import():\n"
        "    assert isolation_import_probe.VALUE == 223\n"
        f"    subprocess.run([sys.executable, '-c', {child!r}], check=True)\n"
    )
    result = pytester.runpytest_subprocess(
        "-n", str(workers), "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(passed=1)
    assert sorted(path.name for path in source.iterdir()) == [
        "isolation_import_probe.py"
    ]


@pytest.mark.parametrize("workers", [0, 2])
def test_collection_and_session_fixtures_use_worker_project(
    pytester, monkeypatch, workers
):
    """Relative writes must be isolated before function fixtures can run."""
    _prepare(pytester, monkeypatch)
    monkeypatch.setenv("ISOLATION_RECORDS", str(pytester.path))
    pytester.makepyfile(
        "import json, os, subprocess, sys\n"
        "from pathlib import Path\n"
        "import pytest\n"
        "from tests import installation_isolation as isolation\n"
        "project = Path(os.environ['SPEC_EDITOR_PROJECT'])\n"
        "worker = os.environ.get('PYTEST_XDIST_WORKER', 'main')\n"
        "Path('collection-write').write_text(worker)\n"
        "subprocess.run([sys.executable, '-c', "
        "\"from pathlib import Path; Path('child-write').touch()\"], check=True)\n"
        "record = Path(os.environ['ISOLATION_RECORDS']) / f'collection-{worker}.json'\n"
        "record.write_text(json.dumps({'cwd': str(Path.cwd()), 'project': str(project)}))\n"
        "@pytest.fixture(scope='session', autouse=True)\n"
        "def session_writer():\n"
        "    assert Path.cwd() == project\n"
        "    Path('session-write').touch()\n"
        "    yield\n"
        "    assert Path.cwd() == project\n"
        "    Path('session-teardown-write').touch()\n"
        "    assert Path('session-teardown-write').is_file()\n"
        "    record.with_name(f'teardown-{worker}.txt').write_text(str(project))\n"
        "def test_probe():\n"
        "    assert (project / 'collection-write').read_text() == worker\n"
        "    assert (project / 'child-write').is_file()\n"
        "    assert (project / 'session-write').is_file()\n"
    )
    result = pytester.runpytest_subprocess(
        "-n", str(workers), "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(passed=1)
    records = sorted(pytester.path.glob("collection-*.json"))
    assert len(records) == max(workers, 1)
    projects = []
    for record in records:
        observed = json.loads(record.read_text())
        assert observed["cwd"] == observed["project"]
        projects.append(Path(observed["project"]))
    assert len(set(projects)) == len(projects)
    # Cleanup removes worker roots before runpytest_subprocess returns.
    teardowns = list(pytester.path.glob("teardown-*.txt"))
    assert len(teardowns) == 1
    assert Path(teardowns[0].read_text()) in projects
    for name in (
        "collection-write",
        "child-write",
        "session-write",
        "session-teardown-write",
    ):
        assert not (pytester.path / name).exists()


def test_next_type_setup_leaves_shared_sources_untouched(tmp_path):
    """Run the same TypeScript setup as Next's dev server, without a socket."""
    import shutil
    import subprocess

    from tests import installation_isolation as isolation

    node = shutil.which("node")
    source = _REPO / "packages/frontend"
    if node is None or not (source / "node_modules/next").is_dir():
        pytest.skip("Node.js and frontend dependencies are required")
    generated = ("tsconfig.json", "next-env.d.ts")
    before = {name: (source / name).read_bytes() for name in generated}
    workspace = tmp_path / "frontend"
    shutil.copytree(isolation.package_workspace("frontend"), workspace, symlinks=True)
    assert workspace.is_relative_to(Path(isolation._ROOT))
    (workspace / "tsconfig.json").write_text("{}\n")
    (workspace / "next-env.d.ts").write_text("// stale generated declarations\n")
    # The caller runs inside the copy, with the same distDir as the UI tests.
    result = subprocess.run(
        [
            node,
            "-e",
            "require('next/dist/lib/verify-typescript-setup').verifyTypeScriptSetup({"
            "dir: process.cwd(), distDir: '.next', cacheDir: '.next/cache',"
            "intentDirs: ['src/pages'], tsconfigPath: 'tsconfig.json',"
            "typeCheckPreflight: false, disableStaticImages: false,"
            "hasAppDir: false, hasPagesDir: true"
            "}).catch(error => { console.error(error); process.exit(1); });",
        ],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {name: (source / name).read_bytes() for name in generated} == before
    assert (workspace / "tsconfig.json").read_bytes() != before["tsconfig.json"]
    assert (workspace / "next-env.d.ts").is_file()


def test_workers_and_serial_group_match_serial_run(
    pytester, monkeypatch, loopback_listener
):
    _prepare(pytester, monkeypatch)
    core = pytester.path / "core/tests"
    plugin = pytester.path / "plugins/example/tests"
    core.mkdir(parents=True)
    plugin.mkdir(parents=True)
    (core / "test_probes.py").write_text(_PROBES)
    (core / "test_serial_core.py").write_text(_SERIAL)
    (plugin / "test_serial_plugin.py").write_text(_SERIAL)
    home = pytester.path / "fake-home"
    registry = home / ".spec-editor/projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"untouched": true}')
    installation_before = installation_snapshot(registry.parent)
    monkeypatch.setenv("HOME", str(home))

    observations = {}
    for mode, workers in (("serial", 0), ("parallel", 4)):
        records = pytester.path / mode
        records.mkdir()
        monkeypatch.setenv("ISOLATION_RECORDS", str(records))
        result = pytester.runpytest_subprocess(
            "core/tests",
            "plugins/example/tests",
            "-n",
            str(workers),
            "--max-worker-restart=0",
            "-p",
            "no:cacheprovider",
            f"--junitxml={mode}.xml",
            timeout=90,
        )
        result.assert_outcomes(passed=24)
        assert registry.read_bytes() == b'{"untouched": true}'
        assert installation_snapshot(registry.parent) == installation_before
        serial_workers = (records / "serial-workers").read_text().splitlines()
        assert len(serial_workers) == 12
        assert len(set(serial_workers)) == 1
        observations[mode] = [
            json.loads(path.read_text()) for path in records.glob("probe-*.json")
        ]

    assert _outcomes(pytester.path / "serial.xml") == _outcomes(
        pytester.path / "parallel.xml"
    )
    parallel = observations["parallel"]
    assert len(parallel) == 12
    assert len({row["worker"] for row in parallel}) == 4
    assert len({row["pid"] for row in parallel}) == 4
    assert len({row["root"] for row in parallel}) == 4
    assert len({(row["pid"], row["storage"]) for row in parallel}) == 4
    assert len({(row["pid"], row["lock"]) for row in parallel}) == 4
    assert len({port for row in parallel for port in row["ports"]}) == 36
    for row in parallel:
        index = int(row["worker"].removeprefix("gw"))
        assert all(
            20000 + index * 200 <= port < 20200 + index * 200 for port in row["ports"]
        )


@pytest.mark.parametrize(
    "directory",
    ["logs", "builds/revision", "codex", "operator", "stands", "revision/__pycache__"],
)
def test_installation_snapshot_reads_only_registry(tmp_path, monkeypatch, directory):
    home = tmp_path / "installation"
    home.mkdir()
    registry = home / "projects.json"
    registry.write_bytes(b"{}")
    log = home / directory / "live.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"live output")
    original = Path.read_bytes

    def read_registry(path):
        assert path == registry, f"isolation check read a non-registry file: {path}"
        return original(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", read_registry)
        before = installation_snapshot(home)
        log.write_bytes(b"more live output")
        assert installation_snapshot(home) == before
        added = log.with_name("leaked-file")
        added.touch()
        assert installation_snapshot(home)[1] == before[1] | {
            added.relative_to(home).as_posix()
        }
        log.unlink()
        assert log.relative_to(home).as_posix() not in installation_snapshot(home)[1]
        registry.write_bytes(b'{"changed": true}')
        assert installation_snapshot(home)[0] != before[0]
    assert before[1] == frozenset({"projects.json", log.relative_to(home).as_posix()})


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize(
    ("phase", "change"),
    [("collection", "create"), ("teardown", "remove"), ("teardown", "contents")],
)
def test_installation_file_guard(pytester, monkeypatch, workers, phase, change):
    """Catch extra files while allowing live files to grow or disappear."""
    _prepare(pytester, monkeypatch)
    home = pytester.path / "fake-home"
    installation = home / ".spec-editor"
    installation.mkdir(parents=True)
    (installation / "projects.json").write_bytes(b"{}")
    log = installation / "live.log"
    log.write_bytes(b"before")
    monkeypatch.setenv("HOME", str(home))
    operations = {
        "create": f"Path({str(installation / 'leaked-file')!r}).touch()",
        "remove": f"Path({str(log)!r}).unlink(missing_ok=True)",
        "contents": f"Path({str(log)!r}).write_bytes(b'live output')",
    }
    operation = operations[change]
    if phase == "collection":
        body = f"{operation}\ndef test_probe(): pass\n"
    else:
        body = (
            "@pytest.fixture\ndef live_change():\n"
            f"    yield\n    {operation}\n"
            "def test_probe(live_change): pass\n"
        )
    pytester.makepyfile("from pathlib import Path\nimport pytest\n" + body)
    result = pytester.runpytest_subprocess(
        "-n", str(workers), "-p", "no:cacheprovider", timeout=60
    )
    assert (installation / "projects.json").read_bytes() == b"{}"
    if change != "create":
        result.assert_outcomes(passed=1)
        assert result.ret == pytest.ExitCode.OK
        assert "live installation file names changed" not in result.stdout.str()
    else:
        assert result.ret == pytest.ExitCode.TESTS_FAILED
        assert "live installation file names changed" in result.stdout.str()
        assert "added: leaked-file" in result.stdout.str()


@pytest.mark.parametrize("workers", [0, 2])
def test_installation_guard_allows_external_runtime(pytester, monkeypatch, workers):
    """Live imports, deployment queues and Codex work may continue during pytest."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    _prepare(pytester, monkeypatch)
    home = pytester.path / "fake-home"
    installation = home / ".spec-editor"
    installation.mkdir(parents=True)
    registry = installation / "projects.json"
    registry.write_bytes(b"{}")
    for relative in _BUILD_SOURCES:
        source = installation / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("VALUE = 202\n")
    monkeypatch.setenv("HOME", str(home))
    trigger, done = pytester.path / "trigger", pytester.path / "done"
    stop = Event()

    def external_activity():
        while not trigger.exists():
            if stop.wait(0.01):
                return
        for relative in (*_CODEX_RUNTIME_FILES, *_STAND_QUEUE_FILES):
            path = installation / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        # This external interpreter imports real build sources with bytecode
        # enabled, regardless of the test process's isolated environment.
        subprocess.run(
            [
                sys.executable,
                "-E",
                "-c",
                "import importlib.util, sys\n"
                "for path in sys.argv[1:]:\n"
                "    spec = importlib.util.spec_from_file_location('probe', path)\n"
                "    spec.loader.exec_module(importlib.util.module_from_spec(spec))\n",
                *(str(installation / path) for path in _BUILD_SOURCES),
            ],
            check=True,
            capture_output=True,
            timeout=10,
        )
        done.touch()

    pytester.makepyfile(
        "from pathlib import Path\nimport time\n"
        "def test_probe():\n"
        f"    Path({str(trigger)!r}).touch()\n"
        "    deadline = time.monotonic() + 10\n"
        f"    while not Path({str(done)!r}).exists():\n"
        "        assert time.monotonic() < deadline\n"
        "        time.sleep(0.01)\n"
    )
    with ThreadPoolExecutor(max_workers=1) as pool:
        activity = pool.submit(external_activity)
        try:
            result = pytester.runpytest_subprocess(
                "-n", str(workers), "-p", "no:cacheprovider", timeout=60
            )
        finally:
            stop.set()
        activity.result()
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    assert registry.read_bytes() == b"{}"
    assert installation_snapshot(installation)[1] == frozenset(
        ("projects.json", *_BUILD_SOURCES, *_INSTALLATION_RUNTIME_FILES)
    )


@pytest.mark.parametrize("workers", [0, 2])
def test_installation_guard_rejects_test_runtime_writes(pytester, monkeypatch, workers):
    """Even a swallowed direct write to a recognized runtime name fails."""
    _prepare(pytester, monkeypatch)
    home = pytester.path / "fake-home"
    installation = home / ".spec-editor"
    installation.mkdir(parents=True)
    (installation / "projects.json").write_bytes(b"{}")
    for relative in _BUILD_SOURCES:
        source = installation / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("VALUE = 202\n")
    for relative in _INSTALLATION_RUNTIME_FILES:
        (installation / relative).parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    pytester.makepyfile(
        "from pathlib import Path\nimport pytest\n"
        f"@pytest.mark.parametrize('relative', {_INSTALLATION_RUNTIME_FILES!r})\n"
        "def test_probe(relative):\n"
        f"    path = Path({str(installation)!r}) / relative\n"
        "    try:\n"
        "        path.write_bytes(b'test leak')\n"
        "    except AssertionError:\n"
        "        pass\n"
    )
    result = pytester.runpytest_subprocess(
        "-n", str(workers), "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(failed=len(_INSTALLATION_RUNTIME_FILES))
    assert result.ret == pytest.ExitCode.TESTS_FAILED
    assert "test touched the live installation registry" in result.stdout.str()
    assert installation_snapshot(installation)[1] == frozenset(
        ("projects.json", *_BUILD_SOURCES)
    )


@pytest.mark.parametrize(
    "relative",
    [
        "codex/account/config.toml",
        "codex/account/leaked-file",
        "codex/account/__pycache__/leaked.pyc",
        "codex/account/rollout-session.jsonl",
        "codex/account/sessions/rollout-session.jsonl",
        "codex/account/.tmp/git-ignR4c/config",
        "codex/account/.tmp/git-other/HEAD",
        "codex/account/.tmp/git-ign/HEAD",
        f"{_REVISION_ROOT}/src/leaked.py",
        f"{_REVISION_ROOT}/src/__pycache__/leaked.pyc",
        f"{_REVISION_ROOT}/config.toml",
        "builds/revision/src/__pycache__/leaked.cpython-312.pyc",
        "stands/project/green/config.yaml",
        "stands/project/green/queue/leaked-file",
        "stands/project/green/queue/coding-smoke/in_progress/leaked.py",
    ],
)
def test_installation_guard_retains_other_files(monkeypatch, relative):
    from tests import installation_isolation as isolation

    monkeypatch.setattr(
        isolation, "_INITIAL_INSTALLATION_SNAPSHOT", (None, frozenset())
    )
    monkeypatch.setattr(
        isolation, "_FINAL_INSTALLATION_SNAPSHOT", (None, frozenset({relative}))
    )
    # Only the test process's own writes are leaks (COM-1711).
    written = str(Path(isolation._LIVE_REGISTRY) / relative)
    monkeypatch.setattr(isolation, "_OWN_WRITES", [written])
    assert isolation._added_installation_files() == frozenset({relative})


def test_serial_marker_requires_group_scheduler(pytester, monkeypatch):
    _prepare(pytester, monkeypatch)
    pytester.makepyfile("import pytest\n@pytest.mark.serial\ndef test_serial(): pass\n")
    result = pytester.runpytest_subprocess(
        "-n", "2", "--dist=load", "-p", "no:cacheprovider", timeout=60
    )
    assert result.ret != 0
    assert "parallel isolation requires --dist=loadgroup" in result.stderr.str()


def test_serial_marker_rejects_conflicting_group(pytester, monkeypatch):
    _prepare(pytester, monkeypatch)
    pytester.makepyfile(
        "import pytest\n@pytest.mark.serial\n@pytest.mark.xdist_group('other')\n"
        "def test_serial(): pass\n"
    )
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider", timeout=60)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    assert "serial tests must not specify another xdist_group" in result.stderr.str()


@verifies("REQ-223")
def test_private_redis_never_uses_another_process(pytester, monkeypatch):
    """An occupied port must fail before a test can write to another Redis.

    Run real helper processes with a fake network client and port allocator,
    so this ownership regression also runs in sandboxes that deny sockets.

    """
    _prepare(pytester, monkeypatch)
    # The client is fake, so the optional redis package is not needed: this
    # stand-in provides the names the fixture reads in a core-only install.
    pytester.makepyfile(
        redis=(
            "from types import SimpleNamespace\n"
            "class ConnectionError(Exception): pass\n"
            "class TimeoutError(Exception): pass\n"
            "class Redis: from_url = None\n"
            "retry = SimpleNamespace(Retry=lambda *args: None)\n"
            "backoff = SimpleNamespace(NoBackoff=lambda: None)\n"
        )
    )
    records = pytester.path / "records"
    records.mkdir()
    monkeypatch.setenv("ISOLATION_RECORDS", str(records))
    binary = pytester.path / "bin/redis-server"
    binary.parent.mkdir()
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, signal, sys, time\n"
        "from pathlib import Path\n"
        "port = sys.argv[sys.argv.index('--port') + 1]\n"
        "directory = sys.argv[sys.argv.index('--dir') + 1]\n"
        "records = Path(os.environ['ISOLATION_RECORDS'])\n"
        "def stop(*args):\n"
        "    (records / f'stopped-{port}').touch()\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, stop)\n"
        "(records / f'ready-{port}').write_text(json.dumps({\n"
        "    'directory': directory, 'root': os.environ['TMPDIR'],\n"
        "    'port': int(port), 'pid': os.getpid()}))\n"
        "while True: time.sleep(0.01)\n"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")
    pytester.makepyfile(
        "import os\n"
        "from pathlib import Path\n"
        "import pytest\n"
        "import redis\n"
        "@pytest.fixture(scope='session')\n"
        "def worker_port():\n"
        "    base = int(os.environ['SPEC_EDITOR_TEST_PORT_BASE'])\n"
        "    return iter(range(base, base + 200)).__next__\n"
        "class ForeignRedis:\n"
        "    def __init__(self, url, **kwargs):\n"
        "        self.port = url.rsplit(':', 1)[-1]\n"
        "    def ping(self):\n"
        "        ready = Path(os.environ['ISOLATION_RECORDS']) / f'ready-{self.port}'\n"
        "        if not ready.exists(): raise redis.ConnectionError('starting')\n"
        "    def info(self, section): return {'process_id': -1}\n"
        "    def close(self): pass\n"
        "@pytest.fixture(autouse=True)\n"
        "def foreign_listener(monkeypatch):\n"
        "    monkeypatch.setattr(redis.Redis, 'from_url', ForeignRedis)\n"
        "@pytest.mark.parametrize('n', range(2))\n"
        "def test_redis(n, isolated_redis_url):\n"
        "    pytest.fail('must not allow writes to a foreign Redis')\n"
    )
    result = pytester.runpytest_subprocess(
        "-n", "2", "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(errors=2)
    assert result.stdout.str().count("belongs to another Redis instance") >= 2
    started = list(records.glob("ready-*"))
    assert len(started) == 2
    for path in started:
        record = json.loads(path.read_text())
        root = Path(record["root"]).parent.resolve()
        assert Path(record["directory"]).resolve().is_relative_to(root)
        assert (records / f"stopped-{record['port']}").exists()


@verifies("REQ-223", note="the worker's temp project has its own key and id.")
def test_worker_project_identity():
    """"""
    import uuid

    import yaml

    from src.config.project_identity import load_project_identity
    from src.journal.models import JournalEvent
    from src.journal.reader import JournalReader
    from src.journal.store import append_event

    manifest = isolation._PROJECT / "project.yaml"
    before = manifest.read_bytes()
    data = yaml.safe_load(before)
    # Check before loading: the identity loader generates a missing id itself.
    assert data["key"] == isolation._PROJECT_KEY
    assert data["id"] == isolation._PROJECT_ID
    assert uuid.UUID(hex=data["id"]).hex == data["id"]
    identity = load_project_identity(isolation._PROJECT)
    assert manifest.read_bytes() == before
    assert identity.key == isolation._PROJECT_KEY
    assert identity.id == isolation._PROJECT_ID
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    assert identity.key == f"t-{worker}"
    stored = append_event(
        isolation._PROJECT,
        JournalEvent(
            seq=1,
            ts="2026-09-18T10:00:00.000Z",
            kind="run/start",
            run_id=identity.id,
            payload={"worker": worker},
        ),
    )
    assert stored.seq >= 1
    events = list(JournalReader(isolation._PROJECT).iter_events(run_id=identity.id))
    assert stored in events
    assert stored.payload["worker"] == worker
    assert stored.payload["writer_id"]["project"] == identity.key
    assert manifest.read_bytes() == before


@pytest.mark.parametrize("workers", [0, 4])
def test_worker_project_identity_in_fresh_processes(pytester, monkeypatch, workers):
    """Exercise the manifest and event path in every worker before fixtures run."""
    _prepare(pytester, monkeypatch)
    home = pytester.path / "fake-home"
    registry = home / ".spec-editor/projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"untouched": true}')
    before = installation_snapshot(registry.parent)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ISOLATION_RECORDS", str(pytester.path))
    pytester.makepyfile("""
import json
import os
from pathlib import Path

import yaml

from src import tracing
from src.journal.reader import JournalReader
from tests import installation_isolation as isolation
from tests.test_xdist_worker_isolation_req223 import (
    test_worker_project_identity as check_identity,
)

# Collection runs in every xdist worker, including those assigned no tests.
check_identity()
project = isolation._PROJECT
assert tracing._process_project == project
identity = yaml.safe_load((project / "project.yaml").read_text())
tracing.emit_op_event(
    "worker/identity", "info", "worker identity probe",
    {"worker": isolation._WORKER, "project_id": identity["id"]},
    element_id="REQ-223", operation="worker_project_identity", delivery=True,
)
tracing.drain_op_events()
events = list(JournalReader(project).iter_events(kinds=["worker/identity"]))
assert len(events) == 1
assert events[0].payload["project"] == identity["key"]
assert events[0].payload["project_id"] == identity["id"]
assert events[0].payload["worker"] == isolation._WORKER
record = Path(os.environ["ISOLATION_RECORDS"]) / f"identity-{isolation._WORKER}.json"
record.write_text(json.dumps({**identity, "project": str(project)}))

def test_probe():
    pass
""")
    result = pytester.runpytest_subprocess(
        "-n",
        str(workers),
        "--max-worker-restart=0",
        "-p",
        "no:cacheprovider",
        timeout=60,
    )
    result.assert_outcomes(passed=1)
    assert result.ret == pytest.ExitCode.OK
    assert "event write failed" not in result.stdout.str() + result.stderr.str()
    records = {
        path.stem.removeprefix("identity-"): json.loads(path.read_text())
        for path in pytester.path.glob("identity-*.json")
    }
    expected = {f"gw{index}" for index in range(workers)} if workers else {"main"}
    assert set(records) == expected
    assert {row["key"] for row in records.values()} == {
        f"t-{worker}" for worker in expected
    }
    assert len({row["id"] for row in records.values()}) == len(expected)
    assert len({row["project"] for row in records.values()}) == len(expected)
    assert installation_snapshot(registry.parent) == before
