"""Unknown config fields are skipped by the agents loader and shown by run_validate."""

from pathlib import Path

from src.config.settings import AgentsConfig
from src.config.unknown_fields import (
    reported_unknown_fields,
    reset_unknown_field_reports,
)
from src.tracing import implements_module

implements_module("MOD-005.skip_unknown_fields", "MOD-005.reported_unknown_fields")


def test_agents_yaml_unknown_field_skipped_and_reported(tmp_path: Path) -> None:
    reset_unknown_field_reports()
    f = tmp_path / "agents.yaml"
    f.write_text("max_rounds: 5\nfuture_knob: 1\nagent_1:\n  model: m\n  weight: 2\n")
    cfg = AgentsConfig.from_yaml(f)
    assert cfg.max_rounds == 5 and cfg.agent_1.model == "m"
    assert reported_unknown_fields(f)[str(f)] == ("future_knob", "agent_1.weight")
