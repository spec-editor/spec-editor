""""""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module(
    "REQ-216", note="three parts of sorted tests/*.py cover every file exactly once."
)


_TESTS = Path(__file__).resolve().parent


def _parts():
    files = sorted(p.name for p in _TESTS.glob("*.py"))
    return files, [files[k::3] for k in range(3)]


def test_parts_cover_every_file_exactly_once():
    files, parts = _parts()
    merged = sorted(f for part in parts for f in part)
    assert merged == files
    assert len(set(merged)) == len(merged)


def test_runner_exists_for_each_part():
    script = _TESTS.parent / "scripts" / "run_toplevel_tests_part.sh"
    text = script.read_text()
    assert "projects.json" in text and "(NR-1)%3==k" in text


@pytest.fixture
def runner_project(tmp_path):
    """Exercise the shell runner with a child that records the pytest launch."""
    project = tmp_path / "checkout"
    (project / "scripts").mkdir(parents=True)
    (project / "tests").mkdir()
    script = project / "scripts/run_toplevel_tests_part.sh"
    shutil.copyfile(_TESTS.parent / "scripts/run_toplevel_tests_part.sh", script)
    for name in ["__init__.py", "conftest.py", "helper.py"] + [
        f"test_{n}.py" for n in range(7)
    ]:
        (project / "tests" / name).touch()
    registry = tmp_path / "fake-home/.spec-editor/projects.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"projects": {}}\n')
    record = tmp_path / "launch.json"
    binary = tmp_path / "bin/python"
    binary.parent.mkdir()
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "keys = ('SPEC_EDITOR_HOME', 'SPEC_EDITOR_LOOP_STATE_DIR', 'SPEC_EDITOR_QUEUE_URL')\n"
        "Path(os.environ['RUNNER_RECORD']).write_text(json.dumps({\n"
        "    'args': sys.argv[1:], 'env': {k: os.environ[k] for k in keys}}))\n"
        "with Path(os.environ['RUNNER_RECORD']).with_suffix('.jsonl').open('a') as f:\n"
        "    f.write(Path(os.environ['RUNNER_RECORD']).read_text() + '\\n')\n"
        "assert not os.environ.get('PYTEST_ADDOPTS')\n"
        "if os.environ.get('RUNNER_CHANGE_REGISTRY'):\n"
        "    (Path.home() / '.spec-editor/projects.json').write_bytes(b'changed')\n"
        "print(os.environ.get('RUNNER_STDOUT', ''))\n"
        "print(os.environ.get('RUNNER_STDERR', ''), file=sys.stderr)\n"
        "sys.exit(int(os.environ.get('RUNNER_EXIT', '0')))\n"
    )
    binary.chmod(0o755)
    env = dict(
        os.environ,
        HOME=str(registry.parent.parent),
        PATH=f"{binary.parent}{os.pathsep}{os.environ['PATH']}",
        RUNNER_RECORD=str(record),
    )
    return project, script, registry, record, env


@pytest.mark.parametrize("part", range(3))
def test_runner_launches_isolated_serial_part(runner_project, part):
    project, script, registry, record, env = runner_project
    before = registry.read_bytes()
    result = subprocess.run(
        ["bash", str(script), str(part)], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    launch = json.loads(record.read_text())
    files = sorted(f"tests/{p.name}" for p in (project / "tests").glob("*.py"))
    assert [arg for arg in launch["args"] if arg.startswith("tests/")] == [
        name for i, name in enumerate(files) if i % 3 == part
    ]
    assert "no:xdist" in launch["args"]
    assert "addopts=" in launch["args"]
    assert "-n" not in launch["args"]
    isolated = launch["env"]
    home = isolated["SPEC_EDITOR_HOME"]
    assert home != env["SPEC_EDITOR_HOME"]
    assert Path(home).is_dir()
    assert isolated["SPEC_EDITOR_LOOP_STATE_DIR"] == home
    assert isolated["SPEC_EDITOR_QUEUE_URL"] == f"file://{home}/queue"
    assert registry.read_bytes() == before
    assert "real registry unchanged:" in result.stdout


def test_runner_checks_coverage_without_launching_pytest(runner_project):
    _, script, registry, record, env = runner_project
    before = registry.read_bytes()
    result = subprocess.run(
        ["bash", str(script), "--check-coverage"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Coverage: 10 files, each in exactly one of three parts" in result.stdout
    assert not record.exists()
    assert registry.read_bytes() == before


def test_runner_rejects_overlapping_parts(runner_project):
    _, script, _, record, env = runner_project
    awk = record.parent / "bin/awk"
    # A broken selector assigns every file to all three parts.
    awk.write_text("#!/bin/sh\ncat\n")
    awk.chmod(0o755)
    result = subprocess.run(
        ["bash", str(script), "--check-coverage"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert "parts do not cover tests/*.py exactly once" in result.stderr
    assert not record.exists()


@pytest.mark.parametrize("args", [[], ["all"]])
def test_runner_all_parts_cover_actual_files_once(runner_project, args):
    project, script, registry, record, env = runner_project
    before = registry.read_bytes()
    env["PYTEST_ADDOPTS"] = "-n auto --maxfail=1"
    result = subprocess.run(
        ["bash", str(script), *args], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    launches = [
        json.loads(line)
        for line in record.with_suffix(".jsonl").read_text().splitlines()
    ]
    assert len(launches) == 3
    files = sorted(f"tests/{p.name}" for p in (project / "tests").glob("*.py"))
    parts = [
        [arg for arg in launch["args"] if arg.startswith("tests/")]
        for launch in launches
    ]
    for k, part in enumerate(parts):
        assert part == files[k::3]
    assert sorted(name for part in parts for name in part) == files
    assert len({launch["env"]["SPEC_EDITOR_HOME"] for launch in launches}) == 3
    assert registry.read_bytes() == before


@pytest.mark.parametrize("args", [["3"], ["-1"], ["0", "1"]])
def test_runner_rejects_invalid_arguments(runner_project, args):
    _, script, _, record, env = runner_project
    result = subprocess.run(
        ["bash", str(script), *args], env=env, capture_output=True, text=True
    )
    assert result.returncode == 2
    assert not record.exists()


def test_runner_refuses_registry_checksum_errors(runner_project):
    _, script, registry, record, env = runner_project
    registry.unlink()
    registry.mkdir()
    result = subprocess.run(
        ["bash", str(script), "0"], env=env, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert not record.exists()


def test_runner_preserves_absent_registry(runner_project):
    _, script, registry, _, env = runner_project
    registry.unlink()
    result = subprocess.run(
        ["bash", str(script), "0"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "real registry unchanged: absent" in result.stdout
    assert not registry.exists()


@pytest.mark.parametrize(
    ("stream", "diagnostic"),
    [
        ("RUNNER_STDOUT", "1 failed, 2 passed"),
        ("RUNNER_STDERR", "1 error in 0.01s"),
        ("RUNNER_STDOUT", "2 errors in 0.01s"),
        (
            "RUNNER_STDERR",
            "RuntimeError: process project is not bound (emit_op_event): "
            "call bind_from_args_or_env at start",
        ),
    ],
)
def test_runner_rejects_failure_diagnostics_even_with_zero_exit(
    runner_project, stream, diagnostic
):
    _, script, registry, _, env = runner_project
    before = registry.read_bytes()
    env[stream] = diagnostic
    result = subprocess.run(
        ["bash", str(script), "0"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 1
    assert diagnostic in result.stdout
    assert (
        "reported failed tests, errors or an unbound process project" in result.stderr
    )
    assert "real registry unchanged:" in result.stdout
    assert registry.read_bytes() == before


@pytest.mark.parametrize("change_registry", [False, True])
def test_runner_propagates_failures_and_registry_changes(
    runner_project, change_registry
):
    _, script, registry, _, env = runner_project
    if change_registry:
        env["RUNNER_CHANGE_REGISTRY"] = "1"
    else:
        env["RUNNER_EXIT"] = "7"
    result = subprocess.run(
        ["bash", str(script), "0"], env=env, capture_output=True, text=True
    )
    if change_registry:
        assert result.returncode == 1
        assert "projects.json of the real home changed" in result.stderr
        assert registry.read_bytes() == b"changed"
    else:
        assert result.returncode == 7
        assert registry.read_bytes() == b'{"projects": {}}\n'
