"""Tests for contract 6.5b/6.5c in ``spec-editor init``:

- ``--non-interactive --domain "..."`` picks a catalog methodology by
  domain-text ranking (selection only, no LLM call).
- ``--non-interactive --domain "..." --generate-methodology --yes``
  generates one instead (via an injected fake
  ``MethodologyGenerator`` — no real LLM call), and writes it without a
  confirmation prompt.
- ``--generate-methodology`` without both ``--yes`` and ``--domain`` in
  non-interactive mode is a hard error (no project half-written).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import src.cli.commands_init as commands_init
from src.config.methodology import load_kernel
from src.config.methodology_gen import GeneratedMethodology, _parse_and_validate
from src.main import cli


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


_GENERATED_YAML = """\
name: mobile_banking
description: Mobile banking domain methodology
domain: mobile banking
tags: [banking, mobile]
aspects:
  - name: compliance_rules
    title: Compliance Rules
    element_types:
      - name: rule
        title: Rule
        parent: null
roles:
  - name: compliance_officer
    title: Compliance Officer
    description: Reviews rules
    skills: [system_analyst]
    aspects: [compliance_rules]
    analysis: true
"""


class _FakeGenerator:
    """Drop-in replacement for ``MethodologyGenerator`` — ignores the real
    provider entirely and returns a canned, already-merged-with-kernel
    result, so `init` can be tested without any LLM call."""

    def __init__(self, provider) -> None:
        self.provider = provider

    async def generate(self, domain_text: str, *, language: str = "en"):
        methodology, error = _parse_and_validate(_GENERATED_YAML, load_kernel())
        assert methodology is not None, error
        yaml_text = "# generated-by-fake\n" + yaml.safe_dump(
            methodology.model_dump(mode="json"), sort_keys=False, allow_unicode=True
        )
        return GeneratedMethodology(
            yaml_text=yaml_text,
            methodology=methodology,
            summary="fake generated summary",
        )


@pytest.fixture
def fake_generator(monkeypatch):
    monkeypatch.setattr(commands_init, "MethodologyGenerator", _FakeGenerator)
    monkeypatch.setattr(
        commands_init, "_provider_for_generation", lambda *a, **kw: object()
    )


# ======================================================================
# --domain (selection only, no --generate-methodology)
# ======================================================================


class TestNonInteractiveDomainSelection:
    def test_domain_text_matching_waterfall_picks_it(
        self, runner: CliRunner, tmp_path: Path
    ):
        from src.config.methodology import MethodologyManager

        if MethodologyManager().find("waterfall") is None:
            pytest.skip("waterfall methodology pack is not installed")
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--domain",
                "software requirements waterfall project",
            ],
        )
        assert result.exit_code == 0, result.output

        data = yaml.safe_load((proj / "methodology.yaml").read_text())
        assert data["name"] == "waterfall"
        assert "Classical waterfall" in data["description"]  # the EN template, not -ru

    def test_domain_text_with_no_catalog_match_falls_back_to_default(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--domain",
                "quantum biology greenhouse logistics",
            ],
        )
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((proj / "methodology.yaml").read_text())
        assert data["name"] == "software"

    def test_no_domain_no_methodology_is_unchanged_default(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        result = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((proj / "methodology.yaml").read_text())
        assert data["name"] == "software"

    def test_explicit_methodology_flag_skips_domain_selection_entirely(
        self, runner: CliRunner, tmp_path: Path
    ):
        proj = tmp_path / "proj"
        # --domain is ignored once --methodology is given explicitly.
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--methodology",
                "lean-ru",
                "--domain",
                "irrelevant",
            ],
        )
        assert result.exit_code == 0, result.output
        data = yaml.safe_load((proj / "methodology.yaml").read_text())
        assert "lean-ru" not in str(proj)  # sanity: not checking the path
        assert "lean" in data["name"]
        # lean-ru.yaml's own description/title is Russian (Cyrillic).
        assert any("\u0400" <= ch <= "\u04ff" for ch in data["description"])


# ======================================================================
# --generate-methodology --yes (needs --domain too, non-interactive)
# ======================================================================


class TestNonInteractiveGeneration:
    def test_generate_writes_the_fake_generators_methodology(
        self, runner: CliRunner, tmp_path: Path, fake_generator
    ):
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--domain",
                "mobile banking",
                "--generate-methodology",
                "--yes",
            ],
        )
        assert result.exit_code == 0, result.output

        text = (proj / "methodology.yaml").read_text()
        assert "generated-by-fake" in text
        data = yaml.safe_load(text)
        assert data["name"] == "mobile_banking"
        assert "compliance_rules" in [a["name"] for a in data["aspects"]]
        # Kernel aspects were merged in by the host.
        assert "sources" in [a["name"] for a in data["aspects"]]
        assert "implementation" in [a["name"] for a in data["aspects"]]

        # Since the generated methodology declares roles, agents.yaml is v2.
        agents = yaml.safe_load((proj / "agents.yaml").read_text())
        assert agents["version"] == 2
        assert "compliance_officer" in agents["agents"]

    def test_generate_without_yes_is_a_hard_error_non_interactive(
        self, runner: CliRunner, tmp_path: Path, fake_generator
    ):
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--domain",
                "mobile banking",
                "--generate-methodology",
            ],
        )
        assert result.exit_code != 0
        assert not (proj / "methodology.yaml").exists()

    def test_generate_without_domain_is_a_hard_error_non_interactive(
        self, runner: CliRunner, tmp_path: Path, fake_generator
    ):
        proj = tmp_path / "proj"
        result = runner.invoke(
            cli,
            [
                "init",
                "-p",
                str(proj),
                "--non-interactive",
                "--generate-methodology",
                "--yes",
            ],
        )
        assert result.exit_code != 0
        assert not (proj / "methodology.yaml").exists()
