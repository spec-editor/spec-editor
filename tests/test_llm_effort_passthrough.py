"""COM-060: the resolved effort reaches the claude-code CLI, or a WARN says it did not."""

from __future__ import annotations

from unittest.mock import patch

from src.providers import claude_code_provider as ccp
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.tracing import implements_module

implements_module("COM-060")


def _args(effort: str, supported: bool) -> list[str]:
    provider = ClaudeCodeProvider("opus", role="coding", effort=effort)
    with patch.object(ccp, "claude_code_supports_effort", return_value=supported):
        return provider._effort_args()


def test_effort_is_passed_to_the_cli():
    assert _args("high", True) == ["--effort", "high"]


def test_unsupported_effort_warns_and_the_call_still_runs():
    with patch.object(ccp.logger, "warning") as warn:
        assert _args("high", False) == []
    warn.assert_called_once()
    kw = warn.call_args.kwargs
    assert kw["requested_effort"] == "high"
    assert kw["effort_supported"] is False
    assert kw["role"] == "coding" and kw["model"] == "opus"


def test_no_effort_adds_no_flag():
    assert _args("", True) == []
