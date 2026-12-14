"""Choosing the provider of one call: the core's extension point and its
default (COM-639).

Every role's provider — analyst, manager, tester and coder — is built here,
whether it was reached through :func:`~src.providers.create_provider_for_agent`,
:func:`~src.providers.create_provider_for_role` or the coding agent of a
plugin. *Which* provider, model and account one call runs on is the
``provider_selection`` extension point's answer
(:class:`~src.extensions.points.ProviderSelectionPoint`): a plugin fills it
with its account pool and their limits, its attempt routing and its cost
policy, and :func:`decide_provider` hands back the plugin's
:class:`ProviderDecision` — ``provider``, ``model``, ``effort`` and
``account_id`` as one record (COM-196).

**Without a plugin** the core default applies: the one configured provider
(the role's own ``llm:`` route, else ``local.yaml``) and its one account — the
``llm.models`` record of ``init`` / ``account setup``, else the login the CLI
finds on its own — with no rotation and no cost accounting.
:func:`decide_provider_if_routed` then answers ``None`` and the caller builds
that configured provider; :func:`build_claude_code_provider` launches the CLI
on that account (:func:`~src.providers.account.build_child_env`).

Of the four fields of a decision, only ``account_id`` names an account —
never its token, its configuration directory or any other credential
(REQ-024).





"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.extensions.registry import get_extension, registered_points
from src.providers import model_registry
from src.providers.account import AccountIsolation
from src.providers.claude_code_provider import ClaudeCodeProvider, claude_code_available
from src.providers.subscriptions import get_subscription_adapter
from src.tracing import implements, implements_module

implements_module("COM-183", "COM-194", "COM-196", "COM-639")


logger = logging.getLogger(__name__)

__all__ = [
    "NoPoolAccountError",
    "ProviderDecision",
    "ProviderDecisionError",
    "acquire_pool_account",
    "build_claude_code_provider",
    "build_provider_for_role",
    "build_provider_for_decision",
    "decide_provider",
    "decide_provider_if_routed",
    "forget_provider_decisions",
    "grant_headless_role_access",
    "resolve_role_endpoint",
]

#: Why a route is what it is, as a ``run/start`` record names it. The values
#: are the plugin's route reasons; the core only reads them back.
ROLE_PROFILE = "role_profile"
ESCALATED = "escalated"
NO_TRIGGER = "no_trigger"
RISK_GATE = "risk_gate"
VISION_REQUIRED = "vision_required"
DIFFICULTY_START = "difficulty_start"


@implements("COM-196")
class ProviderDecisionError(RuntimeError):
    """No route can be built for this role, so nothing is built at all.

    Raised by :func:`decide_provider` for a role the registry cannot route
    (no record, no effort level the record declares, an unreadable routing
    table) and for an attempt past the last rung of the ladder. COM-194's
    refusal: a role with no resolvable decision gets a diagnosable error, not
    an arbitrary model picked to keep the call going.


    """


@implements("COM-183")
class NoPoolAccountError(RuntimeError):
    """A declared pool has no record to hand a ``claude-code`` provider.

    Raised by the provider-selection plugin when the project's account pool
    is declared but every account of it is unusable (COM-121) or parked out
    of rotation (COM-122) for the requested role right now. Declared here so
    the core and its callers can catch it with or without the plugin. The
    caller has nothing reproducible to build
    a provider on, so this is raised rather than silently reached for the
    ambient login — a declared pool means accounts are managed, and an
    empty rotation is a condition to surface, not paper over.


    """


@dataclass(frozen=True, slots=True)
@implements("COM-196", "COM-338", "COM-083")
class ProviderDecision:
    """What one role's call actually runs on, as one record.

    ``model`` is the ``llm.models`` id of the record chosen and
    ``provider_model`` how that provider is asked for it; ``effort`` is one of
    the levels *that record* declares; ``account_id`` names the pool account
    the call is launched as. All four are non-empty by construction — a decision
    that could not fill one is not a decision, so it is refused here rather
    than written into a journal record as a gap (COM-196).

    ``attempt``, ``reason``, ``risk_gate`` and ``trigger`` say whether the
    ladder (COM-061), the risk gate (COM-063) or the vision requirement
    (COM-292) moved the call off the role's own profile, and on what. They
    reach the journal only when one of the three did (:meth:`journal_fields`)
    — the reason a route was *not* changed is the profile, which the record
    already carries.

    ``start_rung`` and the three ``difficulty_*`` fields are the other way
    round: they reach the journal *always* (COM-338). The rung the task
    started on, the estimate that picked it and the features behind that
    estimate are what a later check compares the model the call actually ran
    on against, and a start rung recorded only sometimes cannot be compared at
    all. ``without_classifier`` marks the choice the policy in force made
    because no complete estimate reached this call.



    """

    role: str
    provider: str
    model: str
    provider_model: str
    effort: str
    account_id: str
    #: Model on the entry returned by ModelPool.acquire (COM-123). A
    #: subscription login may be used for a different requested model.
    account_model: str | None = None
    attempt: int = 1
    reason: str = ROLE_PROFILE
    risk_gate: str = ""
    trigger: str = ""
    max_cost_usd: float | None = None
    #: Whether this call was routed among the image-capable records alone
    #: because the task it runs requires vision (COM-292).
    vision_required: bool = False
    #: The rung of the ladder this task started on and the pre-start estimate
    #: that picked it (COM-338), exactly as the route carried them.
    start_rung: int = 0
    #: The climb a prior round reached, named by a raised run's record (COM-476).
    rung_floor: int = 0
    difficulty_band: str = ""
    difficulty_score: int | None = None
    difficulty_features: tuple[tuple[str, str], ...] = ()
    code_level_hints: bool | None = None
    #: The start rung was picked without the classifier — no estimate, or an
    #: incomplete one — so it is the route the policy in force already made.
    without_classifier: bool = False
    #: Which of the three sources (SRC-BUG-047) produced this route: a
    #: ``delivery/routing.yaml`` rule, the routing module's start heuristic,
    #: or the fixed per-attempt ladder (COM-061) — reached only when the
    #: routing module returned no route. Empty for a vision-required call,
    #: which the plugin routes among the image-capable records instead.
    route_source: str = ""
    #: Why the higher-priority source(s) did not fire, when :attr:`route_source`
    #: is the start heuristic or the fixed ladder. Empty for a rule route.
    route_source_skip_reason: str = ""

    route_rule_id: str | None = None
    route_context: tuple[tuple[str, str | int], ...] = ()

    def __post_init__(self) -> None:
        missing = [
            name
            for name in ("provider", "model", "effort", "account_id")
            if not str(getattr(self, name) or "").strip()
        ]
        if (
            isinstance(self.attempt, bool)
            or not isinstance(self.attempt, int)
            or self.attempt < 1
        ):
            missing.append("attempt")
        if self.rung_reason not in RUNG_REASONS:
            missing.append("rung_reason")
        if missing:
            raise ProviderDecisionError(
                f"role {self.role!r}: the provider decision is missing "
                f"{', '.join(missing)} — a call is only routable when the "
                "registry record, its effort level and the account are all "
                "known"
            )

    @property
    def rung_reason(self) -> str:
        """Why this rung, from the closed set :data:`RUNG_REASONS` (COM-196)."""
        if self.reason == DIFFICULTY_START:
            return "estimate"
        if self.reason == ESCALATED:
            return "climbed_after_failure"
        if self.reason in _PINNED_REASONS:
            return "pinned"
        return ""

    @property
    def route_changed(self) -> bool:
        """Whether something moved this call off the role's own profile.

        The ladder (COM-061), the risk gate (COM-063) or the task's vision
        requirement (COM-292) — the three things that may overrule a profile.
        """
        return self.reason in (
            ESCALATED,
            RISK_GATE,
            VISION_REQUIRED,
            # COM-338: a first attempt the classifier put on a rung of its own
            # is as much "not the profile" as a climbed one.
            DIFFICULTY_START,
        )

    @implements(
        "COM-196",
        "COM-292",
        "COM-123",
        "COM-337",
        "COM-338",
        "COM-245",
        "COM-083",
        note="the arm the attempt's TaskRecord is; written with every attempt, not only with",
    )
    def journal_fields(self) -> dict[str, Any]:
        """The decision as the fields of a ``run/start`` record (COM-196).

        The four fields of the decision always; the attempt and why the route
        changed only when it did — ``route_change_reason`` is ``vision_required``
        for a run whose check has to look at an image, which is how the
        journal shows why *this* model was chosen over the role's profile
        (COM-292). Never a token, a configuration directory or any other
        credential of the account — ``account_id`` is the whole of what the
        journal learns about it (REQ-024).


        """
        fields: dict[str, Any] = {
            "provider": self.provider,
            "model": self.model,
            "effort": self.effort,
            "account_id": self.account_id,
            # collected with: the account the pool chose, its provider and canonical registry model.
            "arm": {
                "account_id": self.account_id,
                "provider": self.provider,
                "model": self.model,
                "effort": self.effort,
            },
            "attempt": self.attempt,
            "rung_reason": self.rung_reason,
            # a changed route: this is the record the launched model is checked
            # against, and the features are what the choice is explained by.
            "start_rung": self.start_rung,
            "difficulty_band": self.difficulty_band,
            "difficulty_score": self.difficulty_score,
            "difficulty_features": dict(self.difficulty_features),
            "without_classifier": self.without_classifier,
            # SRC-BUG-047: which of the three sources decided this route, and
            # why the higher-priority ones did not, written with every
            # attempt so the order it was resolved in can always be checked.
            "route_source": self.route_source,
            "route_source_skip_reason": self.route_source_skip_reason,
            "route_rule_id": self.route_rule_id,
            "route_context": dict(self.route_context),
        }
        if self.difficulty_band:
            difficulty_payload: dict[str, Any] = {
                "score": (
                    self.difficulty_score if self.difficulty_score is not None else 0
                ),
                "band": self.difficulty_band,
                "features": dict(self.difficulty_features),
                "incomplete": self.without_classifier,
            }
            if self.code_level_hints is not None:
                difficulty_payload["code_level_hints"] = self.code_level_hints
            fields["difficulty"] = difficulty_payload
        if self.account_model is not None:
            fields["account_model"] = self.account_model
        if self.route_changed:
            fields["route_change_reason"] = self.reason
            if self.risk_gate:
                fields["risk_gate"] = self.risk_gate
            if self.trigger:
                fields["trigger"] = self.trigger
                fields["rung_floor"] = self.rung_floor
        if self.vision_required:
            fields["vision_required"] = True
        return fields


#: The closed set of ``rung_reason`` values a ``run/start`` record may carry.
RUNG_REASONS = ("estimate", "climbed_after_failure", "pinned")
_PINNED_REASONS = (ROLE_PROFILE, NO_TRIGGER, RISK_GATE, VISION_REQUIRED)


@implements("COM-196", "COM-639")
def decide_provider(
    project_path: str | Path, role: str, **options: Any
) -> ProviderDecision:
    """The one decision about one call: model, effort, provider, account.

    The ``provider_selection`` extension point's answer; ``options`` (the
    attempt, the risk, the recorded failure, the task, the pool, the vision
    requirement, the difficulty estimate) are passed to it unchanged.

    Raises:
        ProviderDecisionError: nothing decides this call — no plugin fills
            the point — or the plugin refuses the role.
        NoPoolAccountError: the plugin's pool has no account for the role.



    """
    decision = get_extension("provider_selection").decide(project_path, role, **options)
    if decision is None:
        raise ProviderDecisionError(
            f"role {role!r}: no provider-selection plugin is installed, so no "
            "routed decision exists; the role's configured provider is used"
        )
    return decision


def _registry_file() -> Path:
    """The model registry's canonical project-relative path."""
    return model_registry.REGISTRY_FILE


def forget_provider_decisions() -> None:
    """Drop every memoised decision (a fresh process, a test, a reload)."""
    get_extension("provider_selection").forget()


@implements("COM-194", "COM-639")
def decide_provider_if_routed(
    project_path: str | Path,
    role: str,
    **kwargs: Any,
) -> ProviderDecision | None:
    """:func:`decide_provider`, or ``None`` when nothing routes this project.

    ``None`` means the core default applies: no plugin is installed, or the
    project has no ``config/llm.models.yaml`` registry for it to route with.
    A project that *has* a registry gets the plugin's answer or its refusal,
    never a model from somewhere else (COM-194).



    """
    registry_file = _registry_file()
    get_extension("provider_selection")
    if (
        "provider_selection" not in registered_points()
        or not (Path(project_path) / registry_file).exists()
    ):
        return None
    return decide_provider(project_path, role, **kwargs)


class ReengineerWroteNothingError(RuntimeError):
    """A reengineer run finished without writing a single element (COM-2267)."""


@implements("COM-2267")
def grant_headless_role_access(
    project_path: str | Path,
    role: str,
    *,
    elements_written: int | None = None,
    task_id: str = "",
    **access_options: Any,
) -> Any:
    """The MCP access a role started without a person runs with (COM-2267).

    Built from the project path, so the role's MCP calls carry the project
    and a write is never refused as a project mismatch; it lists the tools
    the role's work needs (write tools, project-info read), so no call is
    refused for want of approval. The role's provider comes from
    :func:`build_provider_for_role` or the profile route, both of which draw
    the pool account recorded as the call's ``account_id``.

    A reengineer run reporting ``elements_written == 0`` fails visibly: an
    ``incident/reengineer-no-elements`` event is journaled and
    :class:`ReengineerWroteNothingError` is raised.


    """
    from src.providers.mcp_access import build_mcp_access, is_reengineer_role

    if elements_written == 0 and is_reengineer_role(role):
        from src.tracing import emit_op_event

        emit_op_event(
            "incident/reengineer-no-elements",
            "error",
            "reengineer run wrote zero elements",
            {"task_id": task_id, "role": role},
            element_id="COM-2267",
            operation="grant_headless_role_access",
            project_path=project_path,
            delivery=True,
            outcome="error",
        )
        raise ReengineerWroteNothingError("reengineer wrote zero elements")
    return build_mcp_access(project_path, role=role, task_id=task_id, **access_options)


@implements("COM-960")
def resolve_role_endpoint(project_path: str | Path, role: str) -> dict[str, str] | None:
    """The local OpenAI-compatible endpoint ``local.yaml`` sets for ``role``.

    Read from ``local.yaml`` → ``local_endpoints: {<role>: {base_url, model}}``
    (``api_key`` optional). ``None`` when the role has no endpoint.


    """
    import yaml

    path = Path(project_path) / "local.yaml"
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    endpoints = data.get("local_endpoints") if isinstance(data, dict) else None
    entry = endpoints.get(role) if isinstance(endpoints, dict) else None
    if not isinstance(entry, dict):
        return None
    base_url = str(entry.get("base_url") or "").strip()
    model = str(entry.get("model") or "").strip()
    if not base_url or not model:
        raise ProviderDecisionError(
            f"role {role!r}: local_endpoints needs both base_url and model"
        )
    return {
        "base_url": base_url,
        "model": model,
        "api_key": str(entry.get("api_key") or ""),
    }


@implements("COM-960")
def configured_local_endpoints(project_path: str | Path) -> dict[str, dict[str, str]]:
    """Every valid ``local_endpoints`` entry declared in ``local.yaml``."""
    import yaml

    path = Path(project_path) / "local.yaml"
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    endpoints = data.get("local_endpoints") if isinstance(data, dict) else None
    if not isinstance(endpoints, dict):
        return {}
    result: dict[str, dict[str, str]] = {}
    for role_name, entry in endpoints.items():
        if not isinstance(entry, dict):
            continue
        base_url = str(entry.get("base_url") or "").strip()
        model = str(entry.get("model") or "").strip()
        if base_url and model:
            result[str(role_name)] = {
                "base_url": base_url,
                "model": model,
                "api_key": str(entry.get("api_key") or ""),
            }
    return result


@implements("COM-194")
def build_provider_for_role(
    project_path: str | Path,
    role: str,
    *,
    pool: Any = None,
    **options: Any,
) -> Any:
    """The provider one role's next call runs on — decided once.

    The single entry point for every live path that needs a role's provider
    (COM-194): ``provider``, ``model``, ``effort`` and ``account_id`` are one
    decision (:func:`decide_provider`) rather than one per caller. Keyword
    arguments :func:`decide_provider` knows (``attempt``, ``risk``,
    ``last_failure``, ``task_id``, ``vision_required``, ``difficulty``) go to
    the decision; the rest go to the provider.

    ``None`` when nothing routes this project (:func:`decide_provider_if_routed`)
    — the caller then builds its one configured provider.


    """
    endpoint = resolve_role_endpoint(project_path, role)
    if endpoint is not None:
        # A local server: no decision, no pool account, no subscription CLI.
        from src.providers.litellm_provider import LiteLLMProvider

        return LiteLLMProvider(
            model=f"openai/{endpoint['model']}",
            api_key=endpoint["api_key"] or "local",
            api_base=endpoint["base_url"],
            project_path=project_path,
        )
    decision_keys = (
        "attempt",
        "risk",
        "last_failure",
        "task_id",
        "vision_required",
        "difficulty",
    )
    decision_options = {k: options.pop(k) for k in decision_keys if k in options}
    decision = decide_provider_if_routed(
        project_path, role, pool=pool, **decision_options
    )
    if decision is None:
        return None
    return build_provider_for_decision(
        project_path, decision, role=role, pool=pool, **options
    )


@implements("COM-194", "COM-1460", "COM-2267")
def build_provider_for_decision(
    project_path: str | Path,
    decision: ProviderDecision,
    *,
    role: str = "",
    pool: Any = None,
    **provider_kwargs: Any,
) -> Any:
    """Build the client one :class:`ProviderDecision` names (COM-194).

    The subscription CLI is built through :func:`build_claude_code_provider`,
    so the call is launched as the account the decision already chose; a
    metered record's client is built from the decision's own
    ``provider``/``provider_model`` (its API key is the client builder's to
    resolve, COM-133). Either way the model is the decision's, never the
    caller's.




    """
    adapter = get_subscription_adapter(decision.provider)
    if adapter is not None:
        return adapter.build_provider(
            decision.provider_model,
            account_id=decision.account_id,
            effort=decision.effort,
            project_path=project_path,
            role=role or decision.role,
            pool=pool,
            decision=decision,
            **provider_kwargs,
        )

    from src.config.settings import AgentConfig, create_provider

    provider = create_provider(
        AgentConfig(
            provider=decision.provider,
            model=decision.provider_model,
            role=role or decision.role,
        ),
        project_path=project_path,
        account_id=decision.account_id,
    )
    provider.account_id = decision.account_id
    return provider


def _launch_account(
    project_path: str | Path,
    role: str,
    *,
    model: str,
    pool: Any,
    decision: ProviderDecision | None,
) -> tuple[str, AccountIsolation] | None:
    """The plugin's ``(model, account)`` for one launch; ``None`` by default."""
    return get_extension("provider_selection").launch_account(
        project_path, role, model=model, pool=pool, decision=decision
    )


@implements("COM-183", "COM-639")
def acquire_pool_account(
    project_path: str | Path,
    role: str,
    *,
    model: str = "",
    pool: Any = None,
    decision: ProviderDecision | None = None,
) -> AccountIsolation | None:
    """The launch environment of the account ``role`` runs as (COM-183).

    For the callers that launch the ``claude`` CLI themselves rather than
    through :class:`ClaudeCodeProvider`. ``None`` is the core default: the
    one account the CLI finds on its own, with nothing selected.



    """
    launched = _launch_account(
        project_path, role, model=model, pool=pool, decision=decision
    )
    return None if launched is None else launched[1]


@implements("COM-2730")
def _configured_account(project_path: Path) -> AccountIsolation | None:
    """The account of the project's own record, for a launch no plugin routes."""
    from src.providers.provider_setup import configured_account_record

    record = configured_account_record(project_path)
    if record is None:
        return None
    return AccountIsolation(
        account_id=str(record.get("account_id") or record.get("login") or ""),
        config_dir=Path(record["credentials"]["config_dir"]).expanduser(),
    )


@implements("COM-183", "COM-196", "COM-639")
def build_claude_code_provider(
    project_path: str | Path,
    *,
    model: str = "sonnet",
    role: str = "",
    pool: Any = None,
    decision: ProviderDecision | None = None,
    **provider_kwargs: Any,
) -> ClaudeCodeProvider:
    """Build the ``claude-code`` provider for one role's call.

    The model and the account come from the ``provider_selection`` point
    (``decision`` when the caller already holds one, COM-196); without a
    plugin the provider runs on the caller's ``model`` and the account of the
    project's ``llm.models`` record (COM-2730), else the one account the CLI
    finds on its own.

    A missing CLI is only logged, never raised: a
    :class:`~src.providers.profiles.ProfileProvider` chain with
    ``claude-code`` as one of several routes builds every route eagerly, so
    failing here would keep it from ever reaching its fallback.




    """
    available, detail = claude_code_available()
    if not available:
        logger.warning("claude_code_unavailable: %s", detail)

    root = Path(project_path)
    role = role or (decision.role if decision is not None else "")
    launched = _launch_account(root, role, model=model, pool=pool, decision=decision)
    if launched is None:
        # The core default: one configured provider, one account.
        return ClaudeCodeProvider(
            decision.provider_model if decision is not None else model,
            role=role,
            project_path=root,
            account=_configured_account(root),
            effort=decision.effort if decision is not None else "",
            **provider_kwargs,
        )
    launched_model, account = launched
    return ClaudeCodeProvider(
        launched_model or model,
        role=role,
        project_path=root,
        account=account,
        effort=decision.effort if decision is not None else "",
        **provider_kwargs,
    )
