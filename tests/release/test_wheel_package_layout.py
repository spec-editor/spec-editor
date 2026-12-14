"""Verify the built spec-editor wheel installs under spec_editor/ with no src/ paths."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tomllib
import venv
from pathlib import Path
from zipfile import ZipFile

import pytest

from src.tracing import implements_module, verifies

implements_module("REQ-514")

ROOT = Path(__file__).resolve().parents[2]


def _stage_repo_for_wheel_build(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("pyproject.toml", "setup.py", "MANIFEST.in", "VERSION", "README.md"):
        shutil.copy2(ROOT / name, dest / name)
    ignore = shutil.ignore_patterns(
        "__pycache__", "*.pyc", "node_modules", "frontend_dist"
    )
    shutil.copytree(ROOT / "src", dest / "src", ignore=ignore)
    shutil.copytree(ROOT / "data", dest / "data", ignore=ignore)
    return dest


def _clean_venv_with_wheel(venv_dir: Path, wheel_site_dir: Path) -> Path:
    venv.create(venv_dir, with_pip=False)
    python = venv_dir / "bin" / "python"
    deps = venv_dir / "deps"
    deps.mkdir()
    for entry in Path(pytest.__file__).resolve().parent.parent.iterdir():
        name = entry.name.lower()
        entry_points = entry / "entry_points.txt"
        is_plugin = (
            entry_points.is_file()
            and "[spec_editor.plugins]" in entry_points.read_text(encoding="utf-8")
        )
        is_own = (
            is_plugin
            or name in ("src", "spec_editor")
            or name.startswith(("spec_editor-", "spec_editor_core", "__editable__"))
        )
        if not is_own and entry.suffix != ".pth":
            (deps / entry.name).symlink_to(entry)
    purelib = subprocess.run(
        [
            str(python),
            "-c",
            "import sysconfig; print(sysconfig.get_paths()['purelib'])",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    (Path(purelib) / "wheel_and_deps.pth").write_text(
        f"{wheel_site_dir}\n{deps}\n", encoding="utf-8"
    )
    return python


@verifies("REQ-514")
def test_wheel_lists_no_src_path(tmp_path: Path) -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["scripts"]["spec-editor"] == "spec_editor.main:cli"

    find_cfg = pyproject["tool"]["setuptools"]["packages"]["find"]
    assert "spec_editor*" in find_cfg["include"]
    assert not any(pattern.startswith("src") for pattern in find_cfg["include"])
    assert "spec_editor.plugins*" in find_cfg["exclude"]

    package_data = pyproject["tool"]["setuptools"]["package-data"]
    assert "spec_editor" in package_data
    assert "src" not in package_data

    tree = _stage_repo_for_wheel_build(tmp_path / "tree")
    dist_dir = tmp_path / "dist"
    build = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from setuptools.build_meta import build_wheel; build_wheel({str(dist_dir)!r})",
        ],
        cwd=tree,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert build.returncode == 0, build.stdout + build.stderr
    wheel = next(dist_dir.glob("*.whl"))

    site_dir = tmp_path / "site-packages"
    with ZipFile(wheel) as archive:
        names = archive.namelist()
        src_entries = [
            name for name in names if name == "src" or name.startswith("src/")
        ]
        assert src_entries == []
        assert "spec_editor/__init__.py" in names
        assert "spec_editor/main.py" in names
        assert "spec_editor/mcp/snapshot.schema.json" in names

        top_levels = [
            name for name in names if name.endswith(".dist-info/top_level.txt")
        ]
        if top_levels:
            top_entries = archive.read(top_levels[0]).decode("utf-8").splitlines()
            assert "spec_editor" in top_entries
            assert "src" not in top_entries

        entry_points_files = [
            name for name in names if name.endswith(".dist-info/entry_points.txt")
        ]
        assert len(entry_points_files) == 1
        entry_points_text = archive.read(entry_points_files[0]).decode("utf-8")
        assert "spec-editor = spec_editor.main:cli" in entry_points_text
        assert "src." not in entry_points_text

        archive.extractall(site_dir)

    venv_python = _clean_venv_with_wheel(tmp_path / "clean-venv", site_dir)
    outside = tmp_path / "outside"
    outside.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTHONPATH", "PYTHONHOME", "SPEC_EDITOR_"))
    }
    expected_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    probe = subprocess.run(
        [
            str(venv_python),
            "-P",
            "-c",
            (
                "import importlib.util, sys, spec_editor, spec_editor.main\n"
                "assert callable(spec_editor.main.cli)\n"
                f"assert spec_editor.__version__ == {expected_version!r}\n"
                "assert 'src' not in sys.modules\n"
                "assert importlib.util.find_spec('src') is None\n"
            ),
        ],
        cwd=outside,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert probe.returncode == 0, probe.stdout + probe.stderr
