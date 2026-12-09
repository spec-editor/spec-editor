"""migrate_project_identity keeps registry fields and stays in its home."""

import json
import os
from pathlib import Path

import pytest

from src.cli.migrate_project_identity import migrate_project_identity
from src.tracing import implements_module, verifies

implements_module("COM-2065", "COM-2066")


class _Store:
    def keys(self, pattern):
        return []

    def rename(self, old, new):
        pass

    def delete(self, key):
        pass


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _migrate(project: Path, home: Path) -> None:
    migrate_project_identity(
        project, _Store(), key="se", home_dir=home, emit=lambda *_: None
    )


@pytest.mark.parametrize("existing_manifest", [False, True])
@verifies("COM-2065")
def test_existing_registry_fields_survive(tmp_path, monkeypatch, existing_manifest):
    """"""
    monkeypatch.setenv("SPEC_EDITOR_HOME", str(tmp_path / "home"))
    project, home = tmp_path / "proj", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    manifest = project / "project.yaml"
    if existing_manifest:
        manifest.write_text("key: se\nid: stable\n")
    record = {
        "engine_url": "http://127.0.0.1:4100",
        "ports": {"mcp": 4101, "ui": 4102},
        "port_slot": 3,
        "path": "/old",
        "home": False,
        "processes": {"server": 1234},
        "custom": {"nested": [0, False, None]},
    }
    other = {"path": "/other", "home": False}
    (home / "projects.json").write_text(json.dumps({"se": record, "other": other}))

    _migrate(project, home)

    got = json.loads((home / "projects.json").read_text())
    assert got == {
        "se": {**record, "path": str(project.resolve()), "home": True},
        "other": other,
    }
    if existing_manifest:
        assert manifest.read_text() == "key: se\nid: stable\n"


@verifies("COM-2066")
def test_writes_stay_under_own_home(tmp_path, monkeypatch):
    """"""
    fake_user = tmp_path / "user"
    real_registry = fake_user / ".spec-editor" / "projects.json"
    real_registry.parent.mkdir(parents=True)
    real_registry.write_bytes(b'{"other": {"path": "/x"}}')
    monkeypatch.setenv("HOME", str(fake_user))
    monkeypatch.delenv("SPEC_EDITOR_HOME", raising=False)
    project, home = tmp_path / "proj", tmp_path / "own-home"
    project.mkdir()
    before_real = _tree(fake_user)
    before_proj = set(_tree(project))

    _migrate(project, home)

    assert _tree(fake_user) == before_real
    assert real_registry.read_bytes() == b'{"other": {"path": "/x"}}'
    assert (home / "projects.json").is_file()
    after_proj = set(_tree(project))
    assert after_proj - before_proj <= {str(project / "project.yaml")}
    assert os.path.commonpath([tmp_path, home]) == str(tmp_path)
