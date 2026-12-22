"""Tests for the declared element-type hierarchy (`ElementTypeDef.parent`).

Covers ``src/config/methodology.py::get_hierarchy``: aspects that declare
``parent`` (explicitly, including ``parent: null``) build their hierarchy
ONLY from those declarations; aspects with no declarations at all keep the
legacy declaration-order heuristic unchanged, for backward compatibility
with existing projects. Also covers the load-time validation of declared
parents, and the real-world consequence this fixes: `write_element_tool`
no longer forces a bogus parent chain (code_artifact -> ... -> build_artifact
-> host) onto the `implementation` aspect of the shipped waterfall
methodology.
"""

from pathlib import Path

import pytest

from src.tracing import verifies

pytestmark = pytest.mark.usefixtures("identified_tool_caller")

from src.agents.tools import write_element_tool
from src.config._data_path import data_path
from src.config.methodology import (
    Methodology,
    get_hierarchy,
    get_leaf_types,
    load_methodology,
)
from src.storage.filesystem import FilesystemStorage

_METHODOLOGIES_DIR = data_path("methodologies")


def _methodology(aspects: list[dict]) -> Methodology:
    return Methodology(name="test", version="1.0", aspects=aspects)


# ======================================================================
# Heuristic (backward compatible): no element type declares `parent`
# ======================================================================


class TestHeuristicUnchanged:
    def test_heuristic_chain_when_nothing_declared(self):
        m = _methodology(
            [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module"},
                        {"name": "component", "title": "Component"},
                    ],
                }
            ]
        )
        assert get_hierarchy(m, "modules") == {"module": None, "component": "module"}

    def test_unknown_aspect_returns_empty_dict(self):
        m = _methodology([])
        assert get_hierarchy(m, "unknown") == {}


# ======================================================================
# Declared hierarchy wins once ANY type in the aspect declares `parent`
# ======================================================================


class TestDeclaredHierarchyWins:
    def test_explicit_root_via_parent_null(self):
        m = _methodology(
            [
                {
                    "name": "implementation",
                    "title": "Implementation",
                    "element_types": [
                        {"name": "code_artifact", "title": "Code", "parent": None},
                        {"name": "test_case", "title": "Test", "parent": None},
                    ],
                }
            ]
        )
        assert get_hierarchy(m, "implementation") == {
            "code_artifact": None,
            "test_case": None,
        }

    def test_explicit_child_of_named_type(self):
        m = _methodology(
            [
                {
                    "name": "backlog",
                    "title": "Backlog",
                    "element_types": [
                        {"name": "epic", "title": "Epic", "parent": None},
                        {
                            "name": "story",
                            "title": "Story",
                            "parent": "epic",
                        },
                    ],
                }
            ]
        )
        assert get_hierarchy(m, "backlog") == {"epic": None, "story": "epic"}

    def test_undeclared_type_in_a_declared_aspect_defaults_to_root(self):
        """Once ANY type in the aspect declares `parent`, undeclared types
        in that SAME aspect are treated as roots -- not run through the
        heuristic."""
        m = _methodology(
            [
                {
                    "name": "mixed",
                    "title": "Mixed",
                    "element_types": [
                        {"name": "a", "title": "A", "parent": None},
                        {"name": "b", "title": "B"},  # undeclared
                    ],
                }
            ]
        )
        assert get_hierarchy(m, "mixed") == {"a": None, "b": None}

    def test_self_nesting_parent_is_valid(self):
        """A type may declare itself as its own parent (e.g. module ->
        module nesting) -- the parent must merely name a type of the same
        aspect, which it does here (itself)."""
        m = _methodology(
            [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module", "parent": "module"},
                    ],
                }
            ]
        )
        assert get_hierarchy(m, "modules") == {"module": "module"}

    def test_other_aspects_are_unaffected_by_a_declared_aspect(self):
        m = _methodology(
            [
                {
                    "name": "implementation",
                    "title": "Implementation",
                    "element_types": [
                        {"name": "code_artifact", "title": "Code", "parent": None},
                    ],
                },
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module"},
                        {"name": "component", "title": "Component"},
                    ],
                },
            ]
        )
        assert get_hierarchy(m, "implementation") == {"code_artifact": None}
        assert get_hierarchy(m, "modules") == {"module": None, "component": "module"}


# ======================================================================
# has_declared_parent(): explicit root vs undeclared
# ======================================================================


class TestHasDeclaredParent:
    def test_absent_parent_key_is_undeclared(self):
        m = _methodology(
            [
                {
                    "name": "a",
                    "title": "A",
                    "element_types": [{"name": "t", "title": "T"}],
                }
            ]
        )
        et = m.aspects[0].element_types[0]
        assert et.has_declared_parent() is False
        assert et.parent is None

    def test_explicit_null_parent_is_declared(self):
        m = _methodology(
            [
                {
                    "name": "a",
                    "title": "A",
                    "element_types": [
                        {"name": "t", "title": "T", "parent": None},
                    ],
                }
            ]
        )
        et = m.aspects[0].element_types[0]
        assert et.has_declared_parent() is True
        assert et.parent is None


# ======================================================================
# Invalid declared parent -> ValueError at load
# ======================================================================


class TestInvalidDeclaredParentRaises:
    def test_parent_naming_unknown_type_raises_value_error(self):
        with pytest.raises(ValueError, match="not an element type"):
            _methodology(
                [
                    {
                        "name": "implementation",
                        "title": "Implementation",
                        "element_types": [
                            {
                                "name": "code_artifact",
                                "title": "Code",
                                "parent": "does_not_exist",
                            },
                        ],
                    }
                ]
            )

    def test_parent_naming_type_from_a_different_aspect_raises(self):
        with pytest.raises(ValueError, match="not an element type"):
            _methodology(
                [
                    {
                        "name": "implementation",
                        "title": "Implementation",
                        "element_types": [
                            {
                                "name": "code_artifact",
                                "title": "Code",
                                "parent": "module",
                            },
                        ],
                    },
                    {
                        "name": "modules",
                        "title": "Modules",
                        "element_types": [{"name": "module", "title": "Module"}],
                    },
                ]
            )

    def test_load_methodology_from_yaml_raises_on_invalid_parent(self, tmp_path: Path):
        bad_yaml = """
name: test
version: "1.0"
aspects:
  - name: implementation
    title: Implementation
    element_types:
      - name: code_artifact
        title: Code Artifact
        parent: nonexistent_type
"""
        path = tmp_path / "methodology.yaml"
        path.write_text(bad_yaml, encoding="utf-8")
        with pytest.raises(ValueError, match="not an element type"):
            load_methodology(path)


# ======================================================================
# End to end: write_element_tool + the real v1.1 waterfall template
# ======================================================================


class TestWriteElementToolWithRealTemplate:
    """Regression test for the bug this fix addresses: creating an
    `host` element used to require a `build_artifact` parent because
    `get_hierarchy` inferred a linear declaration-order chain across the
    whole `implementation` aspect (code_artifact -> api_endpoint ->
    test_case -> build_artifact -> host). With all five
    types now declared as explicit roots in the shipped template, none of
    them should require a parent.
    """

    @pytest.fixture
    def project(self, tmp_path: Path) -> Path:
        wf = _METHODOLOGIES_DIR / "waterfall.yaml"
        if not wf.is_file():
            pytest.skip("waterfall methodology pack is not installed")
        template_text = wf.read_text(encoding="utf-8")
        (tmp_path / "methodology.yaml").write_text(template_text, encoding="utf-8")
        return tmp_path

    @verifies("REQ-086", note="a host (HOST-*) is a root of implementation.")
    async def test_creates_host_with_no_parent(self, project: Path):
        """"""
        methodology = load_methodology(project / "methodology.yaml")
        storage = FilesystemStorage(project)

        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="host",
            id="HOST-001",
            title="Production",
            attributes={"kind": "prod"},
            intent="create",
        )

        assert result["status"] == "ok", result
        assert storage.exists("HOST-001")

    async def test_creates_build_artifact_with_no_parent(self, project: Path):
        methodology = load_methodology(project / "methodology.yaml")
        storage = FilesystemStorage(project)

        result = await write_element_tool(
            storage,
            methodology,
            aspect="implementation",
            element_type="build_artifact",
            id="BLD-001",
            title="Core build",
            intent="create",
        )

        assert result["status"] == "ok", result

    def test_template_hierarchy_has_no_implementation_chain(self, project: Path):
        """Direct check on the hierarchy dict itself: none of the five
        implementation types should have an expected parent type anymore."""
        methodology = load_methodology(project / "methodology.yaml")
        hierarchy = get_hierarchy(methodology, "implementation")
        for type_name in (
            "code_artifact",
            "api_endpoint",
            "test_case",
            "build_artifact",
            "host",
        ):
            assert hierarchy.get(type_name) is None, (
                f"{type_name} still has an expected parent: {hierarchy}"
            )

    def test_other_aspects_still_use_heuristic_in_real_template(self, project: Path):
        """modules/user_scenarios/user_interface/data_entities were NOT
        given `parent:` declarations -- their heuristic chain is intended
        and must survive unchanged."""
        methodology = load_methodology(project / "methodology.yaml")
        modules_hierarchy = get_hierarchy(methodology, "modules")
        assert modules_hierarchy.get("component") == "module"


# ======================================================================
# Sanity: all three shipped methodology YAMLs load and agree
# ======================================================================


class TestShippedTemplatesLoad:
    @pytest.mark.parametrize(
        "path",
        [
            _METHODOLOGIES_DIR / "waterfall.yaml",
            _METHODOLOGIES_DIR / "waterfall-ru.yaml",
        ],
        ids=lambda p: p.name,
    )
    def test_loads_and_implementation_types_are_roots(self, path: Path):
        if not path.is_file():
            pytest.skip("waterfall methodology pack is not installed")
        m = load_methodology(path)
        hierarchy = get_hierarchy(m, "implementation")
        assert all(parent is None for parent in hierarchy.values()), hierarchy


# ======================================================================
# get_leaf_types — the mirror of get_root_types
#
# "Trace and measure coverage against requirement leaves, not intermediate
# nodes" is a product rule that used to live in one consumer as an
# `id.startswith("MOD-")` test, which is why it kept being mistaken for
# legacy-id cleanup. These pin the declared-hierarchy answer that replaced
# it (a plugin's own requirement-hierarchy trimming helper).
# ======================================================================


class TestGetLeafTypes:
    def test_declared_hierarchy_yields_the_deepest_type(self):
        m = _methodology(
            [
                {
                    "name": "ui",
                    "title": "UI",
                    "element_types": [
                        {"name": "section", "title": "Section", "parent": None},
                        {"name": "screen", "title": "Screen", "parent": "section"},
                        {"name": "control", "title": "Control", "parent": "screen"},
                    ],
                }
            ]
        )
        assert get_leaf_types(m, "ui") == {"control"}

    def test_heuristic_hierarchy_yields_the_last_declared_type(self):
        # No `parent` anywhere -> declaration-order heuristic, same as
        # get_hierarchy falls back to.
        m = _methodology(
            [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module"},
                        {"name": "component", "title": "Component"},
                    ],
                }
            ]
        )
        assert get_leaf_types(m, "modules") == {"component"}

    def test_several_siblings_are_all_leaves(self):
        m = _methodology(
            [
                {
                    "name": "a",
                    "title": "A",
                    "element_types": [
                        {"name": "root", "title": "Root", "parent": None},
                        {"name": "left", "title": "Left", "parent": "root"},
                        {"name": "right", "title": "Right", "parent": "root"},
                    ],
                }
            ]
        )
        assert get_leaf_types(m, "a") == {"left", "right"}

    def test_single_type_aspect_is_its_own_leaf(self):
        m = _methodology(
            [
                {
                    "name": "nfr",
                    "title": "NFR",
                    "element_types": [{"name": "requirement", "title": "Requirement"}],
                }
            ]
        )
        assert get_leaf_types(m, "nfr") == {"requirement"}

    def test_unknown_aspect_is_empty(self):
        assert get_leaf_types(_methodology([]), "nope") == set()

    def test_leaves_and_roots_never_overlap_unless_the_type_is_alone(self):
        m = _methodology(
            [
                {
                    "name": "modules",
                    "title": "Modules",
                    "element_types": [
                        {"name": "module", "title": "Module"},
                        {"name": "component", "title": "Component"},
                    ],
                }
            ]
        )
        hierarchy = get_hierarchy(m, "modules")
        roots = {t for t, parent in hierarchy.items() if parent is None}
        assert roots.isdisjoint(get_leaf_types(m, "modules"))

    @pytest.mark.parametrize(
        "path",
        [
            _METHODOLOGIES_DIR / "waterfall.yaml",
            _METHODOLOGIES_DIR / "waterfall-ru.yaml",
        ],
        ids=lambda p: p.name,
    )
    def test_shipped_waterfall_leaves(self, path: Path):
        if not path.is_file():
            pytest.skip("waterfall methodology pack is not installed")
        m = load_methodology(path)
        assert get_leaf_types(m, "modules") == {"component"}
        assert get_leaf_types(m, "user_scenarios") == {"step"}
        assert get_leaf_types(m, "user_interface") == {"control"}
        assert get_leaf_types(m, "data_entities") == {"field"}
        assert get_leaf_types(m, "non_functional") == {"requirement"}
