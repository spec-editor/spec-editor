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

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterator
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


@implements("COM-384.classify_module_ownership", silent=True)
async def apply_analysis_doc(
    storage: Any,
    methodology: Any,
    doc: dict,
    source_id: str,
    project_path: str,
    *,
    require_estimate: bool = True,
) -> dict:
    """Write the elements and links of ``doc`` into the model and the
    questions into the Inbox.

    """
    from src.agents.questions import QuestionList, QuestionWithoutOptionsError
    from src.agents.tools import add_relationship_tool, write_element_tool
    from src.config.project_identity import caller_identity

    identity = caller_identity(project_path) if project_path else {}
    ids: dict[str, str] = {}
    written: list[str] = []
    merged: list[str] = []
    failed: list[Any] = []
    for el in doc.get("elements") or []:
        res = await write_element_tool(
            storage,
            methodology,
            # a parent: an earlier element of the doc (by title) or a model id
            parent=ids.get(_norm(el.get("parent") or ""), el.get("parent")) or None,
            aspect=el["aspect"],
            element_type=el["element_type"],
            title=el["title"],
            content=el.get("content", ""),
            provenance_source=el.get("provenance_source") or None,
            provenance_sources=el.get("provenance_sources") or None,
            derived_from=list(
                dict.fromkeys(
                    [
                        *(el.get("derived_from") or []),
                        *([source_id] if source_id else []),
                    ]
                )
            )
            or None,
            intent="create",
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

REENGINEER_PHASES: dict[str, str] = {
    "structure": "modules by function, data entities and one field element per "
    "field of each entity.",
    "devops": "one build_artifact per buildable artifact (image, package, make "
    "target, pipeline), linked to the modules it builds.",
    "api": "one api_endpoint per API route group, linked to its module.",
    "ui": "one screen per page or route under its section, linked to the "
    "endpoints and entities it uses.",
    "behaviour": "one detailed scenario per user-facing flow under a high level "
    "scenario, with its steps in order, linked to screens and endpoints.",
}


def _scope_files(root: Path) -> dict[str, Path]:
    """The code and build files of the reengineer scope by relative path.

    Nothing else is ever read, so ``.env`` files, keys and certificates are out;
    symlinks are not followed.
    """
    from src.ui.adapters.standalone import StandaloneAdapter

    files: dict[str, Path] = {}
    for rel in StandaloneAdapter().walk_directory(root):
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


@implements("COM-2815.run_reengineer_in_process", "COM-384", "COM-2747", "REQ-490")
def _reengineer_tools(
    storage: Any,
    methodology: Any,
    files: dict[str, Path],
    project_path: str,
    written: list[str],
    merged: list[str],
    source_id: str = "",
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
    ) -> dict:
        refusal = reengineer_tool_own_element_refusal(aspect, element_type)
        if refusal is not None:
            return {"status": "error", "message": refusal}
        res = await model_tools.write_element_tool(
            storage,
            methodology,
            aspect=aspect,
            element_type=element_type,
            title=title,
            content=content,
            parent=parent or None,
            provenance_source=provenance_source or None,
            provenance_sources=provenance_sources or None,
            derived_from=[source_id] if source_id else None,
            intent="create",
            project_key=identity.get("project_key"),
            project_path=project_path or None,
            require_estimate=False,
        )
        if res.get("status") == "ok" and res.get("element_id"):
            (merged if res.get("merged") else written).append(res["element_id"])
        return res

    async def add_relationship(source_id: str, rel_type: str, target_id: str) -> dict:
        return await model_tools.add_relationship_tool(
            storage, source_id, rel_type, target_id, methodology=methodology
        )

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
                "aspect": text,
                "element_type": text,
                "title": text,
                "content": text,
                "parent": {"type": "string", "description": "Parent element id"},
                "provenance_source": {"type": "string", "description": "file:line"},
                "provenance_sources": {
                    "type": "array",
                    "items": text,
                    "description": "Every source file path the element is built from",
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


@implements(
    "COM-2822.keep_model_across_runs",
    "COM-2815.run_reengineer_in_process",
    "COM-384",
    "COM-1704",
    "COM-2656",
    "COM-2824",
    "COM-2747",
    "COM-2903",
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
    batches = _code_batches(files)
    if not batches:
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
        build_unnamed_files_pass_task,
        connectivity_gap,
        coverage,
        end_reason,
        ensure_reengineer_source,
        finished_phases,
        partial_reason,
        shortfall,
        shortfall_note,
        unnamed_source_files,
        validate_reengineer_pass,
        validation_note,
    )

    run_id = new_run_id("reengineer")
    layer_cm: Any = nullcontext()
    if project_path and (Path(project_path) / "project.yaml").is_file():
        _emit_role_event(project_path, "run/start", "reengineer", {}, run_id)
        layer_cm = role_layer(project_path, "reengineer", run_id=run_id)

    with layer_cm as layer:
        run_source_id = ensure_reengineer_source(storage, methodology, code_dir) or ""
        written: list[str] = []
        merged: list[str] = []
        problems: list[str] = []
        completed: set[str] = set()
        invalid: list[str] = []
        tools, call_tool = _reengineer_tools(
            storage,
            methodology,
            files,
            project_path,
            written,
            merged,
            source_id=run_source_id,
        )
        requested = [p for p in REENGINEER_PHASES if p in phases]
        due = list(requested)
        failed = False
        passes = 0
        cov: dict = {}
        gap: dict[str, int] | None = None
        ended = ""
        short_note: list[str] = []
        connectivity: tuple[float, int] | None = None
        before_pass: tuple[float, int] | None = None
        unnamed_report: dict[str, Any] | None = None
        unnamed_share: float | None = None
        before_unnamed_share: float | None = None
        tasks = {
            **REENGINEER_PHASES,
            "unnamed_files": _UNNAMED_FILES_TASK,
            "connectivity": _CONNECTIVITY_TASK,
        }
        while True:
            passes += 1
            if passes > 1:
                report(f"pass {passes}: {', '.join(due)}")
            for phase in due:
                report(f"phase: {phase}")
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
                                *short_note,
                                *(f"--- {name}\n{text}" for name, text in batch),
                            ]
                        ),
                        "existing": [f"{s.id} {s.title}" for s in storage.list_all()],
                        "tools": tools,
                        "call_tool": call_tool,
                        "project_path": project_path,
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
                    )
                    written += applied["written"]
                    merged += applied["merged"]
                    problems += [f"{where}: {f['message']}" for f in applied["failed"]]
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
            previous, gap = gap, shortfall(cov)
            due = [p for p in requested if p not in finished_phases(requested, cov)]
            # No requested phase owns a short counter: another pass cannot move it.
            connectivity = None
            unnamed_report = None
            unnamed_share = None
            if not gap:
                unnamed_report = unnamed_source_files(code_dir, elements)
                unnamed_share = float(unnamed_report["share"])
                if ci_threshold is not None:
                    from src.mcp.metrics import compute_metrics

                    metrics = compute_metrics(storage)
                    connectivity = (metrics.connectivity_index, metrics.orphan_elements)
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
            )
            if passes >= max_passes or (ended and not invalid):
                break
            if invalid:
                due = due or list(requested)
                before_pass = None
                before_unnamed_share = None
                short_note = (
                    [shortfall_note(code_dir, elements, gap)] if gap else []
                ) + [validation_note(invalid)]
                continue
            if not gap and unnamed_report and unnamed_report["unnamed"] > 0:
                due = ["unnamed_files"]
                before_unnamed_share = unnamed_share
                before_pass = None
                short_note = [build_unnamed_files_pass_task(unnamed_report)]
                continue
            if not gap and ci_threshold is not None:
                due, before_pass = ["connectivity"], connectivity
                before_unnamed_share = None
                short_note = [
                    build_connectivity_pass_task(metrics, elements, ci_threshold)
                ]
                continue
            before_pass = None
            before_unnamed_share = None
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
        if not written and not merged:
            problems.append("reengineer wrote no elements")
        if failed or not (written or merged):
            status = "error"
        else:
            status = "partial" if problems else "ok"
        if layer is not None:
            layer.positive = status == "ok"
            drain_op_events()
    per_aspect: dict[str, int] = {}
    for element_id in written:
        aspect_name = storage.read_element(element_id).aspect
        per_aspect[aspect_name] = per_aspect.get(aspect_name, 0) + 1
    return {
        "status": status,
        "message": "; ".join(problems),
        "written": written,
        "merged": merged,
        "per_aspect": per_aspect,
        "phases_completed": [
            p for p in finished_phases(requested, cov) if p in completed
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
        **({"validation_errors": len(invalid)} if invalid else {}),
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
