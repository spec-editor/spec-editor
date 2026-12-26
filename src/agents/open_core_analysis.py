"""Open-core analysis of a source by analyst agents (no plugin import).





``run_open_core_analysis`` runs the analyst agents on a source, lets the
coordinator merge their documents by consensus, cross-validates every
document, applies the agreed analysis document to the model and puts the
questions for the human into the Inbox. It reads the model through the
storage adapter only: the code index tools and ``search_semantic`` are not
needed, so their absence changes nothing.

``ANALYSIS_TOOL_DEFS`` / ``build_analysis_handlers`` are the open-core
``check_analysis_doc``, ``notify_analysts_confirmed`` and ``request_helper``
tools served by the MCP server in the oss profile.

``run_open_core_reengineer`` runs the same agent runner over the code of a
folder, phase by phase, with tools that read the code and write the model;
each answer is written into the model as it arrives.
"""

from __future__ import annotations

import ast
import asyncio
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from src.agents.reengineer_coverage import MAX_PASSES
from src.providers.base import ToolDef
from src.providers.base import make_tool_params as _params
from src.providers.shared_env_guard import shared_env_change, shared_env_message
from src.tracing import implements, implements_module

implements_module("COM-1950", "COM-1951", "COM-2451")


#: An analyst agent: ``(analyst_name, context) -> analysis document``.
AnalystRunner = Callable[[str, dict], Awaitable[dict]]

DEFAULT_ANALYSTS = ("analyst-1", "analyst-2", "analyst-3")
COORDINATOR = "analysis-coordinator"

ANALYSIS_TOOL_DEFS: list[ToolDef] = [
    ToolDef(
        name="check_analysis_doc",
        description=(
            "Check an analysis document (elements, links, questions) against the "
            "model and list every violation. Changes nothing."
        ),
        parameters=_params(
            {"doc": {"type": "object", "description": "The analysis document"}},
            ["doc"],
        ),
    ),
    ToolDef(
        name="notify_analysts_confirmed",
        description=(
            "Ask the analysts to check that the fix of every confirmed SRC-BUG-* "
            "is recorded in the requirements (puts a question in the Inbox)."
        ),
        parameters=_params({}),
    ),
    ToolDef(
        name="request_helper",
        description="Request a helper analyst for a specific task.",
        parameters=_params(
            {"role": {"type": "string"}, "task": {"type": "string"}},
            ["role", "task"],
        ),
    ),
]


def list_analysis_tools() -> list[str]:
    """Names of the open-core analysis tools."""
    return [t.name for t in ANALYSIS_TOOL_DEFS]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _key(el: dict) -> tuple[str, str, str]:
    return (
        el.get("aspect", ""),
        el.get("element_type", ""),
        _norm(el.get("title", "")),
    )


_PASSED_OPTIONS = ("-rA", "-rP", "-v")


@implements("COM-1981", note="MOD-001.refuse_unreachable_passed_match")
def _unreachable_passed_match(criterion: Any) -> str:
    """The missing pytest option when ``criterion`` expects a PASSED line that
    its pytest command never prints, else ``""``.


    """
    if not isinstance(criterion, dict) or criterion.get("kind") != "deterministic":
        return ""
    command = str(criterion.get("command") or "")
    if "PASSED" not in str(criterion.get("match") or "") or not re.search(
        r"\bpytest\b", command
    ):
        return ""
    tokens = command.split()
    for tok in tokens:
        if tok in ("-v", "-vv", "-rA", "-rP") or (
            re.fullmatch(r"-r[a-zA-Z]*[AP][a-zA-Z]*", tok)
        ):
            return ""
    return "-rA, -rP or -v"


@implements("COM-2276", note="MOD-011.flag_contradicting_criterion")
def _kept_criterion_of_deprecated(el: dict) -> list[str]:
    """Ids of criteria a deprecated element keeps (acceptance_mode is not
    ``replace``), which would still assert the behaviour the analysis retires.


    """
    if el.get("status") != "deprecated" or el.get("acceptance_mode") == "replace":
        return []
    crits = el.get("acceptance") or el.get("acceptance_criteria") or []
    return [
        str(c.get("id") or f"acceptance[{j}]")
        for j, c in enumerate(crits)
        if isinstance(c, dict)
    ]


@implements("COM-2031")
def check_analysis_doc(storage: Any, doc: dict) -> dict:
    """List every violation of ``doc``; nothing is written."""
    violations: list[str] = []
    if not isinstance(doc, dict):
        return {"status": "error", "ok": False, "violations": ["doc must be an object"]}
    titles: set[str] = set()
    for i, el in enumerate(doc.get("elements") or []):
        for field in ("aspect", "element_type", "title"):
            if not el.get(field):
                violations.append(f"elements[{i}]: '{field}' is required")
        titles.add(_norm(el.get("title", "")))
        for j, crit in enumerate(
            el.get("acceptance") or el.get("acceptance_criteria") or []
        ):
            if isinstance(crit, dict) and crit.get("kind") == "deterministic":
                bad_cmd = shared_env_change(str(crit.get("command") or ""))
                if bad_cmd:
                    name = crit.get("id") or f"acceptance[{j}]"
                    violations.append(
                        f"elements[{i}]: criterion {name}: {shared_env_message(bad_cmd)}"
                    )
            missing = _unreachable_passed_match(crit)
            if missing:
                name = crit.get("id") or f"acceptance[{j}]"
                violations.append(
                    f"elements[{i}]: criterion {name} expects a PASSED line but its pytest "
                    f"command has none of {missing}"
                )
        stale = _kept_criterion_of_deprecated(el)
        if stale:
            violations.append(
                f"elements[{i}]: deprecated element keeps criteria {stale} without "
                f"acceptance_mode replace; retire or rewrite them"
            )
        for ref in el.get("derived_from") or []:
            if not storage.exists(ref):
                violations.append(f"elements[{i}]: derived_from '{ref}' does not exist")
    for i, link in enumerate(doc.get("links") or []):
        if not link.get("rel_type"):
            violations.append(f"links[{i}]: 'rel_type' is required")
        for end in ("source", "target"):
            ref = link.get(end, "")
            if not ref:
                violations.append(f"links[{i}]: '{end}' is required")
            elif _norm(ref) not in titles and not storage.exists(ref):
                violations.append(
                    f"links[{i}]: {end} '{ref}' is neither an element of the doc nor in the model"
                )
    for i, q in enumerate(doc.get("questions") or []):
        if not q.get("question") or not q.get("options"):
            violations.append(
                f"questions[{i}]: 'question' and non-empty 'options' are required"
            )
    return {"status": "ok", "ok": not violations, "violations": violations}


def _consensus(docs: dict[str, dict]) -> tuple[dict, list[dict]]:
    """Merge the valid docs: an element or link proposed by a majority of
    analysts is agreed; the rest becomes a question for the human."""
    quorum = len(docs) // 2 + 1
    votes: dict[tuple, list[tuple[str, dict]]] = {}
    link_votes: dict[tuple, list[tuple[str, dict]]] = {}
    for name, doc in docs.items():
        for el in doc.get("elements") or []:
            votes.setdefault(_key(el), []).append((name, el))
        for link in doc.get("links") or []:
            k = (_norm(link["source"]), link["rel_type"], _norm(link["target"]))
            link_votes.setdefault(k, []).append((name, link))
    elements = [v[0][1] for v in votes.values() if len(v) >= quorum]
    links = [v[0][1] for v in link_votes.values() if len(v) >= quorum]
    questions = [q for d in docs.values() for q in d.get("questions") or []]
    for v in votes.values():
        if len(v) < quorum:
            el = v[0][1]
            questions.append(
                {
                    "question": (
                        f"Analysts disagree: should the {el.get('element_type')} "
                        f"«{el.get('title')}» be added? Proposed by "
                        f"{', '.join(n for n, _ in v)} only."
                    ),
                    "options": ["add", "skip"],
                }
            )
    return {"elements": elements, "links": links, "questions": questions}, questions


@implements(
    "COM-384.classify_module_ownership",
    "COM-2780",
    "COM-2787",
    "COM-2967",
    silent=True,
)
async def apply_analysis_doc(
    storage: Any,
    methodology: Any,
    doc: dict,
    source_id: str,
    project_path: str,
    *,
    require_estimate: bool = True,
    reengineer_code_dir: Path | None = None,
) -> dict:
    """Write the elements and links of ``doc`` into the model and the
    questions into the Inbox.

    """
    from src.agents.questions import QuestionList, QuestionWithoutOptionsError
    from src.agents.reengineer_coverage import (
        find_existing_element_for_reengineer,
        guard_reengineer_write,
    )
    from src.agents.tools import add_relationship_tool, write_element_tool
    from src.config.project_identity import caller_identity
    from src.journal.context import run_context, status_provenance

    identity = caller_identity(project_path) if project_path else {}
    ids: dict[str, str] = {}
    written: list[str] = []
    merged: list[str] = []
    failed: list[Any] = []
    for el in doc.get("elements") or []:
        el_id = str(el.get("id") or "")
        el_status: str | None = el.get("status")
        el_content = el.get("content", "")
        el_intent = "create"
        prov_source = el.get("provenance_source") or None
        prov_sources = el.get("provenance_sources") or None
        prov_symbol = el.get("provenance_symbol") or None
        prov_symbols = el.get("provenance_symbols") or None
        if reengineer_code_dir is not None:
            anchor = anchor_reengineer_element(
                code_dir=reengineer_code_dir,
                provenance_source=prov_source,
                provenance_sources=prov_sources,
                provenance_symbol=prov_symbol,
                provenance_symbols=prov_symbols,
                title=str(el.get("title") or ""),
                element_type=str(el.get("element_type") or ""),
            )
            prov_source = anchor["provenance_source"] or None
            prov_sources = anchor["provenance_sources"] or None
            prov_symbol = anchor["provenance_symbol"] or None
            prov_symbols = anchor["provenance_symbols"] or None
            existing = find_existing_element_for_reengineer(
                storage,
                element_id=el_id,
                aspect=str(el.get("aspect") or ""),
                title=str(el.get("title") or ""),
            )
            guard = guard_reengineer_write(
                existing=existing,
                requested_status=el_status,
                title=str(el.get("title") or ""),
                content=str(el_content or ""),
                provenance_source=prov_source,
                provenance_sources=prov_sources,
                change_reason=str(el.get("change_reason") or el.get("note") or ""),
                change_evidence=str(el.get("change_evidence") or ""),
                code_dir=reengineer_code_dir,
            )
            if not guard["ok"]:
                failed.append(
                    {
                        "title": el.get("title") or el_id,
                        "message": guard["error"],
                    }
                )
                continue
            el_status = guard["status"]
            if guard["changed_fields"]:
                el_content = guard["content"]
            if el_id and existing is not None:
                el_intent = "update"
        actor_cm = (
            run_context(agent="agent:reengineer")
            if reengineer_code_dir is not None and not status_provenance()["actor"]
            else nullcontext()
        )
        with actor_cm:
            res = await write_element_tool(
                storage,
                methodology,
                id=el_id if el_intent == "update" else "",
                # a parent: an earlier element of the doc (by title) or a model id
                parent=ids.get(_norm(el.get("parent") or ""), el.get("parent")) or None,
                aspect=el["aspect"],
                element_type=el["element_type"],
                title=el["title"],
                content=el_content,
                status=el_status,
                provenance_source=prov_source,
                provenance_sources=prov_sources,
                provenance_symbol=prov_symbol,
                provenance_symbols=prov_symbols,
                derived_from=list(
                    dict.fromkeys(
                        [
                            *(el.get("derived_from") or []),
                            *([source_id] if source_id else []),
                        ]
                    )
                )
                or None,
                intent=el_intent,
                project_key=identity.get("project_key"),
                project_path=project_path or None,
                require_estimate=require_estimate,
            )
        if res.get("status") == "ok" and res.get("element_id"):
            ids[_norm(el["title"])] = res["element_id"]
            # COM-521: a create merged by title answers the existing id.
            (merged if res.get("merged") else written).append(res["element_id"])
        else:
            failed.append({"title": el["title"], "message": res.get("message", "")})
    linked = 0
    for link in doc.get("links") or []:
        src = ids.get(_norm(link["source"]), link["source"])
        dst = ids.get(_norm(link["target"]), link["target"])
        res = await add_relationship_tool(
            storage, src, link["rel_type"], dst, methodology=methodology
        )
        if res.get("status") == "ok":
            linked += 1
        else:
            failed.append(
                {
                    "link": f"{src} {link['rel_type']} {dst}",
                    "message": res.get("message", ""),
                }
            )
    asked = 0
    if project_path:
        ql = QuestionList(Path(project_path))
        for q in doc.get("questions") or []:
            try:
                ql.ask(
                    agent=COORDINATOR,
                    question=q["question"],
                    options=[
                        q["options"][0],
                        *q["options"][1:],
                    ],  # COM-1139: never empty
                    context={"element_ids": [source_id] if source_id else []},
                    source=source_id or COORDINATOR,
                    audience="owner",
                )
                asked += 1
            except (QuestionWithoutOptionsError, IndexError):
                continue
    return {
        "written": written,
        "merged": merged,
        "links": linked,
        "questions": asked,
        "failed": failed,
    }


@implements("COM-2875")
async def run_open_core_analysis(
    storage: Any,
    methodology: Any,
    source_id: str,
    run_analyst: AnalystRunner,
    project_path: str = "",
    analysts: tuple[str, ...] = DEFAULT_ANALYSTS,
) -> dict:
    """Analyse ``source_id``: analysts → coordinator consensus →
    cross-validation → apply. ``run_analyst`` is the agent runner."""
    source = storage.read_element(source_id)
    context = {
        "source_id": source_id,
        "source_title": source.title,
        "source_text": getattr(source, "content", "") or "",
        "existing": [f"{s.id} {s.title}" for s in storage.list_all()],
        "project_path": project_path,
    }
    raw = await asyncio.gather(
        *(run_analyst(name, context) for name in analysts), return_exceptions=True
    )
    docs: dict[str, dict] = {}
    rejected: dict[str, list[str]] = {}
    for name, doc in zip(analysts, raw, strict=True):
        if isinstance(doc, BaseException):
            rejected[name] = [f"analyst failed: {doc}"]
            continue
        check = check_analysis_doc(storage, doc)  # cross-validation of each document
        if check["ok"]:
            docs[name] = doc
        else:
            rejected[name] = check["violations"]
    if not docs:
        from src.providers.errors import provider_unavailable_message

        for error in raw:
            if isinstance(error, BaseException) and provider_unavailable_message(error):
                raise error
        return {
            "status": "error",
            "message": "no analyst produced a valid document",
            "rejected": rejected,
        }
    merged, _ = _consensus(docs)
    applied = await apply_analysis_doc(
        storage, methodology, merged, source_id, project_path
    )
    return {"status": "ok", "source_id": source_id, "rejected": rejected, **applied}


_MAX_TOOL_TURNS = 40


@implements("COM-2815.run_reengineer_in_process")
def provider_analyst(provider: Any) -> AnalystRunner:
    """An analyst agent backed by the user's own LLM ``provider``.

    A context with ``tools`` and ``call_tool`` lets a provider that supports
    tool calling use them until it gives its final answer, which may then be
    prose (an empty document). Any other call is answered with one JSON document.

    """
    import json

    from src.llm.gateway import LlmGateway
    from src.llm.llm_run_recorder import LlmRunRecorder
    from src.providers.base import Message, MessageRole

    async def run(name: str, context: dict) -> dict:
        tools = context.get("tools")
        if tools and not provider.supports_tools():
            tools = None
        prompt = (
            f"You are {name}. Analyse the source below and answer with one JSON "
            'object {"elements": [{aspect, element_type, title, content, parent}], '
            '"links": [{source, rel_type, target}], '
            '"questions": [{question, options}]}.\n\n'
            f"Source {context['source_id']} {context['source_title']}:\n"
            f"{context['source_text']}\n\nExisting elements:\n"
            + "\n".join(context["existing"])
        )
        if tools:
            prompt += (
                "\n\nUse the tools to read the code and to write the model; "
                "answer {} when everything is written with the tools."
            )
        messages = [Message(role=MessageRole.USER, content=prompt)]
        extra = {"tools": tools} if tools else {}
        raw_project = context.get("project_path") or None
        project_dir = (
            raw_project
            if raw_project and (Path(raw_project) / "project.yaml").is_file()
            else None
        )
        recorder = (
            LlmRunRecorder(Path(raw_project) / "logs" / "llm-runs")
            if raw_project and project_dir is None
            else None
        )
        with LlmGateway(project_path=project_dir, recorder=recorder).run(
            name, agent=name, provider=provider
        ) as gateway_run:
            for _ in range(_MAX_TOOL_TURNS):
                resp = await gateway_run.complete(messages, max_tokens=8192, **extra)
                if not (tools and resp.tool_calls):
                    break
                messages.append(
                    Message(
                        role=MessageRole.ASSISTANT,
                        content=resp.content or "",
                        tool_calls=resp.tool_calls,
                        response_items=resp.response_items,
                        reasoning_content=resp.reasoning_content,
                    )
                )
                for call in resp.tool_calls:
                    result = await context["call_tool"](call.name, call.arguments)
                    messages.append(
                        Message(
                            role=MessageRole.TOOL,
                            content=json.dumps(result, ensure_ascii=False, default=str),
                            tool_call_id=call.id,
                            name=call.name,
                        )
                    )
            else:
                raise ValueError(f"no final answer after {_MAX_TOOL_TURNS} tool turns")
        text = (resp.content or "").strip()
        if tools and "{" not in text:
            return {}
        return json.loads(text[text.find("{") : text.rfind("}") + 1])

    return run


_CODE_SUFFIXES = frozenset(
    {
        ".c",
        ".cpp",
        ".cs",
        ".go",
        ".h",
        ".java",
        ".js",
        ".jsx",
        ".kt",
        ".php",
        ".py",
        ".rb",
        ".rs",
        ".sql",
        ".svelte",
        ".swift",
        ".ts",
        ".tsx",
        ".vue",
    }
)
_BUILD_FILES = frozenset(
    {
        "Makefile",
        "docker-compose.yaml",
        "docker-compose.yml",
        "go.mod",
        "package.json",
        "pyproject.toml",
    }
)
_FILE_CHARS = 20_000
_BATCH_CHARS = 60_000
_SEARCH_HITS = 100

#: The phases of a reengineer run in their order, each with what it models.
#: The task of a connectivity pass; not a selectable phase (COM-2824).
_CONNECTIVITY_TASK = (
    "relationships between existing elements of different aspects, and the "
    "elements still missing; nothing is deleted."
)

#: The task of an unnamed-source-files pass; not a selectable phase.
_UNNAMED_FILES_TASK = (
    "unnamed non-test source files by merging them into existing elements "
    "or adding missing elements; nothing is deleted."
)

#: The task of a quality-gap pass; not a selectable phase (COM-2994).
_QUALITY_GAPS_TASK = (
    "quality-metric gaps in the existing model (missing links, valid code "
    "references, or unnamed source files); nothing is deleted."
)

REENGINEER_PHASES: dict[str, str] = {
    "structure": "modules by function, data entities and one field element per "
    "field of each entity.",
    "devops": "one build_artifact per buildable artifact (image, package, make "
    "target, pipeline), linked to the modules it builds.",
    "api": "one api_endpoint per API route group, linked to its module.",
    "ui": "one screen per page or route under its section, linked to the "
    "endpoints and entities it uses.",
    "behaviour": (
        "one detailed_scenario per user-facing flow, registration/verification "
        "gate, and product mode under a high_level_scenario, modelling not only "
        "the main path but also rules, variants, and automatic behaviours using "
        "end-to-end tests as evidence, with its steps in order linked to screens "
        "and endpoints, and each detailed_scenario linked directly to the screens "
        "and endpoints its steps use."
    ),
}


def _rel_allows(
    methodology: Any, source_aspect: str, rel_type: str, target_aspect: str
) -> bool:
    if methodology is None:
        return False
    from src.config.methodology import get_aspect, get_relationship_type

    aspect_def = get_aspect(methodology, source_aspect)
    rt_def = (
        next(
            (rt for rt in aspect_def.relationship_types if rt.name == rel_type),
            None,
        )
        if aspect_def
        else None
    )
    if rt_def is None:
        rt_def = get_relationship_type(methodology, rel_type)
    if rt_def is None:
        return False
    if rt_def.source_aspects and source_aspect not in rt_def.source_aspects:
        return False
    if rt_def.target_aspects and target_aspect not in rt_def.target_aspects:
        return False
    return True


def _format_behaviour_evidence(scenario_evidence: dict[str, Any]) -> list[str]:
    """Format model_user_scenarios output as prompt guidance for the behaviour phase."""
    lines: list[str] = []
    scenarios = scenario_evidence.get("scenarios") or []
    if scenarios:
        lines.append(
            "User-facing flows, gates, modes and rules found in code and tests:"
        )
        for sc in scenarios:
            name = sc.get("name") or ""
            kind = sc.get("kind") or "flow"
            parts = [f"- {name} ({kind})"]
            screens = sc.get("screens") or []
            if screens:
                parts.append(f"screens: {', '.join(screens)}")
            ops = sc.get("operations") or []
            if ops:
                parts.append(f"endpoints: {', '.join(ops)}")
            variants = [
                v.get("name", "")
                for v in (sc.get("alternative_flows") or [])
                if isinstance(v, dict) and v.get("name")
            ]
            if variants:
                parts.append(f"rules/variants: {'; '.join(variants)}")
            autos = [
                a.get("action", "")
                for a in (sc.get("automatic_behaviours") or [])
                if isinstance(a, dict) and a.get("action")
            ]
            if autos:
                parts.append(f"automatic: {'; '.join(autos)}")
            e2e_refs = sc.get("e2e_tests") or []
            if e2e_refs:
                parts.append(f"e2e evidence: {', '.join(e2e_refs)}")
            lines.append(" | ".join(parts))
    e2e = scenario_evidence.get("e2e_tests") or {}
    total = int(e2e.get("total") or 0)
    covered = int(e2e.get("covered") or 0)
    share = float(e2e.get("share") or 0.0)
    if total > 0:
        lines.append(
            f"End-to-end test evidence: {covered}/{total} ({share:.0%}) covered by discovered scenarios."
        )
        covered_files = e2e.get("covered_files") or []
        if covered_files:
            lines.append(f"Covered e2e test files: {', '.join(covered_files)}")
        uncovered_files = e2e.get("uncovered_files") or []
        if uncovered_files:
            lines.append(f"Uncovered e2e test files: {', '.join(uncovered_files)}")
    lines.append(
        "Link each detailed_scenario directly to the screens (interacts_with) "
        "and API endpoints (implements from api_endpoint to detailed_scenario) "
        "its steps use, in addition to step links."
    )
    return lines


@implements("COM-3064", "COM-3064.link_detailed_scenario_targets")
def link_detailed_scenario_targets(
    storage: Any,
    methodology: Any = None,
) -> dict[str, Any]:
    """Link each detailed_scenario directly to the screens and endpoints its steps use.

    Preserves existing step links and adds any missing direct relationships
    between a detailed_scenario and the screen / api_endpoint elements linked
    to its child steps.
    """
    from src.storage.models import RelationshipEntry

    all_elements = [storage.read_element(s.id) for s in storage.list_all()]
    by_id = {el.id: el for el in all_elements}
    screen_ids = {el.id for el in all_elements if el.element_type == "screen"}
    endpoint_ids = {el.id for el in all_elements if el.element_type == "api_endpoint"}
    step_ids = {el.id for el in all_elements if el.element_type == "step"}

    adj: dict[str, set[str]] = {el.id: set() for el in all_elements}
    for el in all_elements:
        for entries in (el.relationships or {}).values():
            for entry in entries:
                target = (
                    entry.target
                    if hasattr(entry, "target")
                    else (
                        entry.get("target") if isinstance(entry, dict) else str(entry)
                    )
                )
                if target in adj:
                    adj[el.id].add(target)
                    adj[target].add(el.id)

    steps_by_scenario: dict[str, set[str]] = {}
    for el in all_elements:
        if el.element_type == "detailed_scenario":
            steps = steps_by_scenario.setdefault(el.id, set())
            for child_id in el.children or ():
                if child_id in step_ids:
                    steps.add(child_id)
            for entry in (el.relationships or {}).get("refines", []):
                target = entry.target if hasattr(entry, "target") else str(entry)
                if target in step_ids:
                    steps.add(target)
    for el in all_elements:
        if el.element_type != "step":
            continue
        if el.parent and el.parent in steps_by_scenario:
            steps_by_scenario[el.parent].add(el.id)
        for entry in (el.relationships or {}).get("refines", []):
            target = entry.target if hasattr(entry, "target") else str(entry)
            if target in steps_by_scenario:
                steps_by_scenario[target].add(el.id)

    linked: list[dict[str, str]] = []
    scenarios_updated: list[str] = []
    dirty_ids: set[str] = set()

    for dsc_id in sorted(steps_by_scenario):
        dsc = by_id[dsc_id]
        used_screens: set[str] = set()
        used_endpoints: set[str] = set()
        for sid in steps_by_scenario[dsc_id]:
            used_screens |= adj[sid] & screen_ids
            used_endpoints |= adj[sid] & endpoint_ids

        updated_this = False
        for scr_id in sorted(used_screens):
            if scr_id in adj[dsc_id]:
                continue
            dsc.relationships.setdefault("interacts_with", []).append(
                RelationshipEntry(target=scr_id, role="uses screen via steps")
            )
            adj[dsc_id].add(scr_id)
            adj[scr_id].add(dsc_id)
            dirty_ids.add(dsc_id)
            updated_this = True
            linked.append(
                {
                    "source_id": dsc_id,
                    "rel_type": "interacts_with",
                    "target_id": scr_id,
                    "scenario_id": dsc_id,
                    "target_kind": "screen",
                }
            )

        for ep_id in sorted(used_endpoints):
            if ep_id in adj[dsc_id]:
                continue
            ep = by_id[ep_id]
            if methodology is not None and _rel_allows(
                methodology, dsc.aspect, "interacts_with", ep.aspect
            ):
                dsc.relationships.setdefault("interacts_with", []).append(
                    RelationshipEntry(target=ep_id, role="calls endpoint via steps")
                )
                dirty_ids.add(dsc_id)
                src_id, rel_type, dst_id = dsc_id, "interacts_with", ep_id
            else:
                ep.relationships.setdefault("implements", []).append(
                    RelationshipEntry(
                        target=dsc_id, role="endpoint used by scenario steps"
                    )
                )
                dirty_ids.add(ep_id)
                src_id, rel_type, dst_id = ep_id, "implements", dsc_id
            adj[dsc_id].add(ep_id)
            adj[ep_id].add(dsc_id)
            updated_this = True
            linked.append(
                {
                    "source_id": src_id,
                    "rel_type": rel_type,
                    "target_id": dst_id,
                    "scenario_id": dsc_id,
                    "target_kind": "api_endpoint",
                }
            )

        if updated_this:
            scenarios_updated.append(dsc_id)

    for el_id in sorted(dirty_ids):
        storage.write_element(by_id[el_id])

    return {
        "linked": linked,
        "linked_count": len(linked),
        "scenarios_checked": len(steps_by_scenario),
        "scenarios_updated": scenarios_updated,
    }


@implements("COM-2781")
def _scope_files(root: Path) -> dict[str, Path]:
    """The code and build files of the reengineer scope by relative path.

    Nothing else is ever read, so ``.env`` files, keys and certificates are out;
    symlinks are not followed.
    """
    from src.cli.reengineer_scope import walk_reengineer_files

    files: dict[str, Path] = {}
    for rel in walk_reengineer_files(root):
        file = root / rel
        build = (
            rel.name in _BUILD_FILES
            or rel.name.startswith("Dockerfile")
            or (
                rel.parts[:2] == (".github", "workflows")
                and rel.suffix in (".yml", ".yaml")
            )
        )
        if not (build or rel.suffix in _CODE_SUFFIXES):
            continue
        # a symlinked file or folder resolves elsewhere
        if file.resolve() == root.resolve() / rel:
            files[rel.as_posix()] = file
    return files


def _read_text(file: Path) -> str:
    return file.read_text(encoding="utf-8", errors="replace")


def _code_batches(files: dict[str, Path]) -> list[list[tuple[str, str]]]:
    """``files`` as ``(path, text)``, in batches that fit one prompt."""
    batches: list[list[tuple[str, str]]] = []
    size = 0
    for name, file in files.items():
        text = _read_text(file)[:_FILE_CHARS]
        if not batches or size + len(text) > _BATCH_CHARS:
            batches.append([])
            size = 0
        batches[-1].append((name, text))
        size += len(text)
    return batches


@implements(
    "COM-2815.run_reengineer_in_process",
    "COM-384",
    "COM-2747",
    "COM-2780",
    "COM-2787",
    "COM-2967",
    "REQ-490",
)
def _reengineer_tools(
    storage: Any,
    methodology: Any,
    files: dict[str, Path],
    project_path: str,
    written: list[str],
    merged: list[str],
    source_id: str = "",
    code_dir: Path | None = None,
    linked: list[str] | None = None,
) -> tuple[list[ToolDef], Callable[[str, dict], Awaitable[dict]]]:
    """The tools of a reengineer run and their dispatcher.

    They read only ``files`` and create (or merge by title) elements and links;
    nothing is deleted. Created and merged ids go to ``written`` and ``merged``.

    """
    from src.agents import tools as model_tools
    from src.config.project_identity import caller_identity
    from src.roles.self_improvement import (
        TOOL_FAILURE_FINDING_THRESHOLD,
        record_tool_finding,
        reengineer_tool_own_element_refusal,
    )

    identity = caller_identity(project_path) if project_path else {}
    failure_counts: dict[str, int] = {}

    def _note_tool_outcome(name: str, result: Any) -> None:
        if not project_path:
            return
        ok = (
            isinstance(result, dict)
            and result.get("status") != "error"
            and not result.get("error")
        )
        if ok:
            failure_counts.pop(name, None)
            return
        failure_counts[name] = failure_counts.get(name, 0) + 1
        if failure_counts[name] == TOOL_FAILURE_FINDING_THRESHOLD:
            detail = (
                str(result.get("message") or result.get("error") or "")
                if isinstance(result, dict)
                else str(result)
            )
            record_tool_finding(
                project_path,
                name,
                "reengineer",
                f"tool failed {failure_counts[name]} times in a row: {detail}",
            )

    async def get_file_tree() -> dict:
        return {"files": list(files), "file_count": len(files)}

    async def read_file(path: str, offset: int = 0) -> dict:
        if path not in files:
            return {"status": "error", "message": f"not a file of the run: {path}"}
        text = _read_text(files[path])
        offset = max(int(offset), 0)
        return {
            "path": path,
            "content": text[offset : offset + _FILE_CHARS],
            "truncated": len(text) > offset + _FILE_CHARS,
        }

    async def search_code(pattern: str, path: str = "") -> dict:
        regex = re.compile(pattern)
        under = path.rstrip("/")
        hits: list[str] = []
        for name, file in files.items():
            if under and name != under and not name.startswith(f"{under}/"):
                continue
            for number, line in enumerate(_read_text(file).splitlines(), 1):
                if regex.search(line):
                    hits.append(f"{name}:{number}: {line.strip()[:200]}")
        return {"matches": hits[:_SEARCH_HITS], "truncated": len(hits) > _SEARCH_HITS}

    async def write_element(
        aspect: str,
        element_type: str,
        title: str,
        content: str = "",
        parent: str = "",
        provenance_source: str = "",
        provenance_sources: list[str] | None = None,
        provenance_symbol: str = "",
        provenance_symbols: list[str] | None = None,
        id: str = "",
        status: str = "",
        change_reason: str = "",
        change_evidence: str = "",
    ) -> dict:
        from src.agents.reengineer_coverage import (
            find_existing_element_for_reengineer,
            guard_reengineer_write,
        )
        from src.journal.context import run_context, status_provenance

        refusal = reengineer_tool_own_element_refusal(aspect, element_type)
        if refusal is not None:
            return {"status": "error", "message": refusal}
        anchor = anchor_reengineer_element(
            code_dir=code_dir,
            provenance_source=provenance_source or None,
            provenance_sources=provenance_sources,
            provenance_symbol=provenance_symbol or None,
            provenance_symbols=provenance_symbols,
            title=title,
            element_type=element_type,
        )
        eff_source = anchor["provenance_source"] or None
        eff_sources = anchor["provenance_sources"] or None
        eff_symbol = anchor["provenance_symbol"] or None
        eff_symbols = anchor["provenance_symbols"] or None
        existing = find_existing_element_for_reengineer(
            storage, element_id=id, aspect=aspect, title=title
        )
        guard = guard_reengineer_write(
            existing=existing,
            requested_status=status or None,
            title=title,
            content=content,
            provenance_source=eff_source,
            provenance_sources=eff_sources,
            change_reason=change_reason,
            change_evidence=change_evidence,
            code_dir=code_dir,
        )
        if not guard["ok"]:
            return {"status": "error", "message": guard["error"]}
        effective_content = guard["content"] if guard["changed_fields"] else content
        intent = "update" if id and existing is not None else "create"
        actor_cm = (
            run_context(agent="agent:reengineer")
            if not status_provenance()["actor"]
            else nullcontext()
        )
        with actor_cm:
            res = await model_tools.write_element_tool(
                storage,
                methodology,
                id=id if intent == "update" else "",
                aspect=aspect,
                element_type=element_type,
                title=title,
                content=effective_content,
                status=guard["status"],
                parent=parent or None,
                provenance_source=eff_source,
                provenance_sources=eff_sources,
                provenance_symbol=eff_symbol,
                provenance_symbols=eff_symbols,
                derived_from=[source_id] if source_id else None,
                intent=intent,
                project_key=identity.get("project_key"),
                project_path=project_path or None,
                require_estimate=False,
            )
        if res.get("status") == "ok" and res.get("element_id"):
            (merged if res.get("merged") else written).append(res["element_id"])
        return res

    async def add_relationship(source_id: str, rel_type: str, target_id: str) -> dict:
        res = await model_tools.add_relationship_tool(
            storage, source_id, rel_type, target_id, methodology=methodology
        )
        if res.get("status") == "ok" and linked is not None:
            linked.append(f"{source_id}:{rel_type}:{target_id}")
        return res

    async def read_element(element_id: str) -> dict:
        return await model_tools.read_element(storage, element_id)

    async def search_elements(query: str) -> dict:
        return await model_tools.search_elements(storage, query)

    text = {"type": "string"}
    table: list[tuple[Callable[..., Awaitable[dict]], str, dict, list[str]]] = [
        (get_file_tree, "List the code and build files of the run.", {}, []),
        (
            read_file,
            "Read one file of the run, from a character offset.",
            {"path": text, "offset": {"type": "integer"}},
            ["path"],
        ),
        (
            search_code,
            "Search the files of the run by regular expression, under path if given.",
            {"pattern": text, "path": text},
            ["pattern"],
        ),
        (
            write_element,
            "Create an element, or merge it into the one with the same title.",
            {
                "id": {
                    "type": "string",
                    "description": "Existing element id for updates",
                },
                "aspect": text,
                "element_type": text,
                "title": text,
                "content": text,
                "status": text,
                "parent": {"type": "string", "description": "Parent element id"},
                "provenance_source": {
                    "type": "string",
                    "description": "file:line or file path",
                },
                "provenance_sources": {
                    "type": "array",
                    "items": text,
                    "description": "Every source file path the element is built from",
                },
                "provenance_symbol": {
                    "type": "string",
                    "description": (
                        "Primary stable symbol anchor (file::symbol, "
                        "file::Class.method, or file::METHOD /route)"
                    ),
                },
                "provenance_symbols": {
                    "type": "array",
                    "items": text,
                    "description": "Every stable symbol anchor the element is anchored to",
                },
                "change_reason": {
                    "type": "string",
                    "description": "Required when changing an existing element's status, title or meaning",
                },
                "change_evidence": {
                    "type": "string",
                    "description": "Code evidence supporting a change to an existing element",
                },
            },
            ["aspect", "element_type", "title"],
        ),
        (
            add_relationship,
            "Link two elements.",
            {"source_id": text, "rel_type": text, "target_id": text},
            ["source_id", "rel_type", "target_id"],
        ),
        (read_element, "Read an element.", {"element_id": text}, ["element_id"]),
        (search_elements, "Search the model.", {"query": text}, ["query"]),
    ]
    defs = [
        ToolDef(
            name=handler.__name__,
            description=about,
            parameters=_params(props, required),
        )
        for handler, about, props, required in table
    ]
    handlers = {handler.__name__: handler for handler, *_ in table}

    async def call_tool(name: str, arguments: dict) -> dict:
        if name not in handlers:
            result = {"status": "error", "message": f"unknown tool: {name}"}
        else:
            try:
                result = await handlers[name](**arguments)
            except Exception as exc:  # noqa: BLE001 - the model reads it and goes on
                result = {"status": "error", "message": f"{name}: {exc}"}
        _note_tool_outcome(name, result)
        return result

    return defs, call_tool


@implements("REQ-490")
def _filter_reengineer_doc(doc: Any, where: str) -> tuple[Any, list[str]]:
    """Strip tool-own elements and links targeting them from a reengineer answer."""
    from src.roles.self_improvement import reengineer_tool_own_element_refusal

    if not isinstance(doc, dict):
        return doc, []
    raw_elements = doc.get("elements") or []
    if not isinstance(raw_elements, list) or not raw_elements:
        return doc, []
    allowed: list[Any] = []
    blocked_titles: set[str] = set()
    refusals: list[str] = []
    for el in raw_elements:
        if isinstance(el, dict):
            refusal = reengineer_tool_own_element_refusal(
                str(el.get("aspect") or ""),
                str(el.get("element_type") or ""),
                element_id=str(el.get("id") or ""),
                attributes=(
                    el.get("attributes")
                    if isinstance(el.get("attributes"), dict)
                    else None
                ),
            )
            if refusal is not None:
                refusals.append(f"{where}: {refusal}")
                if el.get("title"):
                    blocked_titles.add(_norm(str(el["title"])))
                continue
        allowed.append(el)
    if not refusals:
        return doc, []
    links = [
        lk
        for lk in (doc.get("links") or [])
        if not (
            isinstance(lk, dict)
            and (
                _norm(str(lk.get("source") or "")) in blocked_titles
                or _norm(str(lk.get("target") or "")) in blocked_titles
            )
        )
    ]
    return {**doc, "elements": allowed, "links": links}, refusals


@implements("COM-2981", "COM-2981.report_reengineer_phase_progress")
def report_reengineer_phase_progress(
    phase: str,
    state: str,
    written_count: int,
    emit: Callable[[str], Any] | None = None,
) -> str:
    """Format and emit one console line for a reengineer phase start or end."""
    if state in ("start", "started"):
        verb = "started"
    elif state in ("end", "ended"):
        verb = "ended"
    else:
        raise ValueError(f"Unsupported phase state: {state!r}")
    line = f"phase: {phase} {verb} ({int(written_count)} elements written)"
    if emit is not None:
        emit(line)
    return line


_EXPLICIT_CONSENT_ANSWERS = frozenset({"y", "yes", "true", "1", "allow", "approve"})
_HASH_COMMENT_SUFFIXES = frozenset({".py", ".sh", ".rb", ".yaml", ".yml", ".toml"})
_SLASH_COMMENT_SUFFIXES = frozenset(
    {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go", ".rs", ".java", ".kt", ".kts"}
)
_HTML_COMMENT_SUFFIXES = frozenset({".html", ".astro", ".md", ".mdx"})
_CSS_COMMENT_SUFFIXES = frozenset({".css"})
_SOURCE_LINE_RE = re.compile(r"^(?P<path>.+?):(?P<line>\d+)(?:-\d+)?$")


def _has_explicit_marker_consent(
    consent: bool | None = None,
    answer: str | bool | None = None,
) -> bool:
    """True only when explicit consent was given via flag or affirmative answer."""
    if consent is True:
        return True
    if consent is False:
        return False
    if isinstance(answer, bool):
        return answer
    if isinstance(answer, str):
        return answer.strip().lower() in _EXPLICIT_CONSENT_ANSWERS
    return False


def _format_implements_comment(file_path: Path, element_id: str) -> str | None:
    suffix = file_path.suffix.lower()
    if suffix in _HASH_COMMENT_SUFFIXES:
        return f"# @implements {element_id}"
    if suffix in _SLASH_COMMENT_SUFFIXES:
        return f"// @implements {element_id}"
    if suffix in _HTML_COMMENT_SUFFIXES:
        return f"<!-- @implements {element_id} -->"
    if suffix in _CSS_COMMENT_SUFFIXES:
        return f"/* @implements {element_id} */"
    return None


def _parse_source_ref(ref: str) -> tuple[str, int | None]:
    cleaned = ref.strip()
    match = _SOURCE_LINE_RE.match(cleaned)
    if match:
        return match.group("path").strip(), int(match.group("line"))
    return cleaned, None


from src.code_index.impact import _normalize_rel_path as _strip_dot_slash  # noqa: E402


def _python_symbol_entries(text: str) -> list[tuple[int, int, str, list[str]]]:
    """Return ``(start_line, end_line, qualname, routes)`` for Python defs."""
    from src.storage.code_locations import _extract_route_anchors

    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    entries: list[tuple[int, int, str, list[str]]] = []

    def _visit(body: list[ast.stmt], scope: list[str]) -> None:
        for node in body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                decs = getattr(node, "decorator_list", None) or []
                start = min((d.lineno for d in decs), default=node.lineno)
                end = node.end_lineno or node.lineno
                qual = ".".join([*scope, node.name])
                routes = _extract_route_anchors(node)
                entries.append((start, end, qual, routes))
                if isinstance(node, ast.ClassDef):
                    _visit(node.body, [*scope, node.name])

    _visit(tree.body, [])
    return entries


def _route_matches_title(route: str, title: str) -> bool:
    cleaned = title.strip().lower()
    if not cleaned:
        return False
    parts = route.split(" ", 1)
    route_path = parts[1].lower() if len(parts) == 2 else route.lower()
    return route.lower() == cleaned or route_path == cleaned or route_path in cleaned


def _resolve_python_anchors(
    rel_path: str,
    text: str,
    line_num: int | None,
    title: str,
    element_type: str,
) -> list[str]:
    entries = _python_symbol_entries(text)
    if not entries:
        return []
    prefer_route = element_type == "api_endpoint"

    def _format(qual: str, routes: list[str]) -> list[str]:
        matched_routes = [r for r in routes if _route_matches_title(r, title)]
        if routes and (prefer_route or matched_routes):
            primary_route = matched_routes[0] if matched_routes else routes[0]
            return [f"{rel_path}::{primary_route}", f"{rel_path}::{qual}"]
        return [f"{rel_path}::{qual}"]

    if line_num is not None:
        enclosing = [e for e in entries if e[0] <= line_num <= e[1]]
        if enclosing:
            best = min(enclosing, key=lambda e: (e[1] - e[0], -e[0]))
            return _format(best[2], best[3])

    cleaned_title = title.strip().lower()
    if cleaned_title:
        for _start, _end, qual, routes in entries:
            for route in routes:
                if _route_matches_title(route, title):
                    return [f"{rel_path}::{route}", f"{rel_path}::{qual}"]
        for _start, _end, qual, routes in entries:
            short = qual.split(".")[-1].lower()
            if cleaned_title in (qual.lower(), short):
                return _format(qual, routes)

    if line_num is not None:
        after = [e for e in entries if e[0] >= line_num]
        chosen = after[0] if after else entries[-1]
        return _format(chosen[2], chosen[3])
    return _format(entries[0][2], entries[0][3])


def _resolve_non_python_anchors(
    rel_path: str,
    file_path: Path,
    line_num: int | None,
    title: str,
) -> list[str]:
    from src.code_index import symbol_search

    symbols: list[tuple[int, str]] = []
    symbol_search._load_parsers()
    parser_entry = symbol_search._cache_parsers.get(file_path.suffix.lower())
    if parser_entry is not None:
        _lang, parse_fn = parser_entry
        try:
            _, parsed = parse_fn(file_path)
            symbols = sorted(
                ((int(sym.line), str(sym.name)) for sym in parsed if sym.name),
                key=lambda item: item[0],
            )
        except Exception:
            symbols = []
    if not symbols:
        from src.code_index.markers import _DEF_RE

        for lineno, line in enumerate(_read_text(file_path).splitlines(), 1):
            match = _DEF_RE.match(line)
            if match:
                symbols.append((lineno, match.group(2)))
    if not symbols:
        return []

    if line_num is not None:
        for ln, name in symbols:
            if ln == line_num:
                return [f"{rel_path}::{name}"]
        before = [item for item in symbols if item[0] <= line_num]
        chosen = before[-1] if before else symbols[0]
        return [f"{rel_path}::{chosen[1]}"]

    cleaned_title = title.strip().lower()
    if cleaned_title:
        for _ln, name in symbols:
            if name.lower() == cleaned_title:
                return [f"{rel_path}::{name}"]
    return [f"{rel_path}::{symbols[0][1]}"]


@implements("COM-2967", "COM-2967.anchor_reengineer_element")
def anchor_reengineer_element(
    *,
    code_dir: Path | str | None = None,
    provenance_source: str | None = None,
    provenance_sources: list[str] | None = None,
    provenance_symbol: str | None = None,
    provenance_symbols: list[str] | None = None,
    title: str = "",
    element_type: str = "",
) -> dict[str, Any]:
    """Resolve and normalize stable symbol anchors for an element written by reengineer.

    Preserves explicit symbol anchors (``path::symbol``, ``path::Class.method``,
    or ``path::METHOD /route``) alongside file paths, and resolves stable symbol
    anchors from ``code_dir`` whenever a source reference carries only a file
    path or ``file:line``.
    """
    from src.storage.code_locations import _find_symbol_in_file, _normalize_anchor_path

    code_root = Path(code_dir).resolve() if code_dir is not None else None
    sources: list[str] = []
    for raw_src in (provenance_source, *(provenance_sources or ())):
        entry = str(raw_src or "").strip()
        if entry and entry not in sources:
            sources.append(entry)

    primary_file_hint = ""
    for raw_src in sources:
        rel_str, _ = _parse_source_ref(raw_src)
        rel_norm = _strip_dot_slash(rel_str)
        if rel_norm:
            primary_file_hint = rel_norm
            break

    explicit_symbols: list[str] = []
    explicit_files: set[str] = set()
    for raw_sym in (provenance_symbol, *(provenance_symbols or ())):
        cleaned = str(raw_sym or "").strip()
        if not cleaned:
            continue
        if "::" in cleaned:
            raw_path, sym_name = cleaned.split("::", 1)
            sym_name = sym_name.strip()
            norm_path = (
                _normalize_anchor_path(raw_path, code_root)
                if code_root is not None
                else _strip_dot_slash(raw_path)
            )
            anchor = f"{norm_path}::{sym_name}" if norm_path and sym_name else cleaned
            if norm_path:
                explicit_files.add(norm_path)
        elif primary_file_hint:
            anchor = f"{primary_file_hint}::{cleaned}"
            explicit_files.add(primary_file_hint)
        else:
            anchor = cleaned
        if anchor not in explicit_symbols:
            explicit_symbols.append(anchor)

    if not sources and explicit_symbols and code_root is not None:
        for anchor in explicit_symbols:
            if "::" not in anchor:
                continue
            rel_path, sym_name = anchor.split("::", 1)
            candidate = (code_root / rel_path).resolve()
            if not candidate.is_relative_to(code_root) or not candidate.is_file():
                continue
            rel_posix = candidate.relative_to(code_root).as_posix()
            line = _find_symbol_in_file(candidate, sym_name)
            derived = f"{rel_posix}:{line}" if line is not None else rel_posix
            if derived not in sources:
                sources.append(derived)

    symbols: list[str] = list(explicit_symbols)
    if code_root is not None:
        for raw_src in sources:
            rel_str, line_num = _parse_source_ref(raw_src)
            rel_norm = _strip_dot_slash(rel_str)
            if not rel_norm or rel_norm in explicit_files:
                continue
            candidate = (code_root / rel_norm).resolve()
            if not candidate.is_relative_to(code_root) or not candidate.is_file():
                continue
            rel_posix = candidate.relative_to(code_root).as_posix()
            if rel_posix in explicit_files:
                continue
            if candidate.suffix.lower() == ".py":
                found = _resolve_python_anchors(
                    rel_posix, _read_text(candidate), line_num, title, element_type
                )
            else:
                found = _resolve_non_python_anchors(
                    rel_posix, candidate, line_num, title
                )
            for item in found:
                if item not in symbols:
                    symbols.append(item)

    return {
        "provenance_source": sources[0] if sources else "",
        "provenance_sources": sources,
        "provenance_symbol": symbols[0] if symbols else "",
        "provenance_symbols": symbols,
    }


def _find_python_symbol_line(text: str, symbol_name: str) -> int | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return None
    parts = [p for p in symbol_name.split(".") if p]
    if not parts:
        return None

    def _node_start(node: ast.AST) -> int:
        decs = getattr(node, "decorator_list", None) or []
        return min((d.lineno for d in decs), default=getattr(node, "lineno", 1))

    if len(parts) >= 2:
        cls_name, member_name = parts[-2], parts[-1]
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for child in node.body:
                    if (
                        isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                        and child.name == member_name
                    ):
                        return _node_start(child)
    target_name = parts[-1]
    for node in ast.walk(tree):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and node.name == target_name
        ):
            return _node_start(node)
    return None


def _find_symbol_line(file_path: Path, text: str, symbol_name: str) -> int | None:
    if file_path.suffix.lower() == ".py":
        return _find_python_symbol_line(text, symbol_name)
    from src.code_index.markers import _DEF_RE

    target_name = symbol_name.split(".")[-1]
    for lineno, line in enumerate(text.splitlines(), 1):
        match = _DEF_RE.match(line)
        if match and match.group(2) == target_name:
            return lineno
    return None


def _resolve_marker_target(
    element: Any, code_root: Path
) -> tuple[Path, int, str] | None:
    prov = getattr(element, "provenance", None)
    if prov is None:
        return None
    source_path_hint = ""
    source_line_hint: int | None = None
    for raw_src in (prov.source, *(prov.sources or [])):
        if raw_src:
            source_path_hint, source_line_hint = _parse_source_ref(str(raw_src))
            if source_path_hint:
                break

    for raw_sym in (prov.symbol, *(prov.symbols or [])):
        if not raw_sym or "::" not in str(raw_sym):
            continue
        rel_str, sym_name = str(raw_sym).split("::", 1)
        rel_str = rel_str.strip()
        sym_name = sym_name.strip()
        if not rel_str:
            continue
        candidate = (code_root / rel_str).resolve()
        if not candidate.is_relative_to(code_root) or not candidate.is_file():
            continue
        text = _read_text(candidate)
        line = _find_symbol_line(candidate, text, sym_name) if sym_name else None
        if line is None:
            if (
                source_line_hint is not None
                and source_path_hint
                and (code_root / source_path_hint).resolve() == candidate
            ):
                line = source_line_hint
            else:
                line = 1
        return candidate, line, sym_name

    for raw_src in (prov.source, *(prov.sources or [])):
        if not raw_src:
            continue
        rel_str, line_num = _parse_source_ref(str(raw_src))
        if not rel_str:
            continue
        candidate = (code_root / rel_str).resolve()
        if not candidate.is_relative_to(code_root) or not candidate.is_file():
            continue
        return candidate, line_num if line_num is not None else 1, ""
    return None


@implements("COM-2967", "COM-2967.apply_marker_consent")
def apply_marker_consent(
    storage: Any,
    code_dir: Path | str,
    element_ids: Iterable[str] | None = None,
    *,
    consent: bool | None = None,
    answer: str | bool | None = None,
) -> dict[str, Any]:
    """Insert ``@implements`` comment markers into customer source files only
    when explicit consent is supplied via CLI flag or affirmative answer.

    Without explicit consent, customer source files are never read or modified.
    """
    if not _has_explicit_marker_consent(consent=consent, answer=answer):
        return {
            "consented": False,
            "marked": [],
            "skipped": [],
            "files_modified": [],
        }

    from src.code_index.markers import scan_comment_markers, scan_markers
    from src.storage.atomic_write import atomic_write_text

    code_root = Path(code_dir).resolve()
    if element_ids is None:
        ids = [s.id for s in storage.list_all() if s.aspect != "sources"]
    else:
        ids = list(dict.fromkeys(element_ids))

    marked: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    # file_path -> list of (insert_line_1based, element_id, symbol_name, comment)
    planned: dict[Path, list[tuple[int, str, str, str]]] = {}
    existing_markers_cache: dict[Path, set[str]] = {}
    original_text_cache: dict[Path, str] = {}

    for eid in ids:
        if not eid or str(eid).startswith("SRC-"):
            continue
        try:
            element = storage.read_element(eid)
        except Exception:
            skipped.append({"element_id": eid, "reason": "not_found"})
            continue
        if element.aspect == "sources":
            continue
        resolved = _resolve_marker_target(element, code_root)
        if resolved is None:
            skipped.append({"element_id": eid, "reason": "no_code_target"})
            continue
        target_path, target_line, symbol_name = resolved
        rel_posix = target_path.relative_to(code_root).as_posix()
        comment = _format_implements_comment(target_path, eid)
        if comment is None:
            skipped.append(
                {
                    "element_id": eid,
                    "file": rel_posix,
                    "reason": "unsupported_file_type",
                }
            )
            continue
        if target_path not in original_text_cache:
            text = _read_text(target_path)
            original_text_cache[target_path] = text
            existing_markers_cache[target_path] = {
                m.element_id
                for m in (
                    *scan_comment_markers(text),
                    *scan_markers(text, str(target_path)),
                )
            }
        if eid in existing_markers_cache[target_path]:
            skipped.append(
                {"element_id": eid, "file": rel_posix, "reason": "already_marked"}
            )
            continue
        existing_markers_cache[target_path].add(eid)
        planned.setdefault(target_path, []).append(
            (target_line, eid, symbol_name, comment)
        )

    files_modified: list[str] = []
    for target_path, insertions in planned.items():
        text = original_text_cache[target_path]
        lines = text.splitlines(keepends=True)
        rel_posix = target_path.relative_to(code_root).as_posix()
        # Insert from bottom to top so earlier line numbers stay accurate.
        for target_line, eid, symbol_name, comment in sorted(
            insertions, key=lambda item: (item[0], item[1]), reverse=True
        ):
            idx = max(0, min(target_line - 1, len(lines)))
            if idx == 0 and lines and lines[0].startswith("#!"):
                idx = 1
            if idx < len(lines):
                line_text = lines[idx]
                indent = line_text[: len(line_text) - len(line_text.lstrip(" \t"))]
            else:
                indent = ""
            lines.insert(idx, f"{indent}{comment}\n")
            marked.append(
                {
                    "element_id": eid,
                    "file": rel_posix,
                    "line": idx + 1,
                    "symbol": symbol_name,
                    "marker": comment,
                }
            )
        atomic_write_text(target_path, "".join(lines))
        files_modified.append(rel_posix)

    return {
        "consented": True,
        "marked": marked,
        "skipped": skipped,
        "files_modified": sorted(files_modified),
    }


REENGINEER_RECONCILIATION_PHASES: frozenset[str] = frozenset(
    {"connectivity", "quality_gaps"}
)


def _normalize_changed_files(
    code_dir: Path, changed_files: Collection[str]
) -> set[str]:
    root = code_dir.resolve()
    normalized: set[str] = set()
    for raw in changed_files:
        text = str(raw).strip()
        if not text:
            continue
        candidate = Path(text)
        if candidate.is_absolute():
            try:
                rel = candidate.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
        else:
            rel = text.replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            rel = rel.lstrip("/")
        if rel:
            normalized.add(rel)
    return normalized


@implements("COM-3257")
def select_reengineer_phase_provider(project_path: str, phase: str) -> Any:
    """Return the LLM provider for ``phase`` of a reengineer run.

    Routes reconciliation phases (``connectivity``, ``quality_gaps``) to
    ``reengineer.reconciliation_model`` and extraction phases to
    ``reengineer.extraction_model`` in ``local.yaml`` when configured.
    Falls back to ``_get_provider_for_project(project_path)`` when no
    phase-specific model is configured.
    """
    from src.agents.tools import _get_provider_for_project
    from src.config.layered_settings import read_project_settings
    from src.config.settings import AgentConfig, create_provider

    if project_path and (Path(project_path) / "local.yaml").is_file():
        raw = read_project_settings(project_path)
        reengineer_cfg = raw.get("reengineer")
        if isinstance(reengineer_cfg, dict):
            key = (
                "reconciliation_model"
                if phase in REENGINEER_RECONCILIATION_PHASES
                else "extraction_model"
            )
            block = reengineer_cfg.get(key)
            if isinstance(block, dict) and block.get("provider") and block.get("model"):
                return create_provider(
                    AgentConfig(
                        provider=str(block["provider"]),
                        model=str(block["model"]),
                        temperature=float(block.get("temperature", 0.7)),
                        max_tokens=int(block.get("max_tokens", 4096)),
                    ),
                    project_path=project_path,
                )
    return _get_provider_for_project(project_path)


@implements("COM-3256")
async def run_incremental_reengineer(
    storage: Any,
    methodology: Any,
    code_dir: Path,
    run_analyst: AnalystRunner,
    project_path: str,
    changed_files: Collection[str],
    phases: tuple[str, ...] = tuple(REENGINEER_PHASES),
    report: Callable[[str], None] = lambda line: None,
    max_passes: int = MAX_PASSES,
    ci_threshold: float | None = None,
    add_markers: bool = False,
) -> dict:
    """Update an existing model by re-extracting only ``changed_files``."""
    return await run_open_core_reengineer(
        storage,
        methodology,
        code_dir,
        run_analyst,
        project_path,
        phases=phases,
        report=report,
        max_passes=max_passes,
        ci_threshold=ci_threshold,
        add_markers=add_markers,
        changed_files=changed_files,
    )


@implements(
    "COM-2822.keep_model_across_runs",
    "COM-2815.run_reengineer_in_process",
    "COM-384",
    "COM-1704",
    "COM-2656",
    "COM-2824",
    "COM-2747",
    "COM-2780",
    "COM-2787",
    "COM-2903",
    "COM-2967",
    "COM-2981",
    "COM-2994",
    "COM-3064",
    "COM-3066",
    "COM-3067",
    "COM-3256",
    "COM-3257",
    "REQ-490",
    note="coverage, further passes; the same coverage shortfall is partial on both routes.; (index, orphans) now, and before a connectivity pass.; a connectivity pass is told the gaps to close.; unnamed source files passes name the largest unnamed files.",
)
async def run_open_core_reengineer(
    storage: Any,
    methodology: Any,
    code_dir: Path,
    run_analyst: AnalystRunner,
    project_path: str,
    phases: tuple[str, ...] = tuple(REENGINEER_PHASES),
    report: Callable[[str], None] = lambda line: None,
    max_passes: int = MAX_PASSES,
    ci_threshold: float | None = None,
    add_markers: bool = False,
    changed_files: Collection[str] | None = None,
) -> dict:
    """Model the code of ``code_dir`` with ``run_analyst``, phase by phase and
    batch by batch within each phase, pass after pass while a coverage counter
    falls short, then, with ``ci_threshold``, connectivity passes while the
    index or orphans of the core metrics report miss it, until ``end_reason``
    gives a reason to stop.

    Each answer and each tool write reaches the model before the next call, so a
    cancelled run keeps what it wrote. Elements are only created or merged by
    title, never deleted. A runner failure ends the run; an unusable answer
    skips its batch.

    """
    from src.config.methodology import get_hierarchy
    from src.llm.gateway import new_run_id
    from src.roles.self_improvement import (
        REENGINEER_BLOCKED_ASPECTS,
        REENGINEER_BLOCKED_TYPES,
        role_layer,
    )
    from src.roles.self_improvement import _emit as _emit_role_event
    from src.tracing import drain_op_events

    unknown = [p for p in phases if p not in REENGINEER_PHASES]
    if unknown or not phases:
        return {
            "status": "error",
            "message": f"unknown phases: {', '.join(unknown) or 'none given'}; "
            f"known: {', '.join(REENGINEER_PHASES)}",
        }
    files = _scope_files(code_dir)
    is_incremental = changed_files is not None
    changed_set = (
        _normalize_changed_files(code_dir, changed_files)
        if changed_files is not None
        else set()
    )
    batch_files = (
        {rel: path for rel, path in files.items() if rel in changed_set}
        if is_incremental
        else files
    )
    batches = _code_batches(batch_files)
    if not batches and not is_incremental:
        return {"status": "error", "message": f"no code files in {code_dir}"}
    types: list[str] = []
    relations: set[str] = set()
    for aspect in methodology.aspects:
        if aspect.name in REENGINEER_BLOCKED_ASPECTS:
            continue
        parents = get_hierarchy(methodology, aspect.name) or {}
        for t in aspect.element_types:
            if t.name in REENGINEER_BLOCKED_TYPES:
                continue
            parent = parents.get(t.name)
            under = f" (parent: a {parent})" if parent else ""
            types.append(f"{aspect.name}/{t.name}{under}")
        relations.update(r.name for r in aspect.relationship_types)
    # and the end reason come from the one public definition in
    # reengineer_coverage; a short counter takes another pass of its phases.
    from src.agents.reengineer_coverage import (
        build_connectivity_pass_task,
        build_quality_gap_pass_task,
        build_unnamed_files_pass_task,
        connectivity_gap,
        coverage,
        end_reason,
        ensure_reengineer_source,
        finished_phases,
        partial_reason,
        reengineer_quality_metrics,
        retire_removed_code_elements,
        shortfall,
        shortfall_note,
        unnamed_source_files,
        validate_reengineer_pass,
        validation_note,
    )

    if is_incremental and not batches:
        retired = retire_removed_code_elements(storage, code_dir)
        elements = [storage.read_element(s.id) for s in storage.list_all()]
        cov = coverage(code_dir, elements, methodology)
        return {
            "status": "ok",
            "message": "" if retired else "no changed code files in scope",
            "written": [],
            "merged": [],
            "retired": [r["element_id"] for r in retired],
            "per_aspect": {},
            "phases_completed": [],
            "passes": 0,
            "coverage": cov,
            "end_reason": "incremental update complete",
            "connectivity": None,
            "markers": {
                "consented": add_markers,
                "marked": [],
                "skipped": [],
                "files_modified": [],
            },
            "incremental": True,
            "changed_files": sorted(changed_set),
        }

    run_id = new_run_id("reengineer")
    layer_cm: Any = nullcontext()
    if project_path and (Path(project_path) / "project.yaml").is_file():
        _emit_role_event(project_path, "run/start", "reengineer", {}, run_id)
        layer_cm = role_layer(project_path, "reengineer", run_id=run_id)

    with layer_cm as layer:
        had_existing_model = any(s.aspect != "sources" for s in storage.list_all())
        run_source_id = ensure_reengineer_source(storage, methodology, code_dir) or ""
        retired = retire_removed_code_elements(storage, code_dir)
        written: list[str] = []
        merged: list[str] = []
        linked_ops: list[str] = []
        linked_count = 0
        problems: list[str] = []
        completed: set[str] = set()
        invalid: list[str] = []
        tools, call_tool = _reengineer_tools(
            storage,
            methodology,
            batch_files,
            project_path,
            written,
            merged,
            source_id=run_source_id,
            code_dir=code_dir,
            linked=linked_ops,
        )
        requested = [p for p in REENGINEER_PHASES if p in phases]
        scenario_evidence: dict[str, Any] | None = None
        behaviour_note: list[str] = []
        scenario_link_result: dict[str, Any] | None = None
        if "behaviour" in requested:
            from src.cli.commands_agents import model_user_scenarios

            scenario_evidence = model_user_scenarios(code_dir)
            behaviour_note = _format_behaviour_evidence(scenario_evidence)
        due = list(requested)
        failed = False
        passes = 0
        cov = {}
        gap: dict[str, int] | None = None
        ended = ""
        short_note: list[str] = []
        connectivity: tuple[float, int] | None = None
        before_pass: tuple[float, int] | None = None
        unnamed_report: dict[str, Any] | None = None
        unnamed_share: float | None = None
        before_unnamed_share: float | None = None
        quality: dict[str, Any] | None = None
        before_quality: dict[str, Any] | None = None
        tasks = {
            **REENGINEER_PHASES,
            "unnamed_files": _UNNAMED_FILES_TASK,
            "connectivity": _CONNECTIVITY_TASK,
            "quality_gaps": _QUALITY_GAPS_TASK,
        }
        while True:
            passes += 1
            if passes > 1:
                report(f"pass {passes}: {', '.join(due)}")
            for phase in due:
                report_reengineer_phase_progress(phase, "started", len(written), report)
                before = len(problems)
                for number, batch in enumerate(batches, 1):
                    report(f"code batch {number}/{len(batches)}: {len(batch)} files")
                    where = f"pass {passes} {phase} batch {number}"
                    context = {
                        "source_id": run_source_id,
                        "source_title": f"code of the project, batch {number}/{len(batches)}",
                        "source_text": "\n".join(
                            [
                                f"Model this code. Phase {phase}: {tasks[phase]}",
                                f"Allowed aspect/element_type pairs: {', '.join(types)}.",
                                f"Relationship types: {', '.join(sorted(relations))}.",
                                "A parent is the id of an existing element or the title of "
                                "an element listed earlier in your answer.",
                                "To add to an existing element, repeat its exact title.",
                                *(behaviour_note if phase == "behaviour" else []),
                                *short_note,
                                *(f"--- {name}\n{text}" for name, text in batch),
                            ]
                        ),
                        "existing": [f"{s.id} {s.title}" for s in storage.list_all()],
                        "tools": tools,
                        "call_tool": call_tool,
                        "project_path": project_path,
                        "phase": phase,
                        "select_provider": select_reengineer_phase_provider,
                    }
                    try:
                        doc = await run_analyst("reengineer", context)
                    except ValueError as exc:  # the answer is not a JSON document
                        problems.append(f"{where}: unreadable answer: {exc}")
                        continue
                    except Exception as exc:  # noqa: BLE001 - a provider failure ends the run
                        problems.append(f"{where}: {exc}")
                        failed = True
                        break
                    doc, blocked = _filter_reengineer_doc(doc, where)
                    problems.extend(blocked)
                    check = check_analysis_doc(storage, doc)
                    if not check["ok"]:
                        problems.append(f"{where}: {'; '.join(check['violations'])}")
                        continue
                    applied = await apply_analysis_doc(
                        storage,
                        methodology,
                        doc,
                        run_source_id,
                        project_path,
                        require_estimate=False,
                        reengineer_code_dir=code_dir,
                    )
                    written += applied["written"]
                    merged += applied["merged"]
                    linked_count += int(applied.get("linked", 0) or 0)
                    problems += [f"{where}: {f['message']}" for f in applied["failed"]]
                if phase == "behaviour" and not failed:
                    scenario_link_result = link_detailed_scenario_targets(
                        storage, methodology
                    )
                    linked_count += scenario_link_result["linked_count"]
                    if scenario_evidence is not None:
                        e2e_info = scenario_evidence.get("e2e_tests") or {}
                        e2e_total = int(e2e_info.get("total") or 0)
                        e2e_covered = int(e2e_info.get("covered") or 0)
                        e2e_share = float(e2e_info.get("share") or 0.0)
                        report(
                            f"e2e tests covered by scenarios: {e2e_covered}/{e2e_total} ({e2e_share:.0%})"
                        )
                report_reengineer_phase_progress(phase, "ended", len(written), report)
                if failed:
                    break
                if len(problems) == before:
                    completed.add(phase)
            if hasattr(storage, "relocate_element_files"):
                storage.relocate_element_files()
            elements = [storage.read_element(s.id) for s in storage.list_all()]
            cov = coverage(code_dir, elements, methodology)
            if failed:
                ended = f"runner failed: {problems[-1]}"
                break
            invalid = validate_reengineer_pass(
                storage, methodology, set(written) | set(merged)
            )
            if is_incremental:
                ended = "incremental update complete"
                break
            previous, gap = gap, shortfall(cov)
            due = [p for p in requested if p not in finished_phases(requested, cov)]
            # No requested phase owns a short counter: another pass cannot move it.
            connectivity = None
            unnamed_report = None
            unnamed_share = None
            quality = None
            if not gap:
                unnamed_report = unnamed_source_files(code_dir, elements)
                unnamed_share = float(unnamed_report["share"])
                if ci_threshold is not None:
                    from src.mcp.metrics import compute_metrics

                    metrics = compute_metrics(storage)
                    connectivity = (metrics.connectivity_index, metrics.orphan_elements)
                if had_existing_model:
                    quality = reengineer_quality_metrics(code_dir, elements)
            ended = end_reason(
                gap,
                passes,
                max_passes,
                gap if not due else previous,
                connectivity=connectivity,
                threshold=ci_threshold,
                previous_connectivity=before_pass,
                unnamed_share=unnamed_share,
                previous_unnamed_share=before_unnamed_share,
                quality_metrics=quality,
                previous_quality_metrics=before_quality,
            )
            if passes >= max_passes or (ended and not invalid):
                break
            if invalid:
                due = due or list(requested)
                before_pass = None
                before_unnamed_share = None
                before_quality = None
                short_note = (
                    [shortfall_note(code_dir, elements, gap)] if gap else []
                ) + [validation_note(invalid)]
                continue
            if not gap and unnamed_report and unnamed_report["unnamed"] > 0:
                due = ["unnamed_files"]
                before_unnamed_share = unnamed_share
                before_pass = None
                before_quality = None
                short_note = [build_unnamed_files_pass_task(unnamed_report)]
                continue
            if (
                not gap
                and ci_threshold is not None
                and connectivity_gap(connectivity, ci_threshold)
            ):
                due, before_pass = ["connectivity"], connectivity
                before_unnamed_share = None
                before_quality = None
                short_note = [
                    build_connectivity_pass_task(metrics, elements, ci_threshold)
                ]
                continue
            if (
                not gap
                and quality is not None
                and (quality_task := build_quality_gap_pass_task(quality))
            ):
                due = ["quality_gaps"]
                before_quality = quality
                before_pass = None
                before_unnamed_share = None
                short_note = [quality_task]
                continue
            before_pass = None
            before_unnamed_share = None
            before_quality = None
            short_note = [
                shortfall_note(code_dir, elements, gap),
                "Take only this remaining scope; search before create and do not "
                "rewrite existing elements.",
            ]
        reason = partial_reason(gap or {}, invalid, passes, ended)
        if reason:
            problems.append(reason)
        if not gap and connectivity_gap(connectivity, ci_threshold):
            problems.append(ended)  # names connectivity and the unmet index or orphans
        total_linked = linked_count + len(linked_ops)
        if not written and not merged and not retired and not total_linked:
            problems.append("reengineer wrote no elements")
        if failed or not (written or merged or retired or total_linked):
            status = "error"
        else:
            status = "partial" if problems else "ok"
        if layer is not None:
            layer.positive = status == "ok"
            drain_op_events()
    marker_result = apply_marker_consent(
        storage,
        code_dir,
        element_ids=list(dict.fromkeys([*written, *merged])),
        consent=add_markers,
    )
    duplication_result: dict[str, Any] | None = None
    if not failed:
        from src.code_index.duplication import scan_duplications
        from src.code_index.duplication_store import (
            record_duplication_metrics,
            upsert_duplication_findings,
        )

        dup_project = Path(project_path) if project_path else code_dir
        dup_scan = scan_duplications(dup_project, storage, code_dir=code_dir)
        dup_findings = upsert_duplication_findings(dup_project, dup_scan["groups"])
        dup_snapshot = record_duplication_metrics(dup_project, dup_scan["summary"])
        duplication_result = {
            "groups": dup_scan["groups"],
            "findings": dup_findings,
            "summary": dup_scan["summary"],
            "metrics_snapshot": dup_snapshot,
        }
    per_aspect: dict[str, int] = {}
    for element_id in written:
        aspect_name = storage.read_element(element_id).aspect
        per_aspect[aspect_name] = per_aspect.get(aspect_name, 0) + 1
    return {
        "status": status,
        "message": "; ".join(problems),
        "written": written,
        "merged": merged,
        "retired": [r["element_id"] for r in retired],
        "per_aspect": per_aspect,
        "phases_completed": [
            p for p in finished_phases(requested, cov, elements) if p in completed
        ],
        "passes": passes,
        "coverage": cov,
        "end_reason": ended,
        "connectivity": None
        if connectivity is None
        else {
            "index": connectivity[0],
            "orphans": connectivity[1],
            "threshold": ci_threshold,
        },
        **(
            {"unnamed_source_files": unnamed_report}
            if unnamed_report is not None
            else {}
        ),
        **({"quality_metrics": quality} if quality is not None else {}),
        **({"validation_errors": len(invalid)} if invalid else {}),
        "markers": marker_result,
        **(
            {"e2e_tests": scenario_evidence["e2e_tests"]}
            if scenario_evidence is not None
            else {}
        ),
        **(
            {"scenario_links": scenario_link_result}
            if scenario_link_result is not None
            else {}
        ),
        **(
            {"duplication": duplication_result}
            if duplication_result is not None
            else {}
        ),
        **(
            {
                "incremental": True,
                "changed_files": sorted(batch_files.keys()),
            }
            if is_incremental
            else {}
        ),
    }


@implements("COM-2391", note="entry of ``source add`` and the MCP tool.")
async def start_open_core_analysis(
    storage: Any,
    methodology: Any,
    source_id: str,
    project_path: str = "",
    provider: Any = None,
) -> dict:
    """Start the open-core analysis of ``source_id`` with the user's own
    provider; an unknown id is refused and nothing is started.


    """
    if not source_id or not storage.exists(source_id):
        return {
            "status": "error",
            "message": f"unknown source id: {source_id!r}; nothing started",
        }
    if provider is None:
        from src.agents.tools import _get_provider_for_project

        provider = _get_provider_for_project(project_path)
    return await run_open_core_analysis(
        storage, methodology, source_id, provider_analyst(provider), project_path
    )


_AUTO_START_OFF: ContextVar[bool] = ContextVar("auto_start_off", default=False)


@contextmanager
@implements("COM-2873", note="the caller analyses the source it writes itself.")
def auto_start_suppressed() -> Iterator[None]:
    """Writes inside start no automatic analysis."""
    token = _AUTO_START_OFF.set(True)
    try:
        yield
    finally:
        _AUTO_START_OFF.reset(token)


@implements("COM-2391", note="automatic start from every intake path (storage write).")
def auto_start_analysis(storage: Any, source_id: str, project_path: str = "") -> bool:
    """Analyse a newly added source on its own with the user's provider.

    Starts only under the oss profile with no plugin loaded and a provider
    configured; the analysis runs on a background thread through
    ``start_open_core_analysis`` and marks the source ``done`` when it
    succeeds. Returns whether an analysis was started.
    """
    import threading

    if _AUTO_START_OFF.get():
        return False
    if not (oss_without_plugin() and provider_configured(project_path)):
        return False

    def _run() -> None:
        try:
            from src.agents.tools import system_caller
            from src.config.methodology import load_methodology

            methodology = load_methodology(Path(project_path) / "methodology.yaml")
            # a new thread has no tool caller: the analysts write as the host
            with system_caller(project_path):
                res = asyncio.run(
                    start_open_core_analysis(
                        storage, methodology, source_id, project_path
                    )
                )
            if res.get("status") == "ok":
                mark_analysed(storage, source_id)
        except Exception:  # noqa: BLE001 - a failed analysis never breaks the intake
            import logging

            logging.getLogger(__name__).exception(
                "open-core analysis of %s failed", source_id
            )

    threading.Thread(target=_run, name=f"open-core-analysis-{source_id}").start()
    return True


OPEN_CORE_ROLES = (*DEFAULT_ANALYSTS, COORDINATOR)
_ROLES_FILE = Path(".spec-editor") / "open_core_roles.json"


def _roles_state(project_path: str) -> dict[str, bool]:
    """Persisted on/off of every open-core role (on unless switched off)."""
    import json

    try:
        raw = json.loads((Path(project_path) / _ROLES_FILE).read_text())
    except (OSError, ValueError):
        raw = {}
    return {
        r: bool(raw.get(r, True)) if isinstance(raw, dict) else True
        for r in OPEN_CORE_ROLES
    }


@implements("COM-2451", note="operation ``list_open_core_roles`` of ``agents``.")
def list_open_core_roles(project_path: str) -> dict:
    """The open-core analyst roles, whether each runs and how many of each."""
    state = _roles_state(project_path)
    roles = {
        r: {
            "state": "running" if on else "stopped",
            "slots": {"busy": 0, "total": 1 if on else 0},
        }
        for r, on in state.items()
    }
    running = sorted(r for r, info in roles.items() if info["state"] == "running")
    return {"status": "ok", "roles": roles, "running": running, "count": len(running)}


@implements(
    "COM-2451", note="``agents start`` / ``agents stop`` under the oss profile."
)
def set_open_core_roles(
    project_path: str, enabled: bool, role: str | None = None
) -> dict:
    """Turn the open-core analyst roles (or only ``role``) on or off."""
    import json

    if role is not None and role not in OPEN_CORE_ROLES:
        return {"status": "error", "message": f"unknown open-core role: {role!r}"}
    state = _roles_state(project_path)
    for r in OPEN_CORE_ROLES if role is None else (role,):
        state[r] = enabled
    target = Path(project_path) / _ROLES_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(state, indent=2))
    return list_open_core_roles(project_path)


WAITING_MESSAGE = (
    "Analysis starts when a provider is connected: the added source stays "
    "unanalysed until then."
)
_WAITING_ATTR = "analysis"


def oss_without_plugin() -> bool:
    """True under the oss profile when no plugin is loaded."""
    import os

    from src.hooks import PROFILE_ENV_VAR, get_plugins

    return os.environ.get(PROFILE_ENV_VAR, "").strip() == "oss" and not get_plugins()


@implements("COM-2730")
def provider_configured(project_path: str = "") -> bool:
    """Whether the project names a provider of its own (local.yaml or env).

    The ``llm.models`` account record of ``init`` / ``account setup`` counts.

    """
    import os

    if os.environ.get("SPEC_EDITOR__AGENT_1__PROVIDER"):
        return True
    local = Path(project_path or ".") / "local.yaml"
    if not local.exists():
        return False
    from src.config.layered_settings import read_project_settings

    raw = read_project_settings(local.parent)
    if not raw:
        return False
    agents = raw.get("agents", raw)
    if isinstance(agents, dict) and isinstance(agents.get("agent_1"), dict):
        return True
    llm = raw.get("llm")
    if isinstance(llm, dict) and llm.get("provider") and llm.get("model"):
        return True
    from src.providers.provider_setup import configured_account_record

    return configured_account_record(local.parent) is not None


def waiting_sources(storage: Any) -> list[str]:
    """Ids of the sources left unanalysed for want of a provider."""
    return [
        e.id
        for e in storage.list_aspect("sources")
        if (getattr(e, "attributes", None) or {}).get(_WAITING_ATTR) == "waiting"
    ]


def _set_analysis_state(storage: Any, source_id: str, state: str) -> None:
    el = storage.read_element(source_id)
    attrs = dict(getattr(el, "attributes", None) or {})
    attrs[_WAITING_ATTR] = state
    storage.write_element(
        el.model_copy(update={"attributes": attrs}), actor="human:cli"
    )


def mark_analysed(storage: Any, source_id: str) -> None:
    """Record that the analysis of ``source_id`` succeeded."""
    _set_analysis_state(storage, source_id, "done")


@implements("COM-2450")
def report_waiting_analysis(
    storage: Any, project_path: str, source_ids: list[str]
) -> str:
    """Mark ``source_ids`` as waiting and tell the user once in the Inbox.

    Returns the message for the ``source add`` output.


    """
    from src.agents.questions import QuestionList

    already = bool(waiting_sources(storage))
    for sid in source_ids:
        _set_analysis_state(storage, sid, "waiting")
    if project_path and not already:
        QuestionList(Path(project_path)).ask(
            agent=COORDINATOR,
            question=WAITING_MESSAGE,
            options=["ok"],
            source=COORDINATOR,
            audience="owner",
        )
    return WAITING_MESSAGE


@implements("COM-2450")
async def start_waiting_analyses(
    storage: Any, methodology: Any, project_path: str = ""
) -> list[dict]:
    """With a provider connected, start the analysis of every waiting source
    through ``run_open_core_analysis``.


    """
    if not provider_configured(project_path):
        return []
    results = []
    for sid in waiting_sources(storage):
        res = await start_open_core_analysis(storage, methodology, sid, project_path)
        if res.get("status") == "ok":
            mark_analysed(storage, sid)
        results.append(res)
    return results


def notify_analysts_confirmed(storage: Any, project_path: str = "") -> dict:
    """Put a question in the Inbox for the confirmed SRC-BUG-* elements."""
    from src.agents.questions import QuestionList

    confirmed = [
        e
        for e in storage.list_all()
        if e.id.startswith("SRC-BUG-") and getattr(e, "status", "") == "confirmed"
    ]
    if not confirmed:
        return {"status": "ok", "notified": 0, "message": "No confirmed bugs"}
    if project_path:
        QuestionList(Path(project_path)).ask(
            agent=COORDINATOR,
            question=(
                "Confirmed bugs need their fix recorded in the requirements: "
                + ", ".join(e.id for e in confirmed)
            ),
            options=["recorded", "needs update"],
            context={"element_ids": [e.id for e in confirmed]},
            source=COORDINATOR,
            audience="team",
        )
    return {"status": "ok", "notified": len(confirmed)}


def request_helper(role: str, task: str, project_path: str = "") -> dict:
    """Record a helper request for the analysis team in the Inbox."""
    from src.agents.questions import QuestionList

    if project_path:
        QuestionList(Path(project_path)).ask(
            agent=COORDINATOR,
            question=f"Helper requested for {role}: {task}",
            options=["assign", "decline"],
            source=COORDINATOR,
            audience="team",
        )
    return {"status": "ok", "helper": f"analyst-{role}", "role": role, "task": task}


def _plugin_analysis_doc_checker(
    storage: Any, project_path: str
) -> Callable[..., dict] | None:
    """The first plugin's ``analysis_doc_checker`` (COM-2028 extension point)."""
    from src.hooks import get_plugins

    for plugin in get_plugins():
        checker = plugin.analysis_doc_checker(storage, project_path)
        if checker is not None:
            return checker
    return None


def plugin_check_analysis_doc_schema() -> dict | None:
    """The first plugin's ``check_analysis_doc`` schema, else ``None``."""
    from src.hooks import get_plugins

    for plugin in get_plugins():
        schema = plugin.analysis_doc_check_schema()
        if schema:
            return schema
    return None


@implements("COM-534", note="the analyst's call reaches the host's own validator.")
def _check_analysis_doc_handler(storage: Any, project_path: str) -> Callable[..., dict]:
    """``check_analysis_doc``: a plugin's checker when one is installed, else
    the open-core check.


    """

    def handler(doc=None, **kwargs):
        checker = _plugin_analysis_doc_checker(storage, project_path)
        if checker is not None:
            return checker(**kwargs)
        return check_analysis_doc(storage, doc or {})

    return handler


def build_analysis_handlers(
    storage: Any, project_path: str, methodology: Any = None
) -> dict[str, Callable]:
    """MCP handlers of the open-core analysis tools."""
    return {
        "check_analysis_doc": _check_analysis_doc_handler(storage, project_path),
        "notify_analysts_confirmed": lambda **__: notify_analysts_confirmed(
            storage, project_path
        ),
        "request_helper": lambda role="", task="", **__: request_helper(
            role, task, project_path
        ),
    }
