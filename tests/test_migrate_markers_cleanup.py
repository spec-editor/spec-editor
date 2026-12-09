"""Regression coverage for the guarded marker whitespace cleanup."""

import ast
import subprocess
from pathlib import Path

import pytest

from src.code_index.migrate_markers import clean_whitespace_lines, rewrite_markers
from src.tracing import verifies


@pytest.mark.parametrize(
    ("docstring", "expected"),
    [
        ('"""\n    @implements COM-546\n    """', ""),
        ('"""\n    \n    @implements COM-546\n    \n    """', ""),
        ('"""Prose.\n    @implements COM-546\n    More.\n    """', "Prose.\nMore."),
    ],
)
@verifies("COM-2554.migrate_markers", "COM-2567.remove_marker_line")
def test_marker_line_removal(docstring, expected):
    source = f"def run():\n    {docstring}\n"
    rewritten = rewrite_markers(source, "src/sample.py")
    function = ast.parse(rewritten).body[-1]
    assert ast.get_docstring(function) == expected
    assert not any(line and not line.strip() for line in rewritten.splitlines())
    assert "COM-546" in rewritten
    assert rewrite_markers(rewritten, "src/sample.py") == rewritten


@pytest.mark.parametrize("failure", [None, 0, 1, 2, 3])
@verifies("COM-2569.clean_whitespace_lines")
def test_cleanup_requires_every_ci_gate(tmp_path, monkeypatch, failure):
    import src.code_index.migrate_markers as migration

    dirty = 'def run():\n    """Prose.\n    \n    More.\n    """\n'
    paths = ["src/sample.py", "tests/test_sample.py", "plugins/atlas/sample.py"]
    for relative in paths:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dirty)
    outside = tmp_path / "outside.py"
    outside.write_text(dirty)
    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", "/outside/plugins")
    run = subprocess.run
    gates = []

    def check(command, **kwargs):
        if "--fix" in command:
            return run(command, **kwargs)
        copy = Path(kwargs["cwd"])
        assert copy != tmp_path
        assert (copy / paths[0]).read_text() != dirty
        assert all((tmp_path / relative).read_text() == dirty for relative in paths)
        if "ruff" in command:
            assert command[-3:] == ["src", "tests", "plugins/atlas"]
        else:
            assert kwargs["env"]["SPEC_EDITOR_IMPLEMENTS_MODE"] == "strict"
            assert kwargs["env"]["PYTHONPATH"] == str(copy)
            assert "SPEC_EDITOR_PLUGINS_PATH" not in kwargs["env"]
        index = len(gates)
        gates.append(command)
        return subprocess.CompletedProcess(
            command, int(index == failure), stdout="gate failed", stderr=""
        )

    monkeypatch.setattr(migration.subprocess, "run", check)
    if failure is None:
        assert clean_whitespace_lines(tmp_path) == sorted(paths)
        assert len(gates) == 4
        for relative in paths:
            assert not any(
                line and not line.strip()
                for line in (tmp_path / relative).read_text().splitlines()
            )
    else:
        with pytest.raises(
            ValueError, match="whitespace cleanup not landed: gate failed"
        ):
            clean_whitespace_lines(tmp_path)
        assert len(gates) == failure + 1
        assert all((tmp_path / relative).read_text() == dirty for relative in paths)
    assert outside.read_text() == dirty
