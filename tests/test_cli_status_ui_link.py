"""spec-editor status prints the web interface link with a probed state."""

from unittest.mock import patch

from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module

implements_module("COM-1349")


def _status(running: bool) -> str:
    with (
        patch("src.cli.commands_core._ui_running", return_value=running),
        patch("src.cli.commands_core.check_environment"),
        patch("src.cli.commands_core.ui_port", return_value=3080),
    ):
        result = CliRunner().invoke(cli, ["status", "--path", "."])
    assert result.exit_code == 0, result.output
    return result.output


def test_status_ui_link_running():
    out = _status(True)
    assert "Web interface: spec-editor ui → http://127.0.0.1:3080" in out
    assert "(running)" in out


def test_status_ui_link_not_running():
    assert "(not running)" in _status(False)
