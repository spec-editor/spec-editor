"""Tests for ``spec-editor account list / disable / enable`` CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.tracing import implements_module, verifies

implements_module("COM-600", "COM-2271")


def _write_sample_local_yaml(project: Path) -> Path:
    data = {
        "llm": {
            "provider": "gemini-subscription",
            "model": "gemini-4-neon",
            "models": [
                {
                    "account_id": "gemini-main",
                    "provider": "gemini-subscription",
                    "model": "gemini-4-neon",
                    "tariff": 40,
                    "priority": 10,
                },
                {
                    "account_id": "router-sobs-qwen",
                    "provider": "litellm",
                    "model": "openai/qwen4-35b-a3b",
                    "allowed_roles": ["coding"],
                    "tariff": 10,
                    "priority": 90,
                },
            ],
        }
    }
    path = project / "local.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


@verifies("COM-600", "COM-2271")
def test_account_disable_enable_and_list_roundtrip(tmp_path: Path) -> None:
    _write_sample_local_yaml(tmp_path)
    runner = CliRunner()

    # Initial list shows both enabled
    res = runner.invoke(cli, ["account", "list", "-p", str(tmp_path)])
    assert res.exit_code == 0, res.output
    assert (
        "router-sobs-qwen: provider=litellm model=openai/qwen4-35b-a3b status=enabled"
        in res.output
    )

    # Dry-run writes nothing
    dry = runner.invoke(
        cli,
        ["account", "disable", "router-sobs-qwen", "-p", str(tmp_path), "--dry-run"],
    )
    assert dry.exit_code == 0, dry.output
    assert "dry run" in dry.output.lower()
    assert not (tmp_path / ".spec-editor" / "provider_account_limits.json").exists()

    # Disable by account_id updates local.yaml and clears any stale runtime cooldowns
    (tmp_path / ".spec-editor").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".spec-editor" / "provider_account_limits.json").write_text(
        json.dumps({"router-sobs-qwen": "2026-12-28T09:00:00+00:00"}),
        encoding="utf-8",
    )
    dis = runner.invoke(
        cli, ["account", "disable", "router-sobs-qwen", "-p", str(tmp_path)]
    )
    assert dis.exit_code == 0, dis.output
    assert "Disabled router-sobs-qwen" in dis.output

    cfg = yaml.safe_load((tmp_path / "local.yaml").read_text(encoding="utf-8"))
    qwen = [m for m in cfg["llm"]["models"] if m["account_id"] == "router-sobs-qwen"][0]
    assert qwen["disabled_until"] == "2099-12-31T00:00:00+00:00"
    limits = json.loads(
        (tmp_path / ".spec-editor" / "provider_account_limits.json").read_text(
            encoding="utf-8"
        )
    )
    assert "router-sobs-qwen" not in limits

    # List reflects disabled status
    res2 = runner.invoke(cli, ["account", "list", "-p", str(tmp_path)])
    assert res2.exit_code == 0, res2.output
    assert "status=disabled (until 2099-12-31T00:00:00+00:00)" in res2.output

    # Re-enable by short model name clears both local.yaml and runtime cooldowns
    en = runner.invoke(cli, ["account", "enable", "qwen4-35b-a3b", "-p", str(tmp_path)])
    assert en.exit_code == 0, en.output
    assert "Enabled router-sobs-qwen" in en.output
    cfg2 = yaml.safe_load((tmp_path / "local.yaml").read_text(encoding="utf-8"))
    qwen2 = [m for m in cfg2["llm"]["models"] if m["account_id"] == "router-sobs-qwen"][
        0
    ]
    assert "disabled_until" not in qwen2
    limits2 = json.loads(
        (tmp_path / ".spec-editor" / "provider_account_limits.json").read_text(
            encoding="utf-8"
        )
    )
    assert "router-sobs-qwen" not in limits2


@verifies("COM-600", "COM-2271")
def test_account_disable_by_provider_and_hours_and_unknown_error(
    tmp_path: Path,
) -> None:
    _write_sample_local_yaml(tmp_path)
    runner = CliRunner()

    res = runner.invoke(
        cli, ["account", "disable", "litellm", "--hours", "12", "-p", str(tmp_path)]
    )
    assert res.exit_code == 0, res.output
    assert "Disabled router-sobs-qwen until " in res.output

    bad = runner.invoke(cli, ["account", "disable", "nonexistent", "-p", str(tmp_path)])
    assert bad.exit_code != 0
    assert "available:" in bad.output
