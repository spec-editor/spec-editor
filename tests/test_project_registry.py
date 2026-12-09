"""Installation registry (COM-597)."""

from src.config.project_registry import (
    project_list,
    project_remove,
    project_show,
    register_project,
    select_projects,
)


def test_project_registry_add_list_show_remove(tmp_path):
    home = tmp_path / "home"
    register_project(home, "se", tmp_path / "a", home=True)
    register_project(home, "b", tmp_path / "b")
    assert set(project_list(home)) == {"se", "b"}
    assert project_show(home, "se")["home"] is True
    assert project_show(home, "b").get("home") is None
    assert project_remove(home, "b") is True
    assert project_remove(home, "b") is False
    assert project_show(home, "b") is None


def test_project_registry_select_scope(tmp_path):
    home = tmp_path / "home"
    register_project(home, "se", tmp_path / "a")
    register_project(home, "b", tmp_path / "b")
    assert set(select_projects(home, key="b", all_projects=False)) == {"b"}
    assert set(select_projects(home, key=None, all_projects=True)) == {"se", "b"}
    assert select_projects(home, key="zz", all_projects=False) == {}


def test_registry_home_isolated():
    import os
    from pathlib import Path

    from src.config.project_registry import registry_home
    from tests.installation_isolation import _ROOT

    real = (Path.home() / ".spec-editor").resolve()
    home = registry_home().resolve()
    assert home == Path(os.environ["SPEC_EDITOR_HOME"]).resolve()
    assert home.is_relative_to(Path(_ROOT).resolve())
    assert real not in [home, *home.parents]
