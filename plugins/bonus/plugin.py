"""Attachable bonus programme plugin entry point.

Discovered through the standard directory-plugin path (``plugins/bonus/plugin.py``)
and extends spec-editor-core solely through ``SpecEditorPlugin`` hooks.
"""

from __future__ import annotations

from typing import Any

from src.hooks import SpecEditorPlugin
from src.tracing import implements, implements_module

implements_module("COM-3010")


@implements("COM-3010")
class BonusPlugin(SpecEditorPlugin):
    """Attachable plugin for the spec-editor bonus programme."""

    @implements("COM-3010")
    def capabilities(self) -> dict[str, Any]:
        """Declare bonus programme capabilities for ``GET /capabilities``."""
        return {
            "name": "bonus",
            "version": self._version(),
            "features": ["bonus"],
        }

    @implements("COM-3010")
    def register_cli_commands(self, cli_group) -> None:
        """Register the ``bonus`` CLI command group on ``cli_group``."""
        from src.cli.commands_bonus import configure_bonus_cli

        configure_bonus_cli(cli_group)

    @staticmethod
    def _version() -> str:
        return "0.1.0"
