"""Tests for methodology roles (RoleDef), header fields (domain/tags),
skill dedup, and the kernel check (contract 6.3a / 6.5a).
"""

from pathlib import Path

import pytest
import yaml

from src.config.methodology import (
    SOURCE_KINDS,
    Methodology,
    MethodologyManager,
    RoleDef,
    check_kernel,
    declare_source_kind,
    get_element_type,
    load_methodology,
)
from src.tracing import verifies


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, allow_unicode=True, default_flow_style=False)


BASE_METHODOLOGY: dict = {
    "name": "roled",
    "version": "1.0",
    "description": "Methodology with roles for testing",
    "aspects": [
        {
            "name": "sources",
            "title": "Sources",
            "element_types": [{"name": "source", "title": "Source"}],
        },
        {
            "name": "modules",
            "title": "Modules",
            "element_types": [{"name": "module", "title": "Module"}],
        },
    ],
}


# ======================================================================
# RoleDef / Methodology.roles validation
# ======================================================================


class TestRoleDefBasics:
    def test_role_defaults(self):
        role = RoleDef(name="analyst", title="Analyst")
        assert role.description == ""
        assert role.skills == []
        assert role.aspects == []
        assert role.llm_profile is None
        assert role.analysis is False
        assert role.tools == []
        assert role.restricted_tools is None

    def test_methodology_without_roles_loads_as_before(self):
        m = Methodology(**BASE_METHODOLOGY)
        assert m.roles == []
        assert m.domain == ""
        assert m.tags == []


class TestRoleValidation:
    def test_valid_role_loads(self):
        data = dict(BASE_METHODOLOGY)
        data["roles"] = [
            {
                "name": "analyst",
                "title": "Analyst",
                "skills": ["system_analyst"],
                "aspects": ["sources", "modules"],
                "analysis": True,
            }
        ]
        m = Methodology(**data)
        assert len(m.roles) == 1
        assert m.roles[0].analysis is True

    def test_duplicate_role_names_rejected(self):
        data = dict(BASE_METHODOLOGY)
        data["roles"] = [
            {"name": "analyst", "title": "Analyst 1"},
            {"name": "analyst", "title": "Analyst 2"},
        ]
        with pytest.raises(ValueError, match="Duplicate role name"):
            Methodology(**data)

    def test_role_referencing_unknown_aspect_rejected(self):
        data = dict(BASE_METHODOLOGY)
        data["roles"] = [
            {"name": "analyst", "title": "Analyst", "aspects": ["does_not_exist"]}
        ]
        with pytest.raises(ValueError, match="unknown aspect|not declared"):
            Methodology(**data)

    def test_role_skill_not_in_methodology_skills_is_allowed(self):
        """A role's skill need not be declared in the methodology's own
        top-level `skills:` — the SKILL.md catalog may define it later."""
        data = dict(BASE_METHODOLOGY)
        data["skills"] = []
        data["roles"] = [
            {"name": "analyst", "title": "Analyst", "skills": ["not_in_skills_list"]}
        ]
        m = Methodology(**data)
        assert m.roles[0].skills == ["not_in_skills_list"]


class TestSkillsDedup:
    def test_duplicate_skills_deduped_with_warning(self, caplog):
        data = dict(BASE_METHODOLOGY)
        data["skills"] = ["system_analyst", "system_analyst", "coding_agent"]
        with caplog.at_level("WARNING"):
            m = Methodology(**data)
        assert m.skills == ["system_analyst", "coding_agent"]
        assert any("more than once" in rec.message for rec in caplog.records)


# ======================================================================
# domain / tags header fields
# ======================================================================


class TestHeaderFields:
    def test_domain_and_tags_roundtrip(self):
        data = dict(BASE_METHODOLOGY)
        data["domain"] = "software"
        data["tags"] = ["software", "generic"]
        m = Methodology(**data)
        assert m.domain == "software"
        assert m.tags == ["software", "generic"]


# ======================================================================
# check_kernel
# ======================================================================


class TestCheckKernel:
    def test_methodology_with_full_kernel_has_no_gaps(self):
        """The real waterfall.yaml template ships the kernel verbatim."""
        from src.config._data_path import data_path
        from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

        m = load_methodology(SAMPLE_METHODOLOGY_PATH)
        assert check_kernel(m) == []

    def test_methodology_missing_implementation_warns(self):
        """A methodology lacking the `implementation` aspect (and its
        `sources` element/relationship types) is reported as missing
        kernel items — never raises."""
        m = Methodology(**BASE_METHODOLOGY)  # only sources + modules
        gaps = check_kernel(m)
        assert gaps  # non-empty
        assert any("implementation" in gap for gap in gaps)
        # `sources` exists but lacks the kernel's `source` element_type
        # and `violates` relationship_type.
        assert any("source" in gap for gap in gaps)
        assert any("violates" in gap for gap in gaps)

    def test_load_methodology_logs_kernel_warning(self, tmp_path, caplog):
        path = tmp_path / "methodology.yaml"
        _write_yaml(path, BASE_METHODOLOGY)
        with caplog.at_level("WARNING"):
            methodology = load_methodology(path)
        # COM-1193 adds mandatory items before COM-1194 checks for gaps.
        assert check_kernel(methodology) == []
        assert ("implementation", "aspect") in methodology._kernel_added
        assert not any("missing kernel item" in rec.message for rec in caplog.records)

    def test_kernel_file_itself_skips_self_check(self):
        """Loading _kernel.yaml directly must not warn about itself (no
        infinite recursion, no false-positive gap report)."""
        from src.config._data_path import data_path

        kernel_path = data_path("methodologies") / "_kernel.yaml"
        m = load_methodology(kernel_path)
        assert check_kernel(m) == []

    @verifies("COM-3046", "COM-3046.declare_source_kind")
    def test_check_kernel_enforces_source_kind_values(self):
        from src.config._data_path import data_path
        from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

        waterfall = load_methodology(SAMPLE_METHODOLOGY_PATH)
        source_et = get_element_type(waterfall, "sources", "source")
        assert source_et is not None
        kind_attr = next(a for a in source_et.attributes if a.name == "kind")
        assert kind_attr.values == list(SOURCE_KINDS)

        # Removing a required allowed value is flagged by check_kernel.
        kind_attr.values = ["feature", "bug"]
        gaps = check_kernel(waterfall)
        assert any(
            "element_type 'source' attribute 'kind' is missing values" in g
            and "technical" in g
            and "check" in g
            for g in gaps
        )

        # declare_source_kind restores the full set and clears the gap.
        declare_source_kind(waterfall)
        assert check_kernel(waterfall) == []
        assert kind_attr.values == list(SOURCE_KINDS)

    @verifies("COM-3046", "COM-3046.declare_source_kind")
    def test_load_methodology_propagates_source_kind_values(self, tmp_path):
        data = {
            "name": "legacy-source-kind",
            "version": "1.0",
            "description": "Methodology with source.kind declared without values",
            "aspects": [
                {
                    "name": "sources",
                    "title": "Sources",
                    "element_types": [
                        {
                            "name": "source",
                            "title": "Source",
                            "attributes": [
                                {
                                    "name": "kind",
                                    "type": "string",
                                    "title": "Source kind",
                                }
                            ],
                        }
                    ],
                }
            ],
        }
        path = tmp_path / "methodology.yaml"
        _write_yaml(path, data)
        loaded = load_methodology(path)
        source_et = get_element_type(loaded, "sources", "source")
        assert source_et is not None
        kind_attr = next(a for a in source_et.attributes if a.name == "kind")
        assert kind_attr.values == list(SOURCE_KINDS)
        assert check_kernel(loaded) == []


# ======================================================================
# MethodologyManager excludes "_"-prefixed files
# ======================================================================


class TestUnderscorePrefixExcluded:
    def test_list_available_excludes_kernel(self):
        mgr = MethodologyManager()
        available = mgr.list_available()
        assert "lean" in available
        assert not any(name.startswith("_") for name in available)
        assert "_kernel" not in available


# ======================================================================
# `spec-editor validate` surfaces the kernel warning
# ======================================================================


class TestValidateCommandKernelWarning:
    def test_validate_warns_on_missing_kernel(self, tmp_path):
        from click.testing import CliRunner

        from src.main import cli

        proj = tmp_path / "proj"
        proj.mkdir()
        _write_yaml(proj / "methodology.yaml", BASE_METHODOLOGY)  # no `implementation`
        (proj / "source").mkdir()

        runner = CliRunner()
        result = runner.invoke(cli, ["validate", "-p", str(proj)])
        assert result.exit_code == 0
        # COM-1193 repairs the effective schema before validation.
        assert check_kernel(load_methodology(proj / "methodology.yaml")) == []
        assert "kernel_missing" not in result.output

    def test_validate_no_kernel_warning_for_full_methodology(self, tmp_path):
        import shutil

        from click.testing import CliRunner

        from src.config._data_path import data_path
        from src.main import cli

        proj = tmp_path / "proj"
        proj.mkdir()
        from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

        shutil.copy(SAMPLE_METHODOLOGY_PATH, proj / "methodology.yaml")
        (proj / "source").mkdir()

        runner = CliRunner()
        result = runner.invoke(cli, ["validate", "-p", str(proj)])
        assert result.exit_code == 0
        assert "kernel_missing" not in result.output
