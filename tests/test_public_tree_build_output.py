"""Exercise the public audit CLI with generated frontend output."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("COM-1778")


REPO = Path(__file__).resolve().parents[1]


def _run(root, *args):
    return subprocess.run(args, cwd=root, capture_output=True, text=True)


@pytest.fixture
def public_tree(tmp_path):
    """A git checkout with the real audit, ignore rules and translation reader."""
    for rel in (
        "scripts/check_public_tree.py",
        "src/config/translation_parity.py",
        ".gitignore",
    ):
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, dest)
    # Minimal complete translations let the full CLI run without unrelated data.
    for lang in ("en", "es", "pt", "fr", "de", "ru", "tr", "id", "zh", "ko"):
        for rel in (
            f"data/prompts/{lang}.yaml",
            "data/methodologies/waterfall.yaml"
            if lang == "en"
            else f"data/methodologies/waterfall-{lang}.yaml",
            "data/methodologies/_kernel.yaml",
        ):
            dest = tmp_path / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("{}\n", encoding="utf-8")
    assert _run(tmp_path, "git", "init", "-q").returncode == 0
    return tmp_path


@pytest.mark.parametrize("state", ["untracked", "tracked", "modified"])
def test_build_output_is_ignored_and_excluded_from_audit(public_tree, tmp_path, state):
    output = public_tree / "packages/frontend/tmp/nested/generated.js"
    output.parent.mkdir(parents=True)
    output.write_text("spec-editor " + "Auto" + "nomic\n", encoding="utf-8")
    rel = output.relative_to(public_tree).as_posix()
    assert _run(public_tree, "git", "check-ignore", "--no-index", rel).returncode == 0
    if state != "untracked":
        assert _run(public_tree, "git", "add", "-f", rel).returncode == 0
    if state == "modified":
        with output.open("a", encoding="utf-8") as stream:
            stream.write("// rebuilt\n")

    result = _run(public_tree, sys.executable, "scripts/check_public_tree.py")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "packages/frontend/tmp/" not in result.stdout

    export = tmp_path.parent / f"snapshot-{state}"
    result = _run(
        public_tree,
        sys.executable,
        "scripts/check_public_tree.py",
        "--snapshot",
        "--export",
        str(export),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (export / rel).exists()
    assert (export / "scripts/check_public_tree.py").is_file()

    # A similarly named source directory remains subject to the audit.
    sibling = public_tree / "packages/frontend/tmp-source/generated.js"
    sibling.parent.mkdir()
    sibling.write_text(output.read_text(encoding="utf-8"), encoding="utf-8")
    result = _run(public_tree, sys.executable, "scripts/check_public_tree.py")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "packages/frontend/tmp-source/generated.js" in result.stdout
    assert "packages/frontend/tmp/" not in result.stdout
