"""COM-258's single catalog of tools the coder's session may never hold.

The coder role is launched non-interactively (``claude -p`` — see the module
docstring of :mod:`src.providers.claude_code_provider`): the process prints
one result and exits, nobody is watching a terminal it could later attach
to, and no other agent process is going to poll it for a background job's
outcome. A tool whose whole point is a *later* callback into that same
session — a deferred wake-up, a background sub-agent it would have to be
asked about afterwards, a roster of agents it could hand work to, a monitor
or a cron-type schedule — has no way to ever be observed by this run, so its
presence on the coder's tool list is not a capability, it is a dead end the
model can spend a turn walking into.

:data:`NON_INTERACTIVE_UNSAFE_TOOLS` is the one place that names them, so
every point that builds the coder's tool surface — the hardcoded
:data:`~src.providers.mcp_access.CODER_CODE_TOOLS`, the composed-role
derivation (:mod:`src.delegation.role_permissions`), a declared role's own
``tools:`` (``methodology.yaml``/``agents.yaml``/a plugin) — reads the same
list rather than each keeping (and drifting from) its own idea of what a
non-interactive run cannot use:

- :func:`assert_coder_toolset_safe` is the check itself: it raises
  :class:`UnsafeCoderToolError`, naming the offending tool, and is called
  both where the coder's config is loaded (so a bad configuration is
  rejected before any session starts) and right before the CLI argv is
  built (so a tool that reached the toolset through any other path than
  config — a code edit to :data:`~src.providers.mcp_access.CODER_CODE_TOOLS`
  itself, for instance — still cannot make it into a launched session).
- :func:`resolve_coder_toolset` is the owner's gate (COM-262): a *change* to
  the coder's toolset (an add, a remove, or an edit of what it may hold) is
  not self-authorizing just because it also passes the safety check above. It
  takes effect only against a matching :class:`CoderToolsetApproval` — an
  owner's gate decision naming exactly the previous and the proposed set —
  and journals that decision (:data:`CODER_TOOLSET_GATE_KIND`) so who
  approved it, when, and what changed is on the record. Without a matching
  approval the previous toolset keeps applying and the proposed one is
  rejected; the caller is never left running with no toolset at all.
  :func:`require_approved_coder_toolset` is the same gate as a door for the
  point that *loads* a coder configuration: an unapproved change is refused
  there with :class:`UnapprovedCoderToolsetChangeError`, which names the
  unapproved difference rather than only the fact of one.

:data:`APPROVED_CODER_TOOLSET` is the set those changes are measured
against — the coder's tool surface as the owner approved it, in the same one
place, so every launch point starts from the approved set instead of its own
copy of it.



"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from src.tracing import implements, implements_module

implements_module("COM-258", "COM-262")


__all__ = [
    "APPROVED_CODER_TOOLSET",
    "AWAITED_UNREACHABLE_TOOLS",
    "CODER_TOOLSET_GATE_KIND",
    "NON_INTERACTIVE_UNSAFE_TOOLS",
    "CoderToolsetApproval",
    "CoderToolsetGateDecision",
    "UnapprovedCoderToolsetChangeError",
    "UnsafeCoderToolError",
    "assert_coder_toolset_safe",
    "load_coder_role_config",
    "require_approved_coder_toolset",
    "resolve_coder_toolset",
]

#: Tools whose result a non-interactive coder run can never observe
#: (COM-258): deferred wake-up, a background sub-agent launch, the agent
#: roster, a monitor, and every cron-type scheduler. Exact CLI tool names —
#: matched verbatim, never by prefix or substring, so a tool that merely
#: mentions "cron" in its description is not swept in by accident.
NON_INTERACTIVE_UNSAFE_TOOLS: tuple[str, ...] = (
    "ScheduleWakeup",
    "Agent",
    # The same background sub-agent launch under its other CLI name; both
    # spellings reach one, so both are listed.
    "Task",
    "ListAgents",
    "Monitor",
    "CronCreate",
    "CronDelete",
    "CronList",
)

#: The entries above whose *result* the calling run would have to wait for:
#: a wake-up that never comes, a sub-agent whose answer is never handed
#: back, a monitor or a schedule that fires after this process is gone. A
#: call to one of them is what tells a run that stalled without edits apart
#: from one that simply did not understand its task (COM-260) —
#: ``ListAgents`` is absent because it answers at once and waits for
#: nothing.
AWAITED_UNREACHABLE_TOOLS: tuple[str, ...] = tuple(
    tool for tool in NON_INTERACTIVE_UNSAFE_TOOLS if tool != "ListAgents"
)

#: The coder's tool surface as the owner approved it: a developer's full
#: shell (bare ``Bash`` allows every command) plus reading, searching and
#: editing — owner decision 2026-09-26. The single place a launch point
#: reads the *approved* set from, so a change to it is one edit measured by
#: one gate decision (COM-262) rather than a drift between the points that
#: build a coder session.
APPROVED_CODER_TOOLSET: tuple[str, ...] = (
    "Read",
    "Edit",
    "Write",
    "MultiEdit",
    "Glob",
    "Grep",
    "Bash",
)
#: Journal kind an owner's gate decision over a coder toolset change is
#: recorded under (COM-262) — who approved it, when, and the before/after.
CODER_TOOLSET_GATE_KIND = "coder/toolset_gate"


@implements("COM-258")
class UnsafeCoderToolError(ValueError):
    """A coder toolset named a tool unreachable in a non-interactive run.

    Raised by :func:`assert_coder_toolset_safe`, naming both the tool and the
    ``context`` (a role name, a config source, ...) it was found in, so the
    message that reaches a config-load failure or a launch refusal always
    says which tool and where — never a bare rejection.


    """

    def __init__(self, tool: str, *, context: str) -> None:
        self.tool = tool
        self.context = context
        super().__init__(
            f"{context}: tool {tool!r} is unreachable in a non-interactive "
            f"coder run and may not be part of its toolset (COM-258)"
        )


@implements("COM-258")
def assert_coder_toolset_safe(tools: Iterable[str], *, context: str) -> None:
    """Raise :class:`UnsafeCoderToolError` if ``tools`` holds a listed tool.

    Checked in declaration order so the error always names the first
    offender rather than an arbitrary one across repeated runs. ``context``
    identifies what was being validated (a role name, ``"CODER_CODE_TOOLS"``,
    a proposed toolset change, ...).


    """
    unsafe = set(NON_INTERACTIVE_UNSAFE_TOOLS)
    for tool in tools:
        if tool in unsafe:
            raise UnsafeCoderToolError(tool, context=context)


# The approved set is itself held to the catalog: an edit that put one of the
# unreachable tools into it would fail at import rather than at a launch.
assert_coder_toolset_safe(APPROVED_CODER_TOOLSET, context="APPROVED_CODER_TOOLSET")


@implements("COM-262")
class UnapprovedCoderToolsetChangeError(ValueError):
    """A coder toolset differs from the approved one with no gate decision.

    The refusal COM-262 asks a *load* of the coder's configuration to end
    in: the message names the unapproved difference — which tools the
    configuration adds and which it drops — and not merely the fact that
    there is one, so the owner sees what is waiting for a decision.


    """

    def __init__(
        self,
        *,
        previous: Sequence[str],
        proposed: Sequence[str],
        context: str,
    ) -> None:
        self.previous = tuple(previous)
        self.proposed = tuple(proposed)
        before, after = set(self.previous), set(self.proposed)
        self.added = tuple(tool for tool in self.proposed if tool not in before)
        self.removed = tuple(tool for tool in self.previous if tool not in after)
        parts = []
        if self.added:
            parts.append(f"adds {list(self.added)}")
        if self.removed:
            parts.append(f"drops {list(self.removed)}")
        self.difference = " and ".join(parts) or "reorders the toolset"
        super().__init__(
            f"{context}: the coder toolset {self.difference} against the "
            f"approved {list(self.previous)} with no owner gate decision for "
            "that difference; the change is rejected and the approved "
            "toolset applies (COM-262)"
        )


@implements("COM-262")
class CoderToolsetApproval(BaseModel):
    """One owner gate decision over a proposed coder toolset change.

    Names the exact ``previous``/``proposed`` pair it approves — an approval
    for one diff never carries over to a different one, even a smaller
    change against the same starting set, so a stale approval can't be
    replayed against a new proposal. ``proposed`` must itself hold no
    :data:`NON_INTERACTIVE_UNSAFE_TOOLS` entry: an owner cannot approve what
    COM-258 never allows onto the coder's toolset in the first place.


    """

    model_config = ConfigDict(frozen=True)

    previous: tuple[str, ...]
    proposed: tuple[str, ...]
    approved_by: str
    approved_at: datetime

    @field_validator("approved_by")
    @classmethod
    def _approved_by_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("a gate decision must name who approved it")
        return stripped

    @model_validator(mode="after")
    def _proposed_is_safe(self) -> CoderToolsetApproval:
        assert_coder_toolset_safe(self.proposed, context="approved coder toolset")
        return self

    @property
    def added(self) -> tuple[str, ...]:
        """Tools ``proposed`` holds that ``previous`` did not."""
        before = set(self.previous)
        return tuple(tool for tool in self.proposed if tool not in before)

    @property
    def removed(self) -> tuple[str, ...]:
        """Tools ``previous`` held that ``proposed`` drops."""
        after = set(self.proposed)
        return tuple(tool for tool in self.previous if tool not in after)

    def matches(self, *, previous: Sequence[str], proposed: Sequence[str]) -> bool:
        """Whether this approval was granted for exactly this diff."""
        return self.previous == tuple(previous) and self.proposed == tuple(proposed)


@implements("COM-262")
class CoderToolsetGateDecision(BaseModel):
    """The toolset actually in effect after :func:`resolve_coder_toolset` runs.

    :attr:`toolset` is what a caller must use — the proposed set only when
    :attr:`applied_approval` is ``True``, the previous one otherwise, so a
    caller that always launches with :attr:`toolset` can never end up
    running an unapproved change.


    """

    model_config = ConfigDict(frozen=True)

    toolset: tuple[str, ...]
    changed: bool
    applied_approval: bool
    reason: str | None = None

    @model_validator(mode="after")
    def _reason_matches(self) -> CoderToolsetGateDecision:
        if self.applied_approval and self.reason is not None:
            raise ValueError("an applied change carries no rejection reason")
        if self.changed and not self.applied_approval and self.reason is None:
            raise ValueError("a rejected change must carry a reason")
        return self


@implements("COM-262")
def resolve_coder_toolset(
    proposed: Sequence[str],
    *,
    previous: Sequence[str],
    approval: CoderToolsetApproval | None = None,
    project_path: str | Path | None = None,
) -> CoderToolsetGateDecision:
    """The owner's gate over a change to the coder's toolset (COM-262).

    ``proposed`` is checked against :data:`NON_INTERACTIVE_UNSAFE_TOOLS`
    first — a listed tool is rejected outright, approval or not, since no
    owner decision can put one back on the coder's toolset.

    A ``proposed`` set equal to ``previous`` is not a change and needs no
    approval. Otherwise the diff takes effect only when ``approval`` is
    given and :meth:`CoderToolsetApproval.matches` it exactly; the outcome
    is then journalled under :data:`CODER_TOOLSET_GATE_KIND` (who approved
    it, when, and what changed) and the caller gets the proposed set back.
    Without a matching approval the previous toolset is returned unchanged
    and the decision names why — the caller never ends up applying an
    unapproved diff.


    """
    proposed_t = tuple(proposed)
    previous_t = tuple(previous)
    assert_coder_toolset_safe(proposed_t, context="proposed coder toolset")

    if proposed_t == previous_t:
        return CoderToolsetGateDecision(
            toolset=previous_t, changed=False, applied_approval=False
        )

    if approval is not None and approval.matches(
        previous=previous_t, proposed=proposed_t
    ):
        _emit_coder_toolset_gate_decision(approval, project_path=project_path)
        return CoderToolsetGateDecision(
            toolset=proposed_t, changed=True, applied_approval=True
        )

    return CoderToolsetGateDecision(
        toolset=previous_t,
        changed=True,
        applied_approval=False,
        reason=(
            f"coder toolset change from {list(previous_t)} to {list(proposed_t)} "
            "has no matching owner gate approval — the previous toolset applies"
        ),
    )


@implements("COM-262")
def require_approved_coder_toolset(
    proposed: Sequence[str],
    *,
    previous: Sequence[str] = APPROVED_CODER_TOOLSET,
    approval: CoderToolsetApproval | None = None,
    context: str,
    project_path: str | Path | None = None,
) -> tuple[str, ...]:
    """The toolset a coder configuration may be loaded with, or a refusal.

    COM-262 as a door rather than as a return value: the same gate as
    :func:`resolve_coder_toolset` runs, and an unapproved change — the only
    outcome in which the proposed set does not take effect — is refused with
    :class:`UnapprovedCoderToolsetChangeError` naming the difference, so the
    configuration is rejected where it is read instead of quietly applying
    the approved set behind the loader's back. An approved change is applied
    and journalled by the gate; an unchanged set is returned as it is.


    """
    decision = resolve_coder_toolset(
        proposed,
        previous=previous,
        approval=approval,
        project_path=project_path,
    )
    if decision.changed and not decision.applied_approval:
        raise UnapprovedCoderToolsetChangeError(
            previous=previous, proposed=proposed, context=context
        )
    return decision.toolset


@implements("COM-262")
def load_coder_role_config(
    config: Mapping[str, Any],
    gate_journal: Iterable[CoderToolsetApproval] = (),
    *,
    context: str = "coder role config",
    project_path: str | Path | None = None,
) -> tuple[str, ...]:
    """The coder toolset ``config`` may be loaded with, or a refusal (COM-262).

    The base is :data:`APPROVED_CODER_TOOLSET` (owner decision 2026-09-26),
    moved forward by each approval in ``gate_journal`` whose ``previous``
    is the base at that point, in order — the last set the owner approved.
    ``config["tools"]`` (absent means the base) is then measured against it:
    a difference with no matching approval raises
    :class:`UnapprovedCoderToolsetChangeError` naming the difference; an
    approved one is applied and journalled.


    """
    base = APPROVED_CODER_TOOLSET
    approvals = list(gate_journal)
    for approval in approvals:
        if approval.previous == base:
            base = approval.proposed
    proposed = tuple(config.get("tools") or base)
    return require_approved_coder_toolset(
        proposed,
        previous=base,
        approval=next(
            (a for a in approvals if a.matches(previous=base, proposed=proposed)),
            None,
        ),
        context=context,
        project_path=project_path,
    )


@implements("COM-262")
def _emit_coder_toolset_gate_decision(
    approval: CoderToolsetApproval,
    *,
    project_path: str | Path | None = None,
) -> None:
    """Record one approved coder toolset change (COM-258).

    Best-effort, like every other journal producer in this package
    (:func:`src.journal.context.emit` never raises): a run is never failed
    over a missing journal write.


    """
    from src.tracing import emit_op_event

    payload = {
        "approved_by": approval.approved_by,
        "approved_at": approval.approved_at.isoformat(),
        "previous": list(approval.previous),
        "proposed": list(approval.proposed),
        "added": list(approval.added),
        "removed": list(approval.removed),
    }
    emit_op_event(
        CODER_TOOLSET_GATE_KIND,
        "info",
        CODER_TOOLSET_GATE_KIND,
        payload,
        project_path=project_path,
        element_id="COM-262",
        delivery=True,
        operation=CODER_TOOLSET_GATE_KIND,
        outcome="ok",
    )
