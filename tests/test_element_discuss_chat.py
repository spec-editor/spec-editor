"""Core Discuss with real storage and a fake LLM, with no cycle extensions."""

from src.extensions import registry
from src.mcp.system_tools import handle_system_command
from src.storage.filesystem import shared_storage
from src.storage.models import Element, ElementStatus
from src.tracing import verifies


@verifies("CON-043", note="@implements CON-044 @implements CON-045")
def test_discuss_uses_current_element_on_each_turn_without_cycle(tmp_path, monkeypatch):
    """"""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "_discovery_attempted", True)
    (tmp_path / "local.yaml").write_text("llm:\n  provider: fake\n  model: echo\n")
    storage = shared_storage(tmp_path)
    element = Element(
        id="MOD-1",
        aspect="modules",
        element_type="module",
        title="Discuss fixture",
        status=ElementStatus.REVIEWED,
        content="The current content of the selected element.",
    )
    storage.write_element(element, dedupe_by_title=False)
    args = {
        "command": "chat",
        "agent": "analytic-1",
        "message": "Explain this",
        "project_path": str(tmp_path),
        "element_id": element.id,
    }
    first = handle_system_command(args, storage)
    assert first["status"] == "ok", first
    assert first["model"] == "fake/echo"
    assert "Element MOD-1: Discuss fixture" in first["reply"]
    assert element.content in first["reply"]

    element.content = "Content edited between turns."
    storage.write_element(element, dedupe_by_title=False)
    second = handle_system_command(
        {
            **args,
            "message": "And now?",
            "history": [
                {"role": "user", "content": "Explain this"},
                {"role": "assistant", "content": first["reply"]},
            ],
        },
        storage,
    )
    assert second["status"] == "ok", second
    assert element.content in second["reply"]
    assert "The current content" not in second["reply"]

    manager = handle_system_command({**args, "agent": "product-mgr"}, storage)
    assert manager["status"] == "ok", manager
    assert "Element MOD-1" in manager["reply"]
    assert registry.registered_points() == []


def _project(tmp_path):
    (tmp_path / "local.yaml").write_text("llm:\n  provider: fake\n  model: echo\n")
    storage = shared_storage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-2",
            aspect="modules",
            element_type="module",
            title="Neighbour",
            status=ElementStatus.REVIEWED,
            content="x",
        ),
        dedupe_by_title=False,
    )
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="Subject",
            status=ElementStatus.REVIEWED,
            content="y" * 20000,
            parent="MOD-2",
        ),
        dedupe_by_title=False,
    )
    return storage


@verifies("CON-044")
def test_context_is_budgeted_and_has_one_hop_titles(tmp_path):
    """"""
    from src.mcp.element_discuss import CONTEXT_BUDGET, build_element_context

    storage = _project(tmp_path)
    context = build_element_context(storage, "MOD-1", str(tmp_path))
    assert len(context) <= CONTEXT_BUDGET
    assert "parent → MOD-2 Neighbour" in context


@verifies("CON-137")
def test_context_includes_incoming_links_and_context_linked_questions(tmp_path):
    """The analyst can answer what depends on an element, on every turn."""
    from src.agents.questions import QuestionList
    from src.mcp.element_discuss import build_element_context
    from src.storage.models import RelationshipEntry

    storage = _project(tmp_path)
    dependent = storage.read_element("MOD-2")
    dependent.relationships = {
        "depends_on": [RelationshipEntry(target="MOD-1", role="dependency")]
    }
    storage.write_element(dependent, dedupe_by_title=False)
    question = QuestionList(tmp_path).ask_product_question(
        agent="analytic-1",
        source="SRC-1",
        question="Which approach should we choose?",
        options=["Keep it", "Change it"],
        context={"element_ids": ["MOD-1"]},
    )
    assert question is not None

    context = build_element_context(storage, "MOD-1", str(tmp_path))
    assert "depends_on ← MOD-2 Neighbour" in context
    assert f"{question.id}: {question.question}" in context


@verifies("CON-044")
def test_turn_is_journaled_and_thread_loads(tmp_path, monkeypatch):
    """"""
    monkeypatch.setattr(registry, "_registered", {})
    monkeypatch.setattr(registry, "_discovery_attempted", True)
    storage = _project(tmp_path)
    args = {
        "command": "chat",
        "agent": "analytic-1",
        "project_path": str(tmp_path),
        "element_id": "MOD-1",
        "thread": "t1",
    }
    assert (
        handle_system_command({**args, "message": "first"}, storage)["status"] == "ok"
    )
    assert (
        handle_system_command({**args, "message": "second"}, storage)["status"] == "ok"
    )
    loaded = handle_system_command(
        {
            "command": "chat_thread",
            "project_path": str(tmp_path),
            "element_id": "MOD-1",
        },
        storage,
    )
    assert [t["question"] for t in loaded["turns"]] == ["first", "second"]
    assert all(t["reply"].startswith("echo:") for t in loaded["turns"])


@verifies("CON-044")
def test_stop_unknown_turn_is_not_running(tmp_path):
    """"""
    out = handle_system_command(
        {"command": "chat_stop", "turn_id": "nope", "project_path": str(tmp_path)}, None
    )
    assert out == {"status": "ok", "stopped": False}


@verifies("CON-136")
def test_new_thread_and_feedback_are_durable(tmp_path):
    """"""
    storage = _project(tmp_path)
    common = {"project_path": str(tmp_path), "element_id": "MOD-1"}
    result = handle_system_command(
        {
            **common,
            "command": "chat",
            "agent": "analytic-1",
            "message": "Explain",
            "turn_id": "vote-turn",
        },
        storage,
    )
    assert result["status"] == "ok", result
    assert (
        handle_system_command(
            {
                **common,
                "command": "chat_feedback",
                "turn_id": "vote-turn",
                "vote": "up",
            },
            storage,
        )["status"]
        == "ok"
    )
    loaded = handle_system_command({**common, "command": "chat_thread"}, storage)
    assert loaded["turns"][0]["vote"] == "up"
    new = handle_system_command({**common, "command": "chat_new_thread"}, storage)
    assert new["status"] == "ok"
    assert handle_system_command({**common, "command": "chat_thread"}, storage) == {
        "status": "ok",
        "thread": new["thread"],
        "turns": [],
    }
    old = handle_system_command(
        {**common, "command": "chat_thread", "thread": "MOD-1"}, storage
    )
    assert old["turns"][0]["reply"].startswith("echo:")


@verifies("CON-136")
def test_late_answer_does_not_reopen_a_replaced_thread(tmp_path):
    """Another open client can finish its old turn after New thread."""
    from src.mcp.element_discuss import record_turn

    storage = _project(tmp_path)
    common = {"project_path": str(tmp_path), "element_id": "MOD-1"}
    created = handle_system_command({**common, "command": "chat_new_thread"}, storage)
    record_turn(
        str(tmp_path),
        "MOD-1",
        thread="MOD-1",
        turn_id="late-turn",
        agent="analytic-1",
        question="Old question",
        reply="Late answer",
        status="ok",
    )
    loaded = handle_system_command({**common, "command": "chat_thread"}, storage)
    assert loaded == {"status": "ok", "thread": created["thread"], "turns": []}
    old = handle_system_command(
        {**common, "command": "chat_thread", "thread": "MOD-1"}, storage
    )
    assert old["turns"][0]["reply"] == "Late answer"


@verifies("CON-044")
def test_followup_uses_journal_history_instead_of_client_claims(tmp_path, monkeypatch):
    """"""
    from src.agents import tools
    from src.providers.fake_provider import FakeEchoProvider

    seen = []

    class CapturingProvider(FakeEchoProvider):
        async def complete(self, messages, **kwargs):
            seen.append(messages)
            return await super().complete(messages, **kwargs)

    monkeypatch.setattr(
        tools, "_get_provider_for_project", lambda _: CapturingProvider()
    )
    storage = _project(tmp_path)
    common = {
        "project_path": str(tmp_path),
        "element_id": "MOD-1",
        "thread": "server-history",
        "command": "chat",
        "agent": "analytic-1",
    }
    first = handle_system_command({**common, "message": "First question"}, storage)
    assert first["status"] == "ok"
    handle_system_command(
        {
            **common,
            "message": "Follow up",
            "history": [{"role": "user", "content": "FORGED HISTORY"}],
        },
        storage,
    )
    assert seen[1][1].content == "First question"
    assert seen[1][2].content == first["reply"]
    assert all("FORGED HISTORY" not in message.content for message in seen[1])


@verifies("CON-135", note="@implements CON-136")
def test_stream_stop_keeps_partial_answer_and_is_project_scoped(tmp_path, monkeypatch):
    """Exercise the actual synchronous command in its server thread."""
    import asyncio
    import time
    from concurrent.futures import ThreadPoolExecutor

    from src.agents import tools
    from src.providers.fake_provider import FakeEchoProvider
    from src.providers.text_stream import emit_text

    class WaitingProvider(FakeEchoProvider):
        async def complete(self, messages, **kwargs):
            emit_text("A partial answer")
            await asyncio.Event().wait()

    monkeypatch.setattr(tools, "_get_provider_for_project", lambda _: WaitingProvider())
    storage = _project(tmp_path)
    common = {
        "project_path": str(tmp_path),
        "element_id": "MOD-1",
        "turn_id": "stop-turn",
    }
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(
            handle_system_command,
            {**common, "command": "chat", "agent": "analytic-1", "message": "Explain"},
            storage,
        )
        for _ in range(300):
            progress = handle_system_command(
                {**common, "command": "chat_progress"}, storage
            )
            if progress["reply"]:
                break
            time.sleep(0.01)
        assert progress == {"status": "running", "reply": "A partial answer"}
        assert (
            handle_system_command(
                {
                    **common,
                    "project_path": str(tmp_path / "other"),
                    "command": "chat_progress",
                },
                storage,
            )["reply"]
            == ""
        )
        assert handle_system_command({**common, "command": "chat_stop"}, storage)[
            "stopped"
        ]
        stopped = future.result(timeout=3)
        assert stopped["status"] == "stopped"
        assert stopped["reply"] == "A partial answer"
    loaded = handle_system_command({**common, "command": "chat_thread"}, storage)
    assert loaded["turns"][0]["reply"] == "A partial answer"
    assert loaded["turns"][0]["status"] == "stopped"


@verifies("CON-136")
def test_owner_action_uses_auth_roles_and_returns_answer_to_thread(
    tmp_path, monkeypatch
):
    """"""
    from src import auth
    from src.agents.questions import QuestionList
    from src.auth import NoopAuthProvider

    storage = _project(tmp_path)
    common = {
        "project_path": str(tmp_path),
        "element_id": "MOD-1",
        "thread": "owner-thread",
    }
    assert handle_system_command({**common, "command": "chat_viewer"}, storage)[
        "is_owner"
    ]
    question_args = {
        **common,
        "command": "chat_ask_owner",
        "question": "Should we adopt this recommendation?",
        "options": ["Adopt it", "Keep current"],
        "summary": "The discussion summary",
    }
    assert handle_system_command(question_args, storage)["status"] == "error"

    class TeamAuth(NoopAuthProvider):
        def get_roles(self, user, domain=""):
            return ["analyst"]

    monkeypatch.setattr(auth, "create_auth_provider", lambda _: TeamAuth())
    assert not handle_system_command({**common, "command": "chat_viewer"}, storage)[
        "is_owner"
    ]
    asked = handle_system_command(question_args, storage)
    assert asked["status"] == "ok", asked
    questions = QuestionList(tmp_path)
    stored = questions.get(asked["question_id"])
    assert stored.audience == "owner"
    assert stored.source == "MOD-1"
    assert stored.context["summary"] == "The discussion summary"
    questions.answer(stored.id, "Adopt it")
    loaded = handle_system_command({**common, "command": "chat_thread"}, storage)
    assert loaded["turns"][0]["agent"] == "owner"
    assert loaded["turns"][0]["reply"] == "Adopt it"
