"""Extension-point protocols and their empty implementations."""

from __future__ import annotations

from typing import Any, Generic, Protocol, runtime_checkable

from src.tracing import implements, implements_module

implements_module("COM-637", "COM-638", "COM-639")


def protocol_methods(protocol: type) -> frozenset[str]:
    """The public methods a point's protocol declares."""
    return frozenset(
        name
        for cls in protocol.__mro__
        if cls not in (object, Protocol, Generic)
        for name, value in vars(cls).items()
        if not name.startswith("_") and callable(value)
    )


@implements("COM-637")
class NullExtension:
    """Empty implementation of one point's protocol.

    Every method the protocol declares does nothing and returns ``None``; a
    method it does not declare is an ``AttributeError``, so the core can only
    call what the narrow interface names.


    """

    def __init__(self, protocol: type) -> None:
        self._protocol = protocol
        self._methods = protocol_methods(protocol)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_") or name not in self._methods:
            raise AttributeError(
                f"{self._protocol.__name__} declares no method {name!r}"
            )
        return lambda *args, **kwargs: None


@runtime_checkable
@implements("COM-637")
class DeliveryPoint(Protocol):
    """What the core asks of the delivery pipeline (``None`` when nothing is registered)."""

    def record_source_provenance(self, *args: Any, **kwargs: Any) -> bool: ...

    def duty_snapshot(self, project_path: Any) -> dict[str, Any] | None: ...

    def duty_subject_state(
        self, project_path: Any, cls: str, subject: str
    ) -> dict[str, Any]: ...

    def execute_duty_remedy(self, project_path: Any, cls: str, subject: str) -> Any: ...

    def rework_brief_prefix(self) -> str: ...

    def record_skill_pinned(self, **fields: Any) -> None: ...

    def find_wbs_nfr_violations(self, tasks: Any, constraints: Any) -> list[Any]: ...

    def is_validation_question(self, options: Any) -> bool: ...

    def validation_accept_option(self) -> str: ...

    def dispatch_validation_answer(
        self,
        ql: Any,
        question_id: str,
        answer: str,
        *,
        actor: str,
        project_path: Any,
        correction: str = "",
    ) -> Any: ...

    def requeue_question_source(self, project_path: Any, *, question: Any) -> None: ...

    def apply_gate_answer(
        self, project_path: Any, *, question: Any, actor: str
    ) -> None: ...

    def criterion_ids(self, acceptance: Any) -> list[str]: ...

    def backfill_trigger(self, event: dict[str, Any]) -> dict[str, Any] | None: ...

    def migrate_plan_tasks(
        self, project_path: Any, *, dry_run: bool = False
    ) -> dict[str, Any]: ...

    def migrate_violates_links(
        self, project_path: Any, *, dry_run: bool = False
    ) -> dict[str, Any]: ...

    def role_queue_view(
        self, entries: list[dict[str, Any]], cards: list[tuple[str, str]]
    ) -> list[dict[str, Any]]: ...

    def delivery_role(self, event: dict[str, Any]) -> str | None: ...

    def delivery_stage(self, event: dict[str, Any]) -> str | None: ...

    def is_plan_task_id(self, task_id: Any, plan: dict[str, Any] | None) -> bool: ...

    def publish_running_revision(self, *args: Any, **kwargs: Any) -> Any: ...

    def blue_launch_env(self, *args: Any, **kwargs: Any) -> Any: ...

    def restart_refusal_fields(self) -> dict[str, Any]: ...

    def first_engine_sweep(self, project_path: Any) -> Any:
        """One engine sweep, the last warm-up step (COM-2618)."""
        ...

    def analysis_queued_sources(self, project_path: Any) -> Any: ...

    def role_queue_entries(self, project_path: Any, roles: list[str]) -> Any: ...

    def legacy_elements(self, storage: Any) -> Any: ...

    def runner_snapshot_status(
        self, attrs: dict[str, Any]
    ) -> dict[str, Any] | None: ...

    def parked_elements(self, project_path: Any, storage: Any) -> Any: ...

    def queue_acceptance_refines(
        self, report: Any, storage: Any, project_path: Any
    ) -> Any: ...

    def coverage_divergence(
        self, storage: Any, project_path: Any, aspect: Any
    ) -> dict[str, Any]: ...

    def code_bindings_index(self, project_path: Any) -> Any: ...

    def element_bindings(
        self,
        element_id: str,
        index: Any,
        known: set[str],
        last_change: Any,
        children: list[str] | None = None,
        roots: Any = None,
    ) -> dict[str, Any]: ...

    def held_run_files(self, project_path: Any) -> dict[str, list[str]] | None:
        """Each file a coder run in flight holds, with its runs (COM-2554)."""
        ...


@runtime_checkable
@implements("COM-637")
class OpsPoint(Protocol):
    """The Ops journal's action record (nothing is recorded when nothing is registered)."""

    def record_event(self, project_root: str, event: dict[str, Any]) -> None: ...


@runtime_checkable
class DelegationPoint(Protocol):
    def select_assignee(
        self, project_root: str, task: dict[str, Any]
    ) -> dict[str, Any]: ...

    def skills_memory_lookup(self, project_root: str, role: str) -> list[Any]: ...

    def route_model(self, project_root: str, role: str, **options: Any) -> Any: ...

    def delivery_lookup(self, project_root: str, task_id: str) -> dict[str, Any]: ...


@runtime_checkable
class AttributionPoint(Protocol):
    def attribute(
        self, project_root: str, attempt: dict[str, Any]
    ) -> dict[str, Any]: ...


@runtime_checkable
@implements("COM-638")
class SkillsMemoryPoint(Protocol):
    """Skills memory as delegation sees it (``None`` = no skills, no hints)."""

    def recall(self, project_root: str, role: str) -> list[dict[str, Any]]: ...

    def shipped_skills(self, project_path: Any) -> tuple[Any, ...]: ...

    def project_skills(self, project_path: Any) -> tuple[Any, ...]: ...

    def quarantined_skills(self, project_path: Any) -> dict[str, Any]:
        """``{name: lock entry}`` of external skills held in quarantine."""
        ...

    def load_skill_catalog(self, directories: Any, names: Any) -> dict[str, Any]: ...


@runtime_checkable
class StatsPriorsPoint(Protocol):
    def priors(self, project_root: str, key: str) -> dict[str, Any]: ...


@runtime_checkable
class ProviderSelectionPoint(Protocol):
    """Choosing the provider and the account of one call (COM-639).

    The plugin fills it with its account pool, attempt routing and cost
    policy. ``None`` from :meth:`decide` or :meth:`launch_account` is the
    core default: the one configured provider and its one account, with no
    rotation and no cost accounting (:mod:`src.providers.factory`).
    """

    def decide(self, project_path: Any, role: str, **options: Any) -> Any:
        """The :class:`~src.providers.factory.ProviderDecision` of one call."""
        ...

    def launch_account(
        self, project_path: Any, role: str, *, model: str, pool: Any, decision: Any
    ) -> tuple[str, Any] | None:
        """``(model, AccountIsolation)`` the CLI of one call is launched as."""
        ...

    def estimate_cost(
        self, model: str | None, usage: Any, project_path: Any = None
    ) -> float | None:
        """The cost policy: USD of one call's ``usage`` (``None`` = not accounted)."""
        ...

    def forget(self) -> None:
        """Drop every remembered decision."""
        ...

    def raise_for_provider_limit(
        self, provider: str, model: str, **signal: Any
    ) -> None:
        """Raise the typed ``ProviderLimitedError`` when ``signal`` is a provider limit."""
        ...


@runtime_checkable
class PluginSymbolsPoint(Protocol):
    """Late-bound access to a plugin's classes, enums, exceptions and constants.

    ``module`` is a dotted path relative to the plugin package; ``None`` is
    returned when the symbol is not there.
    """

    def resolve(self, module: str, name: str) -> Any: ...


# point name -> protocol
POINTS: dict[str, type] = {
    "delivery": DeliveryPoint,
    "ops": OpsPoint,
    "delegation": DelegationPoint,
    "attribution": AttributionPoint,
    "skills_memory": SkillsMemoryPoint,
    "stats_priors": StatsPriorsPoint,
    "provider_selection": ProviderSelectionPoint,
    "plugin_symbols": PluginSymbolsPoint,
}
