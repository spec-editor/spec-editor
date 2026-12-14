"""Build real release artifacts and inspect the extension shipped in the wheel."""

import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from zipfile import ZipFile

import pytest

from src.tracing import implements_module

implements_module("COM-2055")


ROOT = Path(__file__).resolve().parents[2]
VSIX_DIR = Path("packages/vscode-extension")


@pytest.fixture
def package_tree(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    for name in ("pyproject.toml", "setup.py", "MANIFEST.in", "VERSION"):
        shutil.copy2(ROOT / name, root / name)
    (root / "README.md").write_text("Release packaging test\n", encoding="utf-8")
    (root / "spec_editor").mkdir()
    (root / "spec_editor/__init__.py").write_text("", encoding="utf-8")
    (root / "VERSION").write_text("2.0\n", encoding="utf-8")
    (root / VSIX_DIR).mkdir(parents=True)
    return root


def _vsix(root, filename_version, manifest_version):
    path = root / VSIX_DIR / f"spec-editor-vscode-{filename_version}.vsix"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "extension/package.json",
            json.dumps({"name": "spec-editor-vscode", "version": manifest_version}),
        )
    return path


def _build(root, kind):
    output = root / "dist"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from setuptools.build_meta import build_{kind}; build_{kind}({str(output)!r})",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    suffix = "*.whl" if kind == "wheel" else "*.tar.gz"
    return next(output.glob(suffix))


def _bundled_vsix(wheel):
    with ZipFile(wheel) as archive:
        return {
            name: archive.read(name)
            for name in archive.namelist()
            if name.endswith(".vsix")
        }


def test_wheel_contains_only_the_matching_extension(package_tree):
    for version in ("1.3.0", "1.4.0", "2.1.0"):
        _vsix(package_tree, version, version)
    current = _vsix(package_tree, "2.0.0", "2.0.0")
    bundled = _bundled_vsix(_build(package_tree, "wheel"))
    assert len(bundled) == 1
    name, content = next(iter(bundled.items()))
    assert name.endswith(f".data/data/share/spec-editor/{current.name}")
    assert content == current.read_bytes()


@pytest.mark.parametrize(
    "candidate", ["absent", "old", "renamed", "corrupt", "missing", "invalid"]
)
def test_wheel_omits_extension_when_no_matching_build_exists(package_tree, candidate):
    if candidate == "absent":
        (package_tree / VSIX_DIR).rmdir()
    elif candidate == "old":
        _vsix(package_tree, "1.4.0", "1.4.0")
    elif candidate == "renamed":
        _vsix(package_tree, "2.0.0", "1.4.0")
    elif candidate == "corrupt":
        (package_tree / VSIX_DIR / "spec-editor-vscode-2.0.0.vsix").write_bytes(
            b"broken zip"
        )
    elif candidate == "missing":
        with ZipFile(
            package_tree / VSIX_DIR / "spec-editor-vscode-2.0.0.vsix", "w"
        ) as archive:
            archive.writestr("README.md", "Missing extension manifest")
    elif candidate == "invalid":
        _vsix(package_tree, "2.0.0", None)
    assert _bundled_vsix(_build(package_tree, "wheel")) == {}


def test_wheel_bundles_at_most_one_matching_extension(package_tree):
    _vsix(package_tree, "2.0", "2.0")
    _vsix(package_tree, "2.0.0", "2.0.0")
    assert len(_bundled_vsix(_build(package_tree, "wheel"))) == 1


def test_empty_release_cannot_match_an_empty_extension_version(package_tree):
    (package_tree / "VERSION").write_text("\n", encoding="utf-8")
    _vsix(package_tree, "2.0.0", "")
    assert _bundled_vsix(_build(package_tree, "wheel")) == {}


@pytest.mark.parametrize("matching", [True, False])
def test_sdist_build_preserves_the_wheel_extension_rule(package_tree, matching):
    _vsix(package_tree, "1.4.0", "1.4.0")
    current = _vsix(package_tree, "2.0.0", "2.0.0") if matching else None
    sdist = _build(package_tree, "sdist")
    extracted = package_tree.parent / "extracted"
    with tarfile.open(sdist) as archive:
        archive.extractall(extracted, filter="data")
    source = next(extracted.iterdir())
    assert (source / "VERSION").read_text(encoding="utf-8").strip() == "2.0"
    bundled = _bundled_vsix(_build(source, "wheel"))
    assert len(bundled) == int(matching)
    if current:
        assert next(iter(bundled.values())) == current.read_bytes()


def test_rebuilding_without_current_vsix_does_not_reuse_old_build_output(package_tree):
    current = _vsix(package_tree, "2.0.0", "2.0.0")
    assert len(_bundled_vsix(_build(package_tree, "wheel"))) == 1
    current.rename(package_tree.parent / current.name)
    assert _bundled_vsix(_build(package_tree, "wheel")) == {}
