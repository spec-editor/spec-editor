"""Regression tests for the Cyrillic rule of scripts/check_public_tree.py."""

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module(
    "COM-642",
    "REQ-094",
    note="findings are per line (``path:line``).; every Python file is audited without exemptions.",
)


REPO = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO / "scripts" / "check_public_tree.py"
FORMER_EXEMPT = (
    "src/main.py",
    "tests/test_yaml_repair.py",
    "tests/test_init_methodology_domain.py",
)


def _load():
    spec = importlib.util.spec_from_file_location("check_public_tree", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _audit(root: Path, monkeypatch, capsys) -> tuple[int, str]:
    module = _load()
    monkeypatch.setattr(module, "ROOT", root)
    code = module.main()
    return code, capsys.readouterr().out


def _named(out: str) -> set[str]:
    """Files named by the Cyrillic findings, without their line numbers."""
    return {
        line.split()[-1].rsplit(":", 1)[0]
        for line in out.splitlines()
        if line.strip().startswith("Cyrillic")
    }


def _copy_tree(dest: Path) -> list[str]:
    ignore = shutil.ignore_patterns("__pycache__", "node_modules")
    for d in ("src", "tests", "scripts"):
        shutil.copytree(REPO / d, dest / d, ignore=ignore)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    return sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*.py"))


def test_clean_tree_has_no_py_cyrillic_findings(tmp_path, monkeypatch, capsys):
    _copy_tree(tmp_path)
    code, out = _audit(tmp_path, monkeypatch, capsys)
    # Other audit rules may flag a bare copy; only the Cyrillic rule is asserted.
    cyrillic = [rel for rel in _named(out) if rel.endswith(".py")]
    assert cyrillic == []


def test_every_py_file_with_cyrillic_is_named(tmp_path, monkeypatch, capsys):
    files = _copy_tree(tmp_path)
    for rel in FORMER_EXEMPT:
        assert rel in files
    for rel in files:
        with (tmp_path / rel).open("a", encoding="utf-8") as f:
            f.write("\n# \u041f\u0440\u0438\u0432\u0435\u0442\n")
    code, out = _audit(tmp_path, monkeypatch, capsys)
    assert code != 0
    assert set(files) <= _named(out)


def test_audit_source_has_no_cyrillic_exemption():
    src = MODULE_PATH.read_text(encoding="utf-8")
    # No exempt path may be named anywhere in the audit.
    for rel in FORMER_EXEMPT:
        assert rel not in src
    assert "noqa: cyrillic" not in src.lower()


def test_cli_exits_nonzero_and_names_each_file(tmp_path):
    files = _copy_tree(tmp_path)
    shutil.copy(MODULE_PATH, tmp_path / "scripts" / "check_public_tree.py")
    for rel in files:
        with (tmp_path / rel).open("a", encoding="utf-8") as f:
            f.write("\n# \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430\n")
    res = subprocess.run(
        [sys.executable, "scripts/check_public_tree.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert res.returncode != 0
    assert set(files) <= _named(res.stdout)


@pytest.mark.parametrize(
    "rel",
    [
        "src/.hidden/example.py",
        "tests/build/example.py",
        "scripts/dist/example.py",
        "tests/test_content_language.py",
        "tests/test_validator_requirement_form.py",
    ],
)
@verifies("COM-642", note="even a broad allowlist cannot exempt Python files.")
def test_python_files_cannot_be_allowlisted(tmp_path, monkeypatch, rel):
    """"""
    module = _load()
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "ALLOWED_CYRILLIC_PREFIXES", module.CODE_DIRS)
    monkeypatch.setattr(module, "ALLOWED_CYRILLIC_GLOBS", ("**/*.py",))
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    path.write_text("# \u041f\u0440\u0438\u0432\u0435\u0442\n", encoding="utf-8")
    assert module.cyrillic_findings() == [
        (f"{rel}:1", "Cyrillic: # \u041f\u0440\u0438\u0432\u0435\u0442")
    ]


@pytest.mark.parametrize(
    "letter", ["\u0416", "\u0406", "\u0510", "\u1c80", "\u2de0", "\ua640", "\U0001e030"]
)
@verifies("COM-642", note="the rule covers the Cyrillic Unicode blocks.")
def test_cyrillic_detection_includes_non_russian_letters(letter):
    """"""
    assert _load().CYRILLIC.search(letter)
