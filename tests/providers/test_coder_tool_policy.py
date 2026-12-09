"""Tests for COM-258: the coder's non-interactive tool catalog and its gate.

Three things are covered:

- the built CLI argv (:mod:`src.providers.mcp_access`,
  :mod:`src.providers.claude_code_provider`) never carries a
  :data:`~src.providers.coder_tool_policy.NON_INTERACTIVE_UNSAFE_TOOLS`
  entry, whatever produced the coder's tool surface;
- a coder role configuration naming one of them is rejected at registry
  load time with an explicit error naming the tool;
- :func:`~src.providers.coder_tool_policy.resolve_coder_toolset`'s
  approved/unapproved owner-gate paths.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from src.agents.registry import AgentRegistry
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.providers.coder_tool_policy import (
    APPROVED_CODER_TOOLSET,
    CODER_TOOLSET_GATE_KIND,
    NON_INTERACTIVE_UNSAFE_TOOLS,
    CoderToolsetApproval,
    UnapprovedCoderToolsetChangeError,
    UnsafeCoderToolError,
    assert_coder_toolset_safe,
    resolve_coder_toolset,
)
from src.providers.mcp_access import build_mcp_access
from tests.registry_stub import register_engine  # noqa: E402


@pytest.fixture
def project(tmp_path, monkeypatch):
    return register_engine(monkeypatch, tmp_path, "PRJ", tmp_path / "proj")


def _up(_url: str) -> bool:
    return True


# ──────────────────────────────────────────────────────────────────
# The catalog itself
# ──────────────────────────────────────────────────────────────────


class TestAssertCoderToolsetSafe:
    @pytest.mark.parametrize("tool", NON_INTERACTIVE_UNSAFE_TOOLS)
    def test_rejects_every_catalog_tool_naming_it(self, tool: str) -> None:
        with pytest.raises(UnsafeCoderToolError) as excinfo:
            assert_coder_toolset_safe(["Read", tool], context="a role")

        assert tool in str(excinfo.value)
        assert excinfo.value.tool == tool

    def test_accepts_a_toolset_with_none_of_the_catalog(self) -> None:
        assert_coder_toolset_safe(["Read", "Edit", "Bash"], context="a role")

    def test_names_the_first_offender_in_declaration_order(self) -> None:
        with pytest.raises(UnsafeCoderToolError) as excinfo:
            assert_coder_toolset_safe(["Agent", "ScheduleWakeup"], context="x")

        assert excinfo.value.tool == "Agent"


# ──────────────────────────────────────────────────────────────────
# Every point the coder's argv is built (COM-258)
# ──────────────────────────────────────────────────────────────────


class TestArgvNeverCarriesAnUnsafeTool:
    def test_coder_command_line_holds_none_of_the_catalog(self, project) -> None:
        provider = ClaudeCodeProvider(
            role="coder",
            mcp_access=build_mcp_access(project, role="coder", http_probe=_up),
        )

        args = provider._tool_args()
        allowed = args[args.index("--allowed-tools") + 1].split(",")

        assert not (set(allowed) & set(NON_INTERACTIVE_UNSAFE_TOOLS))

    def test_build_mcp_access_rejects_an_unsafe_tool_reaching_the_coders_extras(
        self, monkeypatch: pytest.MonkeyPatch, project
    ) -> None:
        """Defense in depth: even if the hardcoded code-tools tuple ever grew
        a listed tool, ``build_mcp_access`` refuses to hand it out rather
        than silently launching a session with it."""
        monkeypatch.setattr(
            "src.providers.mcp_access.CODER_CODE_TOOLS",
            ("Read", "Edit", "ScheduleWakeup"),
        )

        with pytest.raises(UnsafeCoderToolError) as excinfo:
            build_mcp_access(project, role="coder", http_probe=_up)

        assert excinfo.value.tool == "ScheduleWakeup"

    def test_non_coder_roles_are_unaffected_by_the_coder_check(
        self, monkeypatch: pytest.MonkeyPatch, project
    ) -> None:
        monkeypatch.setattr(
            "src.providers.mcp_access.CODER_CODE_TOOLS",
            ("Read", "Edit", "ScheduleWakeup"),
        )

        access = build_mcp_access(project, role="tester", http_probe=_up)

        assert access.extra_allowed_tools == ()


# ──────────────────────────────────────────────────────────────────
# Config rejected at load time (COM-258)
# ──────────────────────────────────────────────────────────────────


class TestCoderRoleConfigRejectedAtLoad:
    @pytest.mark.parametrize("role_name", ["coder", "coding-agent", "developer"])
    def test_declared_coder_role_with_an_unsafe_tool_fails_registry_load(
        self, role_name: str
    ) -> None:
        with pytest.raises(UnsafeCoderToolError) as excinfo:
            AgentRegistry.from_dict(
                {
                    "version": 2,
                    "roles": {role_name: {"tools": ["Edit", "ListAgents"]}},
                    "agents": {},
                    "teams": [],
                }
            )

        assert excinfo.value.tool == "ListAgents"
        assert role_name in str(excinfo.value)

    def test_declared_coder_role_without_an_unsafe_tool_loads_fine(self) -> None:
        registry = AgentRegistry.from_dict(
            {
                "version": 2,
                "roles": {"coder": {"tools": list(APPROVED_CODER_TOOLSET)}},
                "agents": {},
                "teams": [],
            }
        )

        assert registry.get_role("coder").tools == list(APPROVED_CODER_TOOLSET)

    def test_unapproved_toolset_diff_fails_registry_load_naming_it(self) -> None:
        with pytest.raises(UnapprovedCoderToolsetChangeError, match="WebFetch"):
            AgentRegistry.from_dict(
                {
                    "version": 2,
                    "roles": {
                        "coder": {"tools": [*APPROVED_CODER_TOOLSET, "WebFetch"]}
                    },
                    "agents": {},
                    "teams": [],
                }
            )

    def test_a_non_coder_role_may_still_declare_any_tool(self) -> None:
        """The catalog is COM-258's rule for the coder specifically."""
        registry = AgentRegistry.from_dict(
            {
                "version": 2,
                "roles": {"analyst": {"tools": ["ScheduleWakeup"]}},
                "agents": {},
                "teams": [],
            }
        )

        assert registry.get_role("analyst").tools == ["ScheduleWakeup"]


# ──────────────────────────────────────────────────────────────────
# The owner gate over a toolset change (COM-258)
# ──────────────────────────────────────────────────────────────────


class TestResolveCoderToolset:
    PREVIOUS = ("Read", "Edit", "Bash")
    PROPOSED = ("Read", "Edit", "Bash", "Grep")

    def test_no_change_needs_no_approval(self) -> None:
        decision = resolve_coder_toolset(self.PREVIOUS, previous=self.PREVIOUS)

        assert decision.toolset == self.PREVIOUS
        assert decision.changed is False
        assert decision.applied_approval is False

    def test_unapproved_change_applies_the_previous_toolset(self) -> None:
        decision = resolve_coder_toolset(self.PROPOSED, previous=self.PREVIOUS)

        assert decision.toolset == self.PREVIOUS
        assert decision.changed is True
        assert decision.applied_approval is False
        assert decision.reason is not None

    def test_approval_for_a_different_diff_does_not_apply(self) -> None:
        stale = CoderToolsetApproval(
            previous=("Read",),
            proposed=("Read", "Edit"),
            approved_by="owner",
            approved_at=datetime.now(UTC),
        )

        decision = resolve_coder_toolset(
            self.PROPOSED, previous=self.PREVIOUS, approval=stale
        )

        assert decision.toolset == self.PREVIOUS
        assert decision.applied_approval is False

    def test_matching_approval_applies_the_proposed_toolset_and_journals_it(
        self, tmp_path
    ) -> None:
        approval = CoderToolsetApproval(
            previous=self.PREVIOUS,
            proposed=self.PROPOSED,
            approved_by="owner@example.com",
            approved_at=datetime.now(UTC),
        )

        decision = resolve_coder_toolset(
            self.PROPOSED,
            previous=self.PREVIOUS,
            approval=approval,
            project_path=tmp_path,
        )

        assert decision.toolset == self.PROPOSED
        assert decision.applied_approval is True
        assert decision.reason is None

        from src.journal.reader import JournalReader

        events = list(
            JournalReader(tmp_path).iter_events(kinds=[CODER_TOOLSET_GATE_KIND])
        )
        assert len(events) == 1
        assert events[0].payload["approved_by"] == "owner@example.com"
        assert events[0].payload["added"] == ["Grep"]
        assert events[0].payload["removed"] == []

    def test_an_approval_cannot_cover_an_unsafe_tool(self) -> None:
        with pytest.raises(ValidationError, match="Agent"):
            CoderToolsetApproval(
                previous=self.PREVIOUS,
                proposed=(*self.PREVIOUS, "Agent"),
                approved_by="owner",
                approved_at=datetime.now(UTC),
            )

    def test_a_proposed_unsafe_tool_is_rejected_even_with_an_approval(self) -> None:
        """An approval object can never be constructed for an unsafe
        proposal (see the test above); a caller that tries to pass a raw
        unsafe list through the gate directly is still refused."""
        with pytest.raises(UnsafeCoderToolError):
            resolve_coder_toolset(("Read", "Agent"), previous=self.PREVIOUS)
