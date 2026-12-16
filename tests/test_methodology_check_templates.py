"""Tests for methodology architecture check templates (COM-3026)."""

from __future__ import annotations

import json
import os
import shlex
import stat
import subprocess
from pathlib import Path

import pytest

from src.config._data_path import data_path
from src.config.methodology import Methodology, load_methodology
from src.tracing import verifies


def _write_fake_bin(bin_dir: Path, name: str, script_body: str) -> Path:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{script_body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _run_template_command(
    command: str, files: list[str], cwd: Path, bin_dir: Path
) -> tuple[int, list[dict]]:
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    done = subprocess.run(
        [*shlex.split(command), *files],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    listed = json.loads(done.stdout or "[]")
    assert isinstance(listed, list), (done.stdout, done.stderr)
    return done.returncode, listed


@verifies("COM-3026")
def test_methodology_ships_ecosystem_check_templates(tmp_path: Path):
    methodology = load_methodology(data_path("methodologies/waterfall.yaml"))
    assert methodology.unknown_fields == ()

    templates = methodology.load_check_templates()
    by_tool = {str(t["tool"]).lower(): t for t in templates}

    assert "semgrep" in by_tool
    assert "import-linter" in by_tool or "tach" in by_tool
    assert "dependency-cruiser" in by_tool
    assert "archunit" in by_tool

    for tpl in templates:
        assert str(tpl.get("name") or "").strip()
        assert str(tpl.get("command") or "").strip()
        assert shlex.split(tpl["command"])
        out_fmt = tpl.get("output_format") or {}
        assert {"file", "line", "rule"}.issubset(set(out_fmt.get("fields") or ()))

    # Mutating returned templates must not mutate the methodology instance.
    copy_check = methodology.load_check_templates()
    copy_check[0]["command"] = "mutated"
    assert methodology.load_check_templates()[0]["command"] != "mutated"

    # Exercise each template command with stub binaries in violation and clean modes.
    viol_bin = tmp_path / "viol_bin"
    viol_bin.mkdir()
    _write_fake_bin(
        viol_bin,
        "semgrep",
        'printf \'%s\\n\' \'{"results": [{"path": "src/app.py", "start": {"line": 14}, "check_id": "no-raw-sql"}]}\'\nexit 1',
    )
    _write_fake_bin(
        viol_bin,
        "lint-imports",
        "printf '%s\\n' 'storage_boundary (BROKEN)' 'src.api.handler -> src.storage.raw (l.27)'\nexit 1",
    )
    _write_fake_bin(
        viol_bin,
        "depcruise",
        'printf \'%s\\n\' \'{"summary": {"violations": [{"from": "src/ui/page.ts", "to": "src/db/raw.ts", "rule": {"name": "no-db-in-ui"}}]}}\'\nexit 1',
    )
    _write_fake_bin(
        viol_bin,
        "mvn",
        "printf '%s\\n' \"Architecture Violation - Rule 'no-cycles' was violated:\" '  at (OrderService.java:42)'\nexit 1",
    )

    expected_violations = {
        "semgrep": (
            ["src/app.py"],
            [{"file": "src/app.py", "line": 14, "rule": "no-raw-sql"}],
        ),
        "import-linter": (
            ["src/api/handler.py"],
            [{"file": "src/api/handler.py", "line": 27, "rule": "storage_boundary"}],
        ),
        "dependency-cruiser": (
            ["src/ui/page.ts"],
            [{"file": "src/ui/page.ts", "line": 1, "rule": "no-db-in-ui"}],
        ),
        "archunit": (
            ["OrderService.java"],
            [{"file": "OrderService.java", "line": 42, "rule": "no-cycles"}],
        ),
    }

    for tool, (files, expected) in expected_violations.items():
        rc, listed = _run_template_command(
            by_tool[tool]["command"], files, tmp_path, viol_bin
        )
        assert rc != 0, f"{tool} should exit non-zero on violations"
        assert listed == expected, f"{tool} produced unexpected violations: {listed}"

    clean_bin = tmp_path / "clean_bin"
    clean_bin.mkdir()
    _write_fake_bin(clean_bin, "semgrep", "printf '%s\\n' '{\"results\": []}'\nexit 0")
    _write_fake_bin(
        clean_bin,
        "lint-imports",
        "printf '%s\\n' 'Contracts: 1 kept, 0 broken.'\nexit 0",
    )
    _write_fake_bin(
        clean_bin,
        "depcruise",
        "printf '%s\\n' '{\"summary\": {\"violations\": []}}'\nexit 0",
    )
    _write_fake_bin(
        clean_bin, "mvn", "printf '%s\\n' 'Tests run: 1, Failures: 0'\nexit 0"
    )

    for tool, (files, _expected) in expected_violations.items():
        rc, listed = _run_template_command(
            by_tool[tool]["command"], files, tmp_path, clean_bin
        )
        assert rc == 0, f"{tool} should exit 0 when clean"
        assert listed == [], f"{tool} should return empty violation list when clean"


@verifies("COM-3026")
def test_load_check_templates_validates_required_fields():
    bad_missing_cmd = Methodology(
        name="sample",
        check_templates=[{"name": "semgrep", "tool": "semgrep"}],
    )
    with pytest.raises(ValueError, match="command"):
        bad_missing_cmd.load_check_templates()

    bad_fields = Methodology(
        name="sample",
        check_templates=[
            {
                "name": "semgrep",
                "tool": "semgrep",
                "command": "python3 -c 'print(\"[]\")'",
                "output_format": {"fields": ["file", "line"]},
            }
        ],
    )
    with pytest.raises(ValueError, match="output_format.fields"):
        bad_fields.load_check_templates()
