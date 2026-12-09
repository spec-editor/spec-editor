"""The public-tree CI job installs the external tools its tests run."""

from pathlib import Path

import pytest
import yaml

from src.tracing import implements_module, verifies

implements_module("REQ-500")


ROOT = Path(__file__).resolve().parents[2]


@verifies("COM-609")
def test_public_audit_and_open_core_are_required_gates():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert {"push", "pull_request"} <= set(workflow.get("on", workflow.get(True)))
    jobs = workflow["jobs"]
    steps = jobs["public-tree"]["steps"]
    for name, command in (
        ("Public-tree audit (COM-385)", "python scripts/check_public_tree.py"),
        (
            "Export and check the publication snapshot (COM-608)",
            "python scripts/check_publication_snapshot.py --export",
        ),
        ("Tests without the plugin", "python -m pytest tests/"),
    ):
        step = next(step for step in steps if step.get("name") == name)
        assert command in step["run"]
        assert not step.get("continue-on-error", False)
        assert "if" not in step
    tests = next(
        step for step in steps if step.get("name") == "Tests without the plugin"
    )
    assert tests["working-directory"] == "${{ runner.temp }}/snapshot"
    gate = jobs["ci-pass"]
    assert {"public-tree", "oss-core-only"} <= set(gate["needs"])
    result = gate["steps"][0]
    assert result["env"]["PUBLIC"] == "${{ needs.public-tree.result }}"
    assert result["env"]["OSS"] == "${{ needs.oss-core-only.result }}"
    assert '"$PUBLIC" "$TEST" "$OSS"' in result["run"]
    assert 'if [ "$result" != "success" ]' in result["run"]
    assert "exit 1" in result["run"]

    release = yaml.safe_load(
        (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    )["jobs"]
    assert release["ci-gate"]["uses"] == "./.github/workflows/ci.yml"
    for name, job in release.items():
        if name.startswith("publish-"):
            assert {"ci-gate", "memory-budget"} <= set(job["needs"])


def test_public_tree_installs_ripgrep_and_node_modules_before_the_tests():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["public-tree"]["steps"]
    names = [step.get("name") for step in steps]
    tests = names.index("Tests without the plugin")

    ripgrep = names.index("Install ripgrep (REQ-500)")
    assert "sudo apt-get install -y ripgrep" in steps[ripgrep]["run"]

    node = next(
        i
        for i, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    modules = names.index("Install node modules the tests need (REQ-500)")
    # Dependency order: e2e links e2e-kit, the frontend links Playwright from e2e.
    assert (
        "for package in e2e-kit e2e frontend vscode-extension; do"
        in (steps[modules]["run"])
    )
    assert '(cd "packages/$package" && npm ci)' in steps[modules]["run"]
    assert steps[modules]["working-directory"] == "${{ runner.temp }}/snapshot"

    assert ripgrep < tests
    assert node < modules < tests
    for index in (ripgrep, node, modules):
        assert not steps[index].get("continue-on-error", False)
        assert "if" not in steps[index]


@pytest.mark.parametrize(
    ("workflow_file", "job"),
    [("ci.yml", "oss-core-only"), ("release.yml", "memory-budget")],
)
@verifies("COM-609")
def test_open_core_e2e_step_has_its_tools(workflow_file, job):
    """CI and the release check install what the mandatory e2e run needs."""
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows" / workflow_file).read_text(encoding="utf-8")
    )
    steps = workflow["jobs"][job]["steps"]
    names = [step.get("name") for step in steps]
    node = next(
        i
        for i, step in enumerate(steps)
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    install = names.index("Install what the end-to-end run needs (COM-609)")
    e2e = names.index("End-to-end run of the open core")

    assert node < install < e2e
    assert "for package in e2e-kit e2e frontend; do" in steps[install]["run"]
    assert '(cd "packages/$package" && npm ci)' in steps[install]["run"]
    assert "playwright install --with-deps chromium" in steps[install]["run"]
    assert "SPEC_EDITOR_PROFILE=oss ./run.sh" in steps[e2e]["run"]
    for index in (node, install, e2e):
        assert not steps[index].get("continue-on-error", False)
        assert "if" not in steps[index]


@verifies("COM-609")
def test_public_tree_installs_the_package_before_the_audit():
    """The audit imports src, so a bare setup-python interpreter cannot run it."""
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["public-tree"]["steps"]
    names = [step.get("name") for step in steps]
    install = names.index("Install the audit's dependencies (COM-609)")

    assert "pip install -e ." in steps[install]["run"]
    assert install < names.index("Public-tree audit (COM-385)")
    assert install < names.index("Export and check the publication snapshot (COM-608)")
    assert not steps[install].get("continue-on-error", False)
    assert "if" not in steps[install]
