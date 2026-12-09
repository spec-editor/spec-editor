"""Devops and tester have cargo build and cargo test in their command sets."""

from __future__ import annotations

from src.agents.role_commands import (
    ROLE_COMMANDS,
    is_command_allowed,
    resolve_role_commands,
)
from src.tracing import implements_module

implements_module("COM-557")


class TestRoleCommandsCargo:
    def test_role_commands_cargo_present_for_devops_and_tester(self) -> None:
        for role in ("devops", "tester"):
            assert "cargo build" in ROLE_COMMANDS[role]
            assert "cargo test" in ROLE_COMMANDS[role]

    def test_role_commands_cargo_not_blocked(self) -> None:
        for role in ("devops", "tester"):
            assert is_command_allowed(role, "cargo build")
            assert is_command_allowed(role, "cargo test")

    def test_resolve_role_commands_cargo_only_for_devops_and_tester(self) -> None:
        cargo = {"cargo build", "cargo test"}
        for role in ("devops", "tester"):
            assert cargo <= resolve_role_commands(role)
        for role in ("coder", "analyst", "reviewer", "unknown"):
            assert resolve_role_commands(role) == frozenset()
