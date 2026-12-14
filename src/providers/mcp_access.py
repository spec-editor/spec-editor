"""Shared spec-editor MCP access for agent role launches.

One place builds everything an agent role needs to read the requirements
model through spec-editor's own MCP server, so the tool set can't drift
between roles (analyst, managers, judge, coder all call the same builder):

- :func:`build_mcp_access` — the ``--mcp-config`` payload, with transport
  selection: the project's registry HTTP endpoint, probed with a health check;
  an unreachable server raises McpUnreachableError (a provider failure).
  No default HTTP address is probed. An unregistered project refuses the
  launch before either transport is probed (COM-1369).
- :data:`READ_ONLY_TOOLS` — the shared read-only model allowlist. The
  reengineer also gets :data:`REENGINEER_TOOLS` to read scoped code and
  write confirmed elements and relationships (COM-1703).
- :data:`MODEL_CHECK_PROMPT` — the prompt block that tells a role to
  actually *use* those tools: the text context it was handed is a
  starting point, the model is what it must check before proposing
  anything (COM-154). Built from :data:`READ_ONLY_TOOLS` in the same
  module so the tool names in the prompt can't drift from the allowlist,
  and shared by every role's system prompt for the same reason.
- :func:`system_prompt_for_access` — the assembly step that makes the
  prompt match the access: with MCP the role's system text keeps the
  block above, without it the block is swapped for
  :data:`NO_MODEL_TOOLS_PROMPT`, which names no tool and says the answer
  must rest on the passed text alone (COM-163). A role must never be sent
  a prompt promising tools the run doesn't have.
- :func:`emit_mcp_access_resolved` — the single place that records what
  the resolution came out as: one ``mcp/access_resolved`` journal event
  per agent-role provider (role, available, url, tool count), so a run
  launched without model access is visible in the journal rather than
  only in the CLI's argv (COM-162).
- :class:`ToolCallBudget` — per-run call/cost guard. Past the limit,
  further calls are refused with
  :data:`TOOL_BUDGET_EXHAUSTED_MESSAGE` instead of failing the run, and
  :attr:`ToolCallBudget.exhausted` marks the run record so an analysis
  cut short by the budget is distinguishable from a complete one.

Roles get repository tools on top of the shared model tools, and the
module names them: the delivery coordinator (:data:`PLANNER_CODE_TOOLS` and
:data:`PLANNER_REPO_TOOLS` — list, read, search; COM-2847), the coder
(:data:`CODER_CODE_TOOLS` — read, edit, run) and the analyst (:data:`ANALYST_CODE_TOOLS` —
``search_code``/``search_semantic``, spec-editor MCP tools like the rest of
:data:`READ_ONLY_TOOLS`, plus :data:`ANALYST_REPO_TOOLS` — the CLI's own
``Read``, COM-442). An analyst without them can only restate the source's
own words about the code, which is exactly what COM-442 exists to stop: a
requirement's "current logic" part must name a real file and
function/class, and that only happens once the analyst has actually looked.

The judge of an acceptance criterion is the opposite of an agent role
(COM-499): it gets no MCP config and no tools at all
(:func:`is_single_turn_role`) — the evidence it judges is a pack the host
already assembled (``Verifier._build_evidence_snippets``), and a missing
file is a second host-run pass, never the judge's own ``Read``/``Grep``
call (COM-269's agentic read-only mode is gone, REQ-010).

The coder is one of those roles and gets exactly the same read-only model
allowlist (COM-155). What it gets *on top* is :data:`CODER_CODE_TOOLS`:
the CLI's own code tools, added to the permission allowlist so that
handing the coder the model's tools doesn't take away the tools it edits
code with. The read-only model allowlist itself
(:attr:`McpAccess.allowed_tools`) stays identical for every *declared*
role except the reengineer, which also writes the model, and the analyst,
whose ``allowed_tools`` also carries
:data:`ANALYST_CODE_TOOLS` (COM-442) — those two are model-adjacent MCP
tools, not a CLI capability, so they belong in the same prefixed set as
``read_element``/``search_elements`` rather than in ``extra_allowed_tools``.

A **composed** role (ENT-007) is the one case where it is not. Such a
role's rights are derived rather than declared — the union of the tools
its catalog skills expose, less the project's prohibitions — and this is
where that derived set reaches the runtime:
:func:`build_mcp_access` looks the launching role up in the project's
``agents.composed.yaml``
(:func:`~src.delegation.role_permissions.runtime_permissions`) and
intersects both halves of the allowlist with it. The launch can only ever
lose tools that way: a composed role is permitted the tools of its skills
and nothing beyond, and a prohibited tool is gone whatever granted it.
A declared role resolves to no composed record and is launched exactly as
before.

The derived set the launch intersects with is COM-110's whole formula, not
only ENT-007's project list: the union of the role's skills' tools, less
every inherited prohibition — its own, its parent chain's, the one its
structural type carries (a queue manager and an analyst write no files, a
verifier does not edit what it checks) — and then narrowed once more by the
methodology's separate restriction layer. All of it arrives here as one
:class:`~src.delegation.role_permissions.RolePermissions`, so this module
enforces the formula without re-deriving any of its layers, and a
prohibition is as unliftable at the launch as it is in the formula: the
intersection can only ever take a tool away.















"""

from __future__ import annotations

import json
import os
import posixpath
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from src.config import get_logger
from src.config.settings import Settings
from src.providers.coder_tool_policy import (
    NON_INTERACTIVE_UNSAFE_TOOLS,
    assert_coder_toolset_safe,
)
from src.providers.errors import ProviderError, ProviderErrorCode
from src.tracing import implements, implements_module

implements_module(
    "COM-110",
    "COM-152",
    "COM-153",
    "COM-154",
    "COM-155",
    "COM-157",
    "COM-162",
    "COM-163",
    "COM-258",
    "COM-442",
    "COM-1369",
    "COM-1703",
    "COM-2267",
    "COM-2847",
    "ENT-007",
    "CON-144",
    "COM-534",
    note=").",
)


if TYPE_CHECKING:  # the derived rights of a composed role (ENT-007)
    from src.delegation.role_permissions import RolePermissions

logger = get_logger(__name__)

# ── Transport ──────────────────────────────────────────────────────

#: Server key inside the ``--mcp-config`` payload. Also the middle part of
#: the CLI's own ``mcp__<server>__<tool>`` tool names.
MCP_SERVER_NAME = "spec-editor"


#: Health probe timeout — a local endpoint either answers immediately or
#: isn't there; a long wait would only delay every role launch.
HEALTH_TIMEOUT_S = 2.0

#: Pause between two health checks of a coder run waiting out a restart.
MCP_RETRY_POLL_S = 0.5

#: Written to the run log when no transport answers (COM-152).
MODEL_ACCESS_UNAVAILABLE = "model access unavailable"


class McpAccessError(RuntimeError):
    """The run has no registered project and must not launch (COM-1369)."""


# ── Read-only allowlist ────────────────────────────────────────────

#: The complete set of spec-editor tools an agent role may call: reading
#: the model, walking its links, validating it, reading the journal.
#:
#: Nothing that creates, updates, deletes, deprecates or restores an
#: element/relationship belongs here, and neither does any journal write —
#: an agent returns a *proposal*, and the host's apply layer is the only
#: writer. ``tests/providers/test_claude_code_provider_mcp.py`` fails if a
#: write tool ever appears in this tuple.
READ_ONLY_TOOLS: tuple[str, ...] = (
    "get_project_info",
    "read_element",
    "search_elements",
    "list_all_elements",
    "element_attributes",
    "list_aspect",
    "find_related",
    "run_validate",
    "journal_query",
    "get_trace",
    "list_trace",
)

# ── The "check the model first" prompt block ───────────────────────

#: Template behind :data:`MODEL_CHECK_PROMPT`; ``{tools}`` is filled from
#: :data:`READ_ONLY_TOOLS` by :func:`model_check_prompt`.
_MODEL_CHECK_TEMPLATE = """\
## Check the model before you answer

The text pasted into this prompt -- the source text, the candidate elements
some heuristic picked, their siblings, the methodology hierarchy -- is a
STARTING POINT ONLY. It is a narrow excerpt of the project's model, it is
truncated, and it is not the source of truth. The model itself is reachable
right now through spec-editor's own read-only tools, and you are expected to
use them rather than reason from the excerpt alone.

Before you propose any change, take any decision or return any verdict, you
MUST:
1. SEARCH for what the model already says about the topic -- `search_elements`
   with the words the source itself uses (try more than one wording), and
   `list_aspect` for the aspect(s) the topic belongs to. Never assume an area
   of the model is empty because this prompt didn't quote it.
2. READ what the search found with `read_element`. The excerpts here are
   truncated; the element's own text, attributes and acceptance criteria are
   not. Judge and edit against the full text, never against the excerpt.
3. CHECK the existing links and the affected modules with `find_related`
   before you touch an element -- what already points at it, what it points
   at, and which module owns it.

Creating is the LAST resort, never the default. You MUST NOT create a new
element, and MUST NOT introduce a new catalogue/registry/list of elements,
unless a search you actually ran came back without a suitable existing
element to edit instead. Duplicating something the model already has is a
worse outcome than proposing no change at all.

For EVERY create you propose, state in that change's own justification text
which search proved the absence of an analogue: the tool you called, the
query you passed it, and what came back -- e.g.
`search_elements("undo toolbar") -> 3 hits, none about the editor toolbar`.
A create whose justification names no such search is not an acceptable
proposal.

These tools only READ the model; none of them writes. You still only
propose, and the host is what applies anything.

Tools available to you (the CLI may show them as `mcp__spec-editor__<name>`):
{tools}"""


@implements("COM-154")
def model_check_prompt(tools: tuple[str, ...] = READ_ONLY_TOOLS) -> str:
    """The shared "check the model with the tools first" prompt block.

    Every agent role's system prompt (analyst, analysis-coordinator,
    delivery-coordinator, judge) carries this verbatim, built here from the same
    :data:`READ_ONLY_TOOLS` the role is actually launched with, so what the
    prompt tells a role to call and what the allowlist lets it call are one
    definition rather than several copies drifting apart.


    """
    return _MODEL_CHECK_TEMPLATE.format(tools=", ".join(tools))


#: :func:`model_check_prompt` over the default allowlist — what role
#: prompts embed.
MODEL_CHECK_PROMPT: str = model_check_prompt()

# ── The "check the code before you write requirements" block ───────

#: The spec-editor MCP code-search tools an analyst role gets on top of the
#: model allowlist (COM-442): search by pattern, search by meaning. These are
#: server tools like the rest of :data:`READ_ONLY_TOOLS`, so they join
#: ``allowed_tools`` rather than ``extra_allowed_tools`` and get the same
#: ``mcp__spec-editor__<name>`` prefix at launch. ``read_file`` lets the
#: Discuss analyst open a file it found without a permission prompt
#: (
ANALYST_CODE_TOOLS: tuple[str, ...] = (
    "search_code",
    "search_semantic",
    "read_file",
)

#: The CLI's own file-read tool the analyst keeps *in addition to* the model
#: and code-search tools above (COM-442) — reading the actual file content a
#: search points at (``search_code`` already covers pattern search over the
#: model's own read-only tool set).
ANALYST_REPO_TOOLS: tuple[str, ...] = ("Read",)

#: Template behind :data:`CODE_CHECK_PROMPT`; ``{code_tools}`` is filled from
#: :data:`ANALYST_CODE_TOOLS`, ``{repo_tools}`` from :data:`ANALYST_REPO_TOOLS`.
_CODE_CHECK_TEMPLATE = """\
## Check the code before you write a requirement

For a source that touches code, the model check above is not enough: an
element's "current logic" part must name a real place in the code, not
restate what the source itself says about it. Before proposing or editing
any element of the modules or implementation aspects, use these read-only
tools: {code_tools} to find where in the code the behaviour lives, {repo_tools}
to open and read what the search found, and `find_related` to walk an
element's own `@implements` links to the code that already claims it.

Every statement about how the code behaves today MUST be followed by the
place you found it: the file path and the function or class. A "current
logic" part that describes behaviour without naming where you found it in
the code is not an acceptable proposal.

These tools only READ the repository; none of them writes or executes
anything."""


def code_check_prompt(
    code_tools: tuple[str, ...] = ANALYST_CODE_TOOLS,
    repo_tools: tuple[str, ...] = ANALYST_REPO_TOOLS,
) -> str:
    """The shared "check the code before writing a requirement" prompt block.

    Built from :data:`ANALYST_CODE_TOOLS`/:data:`ANALYST_REPO_TOOLS` the same
    way :func:`model_check_prompt` is built from :data:`READ_ONLY_TOOLS`, so
    the tools an analyst's prompt names and the tools its launch actually
    grants stay one definition (COM-442).
    """
    return _CODE_CHECK_TEMPLATE.format(
        code_tools=", ".join(f"`{t}`" for t in code_tools),
        repo_tools=", ".join(f"`{t}`" for t in repo_tools),
    )


#: :func:`code_check_prompt` over the default analyst code toolset — the
#: block an analyst role's system prompt embeds alongside
#: :data:`MODEL_CHECK_PROMPT`.
CODE_CHECK_PROMPT: str = code_check_prompt()

# ── The "no model tools in this run" block ─────────────────────────

#: What :data:`MODEL_CHECK_PROMPT` is replaced with when the role is
#: launched without MCP (COM-163). Names no tool: a prompt that lists
#: tools the run does not have is what makes a role "call" something that
#: isn't there and hand back a verdict built on an imagined result. The
#: last paragraph overrides the rest of the role's own brief, because the
#: brief is written for the normal case where the model is reachable.
NO_MODEL_TOOLS_PROMPT = """\
## The model is NOT reachable in this run

spec-editor's own server did not answer, so this run has NO access to the
project's model: you cannot search it, open an element, list an aspect,
follow its links, validate it or read its journal. There is nothing to
call. Never announce, plan, simulate or emit a call to any such tool, and
never present a result you did not receive as if you had.

Everything you may rely on is the text pasted into this prompt. Draw your
conclusions from it alone, and be explicit where it is not enough:
- where a rule below asks you to cite the search that proved something
  absent, write "model tools unavailable" in place of that citation;
- where the excerpt cannot settle a question, say what you would have had
  to look up and lower your confidence, rather than guessing.

This section overrides every other sentence in this prompt that assumes
the model can be read: ignore any instruction to check, search or read the
model before answering — for this run it is not possible."""


@implements("COM-163")
def system_prompt_for_access(
    system_text: str, *, mcp_available: bool, tools: tuple[str, ...] = READ_ONLY_TOOLS
) -> str:
    """The system prompt as it must be sent for this run's MCP access.

    With ``mcp_available=True`` the text is passed through unchanged: the
    role keeps the shared :data:`MODEL_CHECK_PROMPT` block naming the
    tools it really has. With ``mcp_available=False`` that block is
    replaced by :data:`NO_MODEL_TOOLS_PROMPT` — so the prompt that goes
    out carries neither the tool list nor the "check the model with the
    tools first" instruction, and says instead that the model cannot be
    read and the answer must rest on the passed text alone (COM-163).

    A prompt that never carried the block (a role-less call) is returned
    untouched: it promises nothing, so there is nothing to take back.


    """
    if mcp_available:
        return system_text
    block = model_check_prompt(tools)
    if block not in system_text:
        return system_text
    return system_text.replace(block, NO_MODEL_TOOLS_PROMPT)


# ── The coder role ─────────────────────────────────────────────────

#: Role names that mean "this launch writes code". Matched after
#: normalisation (lowercase, ``_`` → ``-``, a trailing ``-<n>`` slot
#: number dropped), so ``coding_agent``, ``Coder-2`` and ``developer``
#: all land here — see :func:`is_coder_role`.
CODER_ROLES: frozenset[str] = frozenset(
    {"coder", "coding", "coding-agent", "developer", "dev"}
)

#: The CLI's own tools the coder keeps *in addition to* the read-only
#: model tools (COM-155). ``--allowed-tools`` is a permission allowlist
#: over every tool, not just the MCP ones: listing only
#: ``mcp__spec-editor__*`` there would leave the coder unable to read or
#: edit a single file under ``--permission-prompts none``. Widening the
#: model allowlist is what's forbidden — keeping the code tools is not.
CODER_CODE_TOOLS: tuple[str, ...] = (
    "Read",
    "Glob",
    "Grep",
    "Edit",
    "Write",
    "Bash",
)
# Self-check (COM-258): a future edit to the tuple above that adds one of
# src.providers.coder_tool_policy.NON_INTERACTIVE_UNSAFE_TOOLS fails at
# import time rather than reaching a launched session.
assert_coder_toolset_safe(CODER_CODE_TOOLS, context="CODER_CODE_TOOLS")


#: Share of the turn budget after which the coder must stop researching and
#: start editing (COM-259).
CODER_EDIT_SWITCH_SHARE = 0.5

#: The three rules every coder system prompt carries (COM-259): one run does
#: both the research and the edits, waiting for an external performer is never
#: the plan, and past a share of the turn budget the run switches to edits.
CODER_RUN_RULES_PROMPT = f"""\
## Rules for this non-interactive run

- Research and edit in THIS run: do the code research and the edits now. Nothing
  that would answer later reaches you.
- Never present waiting for an external performer (a deferred wake-up, a
  background sub-agent, another executor) as your plan, and never end a turn
  expecting to be woken up.
- Once about {int(CODER_EDIT_SWITCH_SHARE * 100)}% of the turn budget is spent,
  stop searching and switch to edits with what you have already gathered."""


@implements("COM-259")
def build_coder_system_prompt(system_text: str) -> str:
    """``system_text`` with :data:`CODER_RUN_RULES_PROMPT` present exactly once."""
    if CODER_RUN_RULES_PROMPT in system_text:
        return system_text
    return (
        f"{system_text}\n\n{CODER_RUN_RULES_PROMPT}"
        if system_text
        else CODER_RUN_RULES_PROMPT
    )


def _role_name(role: str) -> str:
    """``role`` normalised: lowercase, ``_``/space → ``-``, slot number gone."""
    name = str(role or "").strip().lower().replace("_", " ").replace(" ", "-")
    head, _, tail = name.rpartition("-")
    if head and tail.isdigit():
        name = head
    return name


def is_coder_role(role: str) -> bool:
    """``True`` when ``role`` names the coder (``coder-2``, ``coding``, ...)."""
    return _role_name(role) in CODER_ROLES


# ── The judge role ─────────────────────────────────────────────────

#: Role names that mean "this launch judges an acceptance criterion".
#: Normalised the same way as :data:`CODER_ROLES` (see :func:`_role_name`).
#: ``tester-judge`` is the model-routing key COM-499 gives the judge,
#: independent of the agentic ``tester`` role; the older aliases are kept so
#: a caller spelling the role either way still gets the single-turn launch.
SINGLE_TURN_ROLES: frozenset[str] = frozenset(
    {"tester-judge", "judge", "acceptance-judge", "criterion-judge", "ac-judge"}
)


def is_single_turn_role(role: str) -> bool:
    """``True`` when ``role`` names the acceptance-criterion judge.

    A single-turn role gets no MCP config and no tools at all (COM-499): the
    provider is built the same way a plain role-less call is, whatever
    ``role`` is passed for model routing and journalling.
    """
    return _role_name(role) in SINGLE_TURN_ROLES


# ── The analyst role ───────────────────────────────────────────────

#: Role names that mean "this launch analyses sources into requirements".
#: Normalised the same way as :data:`CODER_ROLES` (see :func:`_role_name`);
#: covers both the literal ``analyst`` used by tests/composed roles and the
#: registry's own role names for the analyst seats (``agent-1``/``agent-2``,
#: ``analysis-coordinator``).
ANALYST_ROLES: frozenset[str] = frozenset(
    {"analyst", "agent-1", "agent-2", "analysis-coordinator"}
)


def is_analyst_role(role: str) -> bool:
    """``True`` when ``role`` names an analyst seat (COM-442)."""
    return _role_name(role) in ANALYST_ROLES


#: Roles that get the analyst's read-only code tools without being an analyst
#: seat: a role that checks statements about the code has to be able to read
#: the code. Filled by :func:`register_code_reader_role`.
_CODE_READER_ROLES: set[str] = set()


def register_code_reader_role(role: str) -> None:
    """Give ``role`` the analyst's read-only code tools (search and file read)."""
    name = _role_name(role)
    if name:
        _CODE_READER_ROLES.add(name)


def is_code_reader_role(role: str) -> bool:
    """``True`` for an analyst seat or a role registered to read the code."""
    name = _role_name(role)
    return name in ANALYST_ROLES or name in _CODE_READER_ROLES


# ── The planner role ───────────────────────────────────────────────

#: Spec-editor MCP tools the delivery coordinator gets besides the model
#: allowlist, to check a plan against the tree: list, search, read.
PLANNER_CODE_TOOLS: tuple[str, ...] = ("get_file_tree", "search_code", "read_file")

#: The CLI's own read-only tools it keeps too, so that no listing, read or
#: search is refused for want of permission. None writes or executes anything.
PLANNER_REPO_TOOLS: tuple[str, ...] = ("Read", "Glob", "Grep")


@implements("COM-2847")
def is_planner_role(role: str) -> bool:
    """``True`` when ``role`` names the delivery coordinator."""
    return _role_name(role) == "delivery-coordinator"


# ── The reengineer role ────────────────────────────────────────────

#: Spec-editor MCP tools the reengineer keeps on top of the read-only model
#: tools (COM-1703): it scans the code directory and writes confirmed
#: elements and links itself.
REENGINEER_TOOLS: tuple[str, ...] = (
    "get_file_tree",
    "search_code",
    "read_file",
    "write_element",
    "write_elements",
    "add_relationship",
    "get_project_info",
    "get_methodology",
    "search_symbol",
    "search_semantic",
    "coverage_divergence",
)

_reengineer_scope: ContextVar[dict | None] = ContextVar(
    "reengineer_scope", default=None
)
_mcp_task_id: ContextVar[str] = ContextVar("mcp_task_id", default="")


@contextmanager
@implements("COM-1369")
def mcp_task_scope(task_id: str):
    """Keep queue identity separate from the gateway's model-call run id."""
    token = _mcp_task_id.set(task_id)
    try:
        yield
    finally:
        _mcp_task_id.reset(token)


def mcp_launch_context() -> tuple[str, str, str]:
    """Identity and code root used to invalidate a persistent provider's config."""
    from src.journal.context import get_run_context

    scope = _reengineer_scope.get() or {}
    return (
        get_run_context().get("run_id") or "",
        _mcp_task_id.get() or scope.get("task_id", ""),
        scope.get("code_dir", ""),
    )


@contextmanager
@implements("COM-1703")
def reengineer_scope(code_dir: Path, task_id: str):
    """Carry the task's code root and identity into provider MCP launches."""
    token = _reengineer_scope.set({"code_dir": str(code_dir), "task_id": task_id})
    try:
        yield
    finally:
        _reengineer_scope.reset(token)


def is_reengineer_role(role: str) -> bool:
    """``True`` when ``role`` names the reengineer (COM-1703)."""
    return _role_name(role) == "reengineer"


# ── The analysis self-check ────────────────────────────────────────

#:
#: The spec-editor MCP tool a role that answers with an analysis document
#: calls on its own final document before answering: it runs the host's own
#: checks of that document and lists every violation, so an attempt is not
#: spent on a rule the host would reject it for. A server tool that reads
#: the model and changes nothing in it, so it joins ``allowed_tools``.
ANALYSIS_SELF_CHECK_TOOLS: tuple[str, ...] = ("check_analysis_doc",)

#: Roles that answer with an analysis document: the analyst seats above plus
#: the methodology's second analysis role, ``scenario_designer`` (normalised
#: the same way, see :func:`_role_name`).
ANALYSIS_DOC_ROLES: frozenset[str] = ANALYST_ROLES | {"scenario-designer"}


def is_analysis_doc_role(role: str) -> bool:
    """``True`` when ``role`` answers with an analysis document."""
    return _role_name(role) in ANALYSIS_DOC_ROLES


# ── Tool-call budget ───────────────────────────────────────────────

#: Default per-run cap on MCP tool calls (COM-157).
DEFAULT_TOOL_CALL_LIMIT = 30

#: Default per-run cost budget (USD) for reading the model. ``None``
#: disables the cost half of the guard and leaves only the call count.
DEFAULT_TOOL_COST_BUDGET_USD = 0.50

#: Returned to the agent in place of a tool result once the budget is
#: spent — a refusal, not an error: the agent is expected to answer from
#: the context it already collected.
TOOL_BUDGET_EXHAUSTED_MESSAGE = "tool budget exhausted, proceed with collected context"


@implements("COM-152")
class McpUnreachableError(ProviderError):
    """The project's own MCP server did not answer: a provider failure."""

    def __init__(self, message: str, *, url: str = "") -> None:
        super().__init__(
            ProviderErrorCode.TRANSPORT,
            message,
            provider="claude-code",
            detail="mcp_connect_failed",
        )
        self.url = url


def probe_http(url: str, timeout_s: float = HEALTH_TIMEOUT_S) -> bool:
    """Health-check an MCP HTTP endpoint. ``True`` iff it answers 2xx.

    ``GET /mcp`` is the MCP Streamable-HTTP health check served by
    ``src/mcp/server.py`` (``_handle_mcp_get`` — plain ``ok``). Never
    raises: any connection error, timeout or non-2xx status means "not
    there", which is the unreachable-server signal.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as response:
            return 200 <= int(response.status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


@implements("COM-2829", note="retry_mcp_during_restart.")
def answers_within(url: str, probe: Callable[[str], bool], bound_s: float) -> bool:
    """Probe ``url`` until it answers; ``False`` once ``bound_s`` has passed."""
    deadline = time.monotonic() + bound_s
    while not probe(url):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(MCP_RETRY_POLL_S, remaining))
    return True


@dataclass(frozen=True)
class McpAccess:
    """Resolved MCP access for one agent role launch.

    ``transport`` is ``"http"``, ``"stdio"`` or ``"none"``; with
    ``"none"``, ``config`` is ``None`` and ``warning`` carries the
    ``model access unavailable`` line for the run log.

    ``allowed_tools`` is the role's MCP allowlist: shared reads plus its
    role-specific tools. ``extra_allowed_tools`` are non-model tools the role
    keeps besides them — empty everywhere except the coder, which keeps
    :data:`CODER_CODE_TOOLS` (COM-155).

    ``url`` is the HTTP endpoint this resolution probed — the one in use
    with ``transport="http"``, and the one that stayed silent otherwise.
    It is what the ``mcp/access_resolved`` event reports (COM-162).
    """

    transport: str
    config: dict | None = None
    allowed_tools: tuple[str, ...] = READ_ONLY_TOOLS
    warning: str | None = None
    extra_allowed_tools: tuple[str, ...] = ()
    url: str = ""

    @property
    def available(self) -> bool:
        """``True`` when a transport was found and ``config`` is usable."""
        return self.transport != "none" and self.config is not None

    @property
    def tool_count(self) -> int:
        """How many tools the CLI is actually allowed to call.

        Zero without a transport: :meth:`cli_args` then passes no
        ``--allowed-tools`` at all, so the allowlist the run really got is
        empty regardless of what this object carries.
        """
        if not self.available:
            return 0
        return len(self.allowed_tools) + len(self.extra_allowed_tools)

    def tool_names(self) -> tuple[str, ...]:
        """Allowlist in the CLI's ``mcp__<server>__<tool>`` naming."""
        return tuple(f"mcp__{MCP_SERVER_NAME}__{name}" for name in self.allowed_tools)

    @implements("COM-311")
    def cli_args(self) -> list[str]:
        """The whole MCP block of the ``claude`` command line.

        ``--mcp-config``/``--allowed-tools``/``--disallowed-tools``/
        ``--strict-mcp-config`` (the shared coding.disallowed_tools list,
        COM-258), in that order — the three always travel together, which is why
        ``--strict-mcp-config`` is emitted here and not bolted on by each
        caller: the flag restricts the run to the servers of
        ``--mcp-config``, so passing it without one is what silently
        leaves a role with no tools at all (COM-155, COM-311).

        Empty when no transport is available — never a lone
        ``--strict-mcp-config``. What the caller does with that emptiness
        is its own decision: launch without MCP (and log :attr:`warning`),
        or refuse the run.


        """
        if not self.available:
            return []
        return [
            "--mcp-config",
            json.dumps(self.config, separators=(",", ":"), sort_keys=True),
            "--allowed-tools",
            ",".join((*self.tool_names(), *self.extra_allowed_tools)),
            "--disallowed-tools",
            ",".join(NON_INTERACTIVE_UNSAFE_TOOLS),
            "--strict-mcp-config",
        ]


def http_config(
    url: str,
    headers: dict[str, str] | None = None,
) -> dict:
    """``--mcp-config`` payload for the project's registry HTTP endpoint."""
    server: dict = {"type": "http", "url": url}
    if headers:
        server["headers"] = dict(headers)
    return {"mcpServers": {MCP_SERVER_NAME: server}}


@implements("COM-1369")
def registry_engine(project_path: str | Path | None) -> tuple[str, dict] | None:
    """``(project key, record)`` of the registry record owning ``project_path``."""
    if not project_path:
        return None
    from src.config.project_registry import project_list, registry_home

    resolved = str(Path(project_path).resolve())
    for key, record in project_list(registry_home()).items():
        if record.get("path") == resolved:
            return key, record
    return None


def require_registry_engine(project_path: str | Path | None) -> tuple[str, dict]:
    """Refuse an unregistered run before contacting a provider or transport."""
    if not project_path:
        raise McpAccessError(
            f"{MODEL_ACCESS_UNAVAILABLE}: run project is not specified — run refused"
        )
    engine = registry_engine(project_path)
    if engine is None:
        raise McpAccessError(
            f"{MODEL_ACCESS_UNAVAILABLE}: no registry record for project "
            f"'{Path(project_path).resolve()}' — run refused"
        )
    return engine


@implements("COM-1369")
def registry_headers(key: str, role: str, run_id: str, task_id: str) -> dict[str, str]:
    """The headers the engine checks on every call (``serve_single_project``)."""
    return {
        "X-Project-Key": key,
        "X-Agent-Role": role,
        "X-Run-Id": run_id,
        "X-Task-Id": task_id,
    }


@implements("ENT-007", "COM-110")
def role_permissions(
    project_path: str | Path | None,
    role: str,
) -> RolePermissions | None:
    """The derived rights of ``role``, or ``None`` when it is not composed.

    The bridge between ENT-007's derivation
    (:func:`src.delegation.role_permissions.runtime_permissions`) and a
    launch: a composed role's tools come from its catalog skills and the
    project's prohibitions, so both are read off the project rather than
    taken from whoever is starting the run. The same read brings COM-110's
    remaining layers with it — the parent chain, the structural type's own
    prohibitions and the methodology's restriction on top — because they are
    resolved off the project too, and a record edited to drop one is
    therefore no lighter here than it was when it was composed.

    Without a ``project_path`` there is no project to read a composed
    record from, so nothing is derived. The launch itself requires a
    registered project before reaching permission derivation.

    Imported lazily: the delegation package reads the project's YAML and
    pulls in the skills registry, which a plain role-less provider launch
    has no use for.



    """
    if not project_path or not role:
        return None
    from src.delegation.role_permissions import runtime_permissions

    return runtime_permissions(project_path, role)


@implements(
    "COM-1369",
    "COM-1703",
    "ENT-007",
    "COM-110",
    "COM-258",
    "COM-311",
    "COM-2829",
    "COM-2847",
)
def build_mcp_access(
    project_path: str | Path | None = None,
    *,
    role: str = "",
    http_probe: Callable[[str], bool] | None = None,
    permissions: RolePermissions | None = None,
    run_id: str = "",
    task_id: str = "",
    code_dir: str | Path | None = None,
) -> McpAccess:
    """Resolve MCP access for an agent role launch (COM-152).

    When the run's project has an installation registry record, the engine
    address comes from :func:`src.dispatcher.resolve_engine_url` (the same
    resolver the dispatcher uses; the record needs no ``engine_url``) and the
    payload is that URL plus the project key, role, run id and task id
    headers (COM-1369).



    A project without a registry record raises :class:`McpAccessError`
    before probing either transport, so callers cannot launch it without MCP.

    One shared config for every role: the project's registry HTTP endpoint,
    health-checked. An unreachable server raises :class:`McpUnreachableError`
    (a provider failure) - no stdio server, no launch without MCP. For a coder
    role the check is first retried for ``Settings.mcp_retry_bound_s``, so a
    restarting server does not end the run (COM-2829).

    ``project_path`` is explicit or comes from the current gateway run.
    A missing project refuses access with a reason. ``http_probe`` exists for tests.

    Both halves of the tool surface — the shared read-only model allowlist
    and the coder's code tools — are intersected with the launching role's
    derived permissions when it is a composed role (ENT-007): a composed
    role runs with the tools of its catalog skills and nothing beyond, and
    a tool the project prohibits is gone whichever skill granted it.
    ``permissions`` is that derived set for a caller that already holds it;
    by default it is read off the project (:func:`role_permissions`), and a
    declared role resolves to none and is launched with the shared
    allowlist unchanged.

    That intersection is also where COM-110's inherited prohibitions and the
    methodology's restriction layer take effect on a real launch: they are
    already subtracted from
    :attr:`~src.delegation.role_permissions.RolePermissions.allowed`, and
    :meth:`~src.delegation.role_permissions.RolePermissions.filter` is
    narrowing-only, so no skill and no caller can hand back a tool the
    structural type, a parent role or the methodology took away.




    """
    from src.journal.context import get_run_context

    project_path = project_path or get_run_context().get("project_path")
    key, record = require_registry_engine(project_path)
    assert project_path is not None  # require_registry_engine refuses an empty path
    http_check = http_probe or probe_http
    context_run, context_task, _ = mcp_launch_context()
    run_id = run_id or context_run
    task_id = task_id or context_task
    # Same model allowlist for everyone; the coder additionally keeps the
    # CLI's code tools (COM-155).
    allowed = READ_ONLY_TOOLS
    extra: tuple[str, ...] = ()
    if is_coder_role(role):
        extra = CODER_CODE_TOOLS
    elif is_code_reader_role(role):
        # COM-442: the analyst names real code locations in "current logic" —
        # search_code/search_semantic join the model allowlist (they are
        # spec-editor MCP tools like the rest of it), Read is the CLI's own
        # file-read tool, kept in extra like the judge's repo tools.
        allowed = READ_ONLY_TOOLS + ANALYST_CODE_TOOLS
        extra = ANALYST_REPO_TOOLS
    elif is_planner_role(role):
        # COM-2847: the planner lists, reads and searches the repository.
        allowed = READ_ONLY_TOOLS + PLANNER_CODE_TOOLS
        extra = PLANNER_REPO_TOOLS
    if is_reengineer_role(role):
        # COM-1703: own allowlist, code tools scoped to the code directory.
        allowed = tuple(dict.fromkeys(READ_ONLY_TOOLS + REENGINEER_TOOLS))
        scope = _reengineer_scope.get() or {}
        code_dir = code_dir or scope.get("code_dir") or Path(project_path).resolve()
        code_dir = Path(code_dir)
        if not code_dir.is_absolute():
            code_dir = Path(project_path) / code_dir
        code_dir = code_dir.resolve()
        task_id = task_id or scope.get("task_id", "")
        run_id = run_id or task_id
    if is_analysis_doc_role(role):
        # The analysis self-check: the role runs the host's own checks on
        # its final document before answering.
        allowed = allowed + ANALYSIS_SELF_CHECK_TOOLS

    # A composed role holds only what its skills grant: deny wins over both
    # lists, and neither can gain a tool here (ENT-007).
    rights = permissions
    if rights is None:
        rights = role_permissions(project_path, role)
    if rights is not None:
        allowed = rights.filter(allowed)
        extra = rights.filter(extra)

    # COM-258: whatever produced `extra` — the hardcoded tuple above or a
    # composed role's derived rights — the tools actually about to reach
    # this coder session's `--allowed-tools` are checked one more time
    # right here, at the one point every caller of this function shares.
    if is_coder_role(role):
        assert_coder_toolset_safe(extra, context=f"coder role {role!r}")

    # Both transports use the same registered project and launch identity.
    from src.dispatcher import resolve_engine_url

    url = f"{resolve_engine_url(project_path, record)}/mcp"
    headers = registry_headers(key, role, run_id, task_id)
    if is_reengineer_role(role):
        headers["X-Code-Dir"] = str(code_dir)
    if is_coder_role(role):
        answered = answers_within(url, http_check, Settings().mcp_retry_bound_s)
    else:
        answered = http_check(url)
    if answered:
        return McpAccess(
            transport="http",
            config=http_config(url, headers),
            allowed_tools=allowed,
            extra_allowed_tools=extra,
            url=url,
        )

    raise McpUnreachableError(
        f"{MODEL_ACCESS_UNAVAILABLE}: the project's spec-editor server did not answer on "
        f"{url} — run failed, no stdio server started and no run without MCP",
        url=url,
    )


#: Journal kind of one counted MCP connect failure per run (COM-152).
MCP_CONNECT_FAILURE_KIND = "mcp/connect_failure"


@implements("COM-152")
def emit_mcp_connect_failure(
    error: McpUnreachableError,
    *,
    role: str,
    project_path: str | Path | None = None,
) -> None:
    """Journal one MCP connect failure of a run (COM-152)."""
    from src.tracing import emit_op_event

    emit_op_event(
        MCP_CONNECT_FAILURE_KIND,
        "error",
        MCP_CONNECT_FAILURE_KIND,
        {"role": role, "url": error.url},
        project_path=project_path,
        element_id="COM-152",
        delivery=True,
        operation="fail_fast_on_unreachable_server",
        outcome="error",
    )


#: Journal kind for :func:`emit_mcp_access_resolved` (COM-162). The kind
#: pattern is ``<namespace>/<name>`` (``src.journal.models``), so the
#: requirement's ``mcp_access_resolved`` is spelled with the namespace
#: split out.
MCP_ACCESS_RESOLVED_KIND = "mcp/access_resolved"


@implements("COM-162")
def emit_mcp_access_resolved(
    access: McpAccess,
    *,
    role: str,
    project_path: str | Path | None = None,
) -> None:
    """Record one resolution of MCP access for an agent role (COM-162).

    The single place the outcome of :func:`build_mcp_access` is written
    down — structured log plus one ``mcp/access_resolved`` journal event
    carrying the role, whether the model was reachable, the endpoint that
    was probed and the size of the allowlist the CLI actually gets. The
    caller (``ClaudeCodeProvider.resolve_mcp_access``) calls this exactly
    once per provider, so a reused provider does not emit a second event.

    Best-effort, like every journal producer: ``journal_emit`` never
    raises, and a run is never failed for a missing event.


    """
    payload = {
        "role": role,
        "available": access.available,
        "url": access.url,
        "tool_count": access.tool_count,
        "transport": access.transport,
    }
    logger.info("mcp_access_resolved", **payload)

    from src.tracing import emit_op_event

    emit_op_event(
        MCP_ACCESS_RESOLVED_KIND,
        "info",
        MCP_ACCESS_RESOLVED_KIND,
        payload,
        project_path=project_path,
        element_id="COM-162",
        delivery=True,
        operation=MCP_ACCESS_RESOLVED_KIND,
        outcome="ok",
    )


@dataclass
class ToolCallBudget:
    """Per-run guard over an agent's MCP tool calls (COM-157).

    Counts calls and accumulated cost; once either limit is reached every
    further :meth:`request` is refused with
    :data:`TOOL_BUDGET_EXHAUSTED_MESSAGE` and :attr:`exhausted` flips to
    ``True``. Nothing here raises — the run keeps going and has to produce
    its result from the context collected so far; :meth:`run_record` is
    what tells a truncated analysis from a complete one afterwards.
    """

    max_calls: int = DEFAULT_TOOL_CALL_LIMIT
    max_cost_usd: float | None = DEFAULT_TOOL_COST_BUDGET_USD
    calls: int = 0
    spent_usd: float = 0.0
    exhausted: bool = False

    def request(self, tool_name: str = "", *, cost_usd: float = 0.0) -> str | None:
        """Ask to make one tool call.

        Returns ``None`` when the call is allowed (and books it against the
        budget), or the refusal message once the call limit or the cost
        budget is spent. ``cost_usd`` is this call's known cost, when the
        caller has it up front; otherwise charge it afterwards with
        :meth:`charge`.
        """
        if self._over_limit():
            self.exhausted = True
            logger.warning(
                "tool_budget_exhausted",
                tool=tool_name,
                calls=self.calls,
                max_calls=self.max_calls,
                spent_usd=round(self.spent_usd, 6),
            )
            return TOOL_BUDGET_EXHAUSTED_MESSAGE

        self.calls += 1
        self.charge(cost_usd)
        return None

    def charge(self, cost_usd: float) -> None:
        """Add the cost of a call whose price was only known afterwards."""
        if cost_usd > 0:
            self.spent_usd += cost_usd

    def run_record(self) -> dict:
        """Budget block for the run record — including the exhaustion flag."""
        return {
            "tool_calls": self.calls,
            "tool_call_limit": self.max_calls,
            "tool_cost_usd": round(self.spent_usd, 6),
            "tool_cost_budget_usd": self.max_cost_usd,
            "tool_budget_exhausted": self.exhausted,
        }

    def _over_limit(self) -> bool:
        if self.calls >= self.max_calls:
            return True
        return self.max_cost_usd is not None and self.spent_usd >= self.max_cost_usd


def _code_relative(path: str, code_root: Path) -> str | None:
    """``path`` as a posix path relative to ``code_root``; None when outside it."""
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            return candidate.resolve().relative_to(code_root.resolve()).as_posix()
        except ValueError:
            return None
    normal = posixpath.normpath(path.replace("\\", "/"))
    if normal == ".." or normal.startswith("../"):
        return None
    return normal


_TEST_WALK_SKIP = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "target",
        ".next",
    }
)


def _is_test_file(name: str) -> bool:
    stem = name.split(".", 1)[0]
    return (
        stem.startswith("test_")
        or stem.endswith("_test")
        or ".test." in name
        or ".spec." in name
    )


def _test_backed(relative: str, root: Path) -> bool:
    """A test backs ``relative``: it is a test file, or one named for it exists."""
    name = posixpath.basename(relative)
    if _is_test_file(name) or any(
        f"/{d}/" in f"/{relative}" for d in ("tests", "test")
    ):
        return True
    stem = name.split(".", 1)[0]
    wanted = {f"test_{stem}", f"{stem}_test"}
    for _dir, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _TEST_WALK_SKIP]
        for f in files:
            if f.split(".", 1)[0] in wanted or f.startswith(
                (f"{stem}.test.", f"{stem}.spec.")
            ):
                return True
    return False


# The statuses a reengineer run writes (COM-2295); the shipped reengineer
# SKILL.md names exactly these, and a test keeps the two in step.
REENGINEER_STATUS_TESTED = "tested"
REENGINEER_STATUS_REVIEWED = "reviewed"


@implements("COM-2295", note="assign_recovered_confidence: never ``confirmed``")
def reengineer_evidence_grade(
    provenance_source: str, read_paths: set[str], code_root: Path | None = None
) -> tuple[str, float]:
    """Status and confidence of a recovered element from its evidence.

    (only the live-signal rule sets it). Read paths and the ``file:line``
    source are both resolved to the form relative to ``code_root``.
    ``tested`` (0.9) when that file exists under the code root, was read in
    this run and a test backs it; ``reviewed`` (0.7) when it was read but no
    test backs it; otherwise (including a source that resolves to no file)
    ``reviewed`` with the lowest confidence (0.5).
    """
    root = (code_root or Path.cwd()).resolve()
    source = (
        provenance_source.rsplit(":", 1)[0]
        if ":" in provenance_source
        else provenance_source
    )
    relative = _code_relative(source.strip(), root)
    if not relative or not (root / relative).is_file():
        return REENGINEER_STATUS_REVIEWED, 0.5
    read = {r for r in (_code_relative(str(p), root) for p in read_paths) if r}
    if relative not in read:
        return REENGINEER_STATUS_REVIEWED, 0.5
    if _test_backed(relative, root):
        return REENGINEER_STATUS_TESTED, 0.9
    return REENGINEER_STATUS_REVIEWED, 0.7
