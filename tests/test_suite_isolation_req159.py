""""""

import os
from pathlib import Path

import pytest

from src.config.project_registry import registry_home
from src.tracing import implements_module, verifies
from tests.installation_isolation import _ROOT

implements_module(
    "REQ-159", note="the suite never touches the live registry or queues."
)


pytest_plugins = ["pytester"]


@pytest.mark.parametrize("failure_stage", ["none", "setup", "call"])
@verifies("REQ-364", "REQ-366")
def test_process_connections_released_between_tests(
    pytester, monkeypatch, failure_stage
):
    """


    Real fixture teardown closes cached handles even after setup/call failures.
    """
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    monkeypatch.setenv("HOME", str(pytester.path / "user"))
    monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
    pytester.makeconftest((root / "conftest.py").read_text())
    pytester.makepyfile(
        """
import sqlite3
from types import SimpleNamespace

import pytest

from src.journal import get_journal, store
from src.storage import filesystem

resources = {}

@pytest.fixture
def connections(tmp_path):
    resources["project"] = str(tmp_path)
    resources["journal"] = store.connect(tmp_path)
    resources["op"] = store.connect_op_store(tmp_path)
    get_journal(tmp_path)
    # A cached bus owns a real descriptor, without requiring a Redis server.
    resources["bus"] = (tmp_path / "bus").open("w")
    filesystem._event_bus_cache[str(tmp_path)] = SimpleNamespace(
        close=resources["bus"].close,
    )
    if FAILURE_STAGE == "setup":
        raise AssertionError("intentional setup failure")

def test_open(connections):
    if FAILURE_STAGE == "call":
        raise AssertionError("intentional call failure")

def test_previous_process_closed(tmp_path):
    from src.journal import _journal_cache

    for key in ("journal", "op"):
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            resources[key].execute("SELECT 1")
    assert resources["bus"].closed
    assert not filesystem._event_bus_cache
    assert all(path == str(tmp_path.resolve()) for path in _journal_cache)
    # The worker and new test may open handles, but retain no old projects.
    for cache in store._thread_caches.values():
        assert all(resources["project"] not in path for _, path in cache), list(cache)
    assert store.connect(tmp_path).execute("SELECT 1").fetchone() == (1,)
""".replace("FAILURE_STAGE", repr(failure_stage))
    )
    result = pytester.runpytest_subprocess(
        "-o", "addopts=", "-q", "--tb=short", "-p", "no:cacheprovider", timeout=30
    )
    result.assert_outcomes(
        passed=2 if failure_stage == "none" else 1,
        failed=int(failure_stage == "call"),
        errors=int(failure_stage == "setup"),
    )
    assert result.ret == (0 if failure_stage == "none" else 1)
    assert "INTERNALERROR" not in result.stdout.str() + result.stderr.str()


def test_env_points_to_temp_paths():
    tmp = Path(_ROOT).resolve()
    for key in ("SPEC_EDITOR_HOME", "SPEC_EDITOR_LOOP_STATE_DIR"):
        assert tmp in Path(os.environ[key]).resolve().parents
    url = os.environ["SPEC_EDITOR_QUEUE_URL"]
    assert (
        url.startswith("file://")
        and tmp in Path(url[len("file://") :]).resolve().parents
    )


def test_registry_is_not_the_live_one():
    assert registry_home() != Path.home() / ".spec-editor"


@verifies(
    "REQ-159", note="a registry outside SPEC_EDITOR_HOME is refused, nothing written."
)
def test_ensure_identity_outside_home_registry_untouched(tmp_path, monkeypatch):
    """"""
    import pytest

    from src.config.project_identity import ensure_project_identity

    home = tmp_path / "home"
    home.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(home))
    project = tmp_path / "proj"
    project.mkdir()
    with pytest.raises(ValueError, match="outside SPEC_EDITOR_HOME"):
        ensure_project_identity(project, home_dir=outside)
    assert list(outside.iterdir()) == []


@verifies("REQ-216", note="exercise actual conftests in a fresh interpreter.")
def test_project_fixture_covers_top_level_and_nested_tests(
    pytester, tmp_path, monkeypatch
):
    """"""
    repo = Path(__file__).resolve().parents[1]
    home = tmp_path / "fake-home"
    registry = home / ".spec-editor" / "projects.json"
    registry.parent.mkdir(parents=True)
    before = b'{"projects": {}, "fixture-check": true}\n'
    registry.write_bytes(before)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PYTHONPATH", str(repo))
    pytester.makeconftest((repo / "conftest.py").read_text())
    pytester.makeini("[pytest]\nasyncio_mode = auto\n")
    tree = pytester.path / "tests"
    tree.mkdir()
    (tree / "conftest.py").write_text((repo / "tests/conftest.py").read_text())
    probe = """
import os
import time
from pathlib import Path

import pytest

from src import tracing
from src.config.layered_settings import home_project_path
from src.config.project_registry import project_show
from src.journal.reader import JournalReader

@pytest.mark.parametrize("iteration", range(2))
def test_binding(tmp_path, monkeypatch, iteration):
    # No explicit request for bound_project: its autouse scope must reach here.
    assert tracing._process_project == tmp_path.resolve()
    assert tracing._rate_window == [0.0, 0, False]
    assert Path.cwd() == tmp_path.resolve()
    assert Path(os.environ["SPEC_EDITOR_PROJECT"]) == tmp_path.resolve()
    home = Path(os.environ["SPEC_EDITOR_HOME"])
    assert home.is_dir()
    assert home.parent == tmp_path.parent
    assert home != tmp_path
    record = project_show(home, "t")
    assert record["path"] == str(tmp_path.resolve())
    assert record["home"] is True
    assert set(record["ports"]) == {"mcp", "ui"}
    assert home_project_path() == tmp_path.resolve()
    assert Path(os.environ["SPEC_EDITOR_LOOP_STATE_DIR"]).is_relative_to(tmp_path)
    assert os.environ["SPEC_EDITOR_QUEUE_URL"] == f"file://{tmp_path / 'queue'}"
    assert (tmp_path / "project.yaml").read_text() == "key: t\\n"
    tracing.emit_op_event(
        "fixture/bound", "info", "fixture bound", {"iteration": iteration},
        element_id="REQ-216", operation="fixture_binding", delivery=True,
    )
    tracing.drain_op_events()
    events = list(JournalReader(tmp_path).iter_events(kinds=["fixture/bound"]))
    assert len(events) == 1
    assert events[0].payload["iteration"] == iteration
    assert events[0].payload["project"] == "t"
    monkeypatch.setenv("FIXTURE_PROBE", "patched")
    monkeypatch.undo()
    assert tracing._process_project == tmp_path.resolve()
    assert Path.cwd() == tmp_path.resolve()
    assert Path(os.environ["SPEC_EDITOR_HOME"]) == home
    monkeypatch.setattr(tracing, "_process_project", None)
    with pytest.raises(RuntimeError, match="process project is not bound"):
        tracing.emit_op_event(
            "fixture/bound", "info", "unbound", element_id="REQ-216",
            operation="fixture_binding", delivery=True, project_path=str(tmp_path),
        )
    assert len(list(JournalReader(tmp_path).iter_events(kinds=["fixture/bound"]))) == 1
    # Exhaust this simulated process's telemetry budget. It must not carry
    # into the next test, whether that test is top-level or nested.
    tracing._rate_window[:] = [time.monotonic(), tracing._OP_EVENT_RATE_CAP, True]
"""
    for relative in (
        "test_top_level.py",
        "nested/test_nested.py",
        "packaged/test_packaged.py",
    ):
        path = tree / relative
        path.parent.mkdir(exist_ok=True)
        path.write_text(probe)
    (tree / "packaged/__init__.py").touch()
    result = pytester.runpytest_subprocess(
        "tests", "-q", "-p", "no:xdist", "-p", "no:cacheprovider", timeout=60
    )
    result.assert_outcomes(passed=6)
    assert result.ret == 0
    assert "RuntimeError: process project is not bound" not in result.stdout.str()
    assert "RuntimeError: process project is not bound" not in result.stderr.str()
    assert registry.read_bytes() == before
