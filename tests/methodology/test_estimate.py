"""ENT-006 and its fields: the mandatory ``estimate`` block of a RequirementChange.

Covers the declaration (the block is part of the methodology schema and is
persisted inside the requirement element, next to its acceptance criteria) and
the deterministic checks that run when a change is applied: a missing block, a
missing field, and the allowed values of each of the four fields
(FIE-023 size, FIE-024 modules, FIE-025 novelty, FIE-026 risk).
"""

import contextvars
from pathlib import Path

import pytest

from src.agents import tools
from src.agents.tools import write_element_tool
from src.config.methodology import Methodology, load_methodology
from src.methodology.estimate import (
    ACCEPTANCE_KEY,
    DONE_SECTION_KEYS,
    ESTIMATE_KEY,
    EstimateError,
    EstimateNovelty,
    EstimateRisk,
    EstimateSize,
    carries_estimate,
    declare_estimate,
    is_requirement_change,
    read_estimate,
    validate_estimate,
)
from src.methodology.module_linkage import module_links
from src.tracing import verifies
from tests.needs_plugin import plugin_or_skip

_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
  - name: data_entities
    title: Data
    element_types:
      - name: entity
        title: Entity
        attributes:
          - name: acceptance
            type: list
            title: Acceptance criteria
    relationship_types:
      - name: implemented_by
        title: Implemented by
        source_aspects: [data_entities]
        target_aspects: [modules]
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
"""


@pytest.fixture(autouse=True)
@verifies("COM-1424")
def _owner_caller(monkeypatch):
    """Writes need a caller identity (COM-1803); the project comes from the storage."""
    monkeypatch.setattr(
        tools, "_tool_caller", contextvars.ContextVar("caller", default="")
    )
    monkeypatch.setattr(
        tools, "_tool_project_path", contextvars.ContextVar("project", default="")
    )
    tools.set_tool_caller("owner")


def _block(**overrides) -> dict:
    block = {
        "size": "S",
        "novelty": "new",
        "modules": ["MOD-001"],
        "risk": "low",
    }
    block.update(overrides)
    return block


def _implemented_by(*module_ids: str) -> dict:
    """The requirement's links to the Modules aspect, as write_element takes them."""
    return {
        "implemented_by": [
            {"role": "implemented_by", "target": module_id} for module_id in module_ids
        ]
    }


def _make_project(tmp_path: Path) -> tuple[object, Methodology]:
    from src.storage.filesystem import FilesystemStorage

    methodology_path = tmp_path / "methodology.yaml"
    methodology_path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    return FilesystemStorage(tmp_path), load_methodology(methodology_path)


async def _make_module(storage, methodology: Methodology, module_id: str) -> None:
    """A module of the decomposition a requirement can be bound to."""
    result = await write_element_tool(
        storage,
        methodology,
        intent="create",
        aspect="modules",
        element_type="module",
        id=module_id,
        title=f"Module {module_id}",
    )
    assert result["status"] == "ok"


class TestEstimateBlockIsMandatory:
    """The block itself, on create and on edit alike (ENT-006)."""

    def test_missing_estimate_block_is_rejected_naming_the_block(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(None)
        assert exc.value.field == ESTIMATE_KEY
        assert "required" in str(exc.value)

    @pytest.mark.parametrize("absent", ["size", "novelty", "modules", "risk"])
    def test_each_missing_field_is_named_in_the_error(self, absent: str):
        block = _block()
        del block[absent]
        with pytest.raises(EstimateError) as exc:
            validate_estimate(block)
        assert exc.value.field == absent
        assert f"estimate.{absent}" in str(exc.value)

    def test_complete_block_is_accepted(self):
        estimate = validate_estimate(_block())
        assert estimate.size is EstimateSize.S
        assert estimate.novelty is EstimateNovelty.NEW
        assert estimate.modules == ("MOD-001",)
        assert estimate.risk is EstimateRisk.LOW

    def test_unknown_field_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(hours=8))
        assert exc.value.field == ESTIMATE_KEY

    def test_validation_is_deterministic(self):
        first = validate_estimate(_block())
        second = validate_estimate(_block())
        assert first == second


class TestEstimateSize:
    """FIE-023 — only S or M, consistent with the number of criteria."""

    def test_size_l_is_rejected_asking_for_a_split(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(size="L"))
        assert exc.value.field == "size"
        assert "split" in str(exc.value)

    def test_size_m_with_two_criteria_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(size="M"), criteria_count=2)
        assert exc.value.field == "size"
        assert "2" in str(exc.value)

    def test_size_s_with_two_criteria_is_accepted(self):
        assert (
            validate_estimate(_block(size="S"), criteria_count=2).size is EstimateSize.S
        )

    def test_size_m_with_three_criteria_is_accepted(self):
        assert (
            validate_estimate(_block(size="M"), criteria_count=3).size is EstimateSize.M
        )

    def test_unknown_size_value_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(size="XL"))
        assert exc.value.field == "size"


class TestEstimateModules:
    """FIE-024 — a non-empty list equal to the links to the Modules aspect."""

    def test_empty_modules_list_is_accepted(self):
        # owner decision 2026-09-29 (SRC-BUG-175): module links may be absent.
        assert validate_estimate(_block(modules=[])) is not None

    def test_non_module_id_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(modules=["ENT-001"]))
        assert exc.value.field == "modules"

    def test_unknown_module_id_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(modules=["MOD-404"]), known_module_ids={"MOD-001"})
        assert exc.value.field == "modules"

    def test_modules_differing_from_the_links_are_accepted(self):
        # owner decision 2026-09-29 (SRC-BUG-175): the declaration need not
        # equal the requirement's links -- links may be absent or wider, and
        # are not checked at all (COM-512).
        estimate = validate_estimate(_block(modules=["MOD-001"]))
        assert estimate.modules == ("MOD-001",)

    def test_modules_equal_to_the_links_are_accepted(self):
        estimate = validate_estimate(
            _block(modules=["MOD-001", "COM-002"]),
            known_module_ids={"MOD-001", "COM-002"},
        )
        assert estimate.modules == ("MOD-001", "COM-002")


class TestEstimateNovelty:
    """FIE-025 — edit or new, matching what the change does."""

    def test_unknown_novelty_value_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(novelty="rewrite"))
        assert exc.value.field == "novelty"

    def test_novelty_edit_on_a_create_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(novelty="edit"), is_edit=False)
        assert exc.value.field == "novelty"

    def test_novelty_new_on_an_edit_is_rejected(self):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(novelty="new"), is_edit=True)
        assert exc.value.field == "novelty"

    def test_consistent_novelty_is_accepted(self):
        assert (
            validate_estimate(_block(novelty="edit"), is_edit=True).novelty
            is EstimateNovelty.EDIT
        )


class TestEstimateRisk:
    """FIE-026 — low or high."""

    @pytest.mark.parametrize("value", ["medium", "", "critical"])
    def test_risk_outside_low_high_is_rejected(self, value: str):
        with pytest.raises(EstimateError) as exc:
            validate_estimate(_block(risk=value))
        assert exc.value.field == "risk"

    @pytest.mark.parametrize("value", ["low", "high"])
    def test_risk_low_and_high_are_accepted_and_round_trip(self, value: str):
        estimate = validate_estimate(_block(risk=value))
        assert estimate.risk.value == value
        assert estimate.as_frontmatter()["risk"] == value


class TestEstimateLivesInTheElement:
    """The block is stored in the requirement, next to its criteria (ENT-006)."""

    def test_done_section_holds_acceptance_and_estimate(self):
        assert DONE_SECTION_KEYS == (ACCEPTANCE_KEY, ESTIMATE_KEY)

    def test_estimate_is_read_back_from_the_element_attributes(self):
        attributes = {
            ACCEPTANCE_KEY: [{"id": "AC-1"}],
            ESTIMATE_KEY: _block(),
        }
        assert read_estimate(attributes) == validate_estimate(_block())

    def test_element_without_an_estimate_reads_back_as_none(self):
        assert read_estimate({ACCEPTANCE_KEY: []}) is None

    def test_requirement_aspects_carry_an_estimate_and_others_do_not(self):
        assert carries_estimate("data_entities")
        assert not carries_estimate("sources")
        assert not carries_estimate("implementation")
        assert not carries_estimate("modules")

    def test_only_a_requirement_traced_to_a_source_is_a_requirement_change(self):
        assert is_requirement_change("data_entities", ["SRC-042"])
        assert not is_requirement_change("data_entities", ["ENT-001"])
        assert not is_requirement_change("data_entities", [])
        assert not is_requirement_change("modules", ["SRC-042"])

    def test_methodology_declares_the_estimate_attribute(self, tmp_path: Path):
        _, methodology = _make_project(tmp_path)
        declare_estimate(methodology)  # idempotent: load_methodology already did
        declared = {
            aspect.name: {
                et.name: [attr.name for attr in et.attributes]
                for et in aspect.element_types
            }
            for aspect in methodology.aspects
        }
        assert declared["data_entities"]["entity"].count(ESTIMATE_KEY) == 1
        assert ESTIMATE_KEY not in declared["modules"]["module"]


class TestModuleLinks:
    """FIE-024 — what «the requirement's links to the Modules aspect» means."""

    def test_implemented_by_and_uses_and_a_module_parent_are_links(self):
        assert module_links(
            {
                "implemented_by": [{"role": "implemented_by", "target": "MOD-001"}],
                "uses": [{"role": "uses", "target": "COM-002"}],
            },
            parent="MOD-003",
        ) == ("MOD-001", "COM-002", "MOD-003")

    def test_applies_to_and_a_bare_parent_are_links(self):
        """COM-512: an ``applies_to`` relationship counts equally with any
        other role, and the parent alone — with no relationships at all —
        is also a countable link."""
        assert module_links(
            {"applies_to": [{"role": "applies_to", "target": "MOD-005"}]},
            parent=None,
        ) == ("MOD-005",)
        assert module_links(None, parent="COM-006") == ("COM-006",)

    def test_any_role_to_a_module_counts_but_a_non_module_parent_does_not(self):
        # operator hotfix 2026-09-29 (SRC-BUG-175): requirement aspects have no
        # implemented_by/uses link in the methodology, so every declared
        # relationship to a MOD-*/COM-* element counts (as REQ-015 does); a
        # parent inside the requirement's own aspect still does not.
        assert module_links(
            {"derived_from": [{"role": "derived_from", "target": "MOD-001"}]},
            parent="SEC-001",
        ) == ("MOD-001",)
        assert (
            module_links(
                {"relates_to": [{"role": "relates_to", "target": "SRC-001"}]},
                parent="SEC-001",
            )
            == ()
        )

    def test_a_module_named_twice_is_listed_once(self):
        assert module_links(
            {
                "implemented_by": [{"role": "implemented_by", "target": "MOD-001"}],
                "uses": [{"role": "uses", "target": "MOD-001"}],
            },
            parent="MOD-001",
        ) == ("MOD-001",)

    def test_links_of_an_element_without_any_are_empty(self):
        assert module_links(None, parent=None) == ()


class TestApplyRequirementChange:
    """The check runs when the change is applied, not after the fact."""

    async def test_create_without_an_estimate_is_rejected(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-100",
            title="Order",
            derived_from=["SRC-001"],
        )
        assert result["status"] == "error"
        assert result["field"] == ESTIMATE_KEY
        assert not storage.exists("ENT-100")

    async def test_create_with_a_complete_estimate_is_applied_and_stored(
        self, tmp_path: Path
    ):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-101",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block()},
        )
        assert result["status"] == "ok"
        stored = storage.read_element("ENT-101")
        assert read_estimate(stored.attributes) == validate_estimate(_block())

    async def test_create_with_three_criteria_in_the_same_document_allows_size_m(
        self, tmp_path: Path
    ):
        """COM-513: a brand new requirement has no stored criteria yet — the
        ones the same AnalysisDoc gives it are what size=M is judged against,
        not an empty, always-S count."""
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        criteria = [{"id": f"AC-{n}"} for n in (1, 2, 3)]
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-102",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block(size="M"), ACCEPTANCE_KEY: criteria},
        )
        assert result["status"] == "ok", result
        stored = storage.read_element("ENT-102")
        assert read_estimate(stored.attributes).size is EstimateSize.M

    async def test_edit_must_carry_an_estimate_too(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-102",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block()},
        )
        result = await write_element_tool(
            storage,
            methodology,
            intent="update",
            id="ENT-102",
            title="Order line",
            attributes={ACCEPTANCE_KEY: [{"id": "AC-1"}]},
        )
        assert result["status"] == "error"
        assert result["field"] == ESTIMATE_KEY

    async def test_edit_reports_the_missing_field_by_name(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-103",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block()},
        )
        incomplete = _block(novelty="edit")
        del incomplete["modules"]
        result = await write_element_tool(
            storage,
            methodology,
            intent="update",
            id="ENT-103",
            title="Order line",
            attributes={ESTIMATE_KEY: incomplete},
        )
        assert result["status"] == "error"
        assert result["field"] == "modules"
        assert "estimate.modules" in result["message"]

    async def test_edit_restating_only_the_estimate_keeps_the_stored_criteria(
        self, tmp_path: Path
    ):
        """An edit that restates the estimate alone is stored merged over the
        element's attributes, so its size is judged on the criteria the
        requirement already carries -- not on none."""
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        criteria = [{"id": f"AC-{n}"} for n in (1, 2, 3)]
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-104",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block(), ACCEPTANCE_KEY: criteria},
        )
        result = await write_element_tool(
            storage,
            methodology,
            intent="update",
            id="ENT-104",
            title="Order line",
            attributes={ESTIMATE_KEY: _block(size="M", novelty="edit")},
        )
        assert result["status"] == "ok", result
        stored = storage.read_element("ENT-104")
        assert read_estimate(stored.attributes).size is EstimateSize.M
        assert stored.attributes[ACCEPTANCE_KEY] == criteria


class TestDeprecationOnlyChange:
    """COM-514 — deprecating a requirement, and nothing else, needs no estimate."""

    async def test_deprecating_applies_without_an_estimate(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-120",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block()},
        )
        from src.journal.context import run_context

        with run_context(agent="human:test"):
            result = await write_element_tool(
                storage,
                methodology,
                intent="update",
                id="ENT-120",
                status="deprecated",
            )
        assert result["status"] == "ok", result

    async def test_deprecating_while_editing_content_still_needs_an_estimate(
        self, tmp_path: Path
    ):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-121",
            title="Order",
            content="original",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001"),
            attributes={ESTIMATE_KEY: _block()},
        )
        result = await write_element_tool(
            storage,
            methodology,
            intent="update",
            id="ENT-121",
            status="deprecated",
            content="revised",
        )
        assert result["status"] == "error"


@verifies("REQ-015")
class TestApplyChecksTheModules:
    """FIE-024 at apply time: the ids exist; no reconciliation with the links."""

    async def test_module_that_does_not_exist_is_rejected(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-110",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-404"),
            attributes={ESTIMATE_KEY: _block(modules=["MOD-404"])},
        )
        assert result["status"] == "error"
        assert result["field"] == "modules"
        assert "do not exist" in result["message"]
        assert not storage.exists("ENT-110")

    async def test_requirement_bound_to_no_module_is_accepted(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-111",
            title="Order",
            derived_from=["SRC-001"],
            attributes={ESTIMATE_KEY: _block(modules=["MOD-001"])},
        )
        # owner decision 2026-09-29 (SRC-BUG-175): a requirement with no module
        # link may still declare the module it will touch; the write succeeds.
        assert result["status"] != "error", result
        assert storage.exists("ENT-111")

    async def test_module_omitted_from_the_estimate_is_accepted(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await _make_module(storage, methodology, "COM-002")
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-112",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001", "COM-002"),
            attributes={ESTIMATE_KEY: _block(modules=["MOD-001"])},
        )
        # owner decision 2026-09-29 (SRC-BUG-175): the declaration may be
        # narrower than the links; the write succeeds.
        assert result["status"] != "error", result
        assert storage.exists("ENT-112")

    async def test_estimate_equal_to_the_links_is_applied(self, tmp_path: Path):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-001")
        await _make_module(storage, methodology, "COM-002")
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-113",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-001", "COM-002"),
            attributes={ESTIMATE_KEY: _block(modules=["COM-002", "MOD-001"])},
        )
        assert result["status"] == "ok"
        stored = storage.read_element("ENT-113")
        assert set(read_estimate(stored.attributes).modules) == {"MOD-001", "COM-002"}

    async def test_module_created_in_the_same_document_can_be_referenced(
        self, tmp_path: Path
    ):
        storage, methodology = _make_project(tmp_path)
        await _make_module(storage, methodology, "MOD-009")
        result = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-114",
            title="Order",
            derived_from=["SRC-001"],
            relationships=_implemented_by("MOD-009"),
            attributes={ESTIMATE_KEY: _block(modules=["MOD-009"])},
        )
        assert result["status"] == "ok"

    @verifies("REQ-015")
    async def test_estimate_modules_unknown_or_new_module(self, tmp_path: Path):
        """REQ-015 AC-5 / COM-512 AC-3: applying an AnalysisDoc that creates a
        module in the same document accepts that new module in
        ``estimate.modules``, whereas an identifier that exists neither in the
        project nor in the document is rejected naming both the requirement and
        the unknown module identifier.
        """
        apply_analysis = plugin_or_skip("analysis.apply", "apply_analysis")
        AnalysisDoc = plugin_or_skip("analysis.skill", "AnalysisDoc")

        storage, methodology = _make_project(tmp_path)
        (tmp_path / "tests").mkdir(exist_ok=True)
        (tmp_path / "tests" / "test_order.py").write_text(
            "def test_order():\n    assert True\n", encoding="utf-8"
        )
        await _make_module(storage, methodology, "MOD-009")
        seed = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-114",
            title="Customer",
            derived_from=["SRC-000"],
            relationships=_implemented_by("MOD-009"),
            attributes={ESTIMATE_KEY: _block(modules=["MOD-009"])},
        )
        assert seed["status"] == "ok"
        for src_id in ("SRC-001", "SRC-002", "SRC-003"):
            src_res = await write_element_tool(
                storage,
                methodology,
                intent="create",
                aspect="sources",
                element_type="source",
                id=src_id,
                title=f"Source {src_id}",
                content="Order management and invoice entities.",
            )
            assert src_res["status"] == "ok"

        assert not storage.exists("MOD-010")
        assert not storage.exists("ENT-115")

        def _analysis_doc(*changes: dict) -> object:
            return AnalysisDoc.model_validate(
                {
                    "cause": "Order entities and owning module need specification.",
                    "approach": "Add or update the module and entity requirements.",
                    "code_change_required": True,
                    "work_item": "requirements",
                    "requirement_changes": list(changes),
                    "operation_addresses": {
                        str(i): [f"{ch.get('id') or '@' + str(i)}.manage_orders"]
                        for i, ch in enumerate(changes)
                    },
                    "acceptance": [
                        {
                            "kind": "deterministic",
                            "command": "pytest -q tests/test_order.py -k test_order",
                            "expected": f"{ch.get('id') or '@' + str(i)}.manage_orders passes.",
                            "for": str(i),
                        }
                        for i, ch in enumerate(changes)
                    ],
                    "violates": [],
                    "confidence": 0.9,
                    "source_coverage": [],
                }
            )

        # 1. Module created in the SAME AnalysisDoc (index "0" -> issued MOD-010) is accepted.
        same_doc = _analysis_doc(
            {
                "id": None,
                "aspect": "modules",
                "element_type": "module",
                "title": "Order management",
                "content": "Operation manage_orders persists and queries orders.",
                "parent": None,
                "reason": "Create module for order management.",
                "relationships": [],
                "estimate": None,
            },
            {
                "id": None,
                "aspect": "data_entities",
                "element_type": "entity",
                "title": "Order",
                "content": "Operation manage_orders validates and stores Order entities.",
                "parent": None,
                "reason": "Define Order entity bound to the new module.",
                "relationships": [
                    {
                        "type": "implemented_by",
                        "target": "0",
                        "role": "implemented_by",
                    }
                ],
                "estimate": _block(novelty="new", modules=["0"]),
            },
        )
        applied = await apply_analysis(
            storage, tmp_path, "SRC-001", same_doc, analyst="analyst"
        )
        assert applied.requirement_ids == ["MOD-010", "ENT-115"]
        assert storage.exists("MOD-010")
        assert storage.exists("ENT-115")
        stored_ent115 = storage.read_element("ENT-115")
        assert read_estimate(stored_ent115.attributes).modules == ("MOD-010",)
        assert [
            r.target
            for r in (stored_ent115.relationships or {}).get("implemented_by", [])
        ] == ["MOD-010"]

        # 2. Creating a new requirement referencing unknown MOD-999 (neither in project nor in doc)
        #    is rejected before writing, naming both the requirement and MOD-999.
        unknown_create_doc = _analysis_doc(
            {
                "id": None,
                "aspect": "data_entities",
                "element_type": "entity",
                "title": "Order invoice",
                "content": "Operation manage_orders records invoice totals.",
                "parent": None,
                "reason": "Define invoice entity.",
                "relationships": [],
                "estimate": _block(novelty="new", modules=["MOD-999"]),
            }
        )
        with pytest.raises(ValueError) as exc_create:
            await apply_analysis(
                storage, tmp_path, "SRC-002", unknown_create_doc, analyst="analyst"
            )
        create_err = str(exc_create.value)
        assert "Order invoice" in create_err
        assert "MOD-999" in create_err
        assert not storage.exists("ENT-116")

        # 3. Editing existing requirement ENT-116 with unknown MOD-999 is also rejected whole,
        #    naming both ENT-116 and MOD-999 and leaving ENT-116 unchanged.
        created_116 = await write_element_tool(
            storage,
            methodology,
            intent="create",
            aspect="data_entities",
            element_type="entity",
            id="ENT-116",
            title="Order invoice",
            content="Initial invoice definition.",
            derived_from=["SRC-002"],
            relationships=_implemented_by("MOD-010"),
            attributes={ESTIMATE_KEY: _block(modules=["MOD-010"])},
        )
        assert created_116["status"] == "ok"

        unknown_edit_doc = _analysis_doc(
            {
                "id": "ENT-116",
                "aspect": "data_entities",
                "element_type": "entity",
                "title": "Order invoice",
                "content": "Updated invoice definition referencing unknown module.",
                "parent": None,
                "reason": "Update ENT-116.",
                "relationships": [],
                "estimate": _block(novelty="edit", modules=["MOD-999"]),
            }
        )
        with pytest.raises(ValueError) as exc_edit:
            await apply_analysis(
                storage,
                tmp_path,
                "SRC-003",
                unknown_edit_doc,
                analyst="analyst",
                effects_confirmed=True,
            )
        edit_err = str(exc_edit.value)
        assert "ENT-116" in edit_err
        assert "MOD-999" in edit_err
        assert storage.read_element("ENT-116").content == "Initial invoice definition."
        assert read_estimate(storage.read_element("ENT-116").attributes).modules == (
            "MOD-010",
        )
