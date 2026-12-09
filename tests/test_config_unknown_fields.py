"""SRC-BUG-307 — project configuration loaders skip what they do not know.

A project file is read live by whichever build runs, so a field a newer
build wrote must not stop an older one: it is skipped, logged once (file +
dotted path) and kept for the caller. A wrong value of a known field still
fails the load.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import structlog
import yaml
from pydantic import BaseModel, ConfigDict, Field

from src.config.methodology import load_methodology
from src.config.unknown_fields import (
    UNKNOWN_FIELD_EVENT,
    report_unknown_fields,
    reported_unknown_fields,
    reset_unknown_field_reports,
    skip_unknown_fields,
    split_unknown_fields,
)
from src.delegation.performer_match import (
    PerformerMatchConfigError,
    load_performer_match_config,
)
from src.delegation.role_space import RoleSpaceConfigError, load_role_space_config
from src.tracing import verifies

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _fresh():
    reset_unknown_field_reports()
    yield
    reset_unknown_field_reports()


class _Rate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    per_m: float = Field(gt=0.0)


class _Open(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = ""


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    rate: _Rate
    rates: list[_Rate] = Field(default_factory=list)
    by_name: dict[str, _Rate] = Field(default_factory=dict)
    maybe: _Rate | None = None
    open: _Open | None = None
    params: dict[str, object] = Field(default_factory=dict)


# ── the helper ──────────────────────────────────────────────────────────


def test_split_follows_nested_models_lists_mappings_and_optionals() -> None:
    data = {
        "id": "r",
        "rate": {"per_m": 1.0, "a": 1},
        "rates": [{"per_m": 1.0}, {"per_m": 2.0, "b": 2}],
        "by_name": {"x": {"per_m": 1.0, "c": 3}},
        "maybe": {"per_m": 1.0, "d": 4},
        "open": {"name": "kept", "free": 5},
        "params": {"anything": 6},
        "e": 7,
    }

    cleaned, unknown = split_unknown_fields(_Record, data, "models[0]")

    assert unknown == (
        "models[0].rate.a",
        "models[0].rates[1].b",
        "models[0].by_name.x.c",
        "models[0].maybe.d",
        "models[0].e",
    )
    record = _Record.model_validate(cleaned)  # strict model accepts the rest
    assert record.open is not None and record.open.model_extra == {"free": 5}
    assert record.params == {"anything": 6}


def test_skip_keeps_a_wrong_known_value_for_the_schema_to_refuse(
    tmp_path: Path,
) -> None:
    cleaned, unknown = skip_unknown_fields(
        _Rate, {"per_m": -1.0, "z": 1}, file=tmp_path / "f.yaml"
    )

    assert unknown == ("z",)
    with pytest.raises(ValueError):
        _Rate.model_validate(cleaned)


def test_a_field_is_logged_once_and_the_latest_list_is_kept(tmp_path: Path) -> None:
    file = tmp_path / "local.yaml"

    with structlog.testing.capture_logs() as logs:
        report_unknown_fields(file, ["a.b", "a.c"], section="a")
        report_unknown_fields(file, ["a.b"], section="a")

    assert [(e["event"], e["file"], e["field"]) for e in logs] == [
        (UNKNOWN_FIELD_EVENT, str(file), "a.b"),
        (UNKNOWN_FIELD_EVENT, str(file), "a.c"),
    ]
    assert reported_unknown_fields(file) == {str(file): ("a.b",)}
    report_unknown_fields(file, [], section="a")
    assert reported_unknown_fields(file) == {}


# ── local.yaml: delegation sections ─────────────────────────────────────


def _local(tmp_path: Path, key: str, values: dict) -> Path:
    path = tmp_path / "local.yaml"
    path.write_text(yaml.safe_dump({"delegation": {key: values}}), encoding="utf-8")
    return path


def test_role_space_unknown_key_is_skipped_and_reported(tmp_path: Path) -> None:
    path = _local(tmp_path, "role_space", {"newer_threshold": 0.5})

    load_role_space_config(tmp_path)

    assert reported_unknown_fields(path) == {
        str(path): ("delegation.role_space.newer_threshold",)
    }


def test_role_space_wrong_value_still_fails(tmp_path: Path) -> None:
    from src.delegation.role_space import RoleSpaceConfig

    field = next(iter(RoleSpaceConfig.model_fields))
    _local(tmp_path, "role_space", {field: "not-a-number", "extra": 1})

    with pytest.raises(RoleSpaceConfigError):
        load_role_space_config(tmp_path)


def test_performer_match_unknown_key_is_skipped_and_reported(tmp_path: Path) -> None:
    path = _local(tmp_path, "performer_match", {"newer_threshold": 0.5})

    load_performer_match_config(tmp_path)

    assert reported_unknown_fields(path) == {
        str(path): ("delegation.performer_match.newer_threshold",)
    }


def test_performer_match_wrong_value_still_fails(tmp_path: Path) -> None:
    from src.delegation.performer_match import PerformerMatchConfig

    field = next(iter(PerformerMatchConfig.model_fields))
    _local(tmp_path, "performer_match", {field: "not-a-number"})

    with pytest.raises(PerformerMatchConfigError):
        load_performer_match_config(tmp_path)


# ── methodology.yaml ────────────────────────────────────────────────────


def test_methodology_unknown_key_is_skipped_and_reported(tmp_path: Path) -> None:
    path = tmp_path / "_partial.yaml"  # "_" prefix: no kernel check
    path.write_text(
        yaml.safe_dump(
            {
                "name": "m",
                "colour": "blue",
                "channels": {"kept": "read by another loader"},
                "aspects": [{"name": "a", "title": "A", "icon": "x"}],
            }
        ),
        encoding="utf-8",
    )

    methodology = load_methodology(path)

    assert methodology.name == "m"
    assert methodology.aspects[0].name == "a"
    # File order (safe_dump sorts the keys); `channels` is another loader's.
    assert methodology.unknown_fields == ("aspects[0].icon", "colour")
    assert reported_unknown_fields(path) == {str(path): ("aspects[0].icon", "colour")}


def test_methodology_wrong_value_of_a_known_key_still_fails(tmp_path: Path) -> None:
    path = tmp_path / "_partial.yaml"
    path.write_text(
        yaml.safe_dump({"name": "m", "aspects": "not-a-list", "colour": 1}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        load_methodology(path)


# ── a setting whose provider plugin is not installed ────────────────────


def _unavailable_plugin_setting(tmp_path: Path, monkeypatch, *, required: bool):
    from src.config.plugin_settings import skip_unavailable_plugin_setting

    path = tmp_path / "local.yaml"
    path.write_text(yaml.safe_dump({"optional_plugin": {"required": required}}))
    return lambda: skip_unavailable_plugin_setting(
        path,
        "optional_plugin",
        "nonexistent.plugin is not installed",
        required=required,
    )


@verifies(
    "MOD-005.skip_unavailable_plugin_setting", note="one warning per ignored setting."
)
def test_skip_unavailable_plugin_setting_warns_and_loads(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """"""
    import logging

    from src.config.plugin_settings import PLUGIN_SETTING_SKIPPED_EVENT

    load = _unavailable_plugin_setting(tmp_path, monkeypatch, required=False)
    with caplog.at_level(logging.WARNING, logger="src.config.plugin_settings"):
        assert load() is None
    lines = [
        r.getMessage()
        for r in caplog.records
        if PLUGIN_SETTING_SKIPPED_EVENT in r.getMessage()
    ]
    assert len(lines) == 1
    assert "\n" not in lines[0]
    assert "local.yaml" in lines[0] and "optional_plugin" in lines[0]
    assert "nonexistent.plugin" in lines[0] and "not installed" in lines[0]


@verifies(
    "MOD-005.skip_unavailable_plugin_setting", note="required settings fail closed."
)
def test_skip_unavailable_plugin_setting_required_fails(
    tmp_path: Path, monkeypatch
) -> None:
    """"""
    from src.config.plugin_settings import PluginSettingUnavailableError

    load = _unavailable_plugin_setting(tmp_path, monkeypatch, required=True)
    with pytest.raises(PluginSettingUnavailableError) as err:
        load()
    message = str(err.value)
    assert "\n" not in message
    assert "local.yaml" in message and "optional_plugin" in message
    assert "nonexistent.plugin" in message and "not installed" in message


# ── CI lint: config references must resolve to a plugin in the tree ────


def _lint_plugin_references_tree(tmp_path: Path, module: str):
    import importlib
    import sys

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    lpr = importlib.import_module("lint_plugin_references")
    (tmp_path / "plugins" / "present").mkdir(parents=True)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "llm.models.yaml").write_text(
        yaml.safe_dump({"registry": {"registry_plugin": module}}), encoding="utf-8"
    )
    return lpr


@verifies("COM-997.lint_plugin_references")
def test_lint_plugin_references_rejects_missing_plugin(tmp_path: Path, capsys) -> None:
    """

    COM-997#AC-2: a nonexistent.plugin reference exits non-zero with one line
    naming the file, the setting and the missing module.
    """
    lpr = _lint_plugin_references_tree(tmp_path, "nonexistent.plugin")

    assert lpr.main(tmp_path) != 0

    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        "config/llm.models.yaml: registry.registry_plugin: "
        "plugin 'nonexistent.plugin' is not under plugins/"
    ]


@verifies("COM-997.lint_plugin_references")
def test_lint_plugin_references_passes_present_plugin(tmp_path: Path, capsys) -> None:
    """

    COM-997#AC-2: a reference to a plugin present under plugins/ passes.
    """
    lpr = _lint_plugin_references_tree(tmp_path, "present")

    assert lpr.main(tmp_path) == 0
    assert capsys.readouterr().out == ""


def test_the_projects_own_methodology_loads() -> None:
    """Read-only: this repository's ``methodology.yaml``."""
    path = REPO_ROOT / "methodology.yaml"
    if not path.is_file():
        pytest.skip("no methodology.yaml in this checkout")

    methodology = load_methodology(path)

    assert methodology.aspects
    assert isinstance(methodology.unknown_fields, tuple)
