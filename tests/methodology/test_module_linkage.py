"""REQ-015: the gate that refuses a requirement bound to no module/component,
limited to what the methodology actually prescribes.

The rule itself, as a pure function: which element types the methodology
prescribes a module link for (a declared ``module``/``component`` parent
within the Modules aspect, or a relationship type marked ``required: true``
targeting the Modules aspect), what counts as a link to the Modules aspect
(including a module the same AnalysisDoc creates, whose id does not exist
yet), and the rejection -- one error per unbound requirement, naming it and
both ways out.
"""

import pytest

from src.config.methodology import load_methodology
from src.methodology.module_linkage import (
    RequirementLinkage,
    is_module_link,
    module_linkage_errors,
    requires_module_link,
)

_METHODOLOGY_YAML = """
name: test
version: "1.0"
aspects:
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
        parent: null
      - name: component
        title: Component
        parent: module
  - name: non_functional
    title: Non-Functional
    element_types:
      - name: requirement
        title: Requirement
    relationship_types:
      - name: applies_to
        title: Applies to
        source_aspects: [non_functional]
        target_aspects: [modules, user_interface]
  - name: user_scenarios
    title: Scenarios
    element_types:
      - name: goal
        title: Goal
    relationship_types:
      - name: owned_by
        title: Owned by module
        source_aspects: [user_scenarios]
        target_aspects: [modules]
        required: true
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
  - name: implementation
    title: Implementation
    element_types:
      - name: code_artifact
        title: Code Artifact
        parent: null
"""


def _methodology(tmp_path):
    path = tmp_path / "methodology.yaml"
    path.write_text(_METHODOLOGY_YAML, encoding="utf-8")
    return load_methodology(path)


class TestWhichChangesTheGateGoverns:
    def test_module_binding_is_governed_by_a_methodology_required_relationship(
        self, tmp_path
    ):
        """A relationship type the methodology marks ``required: true``
        towards the Modules aspect governs its source aspect."""
        methodology = _methodology(tmp_path)

        assert requires_module_link(methodology, "user_scenarios", "goal")

    def test_module_binding_is_not_governed_without_a_required_relationship(
        self, tmp_path
    ):
        """A relationship that merely targets the Modules aspect, but is not
        marked required, does not govern the aspect -- even though its
        requirement carries an estimate (SRC-BUG-175: applying this to every
        such aspect made the gate unexecutable)."""
        methodology = _methodology(tmp_path)

        assert not requires_module_link(methodology, "non_functional", "requirement")

    @pytest.mark.parametrize("aspect", ["sources", "implementation"])
    def test_the_sources_and_code_trace_aspects_do_not(self, aspect, tmp_path):
        """Neither carries a requirement, so the methodology declares no
        Modules link for either -- unlike the Modules aspect itself, whose
        own ``component`` -> ``module`` parent is a real prescription
        (COM-512's own parent, MOD-005)."""
        methodology = _methodology(tmp_path)

        assert not requires_module_link(methodology, aspect)


class TestWhatCountsAsAModuleLink:
    @pytest.mark.parametrize("target", ["MOD-001", "COM-042"])
    def test_an_existing_module_or_component_id_counts(self, target: str):
        assert is_module_link(target)

    def test_an_element_of_the_modules_aspect_counts_even_without_an_id(self):
        """The second way out: a module created by this same document -- it is
        only a requirement_changes entry so far, so its aspect is all there is
        to go on."""
        assert is_module_link("0", aspect="modules")

    @pytest.mark.parametrize("target", ["REQ-010", "SCR-001", "", None])
    def test_a_target_outside_the_modules_aspect_does_not(self, target: str | None):
        assert not is_module_link(target, aspect="non_functional")


class TestRejection:
    def test_a_requirement_with_no_link_is_rejected_by_name(self):
        errors = module_linkage_errors(
            [
                RequirementLinkage(
                    label="requirement_changes[1] ('Estimate')", modules=()
                )
            ]
        )

        assert len(errors) == 1
        assert "requirement_changes[1] ('Estimate')" in errors[0]
        # Both allowed actions are offered.
        assert "existing MOD-*/COM-*" in errors[0]
        assert "same AnalysisDoc" in errors[0]

    def test_every_unbound_requirement_is_named_and_bound_ones_are_not(self):
        errors = module_linkage_errors(
            [
                RequirementLinkage(label="REQ-001", modules=("MOD-001",)),
                RequirementLinkage(label="REQ-002", modules=()),
                RequirementLinkage(label="REQ-003", modules=()),
            ]
        )

        assert len(errors) == 2
        assert all("REQ-001" not in error for error in errors)
        assert errors[0].startswith("REQ-002")
        assert errors[1].startswith("REQ-003")

    def test_a_document_whose_requirements_are_all_bound_passes(self):
        assert (
            module_linkage_errors(
                [
                    RequirementLinkage(label="REQ-001", modules=("MOD-001",)),
                    RequirementLinkage(label="REQ-002", modules=("COM-002",)),
                ]
            )
            == []
        )

    def test_the_verdict_is_deterministic(self):
        linkage = [RequirementLinkage(label="REQ-001", modules=())]

        assert module_linkage_errors(linkage) == module_linkage_errors(linkage)
