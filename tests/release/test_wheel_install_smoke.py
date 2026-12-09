"""The required CI operation exercises the installed wheel, away from source."""

from pathlib import Path

import yaml

from src.tracing import implements_module, verifies

implements_module("COM-1336")


ROOT = Path(__file__).resolve().parents[2]


def _workflow():
    return yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())


def test_wheel_install_smoke_builds_and_installs_in_a_clean_environment():
    jobs = _workflow()["jobs"]
    job = jobs["wheel_install_smoke"]
    # The operation must run on every CI invocation, and any failed shell
    # command must fail it (the GitHub Actions bash default is -e).
    assert "if" not in job
    assert not job.get("continue-on-error", False)
    steps = job["steps"]
    build = next(s for s in steps if s.get("name") == "Build the wheel")
    smoke = next(
        s for s in steps if s.get("name") == "Install in a clean venv and run the CLI"
    )
    assert steps.index(build) < steps.index(smoke)
    assert 'python -m build --wheel --outdir "$RUNNER_TEMP/wheelhouse"' in build["run"]
    assert smoke["working-directory"] == "${{ runner.temp }}"
    assert smoke["env"]["PYTHONPATH"] == ""
    assert smoke["env"]["PYTHONHOME"] == ""
    assert smoke["env"]["PYTHONNOUSERSITE"] == "1"
    assert smoke["env"]["SPEC_EDITOR_HOME"] == "${{ runner.temp }}/smoke-home"
    commands = smoke["run"]
    assert 'python -m venv "$RUNNER_TEMP/smoke-venv"' in commands
    assert "--system-site-packages" not in commands
    assert 'smoke_python="$RUNNER_TEMP/smoke-venv/bin/python"' in commands
    assert 'smoke_cli="$RUNNER_TEMP/smoke-venv/bin/spec-editor"' in commands
    assert '"$smoke_python" -m pip install "$RUNNER_TEMP"/wheelhouse/*.whl' in commands
    assert "continue-on-error" not in build
    assert "continue-on-error" not in smoke


def test_wheel_install_smoke_checks_version_and_initializes_a_project():
    steps = _workflow()["jobs"]["wheel_install_smoke"]["steps"]
    commands = next(
        s["run"]
        for s in steps
        if s.get("name") == "Install in a clean venv and run the CLI"
    )
    assert '< "$GITHUB_WORKSPACE/VERSION"' in commands
    assert '"$smoke_cli" --version' in commands
    assert 'if [ "$actual" != "$expected" ]; then' in commands
    assert "exit 1" in commands
    assert 'cd "$RUNNER_TEMP"' in commands
    assert (
        '"$smoke_cli" init --path "$RUNNER_TEMP/smoke-project" '
        "--non-interactive --methodology waterfall"
    ) in commands
    assert 'test -n "$(ls -A "$RUNNER_TEMP/smoke-project")"' in commands


@verifies("COM-1321", note="CI and release run the command from the wheel.")
def test_built_wheel_is_checked_for_mcp_install_before_publishing():
    """"""
    smoke = next(
        s["run"]
        for s in _workflow()["jobs"]["wheel_install_smoke"]["steps"]
        if s.get("name") == "Install in a clean venv and run the CLI"
    )
    lines = [line.strip() for line in smoke.splitlines()]
    command = '"$smoke_cli" mcp install --help'
    assert lines.index('cd "$RUNNER_TEMP"') < lines.index(command)

    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    steps = release["jobs"]["publish-pypi"]["steps"]
    names = [s.get("name") for s in steps]
    check = steps[names.index("Smoke test built wheel")]
    assert not check.get("continue-on-error", False)
    assert (
        "(cd /tmp && /tmp/spec-editor-wheel-smoke/bin/spec-editor mcp install --help)"
        in [line.strip() for line in check["run"].splitlines()]
    )
    assert names.index("Smoke test built wheel") < names.index("Publish to PyPI")


@verifies("COM-1321", note="the four mandatory-client tests block CI.")
def test_ci_runs_the_mandatory_client_tests():
    """"""
    jobs = _workflow()["jobs"]
    job = jobs["test"]
    step = next(
        s for s in job["steps"] if "tests/cli/test_mcp_install.py" in s.get("run", "")
    )
    # The whole file, so no -k selection can drop a mandatory client.
    assert step["run"] == (
        "python -m pytest tests/cli/test_mcp_install.py -v --tb=short"
    )
    assert "if" not in step and not step.get("continue-on-error", False)
    assert "if" not in job and not job.get("continue-on-error", False)
    gate = jobs["ci-pass"]
    check = next(s for s in gate["steps"] if s.get("name") == "Check results")
    assert "test" in gate["needs"]
    assert check["env"]["TEST"] == "${{ needs.test.result }}"
    assert '"$TEST"' in check["run"]


def test_wheel_install_smoke_failure_blocks_ci():
    gate = _workflow()["jobs"]["ci-pass"]
    assert "wheel_install_smoke" in gate["needs"]
    assert gate["if"] == "always()"
    check = next(s for s in gate["steps"] if s.get("name") == "Check results")
    assert check["env"]["WHEEL"] == "${{ needs.wheel_install_smoke.result }}"
    assert '"$WHEEL"' in check["run"]
    assert '"$result" != "success"' in check["run"]
    assert "exit 1" in check["run"]
