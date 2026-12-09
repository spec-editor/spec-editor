"""Run the release gate against complete and broken release trees."""

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from scripts.check_release_versions import PACKAGES, VSIX_DIR, violations
from src.tracing import implements_module

implements_module("COM-2054")


ROOT = Path(__file__).resolve().parents[2]


VSIX = f"{VSIX_DIR}/spec-editor-vscode-2.0.0.vsix"


def _vsix(root, version, name="spec-editor-vscode-2.0.0.vsix"):
    path = root / VSIX_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("extension/package.json", json.dumps({"version": version}))
    return path


def _relative(relative):
    return VSIX if relative == VSIX_DIR else relative


@pytest.fixture
def release_tree(tmp_path):
    (tmp_path / "VERSION").write_text("2.0\n")
    _vsix(tmp_path, "2.0.0")
    for _, relative, _ in PACKAGES:
        path = tmp_path / relative
        if relative == VSIX_DIR:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        content = (
            json.dumps({"version": "2.0.0"})
            if path.suffix == ".json"
            else "[tool.example]\nversion = '9.9'\n[project]\nversion = '2.0.0'\n"
        )
        path.write_text(content)
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts/check_release_versions.py", tmp_path / "scripts")
    return tmp_path


def _check(root):
    return subprocess.run(
        [sys.executable, str(root / "scripts/check_release_versions.py")],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_core_and_extension_manifest_match_in_tree():
    assert [v for v in violations(ROOT) if v.startswith(("core", "editor"))] == []


def _break(root, relative):
    if relative == VSIX_DIR:
        _vsix(root, "1.4.0")
        return
    path = root / relative
    path.write_text(path.read_text().replace("2.0.0", "1.4.0"))


def test_check_accepts_equivalent_release_versions_and_reads_project_table(
    release_tree,
):
    result = _check(release_tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert violations(release_tree) == []


@pytest.mark.parametrize(("name", "relative", "_"), PACKAGES)
def test_check_rejects_each_mismatched_package(release_tree, name, relative, _):
    _break(release_tree, relative)
    result = _check(release_tree)
    assert result.returncode == 1, result.stdout + result.stderr
    assert len(result.stdout.splitlines()) == 1
    for expected in (name, _relative(relative), "1.4.0", "VERSION 2.0"):
        assert expected in result.stdout


def test_check_reports_all_mismatches(release_tree):
    for _, relative, _ in PACKAGES:
        _break(release_tree, relative)
    result = _check(release_tree)
    assert result.returncode == 1
    assert len(result.stdout.splitlines()) == len(PACKAGES)
    for name, relative, _ in PACKAGES:
        assert name in result.stdout and _relative(relative) in result.stdout


@pytest.mark.parametrize("content", ["", "not metadata", "[project]\nversion=20"])
def test_check_rejects_unreadable_or_missing_core_version(release_tree, content):
    (release_tree / "pyproject.toml").write_text(content)
    result = _check(release_tree)
    assert result.returncode == 1
    assert "core (pyproject.toml)" in result.stdout
    assert "VERSION 2.0" in result.stdout
    assert "Traceback" not in result.stderr


def test_check_requires_a_bundled_vsix(release_tree):
    _vsix(release_tree, "2.0.0").unlink()
    result = _check(release_tree)
    assert result.returncode == 1
    assert "bundled editor extension" in result.stdout
    assert "Traceback" not in result.stderr


def test_check_reads_the_newest_vsix_and_ignores_corrupt_ones(release_tree):
    _vsix(release_tree, "0.2.2", "spec-editor-vscode-0.2.2.vsix")
    assert _check(release_tree).returncode == 0
    (release_tree / VSIX_DIR / "spec-editor-vscode-2.1.0.vsix").write_bytes(b"x")
    result = _check(release_tree)
    assert result.returncode == 1
    assert "spec-editor-vscode-2.1.0.vsix" in result.stdout


def test_check_never_names_or_reads_the_commercial_plugin(release_tree):
    script = (ROOT / "scripts/check_release_versions.py").read_text()
    assert "plugins/" not in script and "commercial" not in script
    assert not (release_tree / "plugins").exists()
    assert _check(release_tree).returncode == 0


@pytest.mark.parametrize("content", ["{", "[]", '{"version": null}', '{"version": 20}'])
def test_check_rejects_invalid_extension_manifest(release_tree, content):
    (release_tree / "packages/vscode-extension/package.json").write_text(content)
    result = _check(release_tree)
    assert result.returncode == 1
    assert "editor extension (packages/vscode-extension/package.json)" in result.stdout
    assert "VERSION 2.0" in result.stdout


def test_check_requires_nonempty_version(release_tree):
    (release_tree / "VERSION").write_text("\n")
    result = _check(release_tree)
    assert result.returncode == 1
    assert "VERSION" in result.stdout and "missing" in result.stdout


@pytest.mark.parametrize("failure", ["absent", "invalid encoding"])
def test_check_reports_unreadable_release_version_without_traceback(
    release_tree, failure
):
    path = release_tree / "VERSION"
    if failure == "absent":
        path.rename(path.with_suffix(".unavailable"))
    else:
        path.write_bytes(b"\xff")
    result = _check(release_tree)
    assert result.returncode == 1
    assert "VERSION: cannot read release version" in result.stdout
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("declared", [0, False, [], {}])
def test_check_names_the_actual_invalid_declared_version(release_tree, declared):
    path = release_tree / "packages/vscode-extension/package.json"
    path.write_text(json.dumps({"version": declared}))
    result = _check(release_tree)
    assert result.returncode == 1
    assert f"version {declared!r} differs from VERSION 2.0" in result.stdout
    assert "editor extension (packages/vscode-extension/package.json)" in result.stdout


def test_make_release_check_stops_before_expensive_tests_on_mismatch(release_tree):
    path = release_tree / "pyproject.toml"
    path.write_text(path.read_text().replace("2.0.0", "1.4.0"))
    python = release_tree / ".venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(sys.executable)
    result = subprocess.run(
        ["make", "-f", str(ROOT / "Makefile"), "release-check"],
        cwd=release_tree,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert "core" in result.stdout
    assert "1.4.0" in result.stdout and "2.0" in result.stdout
    assert "pytest" not in result.stdout
