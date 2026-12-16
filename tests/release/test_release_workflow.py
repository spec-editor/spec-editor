"""Release workflow publishes the wheel to PyPI, versioned from VERSION."""

import tomllib
from pathlib import Path

import yaml

from src.tracing import implements_module, verifies

implements_module("COM-1335")


ROOT = Path(__file__).resolve().parents[2]


def _load(path: str) -> dict:
    return yaml.safe_load((ROOT / path).read_text())


def test_release_triggers_on_version_tags():
    wf = _load(".github/workflows/release.yml")
    on = wf.get("on", wf.get(True))
    assert on["push"]["tags"] == ["v*"]


def test_publish_pypi_builds_and_publishes_wheel():
    job = _load(".github/workflows/release.yml")["jobs"]["publish-pypi"]
    steps = job["steps"]
    assert any("python -m build" in s.get("run", "") for s in steps)
    assert any(
        s.get("uses", "").startswith("pypa/gh-action-pypi-publish") for s in steps
    )


def test_wheel_version_comes_from_version_file():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = (ROOT / "VERSION").read_text().strip()
    assert pyproject["project"]["version"] == version
    assert version.split(".")[0] == "2"


def test_release_workflow_publish_pypi_builds_wheel_and_publishes():
    wf = _load(".github/workflows/release.yml")
    job = wf["jobs"]["publish-pypi"]
    steps = job["steps"]
    runs = " ".join(s.get("run", "") for s in steps)
    assert "python -m build" in runs
    assert any(
        str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish") for s in steps
    )
    assert job["permissions"]["id-token"] == "write"


def test_release_workflow_publish_pypi_version_comes_from_version_file():
    import tomllib

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = (ROOT / "VERSION").read_text().strip()
    assert pyproject["project"]["version"] == version
    assert version.startswith("2.")


@verifies("COM-1335")
def test_release_workflow_publish_pypi():
    """Tagged releases publish a wheel whose declared version matches VERSION."""
    import tomllib

    workflow = _load(".github/workflows/release.yml")
    on = workflow.get("on", workflow.get(True))
    assert on["push"]["tags"] == ["v*"]

    job = workflow["jobs"]["publish-pypi"]
    steps = job["steps"]
    assert job["if"] == "github.event.inputs.publish_pypi != 'false'"
    assert any("python -m build" in step.get("run", "") for step in steps)
    smoke = next(
        step["run"] for step in steps if step.get("name") == "Smoke test built wheel"
    )
    assert "GITHUB_REF_NAME#v" in smoke
    assert "configured_version" in smoke and "actual_version" in smoke
    assert "pip install dist/*.whl" in smoke
    assert "spec-editor --version" in smoke
    assert "spec-editor init --help" in smoke
    assert steps.index(
        next(step for step in steps if step.get("name") == "Smoke test built wheel")
    ) < steps.index(
        next(step for step in steps if step.get("name") == "Publish to PyPI")
    )
    assert any(
        step.get("uses", "").startswith("pypa/gh-action-pypi-publish") for step in steps
    )
    assert job["permissions"]["id-token"] == "write"

    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert pyproject["project"]["version"] == (ROOT / "VERSION").read_text().strip()
    assert (ROOT / "VERSION").read_text().strip().startswith("2.")


@verifies("COM-2054", note="no release artifact is published after a mismatch.")
def test_package_version_check_blocks_every_release_publisher():
    """"""
    jobs = _load(".github/workflows/release.yml")["jobs"]
    steps = jobs["memory-budget"]["steps"]
    check = next(s for s in steps if s.get("name") == "Check release package versions")
    assert check["run"] == "python scripts/check_release_versions.py"
    assert not check.get("continue-on-error", False)
    assert steps.index(check) < next(
        i for i, step in enumerate(steps) if "pip install" in step.get("run", "")
    )
    for name, job in jobs.items():
        if name.startswith("publish-"):
            assert "memory-budget" in job["needs"], name
    release = jobs["github-release"]
    assert "memory-budget" in release["needs"]
    assert "needs.memory-budget.result == 'success'" in release["if"]


def test_release_workflow_publishes_all_plugins_and_extensions():
    """"""
    jobs = _load(".github/workflows/release.yml")["jobs"]
    expected_publishers = {
        "publish-pypi",
        "publish-vscode",
        "publish-dsh-plugin",
        "publish-claude-plugin",
        "publish-antigravity-plugin",
        "publish-jetbrains",
        "publish-zed",
    }
    assert expected_publishers.issubset(jobs)

    vscode_job = jobs["publish-vscode"]
    assert vscode_job.get("permissions", {}).get("id-token") == "write"
    vscode_steps = vscode_job["steps"]
    assert any("vsce package" in s.get("run", "") for s in vscode_steps)
    assert any("--oidc" in s.get("run", "") for s in vscode_steps)
    assert any(
        s.get("uses") == "actions/upload-artifact@v4"
        and s.get("with", {}).get("name") == "vscode-vsix"
        for s in vscode_steps
    )

    dsh_steps = jobs["publish-dsh-plugin"]["steps"]
    assert any("npm publish" in s.get("run", "") for s in dsh_steps)

    claude_job = jobs["publish-claude-plugin"]
    assert "publish-pypi" in claude_job["needs"]
    assert any(
        "packages/claude-plugin/uv.lock" in s.get("run", "")
        for s in claude_job["steps"]
    )

    antigravity_job = jobs["publish-antigravity-plugin"]
    assert "publish-pypi" in antigravity_job["needs"]
    assert any(
        "packages/antigravity-plugin" in s.get("run", "")
        for s in antigravity_job["steps"]
    )

    release = jobs["github-release"]
    assert release.get("permissions", {}).get("contents") == "write"
    assert expected_publishers.issubset(set(release["needs"]))
