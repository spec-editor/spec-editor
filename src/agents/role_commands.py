"""Command sets the devops and tester roles have for the Rust crates."""

from __future__ import annotations

from src.tracing import implements_module

implements_module("COM-557")


#: Commands each role has available. The devops and tester roles build and
#: run tests for the crates under ``crates/`` with ``cargo build`` and
#: ``cargo test``, the same way they build and test the rest of the project.
ROLE_COMMANDS: dict[str, frozenset[str]] = {
    "devops": frozenset({"cargo build", "cargo test"}),
    "tester": frozenset({"cargo build", "cargo test"}),
}


def resolve_role_commands(role: str) -> frozenset[str]:
    """Command set of ``role``; empty for roles without cargo commands."""

    return ROLE_COMMANDS.get(role, frozenset())


def is_command_allowed(role: str, command: str) -> bool:
    """Whether ``role`` has ``command`` in its command set."""

    return command in resolve_role_commands(role)
