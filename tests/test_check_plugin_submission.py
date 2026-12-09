"""CLI acceptance coverage for the offline plugin submission rules."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.tracing import implements_module

implements_module("COM-2052.check_plugin_submission")


ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_plugin_submission.py"


def run_check(root):
    # No site packages or package launchers are available to this offline check.
    return subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), str(root)],
        cwd=root,
        env={**os.environ, "PATH": ""},
        capture_output=True,
        text=True,
        timeout=10,
    )


@pytest.fixture
def plugin_root(tmp_path):
    """Build a fixed valid plugin without depending on the working tree."""
    root = tmp_path / "plugin"
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps(
            {
                "name": "spec-editor",
                "version": "2.0.0",
                "description": "Read, write and validate a project model over MCP.",
                "license": "Apache-2.0",
                "homepage": "https://github.com/spec-editor/spec-editor",
                "repository": "https://github.com/spec-editor/spec-editor",
                "skills": "./plugin-skills",
            }
        ),
        encoding="utf-8",
    )
    (root / "plugin-skills").mkdir()
    (root / "plugin-skills" / "SKILL.md").write_text(
        "---\nname: check-model\ndescription: Check the model.\n---\nRun validation.\n",
        encoding="utf-8",
    )
    write_launcher(root, "uvx", ["--from", "spec-editor==2.0", "spec-editor", "mcp"])
    return root


def write_launcher(root, command, args):
    (root / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"spec-editor": {"command": command, "args": args}}}),
        encoding="utf-8",
    )


def assert_finding(root, finding):
    result = run_check(root)
    assert result.returncode == 1, result
    assert result.stdout.splitlines() == [finding]
    assert result.stderr == ""


def test_check_plugin_submission():
    """The actual repository plugin passes the same CLI check as a submission."""
    result = run_check(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == result.stderr == ""


def test_clean_plugin_exits_zero(plugin_root):
    result = run_check(plugin_root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    "field", ["name", "version", "description", "license", "homepage", "repository"]
)
@pytest.mark.parametrize("value", [None, "", "  ", 42])
def test_manifest_requires_nonempty_string_fields(plugin_root, field, value):
    path = plugin_root / ".claude-plugin" / "plugin.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if value is None:
        del manifest[field]
    else:
        manifest[field] = value
    path.write_text(json.dumps(manifest), encoding="utf-8")
    assert_finding(plugin_root, f"plugin.json: missing manifest field '{field}'")


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("uvx", ["--from", "spec-editor==2.0", "spec-editor", "mcp"]),
        ("uvx", ["--from=spec-editor==2.0", "spec-editor", "mcp"]),
        ("uvx", ["spec-editor==2.0", "mcp"]),
        ("npx", ["-y", "some-server@1.2.3"]),
        ("npx", ["-y", "@scope/some-server@1.2.3"]),
    ],
)
def test_exact_launcher_versions_pass(plugin_root, command, args):
    write_launcher(plugin_root, command, args)
    result = run_check(plugin_root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("command", "args"),
    [
        ("uvx", ["spec-editor", "mcp"]),
        ("uvx", ["--from", "spec-editor", "spec-editor", "mcp"]),
        ("uvx", ["--from=spec-editor>=2.0", "spec-editor", "mcp"]),
        ("uvx", ["--from", "spec-editor==2.*", "spec-editor", "mcp"]),
        ("uvx", ["--from"]),
        ("npx", ["-y", "some-server"]),
        ("npx", ["-y", "some-server@latest"]),
        ("npx", ["-y", "some-server@^1.2.3"]),
        ("spec-editor", ["mcp"]),
    ],
)
def test_unpinned_launcher_exits_nonzero(plugin_root, command, args):
    write_launcher(plugin_root, command, args)
    assert_finding(
        plugin_root, ".mcp.json: server 'spec-editor' launcher is not pinned"
    )


@pytest.mark.parametrize("folder", [".claude-plugin", "plugin-skills/nested"])
@pytest.mark.parametrize(
    ("filename", "content", "finding"),
    [
        ("endpoint.md", b"Connect to http://localhost:8080\n", "http://localhost URL"),
        ("endpoint.md", b"Connect to HTTP://LOCALHOST:8080\n", "http://localhost URL"),
        ("tool.bin", b"\x7fELF\0\0\1", "binary file"),
        ("asset.bin", b"\xff\xfe\x80", "binary file"),
        ("bundle.min.js", b"const x=1;" * 150 + b"\n", "minified code"),
        ("large.md", b"a\n" * (128 * 1024) + b"\n", "file over 256 KiB"),
    ],
    # Ids from the file content would overflow PYTEST_CURRENT_TEST on Linux (E2BIG).
    ids=["localhost", "localhost-upper", "elf", "non-utf8", "minified", "large"],
)
def test_plugin_file_findings_exit_nonzero(
    plugin_root, folder, filename, content, finding
):
    path = plugin_root / folder / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    assert_finding(plugin_root, f"{folder}/{filename}: {finding}")


def test_exactly_256_kib_is_allowed(plugin_root):
    (plugin_root / "plugin-skills" / "limit.md").write_bytes(b"a\n" * (128 * 1024))
    result = run_check(plugin_root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == result.stderr == ""
