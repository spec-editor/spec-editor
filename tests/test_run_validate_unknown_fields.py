"""run_validate reports the fields the loaders skipped (COM-875)."""

from pathlib import Path

import pytest
import yaml

from src.agents.tools import run_validate_tool
from src.config.methodology import Methodology
from src.config.unknown_fields import reset_unknown_field_reports
from src.providers.role_llm import load_role_llm_config
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module

implements_module("COM-875", "MOD-005.reported_unknown_fields")


@pytest.fixture(autouse=True)
def _fresh():
    reset_unknown_field_reports()
    yield
    reset_unknown_field_reports()


async def test_unknown_field_of_agents_yaml_is_named_by_run_validate(tmp_path: Path):
    agents = tmp_path / "agents.yaml"
    agents.write_text(
        yaml.safe_dump(
            {
                "roles": {
                    "qa": {"llm": {"model": "m-one", "effort": "low", "reasoning": "x"}}
                }
            }
        ),
        encoding="utf-8",
    )
    load_role_llm_config(tmp_path)

    storage = FilesystemStorage(tmp_path / "proj")
    report = await run_validate_tool(
        storage, Methodology(name="t", version="1.0", aspects=[])
    )

    assert report["unknown_fields"] == {str(agents): ("roles.qa.llm.reasoning",)}
