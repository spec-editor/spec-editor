"""COM-1424: pytest finalization removes every per-session isolation root."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("COM-1424")


_REPO = Path(__file__).resolve().parent.parent
_CHILD = """
import json
import os
from pathlib import Path

import pytest

from src.config.project_registry import registry_home
from tests.installation_isolation import _ROOT

root = Path(_ROOT)
assert registry_home().resolve().is_relative_to(root)
if OUTCOME == 'collection-error':
    raise RuntimeError('intentional collection error')

@pytest.fixture(scope='session', autouse=True)
def check_finalizer():
    yield
    assert root.is_dir(), 'root removed before session fixtures finished'

def test_child():
    assert root.is_dir()
    assert OUTCOME != 'fail', 'intentional test failure'
"""


def _run_child(tmp_path, *, keep=False, workers=0, outcome="pass"):
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    test = tmp_path / "test_child_session.py"
    test.write_text(_CHILD.replace("OUTCOME", repr(outcome)), encoding="utf-8")
    record = tmp_path / "record.json"
    after_session = tmp_path / "after-session.json"
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("SPEC_EDITOR_", "PYTEST_XDIST_"))
    }
    env.update(TMPDIR=str(tmpdir), HOME=str(fake_home), SESSION_RECORD=str(record))
    if keep:
        env["SPEC_EDITOR_KEEP_TEST_ROOT"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "import pytest\n"
            "code = pytest.main(sys.argv[3:])\n"
            "from tests.installation_isolation import _ROOT\n"
            "Path(os.environ['SESSION_RECORD']).write_text(\n"
            "    json.dumps({'root': _ROOT, 'pid': os.getpid()}))\n"
            "roots = sorted(str(p) for p in Path(sys.argv[1]).glob('spec-editor-*'))\n"
            "Path(sys.argv[2]).write_text(json.dumps(roots))\n"
            "raise SystemExit(code)\n",
            str(tmpdir),
            str(after_session),
            "-q",
            "-p",
            "no:cacheprovider",
            "-n",
            str(workers),
            "--dist",
            "loadgroup",
            "--max-worker-restart=0",
            "-p",
            "tests.installation_isolation",
            "--noconftest",
            str(test),
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    output = result.stdout + result.stderr
    expected = {"pass": 0, "fail": 1, "collection-error": 2 if workers == 0 else 1}
    assert result.returncode == expected[outcome], output
    assert record.exists(), output
    return (
        json.loads(record.read_text()),
        json.loads(after_session.read_text()),
        sorted(str(p) for p in tmpdir.iterdir()),
    )


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize("outcome", ["pass", "fail", "collection-error"])
def test_session_root_removed_at_session_end(tmp_path, workers, outcome):
    record, after_session, after_exit = _run_child(
        tmp_path, workers=workers, outcome=outcome
    )
    assert Path(record["root"]).parent == (tmp_path / "tmp").resolve()
    assert after_session == []
    assert after_exit == []


@pytest.mark.parametrize("workers", [0, 2])
def test_session_root_removed_opt_out_keeps_owned_roots(tmp_path, workers):
    record, after_session, after_exit = _run_child(tmp_path, keep=True, workers=workers)
    # Worker roots live inside the controller's TMPDIR, i.e. inside its root.
    assert len(after_exit) == 1
    assert after_session == after_exit
    assert record["root"] in after_exit
    for root in after_exit:
        assert int((Path(root) / "owner.pid").read_text()) > 0
    assert (Path(record["root"]) / "owner.pid").read_text() == str(record["pid"])


@verifies("REQ-223", note="AC-9: a worker's project outlives its exit-time writers.")
def test_worker_project_complete_while_exit_hooks_run(tmp_path):
    """A worker's exit hook still finds project.yaml; the root goes afterwards."""
    seen = tmp_path / "seen-at-exit.json"
    test = tmp_path / "test_child_exit.py"
    test.write_text(
        "import atexit, json\n"
        "from pathlib import Path\n"
        "from tests.installation_isolation import _PROJECT, _ROOT\n"
        "def record():\n"
        "    present = (_PROJECT / 'project.yaml').is_file()\n"
        f"    Path({str(seen)!r}).write_text(json.dumps([present, _ROOT]))\n"
        "def test_child():\n"
        "    atexit.register(record)\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
    env.pop("SPEC_EDITOR_KEEP_TEST_ROOT", None)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-n",
            "1",
            "--dist",
            "loadgroup",
            "--max-worker-restart=0",
            # xdist first, so that the isolation plugin sees it and adds no --dist.
            "-p",
            "xdist",
            "-p",
            "tests.installation_isolation",
            "--noconftest",
            str(test),
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    present, root = json.loads(seen.read_text())
    assert present, "project.yaml removed before the worker's exit hooks ran"
    assert not Path(root).exists()
