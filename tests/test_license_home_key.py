"""Licence key is a personal setting in ~/.spec-editor (FIE-028, FIE-029)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from src.cli.commands_license import license_group
from src.tracing import implements_module

implements_module("FIE-028", "FIE-029")


KEY = "ABCD-EFGH-IJKL-MNOP"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))

    class _Provider:
        def __init__(self, product_id=""):
            pass

        async def validate_key(self, key, **kw):
            return SimpleNamespace(
                valid=True,
                message="",
                product_name="Paid",
                tier=SimpleNamespace(value="paid"),
                email="",
                purchase_date="",
                refunded=False,
                chargebacked=False,
            )

        async def close(self):
            pass

    monkeypatch.setattr("src.licensing.gumroad.GumRoadLicenseProvider", _Provider)
    return h


def test_license_activate_home_key(home, tmp_path):
    proj_a, proj_b = tmp_path / "a", tmp_path / "b"
    for p in (proj_a, proj_b):
        p.mkdir()
        (p / "local.yaml").write_text("project: x\n")
    res = CliRunner().invoke(license_group, ["activate", KEY])
    assert res.exit_code == 0, res.output
    assert (
        json.loads((home / ".spec-editor" / "license.json").read_text())["key"] == KEY
    )
    for p in (proj_a, proj_b):
        assert (p / "local.yaml").read_text() == "project: x\n"
        res = CliRunner().invoke(license_group, ["status"], catch_exceptions=False)
        assert "ABCD" in res.output


def test_license_local_yaml_key_not_read(home, tmp_path, monkeypatch):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "local.yaml").write_text(f"license:\n  backend: gumroad\n  key: {KEY}\n")
    monkeypatch.chdir(proj)
    res = CliRunner().invoke(license_group, ["status"])
    assert "Free Tier" in res.output
    assert "ABCD" not in res.output


def test_license_cli_surface():
    assert sorted(license_group.commands) == ["activate", "deactivate", "status"]
    params = {p.name for p in license_group.commands["activate"].params}
    assert "product" not in params
    assert "cloud" not in (license_group.help or "").lower()


def test_license_cli_surface_runner(home):
    runner = CliRunner()
    for cmd in ("status", "activate", "deactivate"):
        res = runner.invoke(license_group, [cmd, "--help"])
        assert res.exit_code == 0 and "--json" in res.output, cmd
    res = runner.invoke(license_group, ["balance"])
    assert res.exit_code != 0
    assert "No such command" in res.output
    res = runner.invoke(license_group, ["activate", "--product", "cloud", KEY])
    assert res.exit_code != 0 and "No such option" in res.output
