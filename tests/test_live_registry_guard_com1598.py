"""COM-1598: the suite isolates the installation home and guards the live registry."""

import os
from pathlib import Path

import pytest

from src.config import project_registry
from src.tracing import implements_module
from tests import installation_isolation as isolation

implements_module("COM-1598")


_VARS = ("SPEC_EDITOR_HOME", "SPEC_EDITOR_LOOP_STATE_DIR", "SPEC_EDITOR_QUEUE_URL")


def test_live_registry_guard_fails_on_live_path(tmp_path):
    home = tmp_path / "guarded-installation"
    hits = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("SPEC_EDITOR_HOME", str(home))
        patch.setattr(isolation, "_LIVE_REGISTRY", str(home))
        patch.setattr(isolation, "_LIVE_RESOLUTIONS", hits)
        with pytest.raises(AssertionError, match="live installation registry"):
            project_registry.registry_home()
        assert hits == [str(home)]


def test_live_registry_guard_quiet_when_isolated():
    project_registry.registry_home()


def test_conftest_isolation_variables():
    for name in _VARS:
        assert os.environ[name]
    assert Path(os.environ["SPEC_EDITOR_HOME"]).is_relative_to(Path(isolation._ROOT))
