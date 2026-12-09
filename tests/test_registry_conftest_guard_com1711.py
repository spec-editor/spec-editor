"""COM-1711: the conftest guard fails any test touching the real installation home."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.config import project_registry
from src.tracing import implements_module, verifies
from tests import installation_isolation as isolation

implements_module("COM-1711")


def test_registry_conftest_guard_fails_on_real_registry_file(tmp_path):
    home = tmp_path / "guarded-installation"
    hits = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(isolation, "_LIVE_REGISTRY", str(home))
        patch.setattr(isolation, "_LIVE_RESOLUTIONS", hits)
        with pytest.raises(AssertionError, match="live installation registry"):
            project_registry.register_project(home, "x", tmp_path)
        assert hits == [str(home)]


def test_registry_conftest_guard_fails_on_real_home_child(tmp_path):
    home = tmp_path / "guarded-installation"
    hits = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(isolation, "_LIVE_REGISTRY", str(home))
        patch.setattr(isolation, "_LIVE_RESOLUTIONS", hits)
        with pytest.raises(AssertionError):
            isolation.guard_real_home(home / "projects.json")
        assert hits == [str(home / "projects.json")]


def test_registry_conftest_guard_allows_temporary_home(tmp_path):
    isolation.guard_real_home(tmp_path)
    assert Path(os.environ["SPEC_EDITOR_HOME"]).is_relative_to(Path(isolation._ROOT))


pytest_plugins = ["pytester"]

_CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


def _inner(pytester, monkeypatch, tmp_path, body, *args):
    fake_home = tmp_path / "fakehome"
    (fake_home / ".spec-editor").mkdir(parents=True)
    registry = fake_home / ".spec-editor" / "projects.json"
    registry.write_bytes(b"{}")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("SPEC_EDITOR_HOME", raising=False)
    # The copied conftest must import its helpers from this checkout too.
    monkeypatch.setenv("PYTHONPATH", str(_CONFTEST.parent))
    pytester.makeconftest(_CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(body.replace("REGISTRY", repr(str(registry))))
    return pytester.runpytest_subprocess(
        "-p", "no:cacheprovider", "--dist=loadgroup", *args
    ), registry


def test_registry_conftest_guard_pytester_reports_registry_rewrite(
    pytester, monkeypatch, tmp_path
):
    result, registry = _inner(
        pytester,
        monkeypatch,
        tmp_path,
        "def test_rewrites():\n    open(REGISTRY, 'wb').write(b'changed')\n",
    )
    result.assert_outcomes(failed=1)
    assert registry.read_bytes() == b"changed"


def test_registry_conftest_guard_pytester_passes_with_temporary_home(
    pytester, monkeypatch, tmp_path
):
    result, registry = _inner(
        pytester,
        monkeypatch,
        tmp_path,
        "import os\n"
        "def test_tmp_home(tmp_path, monkeypatch):\n"
        "    monkeypatch.setenv('SPEC_EDITOR_HOME', str(tmp_path))\n"
        "    open(os.path.join(str(tmp_path), 'projects.json'), 'wb').write(b'x')\n",
    )
    result.assert_outcomes(passed=1)
    assert registry.read_bytes() == b"{}"


@pytest.mark.parametrize("workers", [0, 2])
def test_registry_conftest_guard_catches_collection_write(
    pytester, monkeypatch, tmp_path, workers
):
    result, registry = _inner(
        pytester,
        monkeypatch,
        tmp_path,
        "open(REGISTRY, 'wb').write(b'changed during collection')\n"
        "def test_collected(): pass\n",
        "-n",
        str(workers),
    )
    assert result.ret != 0
    assert "live installation registry changed" in result.stdout.str()
    assert registry.read_bytes() == b"changed during collection"


@pytest.mark.parametrize("workers", [0, 2])
def test_registry_conftest_guard_catches_teardown_write(
    pytester, monkeypatch, tmp_path, workers
):
    result, registry = _inner(
        pytester,
        monkeypatch,
        tmp_path,
        "import pytest\n"
        "@pytest.fixture\n"
        "def change_on_teardown():\n"
        "    yield\n"
        "    open(REGISTRY, 'wb').write(b'changed')\n"
        "def test_teardown(change_on_teardown): pass\n",
        "-n",
        str(workers),
    )
    result.assert_outcomes(passed=1, errors=1)
    assert result.ret != 0
    assert registry.read_bytes() == b"changed"


@pytest.mark.parametrize("workers", [0, 2])
def test_registry_conftest_guard_catches_swallowed_assertion(
    pytester, monkeypatch, tmp_path, workers
):
    result, registry = _inner(
        pytester,
        monkeypatch,
        tmp_path,
        "from src.storage.registry_path import resolve_registry_path\n"
        "from pathlib import Path\n"
        "def test_swallowed():\n"
        "    try:\n"
        "        resolve_registry_path(Path(REGISTRY).parent)\n"
        "    except AssertionError:\n"
        "        pass\n",
        "-n",
        str(workers),
    )
    result.assert_outcomes(failed=1)
    assert result.ret != 0
    assert registry.read_bytes() == b"{}"


@verifies("COM-1711.guard_real_home", note="a file another process writes under")
def test_registry_conftest_guard_ignores_foreign_process_writes(
    pytester, monkeypatch, tmp_path
):
    """
    the installation home does not fail the session."""
    ready, go = tmp_path / "ready", tmp_path / "go"
    fake_home = tmp_path / "fakehome"
    (fake_home / ".spec-editor").mkdir(parents=True)
    registry = fake_home / ".spec-editor" / "projects.json"
    registry.write_bytes(b"{}")
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("SPEC_EDITOR_HOME", raising=False)
    monkeypatch.setenv("PYTHONPATH", str(_CONFTEST.parent))
    pytester.makeconftest(_CONFTEST.read_text(encoding="utf-8"))
    pytester.makepyfile(
        "import os, time\n"
        "def test_waits_for_foreign_writer():\n"
        f"    open({str(ready)!r}, 'w').close()\n"
        "    deadline = time.monotonic() + 60\n"
        f"    while not os.path.exists({str(go)!r}) and time.monotonic() < deadline:\n"
        "        time.sleep(0.05)\n"
        f"    assert os.path.exists({str(go)!r})\n"
    )
    proc = pytester.popen(
        [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--dist=loadgroup"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    deadline = time.monotonic() + 60
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready.exists()
    # This process is foreign to the inner session.
    registry.write_bytes(b"written by another process")
    (fake_home / ".spec-editor" / "foreign.log").write_text("x")
    go.touch()
    output = proc.communicate(timeout=120)[0].decode()
    assert proc.returncode == 0, output
    assert "changed" not in output
    assert registry.read_bytes() == b"written by another process"
