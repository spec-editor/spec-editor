"""MethodologyEngine — central entry point for methodology operations.

CA-005: Provides methodology loading, validation of specification elements
against methodology rules, and connectivity metrics computation.
"""

from pathlib import Path

from src.config.methodology import (
    AspectDef,
    AttributeDef,
    Methodology,
    RequirementFormRules,
    RoleDef,
    get_aspect,
    get_element_type,
    get_hierarchy,
    get_leaf_types,
    get_relationship_type,
    load_methodology,
)
from src.mcp.metrics import MetricsReport, compute_metrics
from src.mcp.validator import ValidationReport
from src.mcp.validator import validate as run_validate
from src.storage.adapter import StorageAdapter
from src.tracing import implements


def resolve_project_path(candidate: Path) -> Path | None:
    """Resolve a spec-editor project path.

    Checks for methodology.yaml in the given directory, and if not found,
    tries a ``spec-editor`` subdirectory (common when spec-editor files
    live in a subfolder of the main project).

    If methodology.yaml exists in both the root and the subfolder, prefers
    the one that has actual data (an ``aspects/`` directory with content).

    Returns the resolved Path if a project is found, None otherwise.
    """
    root_method = (candidate / "methodology.yaml").is_file()
    root_has_data = (candidate / "aspects").is_dir() and any(
        (candidate / "aspects").iterdir()
    )
    root_has_local = (candidate / "local.yaml").is_file()

    sub = candidate / "spec-editor"
    sub_method = (sub / "methodology.yaml").is_file()
    sub_has_data = (sub / "aspects").is_dir() and any((sub / "aspects").iterdir())
    sub_has_local = (sub / "local.yaml").is_file()

    # If root has methodology but NO data and NO local.yaml, and subfolder has methodology,
    # the project is clearly in the subfolder (root methodology is just a stub)
    if sub_method and not root_has_data and not root_has_local:
        return sub

    # Prefer subfolder if root has methodology but no data, and subfolder has both
    if sub_method and sub_has_data and (not root_has_data or not root_method):
        return sub

    # Prefer root if it has methodology (with data) or has local.yaml
    if root_method and (root_has_data or root_has_local):
        return candidate

    # Subfolder with methodology — valid project
    if sub_method:
        return sub

    # Root with methodology.yaml but no data yet (fresh `spec-editor init`) — valid project
    if root_method:
        return candidate

    return None


def find_project_root(start: Path) -> Path | None:
    """Walk upward from ``start`` to find the enclosing spec-editor project root."""
    resolved_start = start.resolve()
    for candidate in (resolved_start, *resolved_start.parents):
        resolved = resolve_project_path(candidate)
        if resolved is not None:
            return resolved
        if (candidate / "local.yaml").is_file() or (
            candidate / "project.yaml"
        ).is_file():
            return candidate
    return None


@implements("CA-005")
class MethodologyEngine:
    """Central entry point for methodology operations.

    Wraps a Methodology instance and provides:
    - Validation of specification elements against methodology rules
    - Connectivity metrics computation
    - Aspect and element type queries
    - Methodology introspection


    """

    def __init__(self, methodology: Methodology) -> None:
        self._methodology = methodology

    @classmethod
    def from_path(cls, path: Path) -> "MethodologyEngine":
        """Load methodology from a YAML file path and wrap it."""
        methodology = load_methodology(path)
        return cls(methodology)

    @classmethod
    def from_project(cls, project_path: Path) -> "MethodologyEngine":
        """Load methodology from a project directory (methodology.yaml)."""
        method_path = project_path / "methodology.yaml"
        return cls.from_path(method_path)

    # ── Methodology introspection ──

    @property
    def methodology(self) -> Methodology:
        return self._methodology

    @property
    def name(self) -> str:
        return self._methodology.name

    @property
    def version(self) -> str:
        return self._methodology.version

    @property
    def description(self) -> str:
        return self._methodology.description

    @property
    def aspects(self) -> list[AspectDef]:
        return list(self._methodology.aspects)

    @property
    def skills(self) -> list[str]:
        return list(self._methodology.skills)

    @property
    def roles(self) -> list[RoleDef]:
        # Proxies Methodology.roles — without this, callers that hold a
        # MethodologyEngine (e.g. the MCP server's ``get_methodology``
        # handler, wired in src/agents/tools.py:build_read_only_handlers)
        # see ``getattr(engine, "roles", None)`` fall through to None and
        # silently report zero roles, even though the wrapped Methodology
        # (and any code that loads it directly, like registry_get) has them.
        return list(self._methodology.roles)

    @property
    @implements("COM-287")
    def requirement_form(self) -> RequirementFormRules | None:
        """Proxies Methodology.requirement_form — like ``roles`` above: the
        requirement-form checks of ``run_validate`` read their thresholds and
        defect levels off whatever object they are handed, and the MCP server
        hands them this engine. Without the proxy those checks would silently
        not run for every caller that holds an engine.


        """
        return self._methodology.requirement_form

    @property
    @implements("COM-537")
    def common_attributes(self) -> list[AttributeDef]:
        """Proxies Methodology.common_attributes — like ``roles`` above:
        ``check_kernel`` (COM-537) reads this off whatever object it is
        handed, and ``validate`` (src/mcp/validator.py) hands it this engine.


        """
        return list(self._methodology.common_attributes)

    def get_aspect(self, name: str) -> AspectDef | None:
        """Find an aspect by name."""
        return get_aspect(self._methodology, name)

    def list_aspect_names(self) -> list[str]:
        """Return names of all defined aspects."""
        return [a.name for a in self._methodology.aspects]

    def get_element_type(self, aspect_name: str, type_name: str):
        """Find an element type in the specified aspect."""
        return get_element_type(self._methodology, aspect_name, type_name)

    def get_relationship_type(self, name: str):
        """Find a relationship type by name (search across all aspects)."""
        return get_relationship_type(self._methodology, name)

    def get_hierarchy(self, aspect_name: str) -> dict[str, str | None]:
        """Return parent-child hierarchy for an aspect."""
        return get_hierarchy(self._methodology, aspect_name)

    def get_leaf_types(self, aspect_name: str) -> set[str]:
        """Element types in an aspect that nothing else is a child of.

        See :func:`src.config.methodology.get_leaf_types` — this is the
        methodology's answer to "what counts as a requirement leaf", which
        tracing and coverage both need and neither should re-derive.
        """
        return get_leaf_types(self._methodology, aspect_name)

    def is_leaf_type(self, aspect_name: str, type_name: str) -> bool:
        """True when ``type_name`` is a leaf type of ``aspect_name``."""
        return type_name in get_leaf_types(self._methodology, aspect_name)

    def format(self) -> str:
        """Return formatted methodology text for agent prompts."""
        from src.config.methodology import format_methodology

        return format_methodology(self._methodology)

    # ── Validation ──

    @implements("COM-2397", "REQ-274", "COM-2425", "COM-2553")
    def settle_element_status(
        self,
        element,
        *,
        criteria_passed: bool,
        promotion=None,
        observation=None,
        project_path=None,
        elements=None,
    ):
        """Passing criteria is tested; only post-promotion live evidence confirms."""
        from src.config.methodology import (
            MILESTONE_ELEMENT_TYPE,
            evaluate_milestone_gate,
        )
        from src.journal import now_ts
        from src.storage.models import ElementStatus
        from src.tracing import check_observable, derive_live_evidence

        if element.element_type == MILESTONE_ELEMENT_TYPE and elements is not None:
            gate = evaluate_milestone_gate(
                element, elements, own_checks_passed=criteria_passed
            )
            if gate.passed:
                element.status = ElementStatus.CONFIRMED
            return element.status

        if not criteria_passed or element.status in {
            ElementStatus.DRAFT,
            ElementStatus.DEPRECATED,
        }:
            return element.status
        observable = check_observable(element, project_path=project_path)
        if observable["verdict"] == "unobservable":
            # Operator change 2026-11-20 (release blocker): «unobservable» is a finding, not a failed
            # verify. A project without spec-editor markers has no decorated operations at all, so a
            # raise here kept every element of every user project out of «tested». The element is
            # tested on passing criteria and stays unconfirmed (derive_live_evidence says unobservable).
            from src.tracing import emit_op_event

            emit_op_event(
                "element/unobservable",
                "warning",
                f"{element.id}: unobservable: {observable['reason']}",
                {"element_id": element.id, "reason": observable["reason"]},
                project_path=project_path,
                element_id=element.id,
                operation="element/unobservable",
                outcome="empty",
                duration_ms=0.0,
            )
        if element.status not in {ElementStatus.TESTED, ElementStatus.CONFIRMED}:
            element.attributes["tested_at"] = now_ts()
            element.status = ElementStatus.TESTED
        evidence = derive_live_evidence(
            element,
            promotion,
            [observation] if observation is not None else None,
            project_path=project_path,
        )
        if evidence["verdict"] == "confirmed":
            element.status = ElementStatus.CONFIRMED
        return element.status

    def validate(self, storage: StorageAdapter, fix: bool = True) -> ValidationReport:
        """Validate specification elements against methodology rules.

        Args:
            storage: Storage to read elements from.
            fix: If True, auto-fix broken references.

        Returns:
            ValidationReport with errors, warnings, and fix count.
        """
        return run_validate(storage, self._methodology, fix=fix)

    def evaluate_milestone_gate(
        self,
        milestone,
        elements,
        *,
        own_checks_passed=None,
    ):
        """Evaluate a milestone element's acceptance gate against the model."""
        from src.config.methodology import evaluate_milestone_gate

        return evaluate_milestone_gate(
            milestone, elements, own_checks_passed=own_checks_passed
        )

    # ── Metrics ──

    def compute_metrics(self, storage: StorageAdapter) -> MetricsReport:
        """Compute connectivity metrics for the specification.

        Args:
            storage: Storage to read elements from.

        Returns:
            MetricsReport with counts, connectivity, orphans, coverage.
        """
        return compute_metrics(storage)
