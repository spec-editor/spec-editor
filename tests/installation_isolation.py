"""Isolate the test suite from the live installation registry and queues.






A guard fails the run when any code resolves the live installation registry
path (``~/.spec-editor``) while isolation is in force.
Session snapshots also compare the registry checksum and installation file
names, without reading build revisions or live logs.

SPEC_EDITOR_HOME, SPEC_EDITOR_LOOP_STATE_DIR, SPEC_EDITOR_PROJECT and
SPEC_EDITOR_QUEUE_URL (a file queue) point to per-session temporary paths before
application imports and for every test, unless the test is marked
``@pytest.mark.live_environment``.


Under pytest-xdist every worker is its own process, so it gets its own root
(``spec-editor-<worker>-``): home, loop state, queue, temp project, port base and
its own ``shared_storage`` singleton and lock. Tests that cannot run in parallel
carry ``@pytest.mark.serial``; they all join the one xdist group ``serial`` and
run together on a single worker (``--dist loadgroup``).
Test processes enter their temporary project before collection and keep it as
their working directory between tests and during session-fixture teardown.
"""

import asyncio
import atexit
import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from functools import cache
from pathlib import Path

import pytest

_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "main")
_ROOT = str(Path(tempfile.mkdtemp(prefix=f"spec-editor-{_WORKER}-")).resolve())
# Ops uses the same owner marker as verify copies, so a long-running session
# remains protected when its root is older than the stale-tree threshold.
Path(_ROOT, "owner.pid").write_text(str(os.getpid()), encoding="utf-8")
_PORT_CLAIMED: list[Path] = []


def _remove_isolation_root():
    """Remove the session tree; keep a failed session's artifacts only on opt-out.

    Folded path conflicts are journaled before the worker project is removed;
    an exit hook registered earlier than this one would otherwise write them
    into a project that no longer exists.

    """
    filesystem = sys.modules.get("src.storage.filesystem")
    if filesystem is not None:
        filesystem._flush_path_conflicts_at_exit()
    tracing = sys.modules.get("src.tracing")
    if tracing is not None:
        tracing.drain_op_events(timeout=5.0)
    for claim in _PORT_CLAIMED:
        claim.unlink(missing_ok=True)
    # multiprocessing registered its exit hook first, so it would run after
    # this one and fail on its pymp-* dir under the removed TMPDIR; its
    # traceback then hides the pytest summary from a tailed run (REQ-216).
    multiprocessing_util = sys.modules.get("multiprocessing.util")
    if multiprocessing_util is not None:
        multiprocessing_util._exit_function()
    if not os.environ.get("SPEC_EDITOR_KEEP_TEST_ROOT"):
        shutil.rmtree(_ROOT, ignore_errors=True)


# Also cover an import/configuration failure before pytest registers cleanup.
atexit.register(_remove_isolation_root)
_PROJECT = Path(_ROOT, "project").resolve()
#: The project this run was started for (the inherited SPEC_EDITOR_PROJECT),
#: kept before isolation rebinds it: a verify copy carries no gitignored
#: ``local.yaml``, so a check of the installation's own config reads it there.
SERVED_PROJECT = os.environ.get("SPEC_EDITOR_PROJECT", "")
_WORKER_INDEX = (
    int(_WORKER[2:]) if _WORKER.startswith("gw") and _WORKER[2:].isdigit() else 0
)
_ENV = {
    "SPEC_EDITOR_TEST_PORT_BASE": str(20000 + _WORKER_INDEX * 200),
    # One claim directory for every test session on this host, nested
    # pytester sessions included: sessions outside xdist all share worker
    # "main" and its port range.
    "SPEC_EDITOR_TEST_PORT_CLAIMS": os.environ.get(
        "SPEC_EDITOR_TEST_PORT_CLAIMS",
        os.path.join(os.path.dirname(_ROOT), "spec-editor-test-ports"),
    ),
    "SPEC_EDITOR_HOME": os.path.join(_ROOT, "home"),
    "SPEC_EDITOR_LOOP_STATE_DIR": os.path.join(_ROOT, "loop-state"),
    "SPEC_EDITOR_QUEUE_URL": f"file://{os.path.join(_ROOT, 'queue')}",
    "SPEC_EDITOR_PROJECT": str(_PROJECT),
    # Child interpreters run from temporary projects too, and must import
    # the checkout under test even without an editable installation.
    "PYTHONPATH": os.pathsep.join(
        filter(
            None,
            (str(Path(__file__).resolve().parents[1]), os.environ.get("PYTHONPATH")),
        )
    ),
    "PYTHONDONTWRITEBYTECODE": "1",
    "TMPDIR": os.path.join(_ROOT, "tmp"),
    "npm_config_cache": os.path.join(_ROOT, "npm-cache"),
    "SPEC_NEXT_DIST_DIR": os.path.relpath(
        Path(_ROOT, "next"), Path(__file__).resolve().parents[1] / "packages/frontend"
    ),
}
Path(_ENV["TMPDIR"]).mkdir()
_PROJECT.mkdir()
# The worker's own identity: key and id differ between workers (REQ-223).
_PROJECT_KEY = f"t-{_WORKER}"
_PROJECT_ID = uuid.uuid4().hex
(_PROJECT / "project.yaml").write_text(
    f"key: {_PROJECT_KEY}\nid: {_PROJECT_ID}\n", encoding="utf-8"
)
# Importing src.storage.registry_path first imports the storage package and
# its application dependencies. They must already see this worker's paths.
os.environ.update(_ENV)
tempfile.tempdir = _ENV["TMPDIR"]
# The environment covers child interpreters; this flag covers imports and
# pytest assertion rewriting in the interpreter that is already running.
sys.dont_write_bytecode = True


# Keep the worker bound between tests too: asynchronous cleanup must never
# observe an unbound process after an individual fixture restores its state.
from src import tracing as _tracing
from src.tracing import implements_module, verifies

implements_module(
    "COM-2554",
    "REQ-159",
    "COM-1424",
    "COM-1598",
    "COM-1711",
    "REQ-223",
    "REQ-202",
    "COM-1784",
    "COM-2879",
    "COM-2881",
    note="the live application keeps running during pytest.",
)

_tracing.bind_from_args_or_env(_PROJECT)


def _real_registry_file() -> str:
    """The registry of the real installation, from the single resolver (COM-1709)."""
    from src.storage.registry_path import resolve_registry_path

    return str(resolve_registry_path(Path.home() / ".spec-editor"))


_LIVE_REGISTRY_FILE = _real_registry_file()


def artifact_dir(name: str) -> Path:
    """Keep browser captures in this worker's tree (REQ-223)."""
    return Path(_ROOT, "artifacts", name)


@cache
@verifies("REQ-216", note="dependencies are a copy-on-write clone, not a link:")
def package_workspace(name: str) -> Path:
    """Copy mutable npm sources into this worker's tree (REQ-223).

    Next.js also rewrites tsconfig.json and next-env.d.ts beside its sources,
    regardless of distDir. VSCode packaging may generate files there too.
    Reuse installed dependencies while keeping generated files in the copy.


    through a linked node_modules Node at random loads React by the link path
    beside its real path, and every SSR of the dev server then fails with
    "Invalid hook call".
    """
    source = Path(__file__).resolve().parents[1] / "packages" / name
    if name == "frontend":
        require_node_package(source, "next", command="npm")
    target = Path(_ROOT, "packages", name)
    shutil.copytree(
        source,
        target,
        ignore=shutil.ignore_patterns(
            "node_modules",
            ".vscode-test",
            ".next*",
            "out",
            "tmp",
            "*.tsbuildinfo",
            "*.vsix",
            "__pycache__",
            ".DS_Store",
        ),
    )
    dependencies = source / "node_modules"
    if dependencies.exists():
        clone = (
            ["cp", "-cR"]
            if sys.platform == "darwin"
            else ["cp", "-R", "--reflink=auto"]
        )
        subprocess.run(
            [*clone, str(dependencies), str(target / "node_modules")], check=True
        )
    if name == "frontend":
        sdk_web = Path(__file__).resolve().parents[1] / "packages" / "sdk-web"
        if sdk_web.is_dir():
            shutil.copytree(
                sdk_web,
                Path(_ROOT, "packages", "sdk-web"),
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(
                    "node_modules", "dist", "test-results", ".DS_Store"
                ),
            )
    return target


@verifies("REQ-500", "REQ-501")
def require_node_package(source: Path, package: str, *, command: str = "node") -> None:
    """Name absent tools and npm inputs before starting a build."""
    for tool in dict.fromkeys(("node", command)):
        if shutil.which(tool) is None:
            pytest.skip(f"missing {tool}; needed to build {source.name}")
    manifest = source / "node_modules" / package / "package.json"
    if not manifest.is_file():
        pytest.skip(f"missing {manifest}; run npm ci in {source}")


@cache
@verifies(
    "REQ-216", "REQ-501", note="dist/ is a gitignored build output, absent from a"
)
def built_vscode_extension() -> Path:
    """Bundle the VSCode extension into this worker's package workspace.


    fresh checkout and the verify copy, so the tests build it themselves.

    """
    source = Path(__file__).resolve().parents[1] / "packages" / "vscode-extension"
    require_node_package(source, "esbuild")
    workspace = package_workspace("vscode-extension")
    subprocess.run(
        ["node", "esbuild.config.js"],
        cwd=str(workspace),
        check=True,
        capture_output=True,
        timeout=60,
    )
    return workspace


_PORT_BASE = int(_ENV["SPEC_EDITOR_TEST_PORT_BASE"])
#: The first two ports are the bound project's own registry record (``bound_project``
#: in tests/conftest.py); a server handed one of them is refused by the registry.
_WORKER_PORTS = iter(range(_PORT_BASE + 2, _PORT_BASE + 200))
_PORT_CLAIMS = Path(_ENV["SPEC_EDITOR_TEST_PORT_CLAIMS"])


@verifies("REQ-216", note="concurrent sessions outside xdist share one range;")
def _claim_port(port: int) -> bool:
    """Reserve ``port`` against every other live test session on this host.


    a claim names its owner pid, and a dead owner's claim is taken over.
    """
    import errno
    import socket

    # On macOS the reusable probe below binds 127.0.0.1 even while another
    # process listens on the wildcard address; such a port answers a connect.
    with socket.socket() as caller:
        caller.settimeout(0.1)
        if caller.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket() as probe:
        # As the servers themselves do: a closed session's TIME_WAIT is no owner.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as exc:
            if exc.errno in {errno.EPERM, errno.EACCES}:
                pytest.skip("environment denies loopback listeners")
            return False
    _PORT_CLAIMS.mkdir(parents=True, exist_ok=True)
    claim = _PORT_CLAIMS / str(port)
    draft = _PORT_CLAIMS / f".{os.getpid()}-{port}"
    draft.write_text(str(os.getpid()), encoding="utf-8")
    try:
        for _attempt in range(2):
            try:
                # A hard link publishes the claim with its owner atomically.
                os.link(draft, claim)
            except FileExistsError:
                try:
                    owner = int(claim.read_text(encoding="utf-8"))
                except (FileNotFoundError, ValueError):
                    continue
                if owner != os.getpid():
                    try:
                        os.kill(owner, 0)
                        return False
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        return False
                claim.unlink(missing_ok=True)
                continue
            _PORT_CLAIMED.append(claim)
            return True
        return False
    finally:
        draft.unlink(missing_ok=True)


def allocate_worker_port() -> int:
    """Allocate once per process, including callers outside fixtures (REQ-223).

    Bind port 0 when the listener can report its own address. Subprocess
    servers need a port in advance, from the same allocator as ``worker_port``.
    Closing a port-0 probe before starting a server lets another worker reuse
    its port in the meantime. Ports bound or claimed by another session are
    skipped (REQ-216).
    """
    for port in _WORKER_PORTS:
        if _claim_port(port):
            return port
    raise RuntimeError(f"no free test port in {_PORT_BASE + 2}..{_PORT_BASE + 199}")


@pytest.fixture(scope="session")
def loopback_listener():
    """Run network scenarios only where the environment permits local servers."""
    import errno
    import socket

    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", 0))
        except OSError as exc:
            if exc.errno in {errno.EPERM, errno.EACCES}:
                pytest.skip("environment denies loopback listeners")
            raise


@pytest.fixture(scope="session")
def worker_port(loopback_listener):
    """Allocate listener ports from this worker's disjoint range (REQ-223)."""
    return allocate_worker_port


def start_mcp_http(project_path, port: int, *, ui_port: int | None = None):
    """Start an HTTP MCP server process on the test project, served by its key.

    The server refuses to start without the project key (COM-1361). The
    working tree's ``src`` comes first on the child's path whatever the cwd.
    """
    import subprocess

    from src.config.project_identity import load_project_identity

    key = load_project_identity(project_path).key
    root = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (root, env.get("PYTHONPATH")) if p)
    if ui_port is not None:
        env["SPEC_EDITOR_UI_PORT"] = str(ui_port)
    code = (
        "from src.mcp.server import mcp_server; "
        f"mcp_server(key={key!r}, path={str(project_path)!r}, transport='http', "
        f"port={port}, host='127.0.0.1')"
    )
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", code],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=str(project_path),
        env=env,
    )


@verifies("COM-2881")
def stop_process(
    proc: subprocess.Popen | None,
    *,
    timeout: float = 10.0,
    process_group: bool = False,
) -> None:
    """Terminate ``proc`` (or its process group), kill on timeout, reap and close pipes."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if process_group and sys.platform != "win32":
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    proc.terminate()
            else:
                proc.terminate()
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                if process_group and sys.platform != "win32":
                    with contextlib.suppress(OSError):
                        os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=timeout)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()


@verifies("COM-2881")
def reap_test_child_processes() -> list[int]:
    """Reap any already-exited direct child processes without disturbing live ones."""
    with contextlib.suppress(Exception):
        subprocess._cleanup()
    reaped: list[int] = []
    if hasattr(os, "waitpid") and hasattr(os, "WNOHANG"):
        while True:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if pid <= 0:
                break
            reaped.append(pid)
    return reaped


@pytest.fixture(autouse=True)
def _no_fingerprint_reuse(monkeypatch):
    """Core and plugin tests edit model files directly; refresh on every check."""
    monkeypatch.setenv("SPEC_EDITOR_FINGERPRINT_REUSE_MS", "0")


@pytest.fixture(scope="session", autouse=True)
def _session_project():
    """A throwaway project for tests without their own tmp_path (REQ-216)."""
    return _PROJECT


@pytest.fixture
@verifies("REQ-159", "REQ-223")
def isolated_redis_url(worker_port, tmp_path_factory):
    """Start a private Redis inside the worker's tree, with an empty database.



    Use TCP from the worker's port range: Unix socket paths can exceed the
    platform limit when xdist or pytester nests temporary directories.
    """
    import shutil
    import subprocess
    import time

    redis = pytest.importorskip("redis")
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for queue integration tests")
    directory = tmp_path_factory.mktemp("redis")
    port = worker_port()
    process = subprocess.Popen(
        [
            executable,
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            str(directory),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    url = f"redis://127.0.0.1:{port}"
    client = redis.Redis.from_url(
        url,
        protocol=2,
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
        retry=redis.retry.Retry(redis.backoff.NoBackoff(), 0),
    )
    try:
        deadline = time.monotonic() + 5
        while True:
            # Check our child before connecting, so a failed bind cannot
            # silently redirect a test to somebody else's Redis instance.
            if process.poll() is not None:
                output = process.stdout.read().decode()
                if "Operation not permitted" in output or "Permission denied" in output:
                    pytest.skip("sandbox prevents Redis from binding its private port")
                pytest.fail(output)
            try:
                client.ping()
                # A process may fail to bind after the poll above. Verify
                # the server's PID before allowing any test to write to it.
                if client.info("server")["process_id"] != process.pid:
                    pytest.fail(f"port {port} belongs to another Redis instance")
                break
            except (redis.ConnectionError, redis.TimeoutError):
                if time.monotonic() >= deadline:
                    pytest.fail("isolated Redis did not start")
                time.sleep(0.01)
        yield url
    finally:
        client.close()
        stop_process(process, timeout=5.0)


_LIVE_REGISTRY = str(Path(_LIVE_REGISTRY_FILE).parent.resolve())
_LIVE_RESOLUTIONS: list[str] = []
# COM-1711: only changes made by this process or its children are counted. The
# audit hook sees this process's writes; child starts mark a test window in
# which a change may come from a child. A file another process writes under
# the home during the run is not a test leak.
_OWN_WRITES: list[str] = []
_CHILD_STARTS: list[str] = []
_REGISTRY_CHANGED: list[str] = []
_CHILD_START_EVENTS = frozenset(
    {"subprocess.Popen", "os.fork", "os.posix_spawn", "os.spawn", "os.system"}
)


def _own_registry_write(since: int = 0) -> bool:
    registry = str(Path(_LIVE_REGISTRY_FILE).resolve())
    return registry in _OWN_WRITES[since:]


# Recognize its runtime artifacts while retaining code/configuration leaks.
_CODEX_RUNTIME_FILE = re.compile(
    r"codex/[^/]+/(?:"
    r"coder-policy-\d+-[^/]+\.(?:json|audit)"
    r"|sessions/\d{4}/\d{2}/\d{2}/rollout-[^/]+\.jsonl"
    r"|shell_snapshots/[^/]+\.sh"
    r"|[a-z_]+_\d+\.sqlite(?:-shm|-wal)?"
    r"|thread-writer-locks/[^/]+\.lock"
    r"|tmp/arg0-[^/]+/codex-arg0[^/]+/\.lock"
    r"|\.tmp/git-ign[^/]+/HEAD"
    r")"
)
_BUILD_BYTECODE_FILE = re.compile(
    r"(?P<source_dir>builds/[^/]+/revisions/[0-9a-f]{64}/"
    r"(?:src|plugins/[^/]+/src)/(?:[^/]+/)*)"
    r"__pycache__/(?P<module>[^/]+)\.cpython-\d+(?:\.opt-[12])?\.pyc(?:\.\d+)?"
)
_PARTIAL_REVISION_DIR = re.compile(r"\.[0-9a-f]{64}\.partial")
_STAND_QUEUE_FILE = re.compile(
    r"stands/[^/]+/(?:blue|green)/queue/[^/]+/"
    r"(?:pending|in_progress|done)/[^/]+\.json"
)


def _promoted_build_file(relative: str) -> bool:
    """A file of the revision the live pipeline promoted while the tests ran.

    A promotion writes a whole revision under builds/<project>/revisions/<rev>/
    and points builds/<project>/current at it. That is the installation's own
    activity, not a test leak: counting it failed passing criteria with
    «pytest printed no summary» whenever a promotion overlapped (SRC-BUG-917).
    A revision that `current` does not point at still fails the guard.
    The promotion stages the revision in ``.<rev>.partial`` first; that staging
    tree is the same live activity (COM-1923#AC-1 failed on it).
    """
    parts = relative.split("/")
    if len(parts) < 5 or parts[0] != "builds" or parts[2] != "revisions":
        return False
    if _PARTIAL_REVISION_DIR.fullmatch(parts[3]):
        return True
    current = Path(_LIVE_REGISTRY, "builds", parts[1], "current")
    try:
        return Path(os.path.realpath(current)).name == parts[3]
    except OSError:
        return False


@verifies("REQ-364", "REQ-365", "REQ-366")
def _installation_runtime_file(relative: str) -> bool:
    """Recognize live runtime activity while the audit hook rejects test writes."""
    if _CODEX_RUNTIME_FILE.fullmatch(relative) or _STAND_QUEUE_FILE.fullmatch(relative):
        return True
    if _promoted_build_file(relative):
        return True
    # The operator's own workspace (watchers, logs, backups) is never written by
    # tests; its files appearing mid-run are not a test leak (SRC-BUG-917).
    if relative.startswith("operator/"):
        return True
    bytecode = _BUILD_BYTECODE_FILE.fullmatch(relative)
    if bytecode is None or _INITIAL_INSTALLATION_SNAPSHOT is None:
        return False
    # Only caches of sources present before pytest started are live imports.
    # A new source tree or an orphan .pyc must still fail the inventory guard.
    source = f"{bytecode['source_dir']}{bytecode['module']}.py"
    return source in _INITIAL_INSTALLATION_SNAPSHOT[1]


@verifies("REQ-223")
def _guard_installation_runtime_write(event, args):
    """Keep test writes to runtime paths forbidden despite external activity.

    Python audit hooks run during collection and fixture teardown too. An
    attempted write is remembered even if application code catches the error;
    xdist propagates it through the existing live-resolution guard.


    """
    if event in _CHILD_START_EVENTS:
        _CHILD_STARTS.append(event)
        return
    if event == "open":
        if not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            return
        paths = args[:1]
    elif event == "os.rename":
        paths = args[:2]
    elif event in {"os.link", "os.symlink"}:
        paths = args[1:2]
    else:
        return
    for raw in paths:
        if not isinstance(raw, (str, bytes, os.PathLike)):
            continue
        path = Path(os.fsdecode(raw)).resolve()
        if str(path).startswith(_LIVE_REGISTRY + os.sep) or str(path) == _LIVE_REGISTRY:
            _OWN_WRITES.append(str(path))
        relative = os.path.relpath(path, _LIVE_REGISTRY)
        # Only the controller inventories the live installation. Workers must
        # still reject their own bytecode writes without that initial snapshot;
        # source existence only matters when allowing external live imports.
        if _BUILD_BYTECODE_FILE.fullmatch(relative) or _installation_runtime_file(
            relative
        ):
            guard_real_home(path)


@verifies("COM-1711")
def guard_real_home(path) -> None:
    """Fail the test that reads or writes the real installation home."""
    resolved = str(Path(path).expanduser().resolve())
    if resolved == _LIVE_REGISTRY or resolved.startswith(_LIVE_REGISTRY + os.sep):
        _LIVE_RESOLUTIONS.append(resolved)
        raise AssertionError(f"live installation registry touched: {resolved}")


def _install_live_registry_guard():
    from src.storage import registry_path

    original_resolver = registry_path.resolve_registry_path

    def guarded_resolver(home_dir=None):
        path = original_resolver(home_dir)
        guard_real_home(path)
        return path

    registry_path.resolve_registry_path = guarded_resolver

    from src.config import project_registry

    original_file = project_registry._file

    def guarded_file(home_dir):
        guard_real_home(home_dir)
        return original_file(home_dir)

    project_registry._file = guarded_file

    original = project_registry.registry_home

    def guarded():
        home = original()
        guard_real_home(home)
        return home

    project_registry.registry_home = guarded


_install_live_registry_guard()
sys.addaudithook(_guard_installation_runtime_write)


def pytest_sessionfinish(session, exitstatus):
    global _FINAL_INSTALLATION_SNAPSHOT
    # Per-test snapshots start after collection. Keep a session snapshot too
    # so a direct write from a test module cannot become the new baseline.
    if _registry_bytes() != _INITIAL_REGISTRY_BYTES and _own_registry_write():
        _LIVE_RESOLUTIONS.append(_LIVE_REGISTRY_FILE)
        _REGISTRY_CHANGED.append(_LIVE_REGISTRY_FILE)
    if _INITIAL_INSTALLATION_SNAPSHOT is not None:
        _FINAL_INSTALLATION_SNAPSHOT = installation_snapshot(Path(_LIVE_REGISTRY))
        if (
            _FINAL_INSTALLATION_SNAPSHOT[0] != _INITIAL_INSTALLATION_SNAPSHOT[0]
            and _own_registry_write()
        ) or _added_installation_files():
            _LIVE_RESOLUTIONS.append(_LIVE_REGISTRY)
    if hasattr(session.config, "workeroutput"):
        session.config.workeroutput["live_registry_resolutions"] = _LIVE_RESOLUTIONS
        session.config.workeroutput["live_registry_changed"] = _REGISTRY_CHANGED
        session.config.workeroutput["live_own_writes"] = _OWN_WRITES
    if _LIVE_RESOLUTIONS and session.exitstatus == 0:
        session.exitstatus = 1
    reap_test_child_processes()


def pytest_terminal_summary(terminalreporter):
    if _LIVE_RESOLUTIONS:
        terminalreporter.write_sep(
            "!", f"live installation registry guard: {len(_LIVE_RESOLUTIONS)} accesses"
        )
        for path in sorted(set(_LIVE_RESOLUTIONS))[:20]:
            terminalreporter.write_line(f"  {path}")
    else:
        terminalreporter.write_line(
            "live installation registry guard: no test accesses"
        )
    if _REGISTRY_CHANGED:
        terminalreporter.write_sep(
            "!", f"live installation registry changed: {_LIVE_REGISTRY_FILE}"
        )
    added = _added_installation_files()
    if added:
        terminalreporter.write_sep(
            "!", f"live installation file names changed: {_LIVE_REGISTRY}"
        )
        for path in sorted(added)[:20]:
            terminalreporter.write_line(f"  added: {path}")
        if len(added) > 20:
            terminalreporter.write_line(f"  added: {len(added) - 20} more files")


@verifies("COM-1784")
def _added_installation_files() -> frozenset[str]:
    """File names that appeared under the live home during the run (REQ-223).

    Live processes remove their own locks and temporary files and create
    runtime artifacts while tests run, including build bytecode and stand
    queue records. Their lifecycle is not a test leak. The audit hook still
    forbids test writes to those runtime paths.
    The snapshots retain the complete inventory, including these files.


    """
    if _INITIAL_INSTALLATION_SNAPSHOT is None or _FINAL_INSTALLATION_SNAPSHOT is None:
        return frozenset()
    return frozenset(
        path
        for path in _FINAL_INSTALLATION_SNAPSHOT[1] - _INITIAL_INSTALLATION_SNAPSHOT[1]
        if not _installation_runtime_file(path)
        and str(Path(_LIVE_REGISTRY) / path) in _OWN_WRITES
    )


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    """Propagate collection-time violations caught inside worker code."""
    _LIVE_RESOLUTIONS.extend(
        getattr(node, "workeroutput", {}).get("live_registry_resolutions", [])
    )
    _REGISTRY_CHANGED.extend(
        getattr(node, "workeroutput", {}).get("live_registry_changed", [])
    )
    _OWN_WRITES.extend(getattr(node, "workeroutput", {}).get("live_own_writes", []))


def _xdist_will_load(pluginmanager) -> bool:
    """True when pytest-xdist is loaded or will be autoloaded from pytest11."""
    if pluginmanager.hasplugin("xdist"):
        return True
    if pluginmanager.is_blocked("xdist") or os.environ.get(
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD"
    ):
        return False
    from importlib.metadata import entry_points

    return any(ep.name == "xdist" for ep in entry_points(group="pytest11"))


@verifies(
    "REQ-223",
    "COM-2879",
    note="a serial run with xdist switched off accepts the addopts.",
)
def pytest_addoption(parser, pluginmanager):
    """Accept the project's ``--dist`` addopts when xdist is switched off."""
    if not _xdist_will_load(pluginmanager):
        parser.addoption("--dist", help="ignored: xdist is switched off")


@pytest.hookimpl(tryfirst=True)
@verifies("REQ-223", note="a worker keeps its project until its process exits.")
def pytest_configure(config):
    global _INITIAL_INSTALLATION_SNAPSHOT

    # Registered before other cleanup callbacks: pytest runs these in reverse
    # order, after session fixtures, reporting, and restoring the original cwd.
    # This also removes the root when an embedded pytest.main() returns.
    # A worker's threads and exit hooks still write events after its session
    # cleanup, so only the atexit hook, which runs after them, removes its root.
    if not hasattr(config, "workerinput"):
        config.add_cleanup(_remove_isolation_root)
    # The controller brackets the entire run, including worker collection
    # and teardown. Workers retain the per-test registry guard without
    # each walking the same installation's dependency trees.
    if not hasattr(config, "workerinput"):
        _INITIAL_INSTALLATION_SNAPSHOT = installation_snapshot(Path(_LIVE_REGISTRY))
    # Validate on the controller: xdist resets dist/numprocesses in worker
    # configs, and a worker collection UsageError loses its message in xdist.
    if (
        config.getoption("numprocesses", default=0)
        and config.getoption("dist") != "loadgroup"
    ):
        raise pytest.UsageError(
            "parallel isolation requires --dist=loadgroup (REQ-223)"
        )
    # xdist sends its controller's basetemp to workers. Give each worker its
    # own tree instead; a user-supplied serial --basetemp remains respected.
    if hasattr(config, "workerinput") or config.option.basetemp is None:
        config.option.basetemp = os.path.join(_ROOT, "pytest")
    if config.pluginmanager.hasplugin("cacheprovider"):
        config.inicfg["cache_dir"] = os.path.join(_ROOT, "pytest-cache")
    config.addinivalue_line(
        "markers",
        "live_environment: opt out of the per-session registry/queue isolation",
    )
    config.addinivalue_line(
        "markers",
        "serial: cannot run in parallel; all such tests run together in one xdist group",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    """Keep collection and session fixtures inside the worker project (REQ-223).

    The controller keeps its invocation directory so xdist can start workers
    with the original relative arguments. Pytest resolves collection arguments
    against its saved invocation directory, even after a test process moves.
    """
    config = session.config
    if hasattr(config, "workerinput") or not config.getoption(
        "numprocesses", default=0
    ):
        original = Path.cwd()
        os.chdir(_PROJECT)
        config.add_cleanup(lambda: os.chdir(original))


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Put every ``serial`` test into the single xdist group ``serial`` (REQ-223)."""
    for item in items:
        if item.get_closest_marker("serial"):
            if list(item.iter_markers("xdist_group")):
                raise pytest.UsageError(
                    f"{item.nodeid}: serial tests must not specify another xdist_group"
                )
            item.add_marker(pytest.mark.xdist_group("serial"))


@pytest.hookimpl(trylast=True, specname="pytest_collection_modifyitems")
@verifies("REQ-223", note="xdist schedules a group by the node id suffix.")
def pytest_collection_modifyitems_group_suffix(config, items):
    """Keep the ``@group`` node id suffix that ``--dist loadgroup`` schedules by.

    xdist 3.8 writes it to ``item._nodeid``, which pytest 9.2 no longer reads:
    every ``serial`` test would then run in parallel. Runs after xdist's hook.
    """
    if not config.getoption("loadgroup", default=False):
        return
    for item in items:
        mark = item.get_closest_marker("xdist_group")
        if mark is None:
            continue
        group = mark.args[0] if mark.args else mark.kwargs.get("name", "default")
        if not item.nodeid.endswith(f"@{group}"):
            from _pytest.nodes import coerce_node_id

            item._id = coerce_node_id(f"{item.nodeid}@{group}")


def _registry_bytes() -> bytes | None:
    try:
        with open(_LIVE_REGISTRY_FILE, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


@verifies("REQ-223")
def installation_snapshot(home: Path) -> tuple[str | None, frozenset[str]]:
    """Hash only projects.json and list installation files (REQ-223).

    Build revisions and live logs can change during a run. Their contents
    must never be read or hashed by the isolation check. Inventory every
    directory, including build revisions and bytecode: excluding a tree
    would hide files leaked there by tests. Existing log contents may
    change without affecting the inventory.


    """
    registry = home / "projects.json"
    try:
        checksum = hashlib.sha256(registry.read_bytes()).hexdigest()
    except FileNotFoundError:
        checksum = None
    # DirEntry uses the directory's file types without stat'ing every file.
    # Installed revisions contain large dependency trees; walking them with
    # Path.is_file()/is_symlink() makes worker startup needlessly expensive.
    files = set()
    pending = [(str(home), "")]
    while pending:
        directory, prefix = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    relative = os.path.join(prefix, entry.name)
                    if entry.is_dir(follow_symlinks=False):
                        pending.append((entry.path, relative))
                    elif entry.is_file(follow_symlinks=False):
                        files.add(relative)
        except FileNotFoundError:
            continue
    return checksum, frozenset(files)


_INITIAL_REGISTRY_BYTES = _registry_bytes()
_INITIAL_INSTALLATION_SNAPSHOT: tuple[str | None, frozenset[str]] | None = None
_FINAL_INSTALLATION_SNAPSHOT: tuple[str | None, frozenset[str]] | None = None
_SNAPSHOT = pytest.StashKey[bytes | None]()
_GUARD_HITS = pytest.StashKey[int]()
_OWN_MARK = pytest.StashKey[tuple[int, int]]()


@pytest.hookimpl(wrapper=True, tryfirst=True)
@verifies("REQ-294", note="cancel an unfinished await before pytest-timeout")
def pytest_runtest_protocol(item, nextitem):
    item.stash[_SNAPSHOT] = _registry_bytes()
    item.stash[_GUARD_HITS] = len(_LIVE_RESOLUTIONS)
    item.stash[_OWN_MARK] = (len(_OWN_WRITES), len(_CHILD_STARTS))

    # has to terminate the worker. Runner.run covers async tests, async
    # fixtures, and synchronous tests using asyncio.run, including threads.
    # Keep a single deadline across setup, calls and teardown: repeated runs
    # must not each receive a fresh timeout budget.
    from pytest_timeout import get_env_settings

    timeout = get_env_settings(item.config).timeout or 300.0
    marker = item.get_closest_marker("timeout")
    if marker is not None:
        timeout = (
            marker.args[0] if marker.args else marker.kwargs.get("timeout", timeout)
        )
    timeout = float(timeout)
    if timeout <= 0:
        raise pytest.UsageError(f"{item.nodeid}: tests require a bounded timeout")
    deadline = time.monotonic() + timeout - min(5.0, timeout * 0.1)
    run = asyncio.Runner.run

    def bounded_run(runner, awaitable, *, context=None):
        async def bounded():
            async with asyncio.timeout(max(0.0, deadline - time.monotonic())):
                return await awaitable

        return run(runner, bounded(), context=context)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(asyncio.Runner, "run", bounded_run)
        try:
            return (yield)
        finally:
            reap_test_child_processes()


@pytest.hookimpl(wrapper=True, tryfirst=True)
@verifies("COM-2881")
def pytest_runtest_teardown(item, nextitem):
    try:
        return (yield)
    finally:
        reap_test_child_processes()


@pytest.hookimpl(wrapper=True)
@verifies("COM-1711.guard_real_home")
def pytest_runtest_makereport(item, call):
    """

    Fails the test when registry bytes differ, including fixture teardown,
    or code swallowed a resolver assertion (also under xdist).
    """
    report = yield
    if report.passed:
        writes_from, children_from = item.stash.get(_OWN_MARK, (0, 0))
        if _registry_bytes() != item.stash.get(_SNAPSHOT, None) and (
            _own_registry_write(writes_from) or len(_CHILD_STARTS) > children_from
        ):
            report.outcome = "failed"
            report.longrepr = f"test changed the real registry: {_LIVE_REGISTRY_FILE}"
        elif len(_LIVE_RESOLUTIONS) > item.stash.get(_GUARD_HITS, 0):
            report.outcome = "failed"
            report.longrepr = (
                f"test touched the live installation registry: {_LIVE_RESOLUTIONS[-1]}"
            )
    item.stash[_SNAPSHOT] = _registry_bytes()
    item.stash[_GUARD_HITS] = len(_LIVE_RESOLUTIONS)
    item.stash[_OWN_MARK] = (len(_OWN_WRITES), len(_CHILD_STARTS))
    return report
