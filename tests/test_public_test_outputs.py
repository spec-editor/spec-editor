"""Public tests build their inputs or name what is absent."""

import subprocess

import pytest

from src.tracing import implements_module
from tests import installation_isolation as isolation
from tests import test_removed_views_absent as views

implements_module("REQ-500", "REQ-501")


@pytest.mark.parametrize("tool", ["node", "npm", "npx"])
def test_missing_build_tool_is_named(tmp_path, monkeypatch, tool):
    monkeypatch.setattr(
        isolation.shutil, "which", lambda name: None if name == tool else name
    )
    with pytest.raises(pytest.skip.Exception, match=f"missing {tool}"):
        isolation.require_node_package(tmp_path, "next", command=tool)


def test_missing_node_package_is_named(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation.shutil, "which", lambda name: name)
    with pytest.raises(pytest.skip.Exception, match="node_modules/next/package.json"):
        isolation.require_node_package(tmp_path, "next")


def test_extension_build_failure_is_not_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "require_node_package", lambda *args: None)
    monkeypatch.setattr(isolation, "package_workspace", lambda name: tmp_path)

    def fail_build(*args, **kwargs):
        assert kwargs["check"] is True
        raise subprocess.CalledProcessError(1, args[0], stderr="invalid TypeScript")

    monkeypatch.setattr(isolation.subprocess, "run", fail_build)
    with pytest.raises(subprocess.CalledProcessError, match="exit status 1"):
        isolation.built_vscode_extension.__wrapped__()


@pytest.mark.parametrize("partial", [False, True])
def test_missing_frontend_export_is_named(tmp_path, monkeypatch, partial):
    monkeypatch.setattr(views, "BUNDLE_DIR", tmp_path / "out")
    if partial:
        views.BUNDLE_DIR.mkdir()
        (views.BUNDLE_DIR / "stale.js").write_text("stale output")
    with pytest.raises(pytest.skip.Exception, match="out/index.html"):
        views.test_built_bundle_has_no_removed_components()


def test_present_frontend_regression_is_not_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(views, "BUNDLE_DIR", tmp_path)
    (tmp_path / "index.html").write_text("AgentsView")
    with pytest.raises(AssertionError, match="AgentsView"):
        views.test_built_bundle_has_no_removed_components()
