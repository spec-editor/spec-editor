"""Licence key is a personal setting in ~/.spec-editor (FIE-028, FIE-029)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from src.cli.commands_license import license_group
from src.tracing import implements_module, verifies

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


@verifies("COM-3200")
def test_license_cli_offline_ed25519_jwt(tmp_path, monkeypatch):
    import base64
    import socket
    from datetime import UTC, datetime, timedelta

    import jwt
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("USERPROFILE", str(h))

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Outbound network access is forbidden for offline JWT")

    class _ForbidGumRoad:
        def __init__(self, *args, **kwargs):
            raise AssertionError("GumRoad provider must not be used for offline JWT")

    monkeypatch.setattr(socket, "create_connection", _forbid_network)
    monkeypatch.setattr("src.licensing.gumroad.GumRoadLicenseProvider", _ForbidGumRoad)

    private_key = ed25519.Ed25519PrivateKey.generate()
    pub_raw = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")

    license_file = h / ".spec-editor" / "license.json"
    license_file.parent.mkdir(parents=True, exist_ok=True)
    license_file.write_text(json.dumps({"public_key": pub_b64}), encoding="utf-8")

    now = datetime.now(UTC)
    offline_until = (now + timedelta(days=30)).isoformat().replace("+00:00", "Z")
    valid_token = jwt.encode(
        {
            "tier": "enterprise",
            "product": "enterprise",
            "issued_to": "acme@example.com",
            "issued_at": now.isoformat().replace("+00:00", "Z"),
            "packs": ["governance", "audit"],
            "seats": 25,
            "offline_until": offline_until,
            "exp": int((now + timedelta(days=30)).timestamp()),
        },
        private_key,
        algorithm="EdDSA",
    )

    runner = CliRunner()
    res = runner.invoke(
        license_group, ["activate", valid_token], catch_exceptions=False
    )
    assert res.exit_code == 0, res.output
    assert "enterprise" in res.output.lower()

    stored = json.loads(license_file.read_text(encoding="utf-8"))
    assert stored["key"] == valid_token
    assert stored["backend"] == "file"
    assert stored["public_key"] == pub_b64

    status_res = runner.invoke(license_group, ["status"], catch_exceptions=False)
    assert status_res.exit_code == 0, status_res.output
    assert "Valid" in status_res.output
    assert "enterprise" in status_res.output
    assert "governance" in status_res.output
    assert "audit" in status_res.output
    assert "25" in status_res.output
    assert offline_until[:10] in status_res.output

    # Tampered JWT must be rejected and must not overwrite stored valid token.
    header, payload, sig = valid_token.split(".")
    bad_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
    tampered = f"{header}.{payload}.{bad_sig}"
    bad_res = runner.invoke(license_group, ["activate", tampered])
    assert bad_res.exit_code != 0
    assert json.loads(license_file.read_text(encoding="utf-8"))["key"] == valid_token

    # Expired offline_until JWT must be rejected.
    expired_until = (now - timedelta(days=1)).isoformat().replace("+00:00", "Z")
    expired_token = jwt.encode(
        {
            "tier": "enterprise",
            "product": "enterprise",
            "offline_until": expired_until,
            "exp": int((now + timedelta(days=30)).timestamp()),
        },
        private_key,
        algorithm="EdDSA",
    )
    exp_res = runner.invoke(license_group, ["activate", expired_token])
    assert exp_res.exit_code != 0
    assert "expired" in exp_res.output.lower()
    assert json.loads(license_file.read_text(encoding="utf-8"))["key"] == valid_token
