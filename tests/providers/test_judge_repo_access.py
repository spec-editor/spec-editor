"""COM-499: the acceptance-criterion judge is a single-turn call with no
MCP config and no tools at all -- the agentic, read-only Read/Grep judge
of COM-269 is gone (REQ-010): a missing file is a second host-assembled
evidence pass, never the judge's own repository call.
"""

from __future__ import annotations

import pytest

from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.mcp_access import build_mcp_access, is_single_turn_role
from tests.registry_stub import register_engine  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    return register_engine(monkeypatch, tmp_path, "PRJ", tmp_path / "proj")


def _up(_url: str) -> bool:
    return True


class TestJudgeSingleTurnNoTools:
    """The judge's own role names get no MCP access at all."""

    @pytest.mark.parametrize(
        "role",
        ["tester-judge", "Tester-Judge", "judge", "judge-2", "criterion_judge"],
    )
    def test_judge_single_turn_no_tools(self, role: str) -> None:
        assert is_single_turn_role(role) is True

        provider = ClaudeCodeProvider(model="sonnet", role=role, project_path=None)

        assert provider.resolve_mcp_access() is None
        assert provider._tool_args() == ["--tools", "", "--strict-mcp-config"]

    def test_judge_single_turn_never_calls_build_mcp_access(self, monkeypatch) -> None:
        # A single-turn role never reaches build_mcp_access (no HTTP probe,
        # no access grant) -- the launch is the same as a plain
        # role-less call, decided at ``resolve_mcp_access`` alone.
        provider = ClaudeCodeProvider(
            model="sonnet", role="tester-judge", project_path=None
        )

        def _boom(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("build_mcp_access must not be reached")

        monkeypatch.setattr("src.providers.mcp_access.build_mcp_access", _boom)
        monkeypatch.setattr("src.providers.factory.grant_headless_role_access", _boom)

        assert provider.resolve_mcp_access() is None

    def test_judge_readonly_tools_are_not_given_to_other_roles(self, project) -> None:
        access = build_mcp_access(project, role="tester", http_probe=_up)

        assert access.extra_allowed_tools == ()


class TestTesterJudgeRoleKey:
    """The judge's model is routed by ``tester-judge``, not the agentic
    ``tester`` role (COM-499)."""

    def test_tester_judge_role_key_is_not_agentic_tester(self) -> None:
        assert is_single_turn_role("tester-judge") is True
        assert is_single_turn_role("tester") is False
