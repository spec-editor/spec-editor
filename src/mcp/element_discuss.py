"""Server-side Discuss turn: element context, journaled thread, ladder, stop.

Core, not a plugin: everything here works with no extension registered.





"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("CON-043", "CON-044", "CON-045", "CON-137")


#: Role the turns are journaled and costed under.
DISCUSS_ROLE = "discuss"
#: Journal kind of one turn, carried on the element.
TURN_KIND = "discuss/turn"
#: Fixed context budget, characters: the whole block and each section's share.
CONTEXT_BUDGET = 6000
_SECTION_BUDGET = {
    "content": 2400,
    "relationships": 1000,
    "code": 800,
    "questions": 800,
    "source": 1000,
}

_running: dict[tuple[str, str], asyncio.Task[Any]] = {}
_running_loops: dict[tuple[str, str], asyncio.AbstractEventLoop] = {}
_running_lock = threading.Lock()
_progress: dict[tuple[str, str], dict[str, Any]] = {}


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


def _title(storage: Any, element_id: str) -> str:
    try:
        return getattr(storage.read_element(element_id), "title", "") or ""
    except Exception:
        return ""


def _code_locations(storage: Any, element_id: str) -> list[str]:
    """``path:line symbol`` from the held code index; empty without the delivery plugin."""
    from src.extensions.registry import get_extension, has_extension

    project_path = getattr(storage, "_project_path", None)
    delivery = get_extension("delivery")
    if project_path is None:
        return []
    try:
        if has_extension("delivery"):
            index = delivery.code_bindings_index(project_path).index
        else:
            from src.code_index.bindings import held_index

            index = held_index(project_path)
        anns = index.get(element_id, []) or []
    except Exception:
        return []
    return [f"{a.rel_path}:{a.line} {a.symbol or ''}".strip() for a in anns]


@implements("CON-044", "CON-146")
def build_element_context(storage: Any, element_id: str, project_path: str) -> str:
    """The element's context for ONE turn, rebuilt from ``element_id`` within ``CONTEXT_BUDGET``.

    Content, one-hop relationships with titles, code locations, the element's
    open questions and its source. The questions are read on every turn, so a
    waiting-questions list names only those open now and is absent when none are.



    """
    from src.agents.questions import QuestionList

    el = storage.read_element(element_id)
    parts = [
        f"Element {element_id}: {el.title}\n\n"
        f"Current content:\n{_clip(el.content, _SECTION_BUDGET['content'])}"
    ]

    links: list[str] = []
    for rel_type, entries in (el.relationships or {}).items():
        for entry in entries:
            links.append(
                f"{rel_type} → {entry.target} {_title(storage, entry.target)}".rstrip()
            )
    for related in sorted(storage.find_related(element_id), key=lambda item: item.id):
        if related.id == element_id:
            continue
        for rel_type, entries in (related.relationships or {}).items():
            if any(entry.target == element_id for entry in entries):
                links.append(f"{rel_type} ← {related.id} {related.title}".rstrip())
    if el.parent:
        links.append(f"parent → {el.parent} {_title(storage, el.parent)}".rstrip())
    links += [f"child → {c} {_title(storage, c)}".rstrip() for c in el.children]
    if links:
        parts.append(
            "Relationships (one hop):\n"
            + _clip("\n".join(links), _SECTION_BUDGET["relationships"])
        )

    code = _code_locations(storage, element_id)
    if code:
        parts.append(
            "Code locations:\n" + _clip("\n".join(code), _SECTION_BUDGET["code"])
        )

    try:
        open_q = [
            q
            for q in QuestionList(Path(project_path)).query(status="open")
            if element_id in (q.source, q.agent)
            or element_id in q.context.get("element_ids", [])
            or element_id in q.question
        ]
    except Exception:
        open_q = []
    if open_q:
        parts.append(
            "Open questions on this element:\n"
            + _clip(
                "\n".join(f"{q.id}: {q.question}" for q in open_q),
                _SECTION_BUDGET["questions"],
            )
        )

    sources = list(el.derived_from or [])
    if el.provenance is not None:
        sources.append(el.provenance.source)
    if sources:
        lines = [f"{s} {_title(storage, s)}".rstrip() for s in sources]
        parts.append("Source:\n" + _clip("\n".join(lines), _SECTION_BUDGET["source"]))

    return _clip("\n\n".join(parts), CONTEXT_BUDGET)


@implements("CON-044")
def load_thread(
    project_path: str, element_id: str, thread: str | None = None
) -> list[dict[str, Any]]:
    """The element's thread from the journal, oldest first (``thread`` narrows to one)."""
    from src.journal import get_journal
    from src.journal.reader import JournalReader

    if get_journal(project_path) is None:
        return []
    turns = []
    for ev in JournalReader(project_path).iter_events(
        kinds=[TURN_KIND], element=element_id
    ):
        p = ev.payload
        if thread and p.get("thread") != thread:
            continue
        turns.append(
            {
                "seq": ev.seq,
                "ts": ev.ts,
                "turn_id": p.get("turn_id"),
                "thread": p.get("thread"),
                "agent": p.get("agent"),
                "question": p.get("question", ""),
                "reply": p.get("reply", ""),
                "model": p.get("model"),
                "rung": p.get("rung"),
                "cost_usd": p.get("cost_usd", 0.0),
                "status": p.get("status", "ok"),
            }
        )
    votes = {}
    for event in JournalReader(project_path).iter_events(
        kinds=["discuss/feedback"], element=element_id
    ):
        votes[event.payload.get("turn_id")] = event.payload.get("vote")
    for turn in turns:
        if turn["turn_id"] in votes:
            turn["vote"] = votes[turn["turn_id"]]
    from src.agents.questions import QuestionList

    for question in QuestionList(Path(project_path)).query():
        if (
            question.source == element_id
            and question.context.get("discuss_thread") == thread
            and question.answer
        ):
            turns.append(
                {
                    "turn_id": question.id,
                    "question": question.question,
                    "reply": question.answer,
                    "agent": "owner",
                    "status": "answered",
                    "thread": thread,
                    "ts": question.answered_at,
                }
            )
    return turns


def record_turn(project_path: str, element_id: str, **payload: Any) -> None:
    """Journal one finished turn on the element; never raises."""
    from src.journal import get_journal

    try:
        writer = get_journal(project_path)
        if writer is not None:
            writer.append(TURN_KIND, payload, agent=DISCUSS_ROLE, elements=[element_id])
    except Exception:
        pass


def next_rung(project_path: str, current: int | None) -> tuple[int, Any] | None:
    """The ladder rung after ``current`` (``None`` = none used yet) for the discuss role.

    ``None`` when the registry gives the role no further rung.
    """
    ladder = analyst_ladder(project_path)
    index = 0 if current is None else current + 1
    return (index, ladder[index]) if index < len(ladder) else None


def analyst_ladder(project_path: str) -> tuple[Any, ...]:
    from src.providers.model_registry import registry_path
    from src.providers.model_registry_service import registry_service

    if not registry_path(project_path).is_file():
        return ()
    return registry_service(project_path).ladder_for("analyst")


@implements("REQ-374")
def provider_for_rung(project_path: str, profile: Any):
    """Resolve the chosen rung through the gateway."""
    from src.config.settings import AgentConfig
    from src.llm.gateway import configured_provider

    return configured_provider(
        AgentConfig(provider=profile.provider, model=profile.model, role="analyst"),
        project_path=project_path,
    )


async def complete_cancellable(
    turn_id: str, provider: Any, messages: list[Any], project_path: str = ""
) -> Any:
    """``provider.complete`` registered under ``turn_id`` so ``stop_turn`` can cancel it."""
    from src.providers.text_stream import text_observer

    key = (str(Path(project_path).resolve()), turn_id)
    with _running_lock:
        # Only recent, finished snapshots are retained; active calls stay readable.
        for old_key, value in list(_progress.items()):
            if time.monotonic() - value["updated"] > 300 and old_key not in _running:
                _progress.pop(old_key, None)
        _progress[key] = {"reply": "", "status": "running", "updated": time.monotonic()}

    def on_text(delta: str) -> None:
        with _running_lock:
            _progress[key]["reply"] += delta
            _progress[key]["updated"] = time.monotonic()

    token = text_observer.set(on_text)
    from src.llm.gateway import gateway_complete

    task = asyncio.ensure_future(
        gateway_complete(
            "element-discuss",
            messages,
            project_path=project_path or None,
            provider=provider,
        )
    )
    with _running_lock:
        _running[key] = task
        _running_loops[key] = asyncio.get_running_loop()
    try:
        response = await task
        with _running_lock:
            _progress[key].update(reply=response.content or "", status="ok")
        return response
    except asyncio.CancelledError:
        with _running_lock:
            _progress[key]["status"] = "stopped"
        raise
    except Exception:
        with _running_lock:
            _progress[key]["status"] = "error"
        raise
    finally:
        text_observer.reset(token)
        with _running_lock:
            _running.pop(key, None)
            _running_loops.pop(key, None)


def turn_progress(project_path: str, turn_id: str) -> dict[str, Any]:
    with _running_lock:
        value = _progress.get((str(Path(project_path).resolve()), turn_id))
        return (
            {"status": value["status"], "reply": value["reply"]}
            if value
            else {"status": "pending", "reply": ""}
        )


def current_thread(project_path: str, element_id: str) -> str:
    from src.journal.reader import JournalReader

    thread = element_id
    explicitly_started = False
    for event in JournalReader(project_path).iter_events(
        kinds=["discuss/thread", TURN_KIND], element=element_id
    ):
        if event.kind == "discuss/thread":
            thread = event.payload["thread"]
            explicitly_started = True
        elif not explicitly_started:
            thread = event.payload.get("thread") or thread
        # A turn in an older thread may finish after New thread in another
        # client. Its completion must not change the current thread.
    return thread


def viewer_is_owner(project_path: str) -> bool:
    from src.agents.tools import get_tool_caller
    from src.auth import create_auth_provider

    # The single-user auth provider grants admin. Enterprise providers return
    # the caller's actual project roles through the same authorization API.
    return bool(
        {"owner", "admin"}.intersection(
            create_auth_provider(project_path).get_roles(get_tool_caller())
        )
    )


def stop_turn(turn_id: str, project_path: str = "") -> bool:
    """Cancel a running turn; ``False`` when it is not running."""
    with _running_lock:
        key = (str(Path(project_path).resolve()), turn_id)
        task, loop = _running.get(key), _running_loops.get(key)
    if task is None or loop is None:
        return False
    loop.call_soon_threadsafe(task.cancel)
    return True


def new_turn_id() -> str:
    return uuid.uuid4().hex[:12]


def elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
