""""""

import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module

implements_module("REQ-123")


def test_config_host_set(tmp_path):
    runner = CliRunner()
    p = str(tmp_path)
    r = runner.invoke(cli, ["init", "-p", p, "--non-interactive"], input="")
    assert r.exit_code == 0, r.output
    r = runner.invoke(
        cli,
        [
            "config",
            "-p",
            p,
            "host",
            "set",
            "HOST-stand",
            "--address",
            "u@h",
            "--roles",
            "devops,tester",
            "--sync",
            "rsync",
            "--secret-ref",
            "k",
            "--secret",
            "s3cret",
        ],
    )
    assert r.exit_code == 0, r.output
    md = next(tmp_path.rglob("HOST-stand.md")).read_text()
    assert "s3cret" not in md and "u@h" in md
    local = yaml.safe_load((tmp_path / "local.yaml").read_text())
    assert local["secrets"]["entries"]["k"] == "s3cret"


def test_config_host_set_rejects_coding_role(tmp_path):
    runner = CliRunner()
    p = str(tmp_path)
    assert (
        runner.invoke(cli, ["init", "-p", p, "--non-interactive"], input="").exit_code
        == 0
    )
    r = runner.invoke(
        cli,
        [
            "config",
            "-p",
            p,
            "host",
            "set",
            "HOST-stand",
            "--address",
            "u@h",
            "--roles",
            "devops,coding",
        ],
    )
    assert r.exit_code != 0 and "coding" in r.output
    assert not list(tmp_path.rglob("HOST-stand.md"))
