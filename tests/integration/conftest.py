"""Shared harness for execution-based ``claude`` CLI tests.

The wiring requirements over the Claude Code CLI are verified by
*execution*, never by reading the provider's source: COM-162 spells that
out ("interception argv actually launched CLI"), because a judge reading
``src/config/settings.py`` is exactly what missed the missing
``project_path`` in the first place. So these tests put a fake ``claude``
first on ``PATH``, let :class:`~src.providers.claude_code_provider.ClaudeCodeProvider`
really launch it, and assert on the argv the binary was actually invoked
with.

The fake binary records one numbered file per invocation — a test may
launch the provider more than once and compare the launches — and prints
the same stream-json events the real CLI prints under
``--output-format stream-json``, so the provider parses a normal result
(COM-229).
Arguments are stored NUL-separated because ``--system-prompt``'s value
contains newlines.

:class:`CliRecorder` (the ``fake_claude`` fixture's value) is how a test
reads those records back.
"""

from __future__ import annotations

import json
import os
import textwrap
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.registry_stub import register_engine

_FAKE_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    #!/bin/bash
    set -u
    RECORD_DIR="@RECORD_DIR@"
    mkdir -p "$RECORD_DIR"
    # One file per invocation, numbered in launch order.
    n=$(find "$RECORD_DIR" -name 'args.*' | wc -l | tr -d ' ')
    # NUL-separated: --system-prompt's value contains newlines.
    printf '%s\\0' "$@" > "$RECORD_DIR/args.$n"
    cat > /dev/null
    cat <<'JSON'
    {"type":"system","subtype":"init","session_id":"fake","tools":[]}
    {"type":"assistant","message":{"content":[{"type":"text","text":"OK-FAKE"}]}}
    {"type":"result","subtype":"success","result":"OK-FAKE","is_error":false,"stop_reason":"end_turn","num_turns":1,"session_id":"fake","total_cost_usd":0.001,"usage":{"input_tokens":10,"output_tokens":2}}
    JSON
    exit 0
    """
)


@dataclass(frozen=True)
class CliRecorder:
    """The argv of every ``claude`` launch the provider really made.

    ``index`` selects the launch: ``-1`` (default) is the latest one,
    ``0`` the first — the order the provider launched them in.
    """

    record_dir: Path

    def runs(self) -> list[list[str]]:
        """Every recorded launch's argv, in launch order."""
        files = sorted(
            self.record_dir.glob("args.*"), key=lambda p: int(p.suffix.lstrip("."))
        )
        runs: list[list[str]] = []
        for path in files:
            parts = path.read_bytes().split(b"\0")
            if parts and parts[-1] == b"":
                parts = parts[:-1]
            runs.append([part.decode("utf-8") for part in parts])
        return runs

    def argv(self, index: int = -1) -> list[str]:
        runs = self.runs()
        assert runs, "the provider never launched the CLI"
        return runs[index]

    def flag(self, name: str, index: int = -1) -> str:
        """The value the CLI got for ``name`` (fails if the flag is absent)."""
        argv = self.argv(index)
        assert name in argv, f"{name} missing from argv: {argv}"
        return argv[argv.index(name) + 1]

    def system_prompt(self, index: int = -1) -> str:
        return self.flag("--system-prompt", index)

    def mcp_config(self, index: int = -1) -> dict:
        """The ``--mcp-config`` payload as the CLI received it."""
        return json.loads(self.flag("--mcp-config", index))


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliRecorder:
    """A fake ``claude`` first on PATH; returns its :class:`CliRecorder`."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    record_dir = tmp_path / "record"
    record_dir.mkdir()

    script = bin_dir / "claude"
    script.write_text(_FAKE_CLAUDE_SCRIPT.replace("@RECORD_DIR@", str(record_dir)))
    script.chmod(0o755)

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return CliRecorder(record_dir)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty, registered project directory for the launch under test."""
    return register_engine(monkeypatch, tmp_path, "PRJ", tmp_path / "proj")


@pytest.fixture
def mcp_transports(monkeypatch: pytest.MonkeyPatch):
    """Point both MCP transports at "reachable" / "silent".

    Only the two probes are faked — the transport decision, the config
    payload, the allowlist and the command line are the real ones, since
    those are what the argv assertions are about. Binding the real
    ``127.0.0.1:8088`` instead would collide with the developer's own
    running MCP server.
    """

    def set_transports(*, up: bool) -> None:
        monkeypatch.setattr(
            "src.providers.mcp_access.probe_http", lambda url, timeout_s=2.0: up
        )

    return set_transports
