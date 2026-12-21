"""Tests for `spec-editor migrate`.

Covers the pure text-manipulation helpers directly (so failures point at
exactly the right place), and the end-to-end CLI command via CliRunner on
temp projects (tmp_path) — never touching the repo's own methodology.yaml
/ local.yaml / .gitignore.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.cli.commands_migrate import (
    RELATIONSHIP_MIGRATED_KIND,
    _migrate_relationship_snapshots,
    compute_attribute_declarations_to_add,
    compute_colliding_attribute_renames,
    compute_missing_header_fields,
    compute_missing_roles,
    compute_missing_types,
    compute_parent_declarations_to_add,
    ensure_gitignore_line,
    insert_missing_methodology_blocks,
)
from src.config._data_path import data_path
from src.config.methodology import get_aspect, get_element_type, load_methodology
from src.main import cli
from src.storage.filesystem import FilesystemStorage
from src.tracing import verifies

_METHODOLOGIES_DIR = data_path("methodologies")
_CURRENT_MISSING_NAMES = {"host", "deployed_to", "resolves", "violates"}


# ======================================================================
# Fixtures / helpers
# ======================================================================


@pytest.fixture(scope="module")
def waterfall_template() -> dict:
    text = (_METHODOLOGIES_DIR / "waterfall.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _v1_project_dict(template: dict) -> dict:
    """A v1.0-like project methodology: template with the five v1.1 types
    (and their now-empty relationship_types key, where applicable) removed."""
    project = copy.deepcopy(template)
    project["version"] = "1.0"
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            drop_ets = ("host",)
            aspect["element_types"] = [
                et for et in aspect["element_types"] if et["name"] not in drop_ets
            ]
            drop_rts = ("deployed_to", "resolves")
            aspect["relationship_types"] = [
                rt for rt in aspect["relationship_types"] if rt["name"] not in drop_rts
            ]
        if aspect["name"] == "sources":
            aspect["relationship_types"] = [
                rt for rt in aspect["relationship_types"] if rt["name"] != "violates"
            ]
            if not aspect["relationship_types"]:
                del aspect["relationship_types"]
    return project


def _v11_project_without_parent_declarations(template: dict) -> dict:
    """A fully up-to-date v1.1 project (all element/relationship types
    present) whose `implementation` element types simply predate the
    `parent:` declarations -- i.e. exactly what a real v1.1 project's
    methodology.yaml looks like before this fix's template change."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            for et in aspect["element_types"]:
                et.pop("parent", None)
    return project


def _v11_project_with_legacy_deploy_status(template: dict) -> dict:
    """A fully up-to-date v1.1 project whose `deployment` element type
    still declares the pre-rename `status` attribute (colliding with the
    core Element field) instead of `kind` -- i.e. exactly what a
    real pre-fix project's methodology.yaml looks like."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            for et in aspect["element_types"]:
                if et["name"] != "host":
                    continue
                for attr in et["attributes"]:
                    if attr["name"] == "kind":
                        attr["name"] = "status"
                        attr["title"] = "Status: deploying, live, failed, rolled_back"
    return project


def _v11_project_missing_deploy_status(template: dict) -> dict:
    """A fully up-to-date v1.1 project whose `deployment` element type is
    simply missing the `kind` attribute entirely (no collision --
    the project just predates the template gaining it)."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            for et in aspect["element_types"]:
                if et["name"] != "host":
                    continue
                et["attributes"] = [a for a in et["attributes"] if a["name"] != "kind"]
    return project


def _v11_project_missing_change_id(template: dict) -> dict:
    """A fully up-to-date v1.1 project whose `deployment` element type is
    simply missing the `change_id` attribute entirely (no collision -- the
    project just predates the template gaining it, per this fix)."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            for et in aspect["element_types"]:
                if et["name"] != "host":
                    continue
                et["attributes"] = [
                    a for a in et["attributes"] if a["name"] != "plan_id"
                ]
    return project


def _v11_project_missing_formulator_test_case_attrs(template: dict) -> dict:
    """A fully up-to-date v1.1 project whose `test_case` element type is
    simply missing the four Formulator attributes (`kind`, `command`,
    `judge_prompt`, `expected`) entirely -- i.e. exactly what a real
    project's methodology.yaml looks like before the Formulator's template
    change added them."""
    project = copy.deepcopy(template)
    drop_names = {"kind", "command", "judge_prompt", "expected"}
    for aspect in project["aspects"]:
        if aspect["name"] == "implementation":
            for et in aspect["element_types"]:
                if et["name"] != "test_case":
                    continue
                et["attributes"] = [
                    a for a in et["attributes"] if a["name"] not in drop_names
                ]
    return project


def _write_project(
    tmp_path: Path,
    methodology_text: str,
    *,
    local_yaml: dict | None = None,
    gitignore_text: str | None = None,
) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    (project / "project.yaml").write_text("key: migrate-test\n", encoding="utf-8")
    (project / "methodology.yaml").write_text(methodology_text, encoding="utf-8")
    if local_yaml is not None:
        local_text = yaml.safe_dump(local_yaml, sort_keys=False, allow_unicode=True)
        (project / "local.yaml").write_text(local_text, encoding="utf-8")
    if gitignore_text is not None:
        (project / ".gitignore").write_text(gitignore_text, encoding="utf-8")
    return project


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _assert_only_insertions_and_version_bump(original_text: str, new_text: str) -> None:
    """Assert `new_text` differs from `original_text` only by inserted lines
    and, at most, one changed `version:` line — i.e. every pre-existing line
    is preserved verbatim, in order."""
    a = original_text.split("\n")
    b = new_text.split("\n")
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or tag == "insert":
            continue
        if (
            tag == "replace"
            and i2 - i1 == 1
            and j2 - j1 == 1
            and a[i1].strip().startswith("version:")
            and b[j1].strip().startswith("version:")
        ):
            continue
        pytest.fail(
            f"unexpected non-insertion diff ({tag}) at original lines {i1}:{i2} "
            f"vs new lines {j1}:{j2}: {a[i1:i2]!r} -> {b[j1:j2]!r}"
        )


# A hand-written v1.0-like methodology.yaml: comments, blank lines, and a mix
# of "indentless" (relationship_types under implementation) and "extra
# indent" (element_types under both aspects) block-sequence styles, plus
# irregular spacing after "-" — all still valid YAML. Only `sources` and
# `implementation` aspects are included: compute_missing_types skips any
# template aspect that isn't present in the project, so the other template
# aspects (modules, user_interface, ...) are simply irrelevant here.
_HAND_WRITTEN_V1_METHODOLOGY = """\
name: waterfall
version: "1.0"   # project methodology — predates the v1.1 template
description: "Hand-written fixture — irregular spacing on purpose."

aspects:
  -   name: sources
      title: Source Requirements
      description: "Original requirements from external sources."

      # no relationship_types yet on this aspect — migrate must add the key
      element_types:
          - name: source
            title: Source Requirement
            attributes:
                - name: source_file
                  type: string
                  title: Original source file name
                - name: priority
                  type: string
                  title: Priority (high, medium, low)

  -   name: implementation
      title: Implementation (Code)
      description: "Requirements-to-code traceability."
      element_types:
          - name: code_artifact
            title: Code Artifact (class, function, module)
            attributes:
                - name: file_path
                  type: string
                  title: File path
          - name: api_endpoint
            title: API Endpoint
            attributes:
                - name: method
                  type: string
                  title: HTTP method (GET, POST, ...)
      # relationship_types here uses "indentless" style on purpose
      relationship_types:
      - name: implements
        title: Implements requirement
        source_aspects:
        - implementation
        target_aspects:
        - modules
        cardinality: many-to-many
      - name: tested_by
        title: Verified by test
        source_aspects:
        - modules
        target_aspects:
        - implementation
        cardinality: many-to-many

skills:
  - system_analyst
"""


# ======================================================================
# compute_missing_types
# ======================================================================


class TestComputeMissingTypes:
    def test_returns_exactly_five_missing_names(self, waterfall_template):
        project = _v1_project_dict(waterfall_template)
        missing = compute_missing_types(waterfall_template, project)

        names = {
            t["name"]
            for spec in missing.values()
            for t in spec["element_types"] + spec["relationship_types"]
        }
        assert names == _CURRENT_MISSING_NAMES

    def test_nothing_missing_when_up_to_date(self, waterfall_template):
        missing = compute_missing_types(waterfall_template, waterfall_template)
        assert missing == {}

    def test_skips_aspects_absent_from_project(self, waterfall_template):
        project = {"name": "waterfall", "version": "1.0", "aspects": []}
        missing = compute_missing_types(waterfall_template, project)
        assert missing == {}


# ======================================================================
# compute_parent_declarations_to_add
# ======================================================================


class TestComputeParentDeclarationsToAdd:
    def test_returns_all_six_implementation_types(self, waterfall_template):
        project = _v11_project_without_parent_declarations(waterfall_template)
        additions = compute_parent_declarations_to_add(waterfall_template, project)

        assert set(additions) == {"implementation"}
        assert additions["implementation"] == {
            "code_artifact": None,
            "api_endpoint": None,
            "test_case": None,
            "build_artifact": None,
            "host": None,
        }

    def test_nothing_to_add_when_up_to_date(self, waterfall_template):
        additions = compute_parent_declarations_to_add(
            waterfall_template, waterfall_template
        )
        assert additions == {}

    def test_project_already_declaring_parent_is_left_alone(self, waterfall_template):
        """A project that already wrote `parent: null` for a type is
        idempotent -- even though the value matches the template, presence
        of the key (not its value) is what's checked."""
        project = _v11_project_without_parent_declarations(waterfall_template)
        for aspect in project["aspects"]:
            if aspect["name"] == "implementation":
                for et in aspect["element_types"]:
                    if et["name"] == "code_artifact":
                        et["parent"] = None  # already declared

        additions = compute_parent_declarations_to_add(waterfall_template, project)
        assert "code_artifact" not in additions.get("implementation", {})
        assert "api_endpoint" in additions["implementation"]

    def test_type_missing_from_project_is_not_included(self, waterfall_template):
        """A type the project doesn't have yet is `compute_missing_types`'s
        job, not this function's -- it must not appear here."""
        project = _v11_project_without_parent_declarations(waterfall_template)
        for aspect in project["aspects"]:
            if aspect["name"] == "implementation":
                aspect["element_types"] = [
                    et for et in aspect["element_types"] if et["name"] != "host"
                ]

        additions = compute_parent_declarations_to_add(waterfall_template, project)
        assert "host" not in additions["implementation"]

    def test_skips_aspects_absent_from_project(self, waterfall_template):
        project = {"name": "waterfall", "version": "1.1", "aspects": []}
        additions = compute_parent_declarations_to_add(waterfall_template, project)
        assert additions == {}


# ======================================================================
# compute_colliding_attribute_renames
# ======================================================================


class TestComputeCollidingAttributeRenames:
    def test_detects_deployment_status_rename(self, waterfall_template):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        renames = compute_colliding_attribute_renames(waterfall_template, project)
        assert renames == {"implementation": {"host": ("status", "kind")}}

    def test_nothing_to_rename_when_up_to_date(self, waterfall_template):
        renames = compute_colliding_attribute_renames(
            waterfall_template, waterfall_template
        )
        assert renames == {}

    def test_type_missing_from_project_is_not_included(self, waterfall_template):
        """A type the project doesn't have yet is `compute_missing_types`'s
        job, not this function's -- it must not appear here."""
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        for aspect in project["aspects"]:
            if aspect["name"] == "implementation":
                aspect["element_types"] = [
                    et for et in aspect["element_types"] if et["name"] != "host"
                ]
        renames = compute_colliding_attribute_renames(waterfall_template, project)
        assert "host" not in renames.get("implementation", {})

    def test_skips_aspects_absent_from_project(self, waterfall_template):
        project = {"name": "waterfall", "version": "1.1", "aspects": []}
        renames = compute_colliding_attribute_renames(waterfall_template, project)
        assert renames == {}


# ======================================================================
# compute_attribute_declarations_to_add
# ======================================================================


class TestComputeAttributeDeclarationsToAdd:
    def test_detects_missing_deploy_status(self, waterfall_template):
        project = _v11_project_missing_deploy_status(waterfall_template)
        additions = compute_attribute_declarations_to_add(waterfall_template, project)
        assert set(additions) == {"implementation"}
        names = {a["name"] for a in additions["implementation"]["host"]}
        assert names == {"kind"}

    def test_detects_missing_change_id(self, waterfall_template):
        project = _v11_project_missing_change_id(waterfall_template)
        additions = compute_attribute_declarations_to_add(waterfall_template, project)
        assert set(additions) == {"implementation"}
        names = {a["name"] for a in additions["implementation"]["host"]}
        assert names == {"plan_id"}

    def test_nothing_to_add_when_up_to_date(self, waterfall_template):
        additions = compute_attribute_declarations_to_add(
            waterfall_template, waterfall_template
        )
        assert additions == {}

    def test_project_already_declaring_attribute_is_left_alone(
        self, waterfall_template
    ):
        additions = compute_attribute_declarations_to_add(
            waterfall_template, waterfall_template
        )
        assert "host" not in additions.get("implementation", {})

    def test_type_missing_from_project_is_not_included(self, waterfall_template):
        """A type the project doesn't have yet is `compute_missing_types`'s
        job, not this function's -- it must not appear here."""
        project = _v11_project_missing_deploy_status(waterfall_template)
        for aspect in project["aspects"]:
            if aspect["name"] == "implementation":
                aspect["element_types"] = [
                    et for et in aspect["element_types"] if et["name"] != "host"
                ]
        additions = compute_attribute_declarations_to_add(waterfall_template, project)
        assert "host" not in additions.get("implementation", {})

    def test_skips_aspects_absent_from_project(self, waterfall_template):
        project = {"name": "waterfall", "version": "1.1", "aspects": []}
        additions = compute_attribute_declarations_to_add(waterfall_template, project)
        assert additions == {}


# ======================================================================
# compute_missing_roles / compute_missing_header_fields
# ======================================================================


class TestComputeMissingRoles:
    def test_all_roles_missing_when_project_has_all_aspects(self, waterfall_template):
        project = copy.deepcopy(waterfall_template)
        project["roles"] = []
        missing = compute_missing_roles(waterfall_template, project)
        template_names = {r["name"] for r in waterfall_template["roles"]}
        assert {r["name"] for r in missing} == template_names

    def test_nothing_missing_when_up_to_date(self, waterfall_template):
        missing = compute_missing_roles(waterfall_template, waterfall_template)
        assert missing == []

    def test_role_already_present_by_name_is_excluded(self, waterfall_template):
        project = copy.deepcopy(waterfall_template)
        project["roles"] = [
            r for r in waterfall_template["roles"] if r["name"] == "analyst"
        ]
        missing = compute_missing_roles(waterfall_template, project)
        assert "analyst" not in {r["name"] for r in missing}

    def test_role_referencing_aspect_absent_from_project_is_excluded(self):
        """A role naming an aspect the project doesn't have would fail
        Methodology's role-aspect validation if inserted — must be
        skipped, same "aspect must already exist" scoping as
        compute_missing_types."""
        template = {
            "roles": [
                {
                    "name": "developer",
                    "title": "Developer",
                    "aspects": ["implementation"],
                },
                {"name": "ui_designer", "title": "UI", "aspects": ["user_interface"]},
            ]
        }
        project = {"aspects": [{"name": "implementation"}], "roles": []}
        missing = compute_missing_roles(template, project)
        assert {r["name"] for r in missing} == {"developer"}

    def test_no_roles_key_in_project_treated_as_empty(self, waterfall_template):
        project = copy.deepcopy(waterfall_template)
        del project["roles"]
        missing = compute_missing_roles(waterfall_template, project)
        assert len(missing) == len(waterfall_template["roles"])


class TestComputeMissingHeaderFields:
    def test_domain_and_tags_missing(self):
        template = {"domain": "software", "tags": ["software", "generic"]}
        project = {}
        additions = compute_missing_header_fields(template, project)
        assert additions == {"domain": "software", "tags": ["software", "generic"]}

    def test_nothing_missing_when_already_present(self):
        template = {"domain": "software", "tags": ["software"]}
        project = {"domain": "other", "tags": ["x"]}
        additions = compute_missing_header_fields(template, project)
        assert additions == {}

    def test_partial_missing(self):
        template = {"domain": "software", "tags": ["software"]}
        project = {"domain": "already-set"}
        additions = compute_missing_header_fields(template, project)
        assert additions == {"tags": ["software"]}


# ======================================================================
# insert_missing_methodology_blocks: roles / domain / tags sub-steps
# ======================================================================


class TestInsertRolesAndHeaderFieldsSubSteps:
    def test_inserts_domain_tags_and_roles_and_is_idempotent(self, waterfall_template):
        project = copy.deepcopy(waterfall_template)
        project["version"] = "1.1"
        del project["domain"]
        del project["tags"]
        del project["roles"]
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )
        assert changes
        assert any("header fields" in c for c in changes)
        assert any(c.startswith("+roles") for c in changes)

        from src.config.methodology import Methodology

        m = Methodology(**yaml.safe_load(new_text))
        assert m.domain == "software"
        assert "software" in m.tags
        assert {r.name for r in m.roles} == {
            r["name"] for r in waterfall_template["roles"]
        }
        assert m.version == "1.4"

        # Idempotent: running again against the reloaded project changes nothing.
        reloaded_project = yaml.safe_load(new_text)
        new_text_2, changes_2 = insert_missing_methodology_blocks(
            new_text, waterfall_template, reloaded_project
        )
        assert changes_2 == []
        assert new_text_2 == new_text

    def test_roles_anchored_after_existing_skills_block(self):
        template = {
            "domain": "software",
            "tags": ["software"],
            "roles": [{"name": "developer", "title": "Developer", "aspects": []}],
        }
        project_text = (
            "name: custom\n"
            'version: "1.0"\n'
            "description: x\n"
            "aspects: []\n"
            "skills:\n"
            "  - system_analyst\n"
        )
        project = yaml.safe_load(project_text)
        new_text, changes = insert_missing_methodology_blocks(
            project_text, template, project
        )
        assert "roles:" in new_text
        # roles: must come after skills:, not interleaved with it.
        assert new_text.index("skills:") < new_text.index("roles:")
        reloaded = yaml.safe_load(new_text)
        assert reloaded["roles"][0]["name"] == "developer"

    def test_roles_created_at_end_of_file_when_no_skills_key(self):
        template = {
            "roles": [{"name": "developer", "title": "Developer", "aspects": []}]
        }
        project_text = 'name: custom\nversion: "1.0"\naspects: []\n'
        project = yaml.safe_load(project_text)
        new_text, changes = insert_missing_methodology_blocks(
            project_text, template, project
        )
        reloaded = yaml.safe_load(new_text)
        assert reloaded["roles"][0]["name"] == "developer"


# ======================================================================
# insert_missing_methodology_blocks (pure string helper)
# ======================================================================


class TestInsertMissingMethodologyBlocks:
    def test_template_derived_project_gets_all_five_types_and_version_bump(
        self, waterfall_template
    ):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )

        assert changes  # something reported
        reloaded = yaml.safe_load(new_text)
        from src.config.methodology import Methodology

        m = Methodology(**reloaded)
        assert m.version == "1.4"

        impl = get_aspect(m, "implementation")
        assert {"host"} <= {e.name for e in impl.element_types}
        assert {"deployed_to", "resolves"} <= {r.name for r in impl.relationship_types}
        src = get_aspect(m, "sources")
        assert {"violates"} <= {r.name for r in src.relationship_types}

        _assert_only_insertions_and_version_bump(text, new_text)

    def test_idempotent_second_call_makes_no_changes(self, waterfall_template):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, _changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )
        reloaded_project = yaml.safe_load(new_text)

        new_text_2, changes_2 = insert_missing_methodology_blocks(
            new_text, waterfall_template, reloaded_project
        )
        assert changes_2 == []
        assert new_text_2 == new_text

    def test_hand_written_fixture_preserves_untouched_lines(self, waterfall_template):
        project = yaml.safe_load(_HAND_WRITTEN_V1_METHODOLOGY)

        new_text, changes = insert_missing_methodology_blocks(
            _HAND_WRITTEN_V1_METHODOLOGY, waterfall_template, project
        )

        assert changes
        _assert_only_insertions_and_version_bump(_HAND_WRITTEN_V1_METHODOLOGY, new_text)

        from src.config.methodology import Methodology

        m = Methodology(**yaml.safe_load(new_text))
        assert m.version == "1.4"
        impl = get_aspect(m, "implementation")
        assert {"host"} <= {e.name for e in impl.element_types}
        assert {"deployed_to", "resolves"} <= {r.name for r in impl.relationship_types}
        # pre-existing types must survive untouched
        assert {"implements", "tested_by"} <= {r.name for r in impl.relationship_types}
        src = get_aspect(m, "sources")
        # This hand-written fixture predates every `sources` relationship
        # type in the current template (it has no `relationship_types:`
        # key at all — see the fixture's own comment) -- so migrate adds
        # `violates`, `about`, `depends_on`, and `includes` (COM-3039) here.
        assert {"violates", "about", "depends_on", "includes"} == {
            r.name for r in src.relationship_types
        }

    def test_no_aspects_key_returns_text_unchanged_when_nothing_else_to_do(self):
        text = 'name: custom\nversion: "2.0"\n'
        project = yaml.safe_load(text)
        template = {"name": "custom", "version": "1.0", "aspects": []}
        new_text, changes = insert_missing_methodology_blocks(text, template, project)
        assert new_text == text
        assert changes == []


# ======================================================================
# insert_missing_methodology_blocks: parent-declaration sub-step
# ======================================================================


class TestInsertMissingMethodologyBlocksParentSubStep:
    @verifies("COM-2879")
    def test_adds_six_parent_null_lines_and_reports_count(self, waterfall_template):
        project = _v11_project_without_parent_declarations(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )

        assert "added parent declarations: 5" in changes
        assert new_text.count("parent: null") - text.count("parent: null") == 5
        _assert_only_insertions_and_version_bump(text, new_text)

        from src.config.methodology import Methodology, get_hierarchy

        m = Methodology(**yaml.safe_load(new_text))
        hierarchy = get_hierarchy(m, "implementation")
        assert all(v is None for v in hierarchy.values()), hierarchy

    def test_idempotent_second_call_makes_no_changes(self, waterfall_template):
        project = _v11_project_without_parent_declarations(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, _changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )
        reloaded_project = yaml.safe_load(new_text)

        new_text_2, changes_2 = insert_missing_methodology_blocks(
            new_text, waterfall_template, reloaded_project
        )
        assert changes_2 == []
        assert new_text_2 == new_text

    def test_hand_written_fixture_gets_parent_lines_for_existing_types(
        self, waterfall_template
    ):
        """The hand-written v1.0 fixture already has code_artifact and
        api_endpoint (but not environment/deployment, which arrive as
        whole new blocks that already carry `parent: null`). This checks
        the two PRE-EXISTING types each get a single `parent: null` line
        inserted, on top of the whole-block insertions the older test
        (`test_hand_written_fixture_preserves_untouched_lines`) already
        covers."""
        project = yaml.safe_load(_HAND_WRITTEN_V1_METHODOLOGY)

        new_text, changes = insert_missing_methodology_blocks(
            _HAND_WRITTEN_V1_METHODOLOGY, waterfall_template, project
        )

        assert any(c.startswith("added parent declarations:") for c in changes)
        _assert_only_insertions_and_version_bump(_HAND_WRITTEN_V1_METHODOLOGY, new_text)

        from src.config.methodology import Methodology, get_hierarchy

        m = Methodology(**yaml.safe_load(new_text))
        hierarchy = get_hierarchy(m, "implementation")
        assert hierarchy.get("code_artifact") is None
        assert hierarchy.get("api_endpoint") is None
        assert hierarchy.get("host") is None
        assert hierarchy.get("host") is None


# ======================================================================
# insert_missing_methodology_blocks: colliding-attribute rename sub-step
# ======================================================================


class TestInsertMissingMethodologyBlocksAttributeRenameSubStep:
    def test_renames_status_to_deploy_status_as_single_line_edit(
        self, waterfall_template
    ):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )

        assert "rename colliding attribute `status` → `kind` on host" in changes

        # A REAL text edit, not an insertion: exactly one line differs
        # between `text` and `new_text`, and it's the `- name: status`
        # line becoming `- name: deploy_status` -- the attribute's own
        # `title:` line is left untouched.
        a = text.split("\n")
        b = new_text.split("\n")
        sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
        non_equal = [op for op in sm.get_opcodes() if op[0] != "equal"]
        assert len(non_equal) == 1, non_equal
        tag, i1, i2, j1, j2 = non_equal[0]
        assert tag == "replace"
        assert i2 - i1 == 1
        assert j2 - j1 == 1
        assert a[i1].strip() == "- name: status"
        assert b[j1].strip() == "- name: kind"

        from src.config.methodology import Methodology

        m = Methodology(**yaml.safe_load(new_text))
        et = get_element_type(m, "implementation", "host")
        attr_names = {a.name for a in et.attributes}
        assert "kind" in attr_names
        assert "status" not in attr_names

    def test_idempotent_second_call_makes_no_changes(self, waterfall_template):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, _changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )
        reloaded_project = yaml.safe_load(new_text)

        new_text_2, changes_2 = insert_missing_methodology_blocks(
            new_text, waterfall_template, reloaded_project
        )
        assert changes_2 == []
        assert new_text_2 == new_text

    def test_nothing_to_rename_when_up_to_date(self, waterfall_template):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, waterfall_template
        )
        assert not any(c.startswith("rename colliding attribute") for c in changes)
        assert new_text == text


# ======================================================================
# insert_missing_methodology_blocks: attribute-declarations sub-step
# ======================================================================


class TestInsertMissingMethodologyBlocksAttributeDeclarationsSubStep:
    def test_adds_missing_deploy_status_declaration(self, waterfall_template):
        project = _v11_project_missing_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )

        assert "added attribute declarations: ['kind']" in changes
        _assert_only_insertions_and_version_bump(text, new_text)

        from src.config.methodology import Methodology

        m = Methodology(**yaml.safe_load(new_text))
        et = get_element_type(m, "implementation", "host")
        assert "kind" in {a.name for a in et.attributes}

    def test_idempotent_second_call_makes_no_changes(self, waterfall_template):
        project = _v11_project_missing_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, _changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )
        reloaded_project = yaml.safe_load(new_text)

        new_text_2, changes_2 = insert_missing_methodology_blocks(
            new_text, waterfall_template, reloaded_project
        )
        assert changes_2 == []
        assert new_text_2 == new_text

    def test_creates_attributes_key_when_absent(self, waterfall_template):
        """An element type with NO `attributes:` key at all yet (e.g. a
        hand-pruned project fixture) gets one created after its
        `title:`/`parent:` line, not just a list appended to nothing."""
        project = copy.deepcopy(waterfall_template)
        for aspect in project["aspects"]:
            if aspect["name"] == "implementation":
                for et in aspect["element_types"]:
                    if et["name"] == "host":
                        et.pop("attributes", None)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)

        new_text, changes = insert_missing_methodology_blocks(
            text, waterfall_template, project
        )

        assert any(c.startswith("added attribute declarations:") for c in changes)
        _assert_only_insertions_and_version_bump(text, new_text)

        from src.config.methodology import Methodology

        m = Methodology(**yaml.safe_load(new_text))
        et = get_element_type(m, "implementation", "host")
        assert {"kind", "log_channel", "base_url"} <= {a.name for a in et.attributes}
        # `parent: null` (already present in this fixture) survives, and
        # the newly-created `attributes:` key lands after it.
        assert et.has_declared_parent()
        assert et.parent is None


# ======================================================================
# ensure_gitignore_line
# ======================================================================


class TestEnsureGitignoreLine:
    def test_creates_file_when_absent(self, tmp_path):
        gi = tmp_path / ".gitignore"
        changed = ensure_gitignore_line(gi, "journal/")
        assert changed is True
        assert gi.read_text(encoding="utf-8") == "journal/\n"

    def test_appends_when_present_without_line(self, tmp_path):
        gi = tmp_path / ".gitignore"
        gi.write_text("__pycache__/\n*.pyc\n", encoding="utf-8")
        changed = ensure_gitignore_line(gi, "journal/")
        assert changed is True
        text = gi.read_text(encoding="utf-8")
        assert text == "__pycache__/\n*.pyc\njournal/\n"
        assert text.endswith("\n")

    def test_appends_with_newline_when_file_lacks_trailing_newline(self, tmp_path):
        gi = tmp_path / ".gitignore"
        gi.write_text("__pycache__/", encoding="utf-8")
        ensure_gitignore_line(gi, "journal/")
        text = gi.read_text(encoding="utf-8")
        assert text == "__pycache__/\njournal/\n"

    def test_unchanged_when_line_already_present(self, tmp_path):
        gi = tmp_path / ".gitignore"
        gi.write_text("__pycache__/\njournal/\n*.log\n", encoding="utf-8")
        before = gi.read_text(encoding="utf-8")
        changed = ensure_gitignore_line(gi, "journal/")
        assert changed is False
        assert gi.read_text(encoding="utf-8") == before


# ======================================================================
# End-to-end CLI: `spec-editor migrate`
# ======================================================================


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


class TestMigrateCommandMethodologyStep:
    def test_full_migration_creates_backup_and_bumps_version(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        assert reloaded.version == "1.4"
        impl = get_aspect(reloaded, "implementation")
        assert {"host"} <= {e.name for e in impl.element_types}
        assert {"deployed_to", "resolves"} <= {r.name for r in impl.relationship_types}
        src = get_aspect(reloaded, "sources")
        assert {"violates"} <= {r.name for r in src.relationship_types}

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_all_skip_no_new_backup(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output
        backups_after_first = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups_after_first) == 1

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "0 FAIL" in second.output
        assert "0 OK" in second.output  # nothing applied — already up to date

        backups_after_second = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups_after_second) == 1  # no new backup created

    def test_dry_run_writes_nothing(self, runner, tmp_path, waterfall_template):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output

        assert _sha(method_path) == before_hash
        assert list(proj_path.glob("methodology.yaml.bak-*")) == []

    def test_unknown_methodology_without_matching_aspects_skips(self, runner, tmp_path):
        text = yaml.safe_dump(
            {
                "name": "totally-custom",
                "version": "1.0",
                "aspects": [
                    {"name": "custom_stuff", "title": "Custom", "element_types": []}
                ],
            },
            sort_keys=False,
        )
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert "SKIP" in result.output
        assert "no template" in result.output.replace("\n", " ")

    def test_verification_failure_restores_backup_and_fails(
        self, runner, tmp_path, waterfall_template, monkeypatch
    ):
        project = _v1_project_dict(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        def _raise(_path):
            raise ValueError("simulated corruption")

        monkeypatch.setattr("src.cli.commands_migrate.load_methodology", _raise)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 1, result.output
        assert "FAIL" in result.output

        # backup was restored: methodology.yaml is back to its pre-migration content
        assert _sha(method_path) == before_hash
        # but a .bak file still exists (created before the failed write)
        assert list(proj_path.glob("methodology.yaml.bak-*"))


class TestMigrateCommandParentDeclarationsStep:
    """End to end: a v1.1 project (all types already present) whose
    methodology.yaml predates the `parent:` declarations gets them added by
    `spec-editor migrate`, and a second run is a no-op."""

    def test_adds_parent_declarations_and_reports_count(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_without_parent_declarations(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert "added parent declarations: 5" in result.output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        from src.config.methodology import get_hierarchy

        hierarchy = get_hierarchy(reloaded, "implementation")
        for type_name in (
            "code_artifact",
            "api_endpoint",
            "test_case",
            "build_artifact",
            "host",
        ):
            assert hierarchy.get(type_name) is None

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v11_project_without_parent_declarations(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1  # no new backup on the second, no-op run

    def test_dry_run_reports_would_add_parent_declarations(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_without_parent_declarations(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert "added parent declarations: 5" in result.output
        assert _sha(method_path) == before_hash


class TestMigrateCommandAttributeRenameStep:
    """End to end: a v1.1 project whose `deployment` element type still
    declares the pre-rename, core-field-colliding `status` attribute gets
    it renamed to `kind` by `spec-editor migrate` as a real text
    edit, and a second run is a no-op."""

    def test_renames_and_reports_and_reloads(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        # rich's Console wraps long lines at terminal width (mid-phrase,
        # inserting a bare "\n"), so compare with all whitespace runs
        # collapsed to single spaces rather than a raw substring check.
        flat_output = " ".join(result.output.split())
        assert "rename colliding attribute `status` → `kind` on host" in flat_output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "implementation", "host")
        attr_names = {a.name for a in et.attributes}
        assert "kind" in attr_names
        assert "status" not in attr_names

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1  # no new backup on the second, no-op run

    def test_dry_run_reports_would_rename_and_writes_nothing(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_with_legacy_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert "rename colliding attribute `status`" in result.output
        assert _sha(method_path) == before_hash
        assert list(proj_path.glob("methodology.yaml.bak-*")) == []


class TestMigrateCommandAttributeDeclarationsStep:
    """End to end: a v1.1 project whose `deployment` element type is
    simply missing an attribute the template gained gets it inserted by
    `spec-editor migrate`, and a second run is a no-op."""

    def test_adds_missing_attribute_and_reports(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_missing_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert "added attribute declarations: ['kind']" in result.output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "implementation", "host")
        assert "kind" in {a.name for a in et.attributes}

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v11_project_missing_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")

    def test_dry_run_reports_would_add_and_writes_nothing(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_missing_deploy_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert "added attribute declarations: ['kind']" in result.output
        assert _sha(method_path) == before_hash

    def test_adds_missing_change_id_and_reports(
        self, runner, tmp_path, waterfall_template
    ):
        """A project lacking the `change_id` attribute this fix adds to the
        `deployment` element type gets it inserted by `spec-editor
        migrate`."""
        project = _v11_project_missing_change_id(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert "added attribute declarations: ['plan_id']" in result.output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "implementation", "host")
        assert "plan_id" in {a.name for a in et.attributes}

    def test_second_run_is_idempotent_skip_change_id(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_missing_change_id(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")


class TestMigrateCommandFormulatorAttributesStep:
    """End to end: a v1.1 project whose `test_case` element type predates
    the Formulator's `kind`/`command`/`judge_prompt`/`expected` attributes
    gets them inserted by `spec-editor migrate`, and a second run is a
    no-op."""

    def test_adds_missing_attributes_and_reports(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_missing_formulator_test_case_attrs(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert (
            "added attribute declarations: "
            "['command', 'expected', 'judge_prompt', 'kind']"
            in " ".join(result.output.split())
        )

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "implementation", "test_case")
        assert {"kind", "command", "judge_prompt", "expected"} <= {
            a.name for a in et.attributes
        }

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v11_project_missing_formulator_test_case_attrs(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")

    def test_dry_run_reports_would_add_and_writes_nothing(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v11_project_missing_formulator_test_case_attrs(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert (
            "added attribute declarations: "
            "['command', 'expected', 'judge_prompt', 'kind']"
            in " ".join(result.output.split())
        )
        assert _sha(method_path) == before_hash


class TestMigrateCommandHostsStep:
    def test_renames_old_ids_and_second_run_skips(
        self, runner, tmp_path, waterfall_template
    ):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        impl = proj_path / "aspects" / "implementation"
        impl.mkdir(parents=True)
        (impl / "ENV-prod.md").write_text(
            "---\naspect: implementation\nelement_type: environment\n"
            "id: ENV-prod\nkind: prod\nstatus: draft\ntitle: Prod\n---\nbody\n",
            encoding="utf-8",
        )
        other = proj_path / "aspects" / "sources"
        other.mkdir(parents=True)
        (other / "SRC-001.md").write_text(
            "---\naspect: sources\nelement_type: source\nid: SRC-001\n"
            "status: draft\ntags:\n- verified:ENV-prod\ntitle: S\n---\nsee ENV-prod\n",
            encoding="utf-8",
        )

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert "hosts — renamed 1 ids" in result.output, result.output
        assert "has no valid kind" not in result.output

        assert not (impl / "ENV-prod.md").exists()
        host = FilesystemStorage(proj_path).read_element("HOST-prod")
        assert host.element_type == "host"
        src = (other / "SRC-001.md").read_text(encoding="utf-8")
        assert "verified:HOST-prod" in src and "ENV-" not in src

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert "hosts — no ENV-*/DEP-* ids left" in second.output


class TestMigrateCommandGitignoreStep:
    def test_gitignore_absent_is_created(self, runner, tmp_path, waterfall_template):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output

        gi = proj_path / ".gitignore"
        assert gi.exists()
        assert "/journal/" in gi.read_text(encoding="utf-8").splitlines()

    def test_gitignore_present_without_line_is_appended(
        self, runner, tmp_path, waterfall_template
    ):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(
            tmp_path, text, gitignore_text="__pycache__/\n*.pyc\n"
        )

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output

        gi_text = (proj_path / ".gitignore").read_text(encoding="utf-8")
        assert gi_text == "__pycache__/\n*.pyc\n/journal/\n"

    def test_gitignore_present_with_line_is_unchanged(
        self, runner, tmp_path, waterfall_template
    ):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        original_gitignore = "__pycache__/\n/journal/\n*.log\n"
        proj_path = _write_project(tmp_path, text, gitignore_text=original_gitignore)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        gi_text = (proj_path / ".gitignore").read_text(encoding="utf-8")
        assert gi_text == original_gitignore


class TestMigrateCommandMisc:
    def test_dry_run_never_prompts_and_does_not_touch_gitignore_or_environments(
        self, runner, tmp_path, waterfall_template
    ):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        local_yaml = {
            "project_path": str(tmp_path / "proj"),
            "project_slug": "proj",
            "environments": [
                {
                    "id": "ENV-prod",
                    "title": "Production",
                    "kind": "prod",
                    "log_channel": "loki-prod",
                    "base_url": "https://app.example.com",
                }
            ],
        }
        proj_path = _write_project(tmp_path, text, local_yaml=local_yaml)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert not (proj_path / ".gitignore").exists()
        storage = FilesystemStorage(proj_path)
        assert storage.list_aspect("implementation") == []

    def test_summary_line_present(self, runner, tmp_path, waterfall_template):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        assert "Summary:" in result.output

    def test_help(self, runner):
        result = runner.invoke(cli, ["migrate", "--help"])
        assert result.exit_code == 0
        assert "--dry-run" in result.output
        assert "--yes" in result.output

    def test_confirm_prompt_without_yes_can_be_declined(
        self, runner, tmp_path, waterfall_template
    ):
        text = yaml.safe_dump(waterfall_template, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path)], input="n\n")
        assert result.exit_code == 0, result.output
        assert "Aborted" in result.output


# ======================================================================
# Breakpoints (contract 8.1) — new `source` attributes + `about`
# relationship type in aspect `sources`.
# ======================================================================

_BREAKPOINT_ATTR_NAMES = {
    "kind",
    "screen",
    "widget",
    "element_path",
    "data_snapshot",
    "screenshot",
    "reporter",
    "captured_at",
    "app",
    "app_version",
    "note",
    "session_id",
    "dialogue_status",
    "captures",
}


def _v12_project_missing_breakpoint_types(template: dict) -> dict:
    """A fully up-to-date v1.2 project whose `sources` aspect predates
    contract 8.1: the `source` element type is missing all 14 breakpoint
    attributes, and the `about` relationship type doesn't exist at all --
    i.e. exactly what a real project's methodology.yaml looks like before
    this task's template change."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] != "sources":
            continue
        for et in aspect["element_types"]:
            if et["name"] != "source":
                continue
            et["attributes"] = [
                a for a in et["attributes"] if a["name"] not in _BREAKPOINT_ATTR_NAMES
            ]
        aspect["relationship_types"] = [
            rt for rt in aspect["relationship_types"] if rt["name"] != "about"
        ]
    return project


class TestMigrateCommandBreakpointAttributesStep:
    """End to end: a v1.2 project whose `sources` aspect predates contract
    8.1 (breakpoints) gets the 14 new `source` attributes and the `about`
    relationship type inserted by `spec-editor migrate`, and a second run
    is a no-op."""

    def test_adds_missing_attributes_and_relationship_type(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v12_project_missing_breakpoint_types(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        flat_output = " ".join(result.output.split())
        sorted_attrs = sorted(_BREAKPOINT_ATTR_NAMES)
        assert f"added attribute declarations: {sorted_attrs}" in flat_output
        assert "sources: +relationship_types ['about']" in flat_output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "sources", "source")
        attr_names = {a.name for a in et.attributes}
        assert attr_names >= _BREAKPOINT_ATTR_NAMES
        aspect = get_aspect(reloaded, "sources")
        about = next(
            (rt for rt in aspect.relationship_types if rt.name == "about"), None
        )
        assert about is not None
        assert about.source_aspects == ["sources"]
        assert set(about.target_aspects) == {"user_interface", "data_entities"}
        assert about.cardinality == "many-to-many"

        # existing `violates` relationship type must survive untouched.
        assert any(rt.name == "violates" for rt in aspect.relationship_types)

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v12_project_missing_breakpoint_types(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")

    def test_dry_run_reports_would_add_and_writes_nothing(
        self, runner, tmp_path, waterfall_template
    ):
        project = _v12_project_missing_breakpoint_types(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)
        method_path = proj_path / "methodology.yaml"
        before_hash = _sha(method_path)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "WOULD" in result.output
        assert _sha(method_path) == before_hash
        assert not (proj_path / ".gitignore").exists()


# ======================================================================
# Breakpoint binding (contract 8.2) — new `source.binding_status` attribute.
# ======================================================================


def _v12_project_missing_binding_status(template: dict) -> dict:
    """A project that already has every 8.1 breakpoint attribute but
    predates 8.2's `binding_status` — i.e. exactly what a real project's
    methodology.yaml looks like right after adopting 8.1 and before 8.2."""
    project = copy.deepcopy(template)
    for aspect in project["aspects"]:
        if aspect["name"] != "sources":
            continue
        for et in aspect["element_types"]:
            if et["name"] != "source":
                continue
            et["attributes"] = [
                a for a in et["attributes"] if a["name"] != "binding_status"
            ]
    return project


class TestMigrateCommandBindingStatusAttributeStep:
    """`spec-editor migrate` inserts `source.binding_status` (insert-only)
    for a project that predates task 8.2; a second run is a no-op."""

    def test_adds_binding_status_attribute(self, runner, tmp_path, waterfall_template):
        project = _v12_project_missing_binding_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        result = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert result.exit_code == 0, result.output
        flat_output = " ".join(result.output.split())
        assert "added attribute declarations: ['binding_status']" in flat_output

        reloaded = load_methodology(proj_path / "methodology.yaml")
        et = get_element_type(reloaded, "sources", "source")
        assert "binding_status" in {a.name for a in et.attributes}

        backups = list(proj_path.glob("methodology.yaml.bak-*"))
        assert len(backups) == 1

    def test_second_run_is_idempotent_skip(self, runner, tmp_path, waterfall_template):
        project = _v12_project_missing_binding_status(waterfall_template)
        text = yaml.safe_dump(project, sort_keys=False, allow_unicode=True)
        proj_path = _write_project(tmp_path, text)

        first = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert first.exit_code == 0, first.output

        second = runner.invoke(cli, ["migrate", "-p", str(proj_path), "--yes"])
        assert second.exit_code == 0, second.output
        assert "already up to date" in second.output.replace("\n", " ")


# ======================================================================
# Step 4 — relationship linked_at/version snapshots (FIE-027, FIE-033)
# ======================================================================

_RELATIONSHIP_SNAPSHOT_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: data_entities
    title: Data entities
    element_types:
      - name: entity
        title: Entity
"""


class TestMigrateRelationshipSnapshotsStep:
    """FIE-033/REQ-010: backfilling relationships that predate linked_at/
    source_version/target_version is a one-off, explicit, journaled
    migration run through `_migrate_relationship_snapshots`, not an
    implicit side effect of reading (see tests/test_relationship_snapshots.py
    for the read-path side of this contract)."""

    def _project(self, tmp_path: Path):
        import asyncio

        from src.agents.tools import add_relationship_tool, write_element_tool
        from src.config.methodology import load_methodology

        methodology_path = tmp_path / "methodology.yaml"
        methodology_path.write_text(
            _RELATIONSHIP_SNAPSHOT_METHODOLOGY_YAML, encoding="utf-8"
        )
        storage = FilesystemStorage(tmp_path)
        methodology = load_methodology(methodology_path)

        async def _setup():
            from src.agents.tools import set_tool_caller

            set_tool_caller("owner", str(tmp_path))
            await write_element_tool(
                storage,
                methodology,
                aspect="data_entities",
                element_type="entity",
                title="Source",
                id="ENT-001",
                intent="create",
            )
            await write_element_tool(
                storage,
                methodology,
                aspect="data_entities",
                element_type="entity",
                title="Target",
                id="ENT-002",
                intent="create",
            )
            await add_relationship_tool(storage, "ENT-001", "relates_to", "ENT-002")

        asyncio.run(_setup())

        # Strip the snapshot fields, simulating a link created before they
        # existed (observation on FIE-033).
        path = storage._resolve_path("ENT-001")
        text = path.read_text(encoding="utf-8")
        for field in ("linked_at", "source_version", "target_version"):
            text = "\n".join(
                line for line in text.splitlines() if f"{field}:" not in line
            )
        path.write_text(text, encoding="utf-8")
        return storage

    def test_backfills_snapshot_and_journals_once(self, tmp_path):
        from src.journal.reader import JournalReader

        storage = self._project(tmp_path)
        entry = storage.read_element("ENT-001").relationships["relates_to"][0]
        assert entry.linked_at is None

        emitted: list[tuple[str, str]] = []
        _migrate_relationship_snapshots(
            tmp_path, dry_run=False, emit=lambda s, m: emitted.append((s, m))
        )

        entry = storage.read_element("ENT-001").relationships["relates_to"][0]
        assert entry.linked_at is not None
        assert entry.source_version is not None
        assert entry.target_version is not None
        assert any(status == "OK" for status, _ in emitted)

        events = list(
            JournalReader(tmp_path).iter_events(kinds=[RELATIONSHIP_MIGRATED_KIND])
        )
        assert len(events) == 1
        assert events[0].payload["element_id"] == "ENT-001"
        assert events[0].payload["backfilled"] == 1

    def test_second_run_is_idempotent_and_journals_nothing_more(self, tmp_path):
        from src.journal.reader import JournalReader

        storage = self._project(tmp_path)
        _migrate_relationship_snapshots(tmp_path, dry_run=False, emit=lambda *_: None)
        first_linked_at = (
            storage.read_element("ENT-001").relationships["relates_to"][0].linked_at
        )
        print("DEBUG first_linked_at=", repr(first_linked_at))
        from src.storage.filesystem import FilesystemStorage as FS

        fresh = FS(tmp_path)
        for s in fresh.list_all():
            print("DEBUG summary", s.id, s.relationships)

        emitted: list[tuple[str, str]] = []
        _migrate_relationship_snapshots(
            tmp_path, dry_run=False, emit=lambda s, m: emitted.append((s, m))
        )

        second_linked_at = (
            storage.read_element("ENT-001").relationships["relates_to"][0].linked_at
        )
        assert second_linked_at == first_linked_at
        assert emitted == [("SKIP", "relationships — all snapshots already backfilled")]

        events = list(
            JournalReader(tmp_path).iter_events(kinds=[RELATIONSHIP_MIGRATED_KIND])
        )
        assert len(events) == 1

    def test_dry_run_writes_and_journals_nothing(self, tmp_path):
        from src.journal.reader import JournalReader

        storage = self._project(tmp_path)
        emitted: list[tuple[str, str]] = []
        _migrate_relationship_snapshots(
            tmp_path, dry_run=True, emit=lambda s, m: emitted.append((s, m))
        )

        entry = storage.read_element("ENT-001").relationships["relates_to"][0]
        assert entry.linked_at is None
        assert any(status == "WOULD" for status, _ in emitted)

        events = list(
            JournalReader(tmp_path).iter_events(kinds=[RELATIONSHIP_MIGRATED_KIND])
        )
        assert events == []


class TestMigrateMovesNoElementFiles:
    """`migrate` and `migrate --dry-run` leave every element file in place."""

    def test_migrate_and_dry_run_no_flat_relayout_by_default(
        self, tmp_path: Path
    ) -> None:
        modules = tmp_path / "aspects" / "modules"
        nested = modules / "MOD-001"
        nested.mkdir(parents=True)
        (modules / "MOD-001.md").write_text(
            "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
            "title: Parent\nstatus: draft\n---\n",
            encoding="utf-8",
        )
        (nested / "COM-172.md").write_text(
            "---\nid: COM-172\naspect: modules\nelement_type: component\n"
            "title: Child\nstatus: draft\nparent: MOD-001\n---\n",
            encoding="utf-8",
        )
        before = sorted(
            (p.relative_to(tmp_path), p.read_bytes())
            for p in (tmp_path / "aspects").rglob("*.md")
        )
        runner = CliRunner()

        dry = runner.invoke(cli, ["migrate", "-p", str(tmp_path), "--dry-run"])
        assert "element paths" not in dry.output
        run = runner.invoke(cli, ["migrate", "-p", str(tmp_path), "--yes"])
        assert "element paths" not in run.output

        after = sorted(
            (p.relative_to(tmp_path), p.read_bytes())
            for p in (tmp_path / "aspects").rglob("*.md")
        )
        assert after == before
        assert not (modules / "COM-172.md").exists()

        flagged = runner.invoke(
            cli, ["migrate", "-p", str(tmp_path), "--dry-run", "--relayout-elements"]
        )
        assert flagged.exit_code != 0


@verifies("COM-3156")
def test_migrate_runtime_and_logs_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fcntl
    import json
    import os

    from src.cli.commands_migrate import (
        RuntimeDirsMigrationRefusedError,
        migrate_runtime_dirs,
    )
    from src.mcp.control_contour import engine_process_file, supervisor_file

    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "loop-state"))

    # 1. Idle project: dry-run previews without moving, real run moves cleanly, second run skips.
    idle = tmp_path / "idle"
    (idle / "runtime" / "sub").mkdir(parents=True)
    (idle / "runtime" / "events.db").write_bytes(b"sqlite-bytes")
    (idle / "runtime" / "sub" / "state.json").write_text(
        '{"ok": true}', encoding="utf-8"
    )
    (idle / "logs").mkdir(parents=True)
    (idle / "logs" / "server.log").write_text("started\n", encoding="utf-8")
    # Stale PID record and unlocked lock file must NOT block migration.
    (idle / "runtime" / "mcp-http.json").write_text(
        json.dumps({"pid": 99999999, "port": 18080}), encoding="utf-8"
    )
    (idle / "runtime" / "stale.lock").write_text("", encoding="utf-8")

    preview = migrate_runtime_dirs(idle, dry_run=True)
    assert preview == {"runtime": "would_move", "logs": "would_move"}
    assert (idle / "runtime" / "events.db").is_file()
    assert not (idle / ".spec-editor" / "runtime").exists()

    moved = migrate_runtime_dirs(idle, dry_run=False)
    assert moved == {"runtime": "moved", "logs": "moved"}
    assert not (idle / "runtime").exists()
    assert not (idle / "logs").exists()
    assert (
        idle / ".spec-editor" / "runtime" / "events.db"
    ).read_bytes() == b"sqlite-bytes"
    assert (idle / ".spec-editor" / "runtime" / "sub" / "state.json").read_text(
        encoding="utf-8"
    ) == '{"ok": true}'
    assert (idle / ".spec-editor" / "logs" / "server.log").read_text(
        encoding="utf-8"
    ) == "started\n"

    # Idempotent second run.
    assert migrate_runtime_dirs(idle, dry_run=False) == {
        "runtime": "skipped",
        "logs": "skipped",
    }

    # 2. Active MCP HTTP server PID refuses migration and leaves files untouched.
    active_mcp = tmp_path / "active_mcp"
    (active_mcp / "runtime").mkdir(parents=True)
    (active_mcp / "logs").mkdir(parents=True)
    (active_mcp / "project.yaml").write_text("key: sample-active\n", encoding="utf-8")
    (active_mcp / "runtime" / "mcp-http.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 18081}), encoding="utf-8"
    )
    (active_mcp / "logs" / "mcp.log").write_text("live\n", encoding="utf-8")
    with pytest.raises(RuntimeDirsMigrationRefusedError) as exc_mcp:
        migrate_runtime_dirs(active_mcp)
    assert "active MCP HTTP server" in str(exc_mcp.value)
    assert "spec-editor agents stop" in str(exc_mcp.value)
    assert (active_mcp / "runtime" / "mcp-http.json").is_file()
    assert not (active_mcp / ".spec-editor" / "runtime").exists()

    # 3. Active engine process record refuses migration.
    active_engine = tmp_path / "active_engine"
    (active_engine / "runtime").mkdir(parents=True)
    eng_file = engine_process_file(active_engine)
    eng_file.parent.mkdir(parents=True, exist_ok=True)
    eng_file.write_text(
        json.dumps({"pid": os.getpid(), "project": str(active_engine.resolve())}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeDirsMigrationRefusedError) as exc_eng:
        migrate_runtime_dirs(active_engine)
    assert "active engine process" in str(exc_eng.value)
    assert (active_engine / "runtime").is_dir()

    # 4. Active supervisor record refuses migration.
    active_sup = tmp_path / "active_sup"
    (active_sup / "logs").mkdir(parents=True)
    sup_file = supervisor_file(active_sup)
    sup_file.parent.mkdir(parents=True, exist_ok=True)
    sup_file.write_text(
        json.dumps(
            {"pid": os.getpid(), "project": str(active_sup.resolve()), "port": 18082}
        ),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeDirsMigrationRefusedError) as exc_sup:
        migrate_runtime_dirs(active_sup)
    assert "active control contour supervisor" in str(exc_sup.value)
    assert (active_sup / "logs").is_dir()

    # 5. Active flock on a lock file refuses migration.
    locked = tmp_path / "locked"
    (locked / "runtime").mkdir(parents=True)
    lock_file = locked / "runtime" / "server.lock"
    lock_file.write_text("", encoding="utf-8")
    with lock_file.open("a+b") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(RuntimeDirsMigrationRefusedError) as exc_lock:
                migrate_runtime_dirs(locked)
            assert "active lock held" in str(exc_lock.value)
            assert (locked / "runtime").is_dir()
            assert not (locked / ".spec-editor" / "runtime").exists()
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    # 6. CLI `migrate` invokes migrate_runtime_dirs on an idle project and fails on active one.
    runner = CliRunner()
    cli_idle = tmp_path / "cli_idle"
    (cli_idle / "runtime").mkdir(parents=True)
    (cli_idle / "project.yaml").write_text("key: sample-idle\n", encoding="utf-8")
    (cli_idle / "runtime" / "data.bin").write_bytes(b"abc")
    (cli_idle / "logs").mkdir(parents=True)
    (cli_idle / "logs" / "app.log").write_text("ok\n", encoding="utf-8")

    res_dry = runner.invoke(cli, ["migrate", "-p", str(cli_idle), "--dry-run"])
    assert res_dry.exit_code == 0, res_dry.output
    assert "would_move" in res_dry.output
    assert (cli_idle / "runtime" / "data.bin").is_file()

    res_apply = runner.invoke(cli, ["migrate", "-p", str(cli_idle), "--yes"])
    assert res_apply.exit_code == 0, res_apply.output
    assert not (cli_idle / "runtime").exists()
    assert not (cli_idle / "logs").exists()
    assert (cli_idle / ".spec-editor" / "runtime" / "data.bin").read_bytes() == b"abc"
    assert (cli_idle / ".spec-editor" / "logs" / "app.log").read_text(
        encoding="utf-8"
    ) == "ok\n"

    res_refused = runner.invoke(cli, ["migrate", "-p", str(active_mcp), "--yes"])
    assert res_refused.exit_code != 0
    assert "active MCP HTTP server" in res_refused.output
    assert (active_mcp / "runtime" / "mcp-http.json").is_file()
