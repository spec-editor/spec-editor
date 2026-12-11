"""Owner question delivery through the router and chat backends."""

import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.agents.questions import Question, QuestionList
from src.channels import owner_push
from src.channels.backends.telegram_chat import TelegramChatChannel
from src.channels.models import LifecycleEvent
from src.channels.owner_push import push_lifecycle_event, push_owner_question
from src.journal.store import connect_op_store, load_events
from src.tracing import implements_module

implements_module("COM-2435", "COM-2436")


def _channel(name="owners", **response):
    return {
        "type": "telegram",
        "name": name,
        "kind": "chat",
        "response": {"mode": "per_event", **response},
    }


def _configure(tmp_path, channels):
    (tmp_path / "local.yaml").write_text(
        json.dumps({"channels": channels}), encoding="utf-8"
    )


def _ask(ql, text="Pick one?", source="SRC-1", **kwargs):
    return ql.ask(
        "a", text, ["x"], audience="owner", source=source, category="product", **kwargs
    )


@pytest.fixture
def deliveries(monkeypatch):
    sent = []

    async def push(self, event):
        sent.append((self._config.channel_id, event))
        return True

    monkeypatch.setattr(TelegramChatChannel, "push", push)
    return sent


@pytest.mark.parametrize(
    "channels",
    [[], [{**_channel(), "enabled": False}], [{"type": "jira", "kind": "tracker"}]],
    ids=["absent", "disabled", "tracker-only"],
)
def test_no_channel_one_finding(tmp_path, channels):
    _configure(tmp_path, channels)
    first = _ask(QuestionList(tmp_path), "First?")
    second = _ask(QuestionList(tmp_path), "Second?", source="SRC-2")

    from src import tracing

    findings = load_events(
        tmp_path, kinds=["owner_push/no-chat-channel"], as_dicts=True
    )
    assert len(findings) == 1
    tracing._op_event_queue.join()
    messages = (
        connect_op_store(tmp_path)
        .execute(
            "SELECT message FROM op_events WHERE event = 'owner_push/no-chat-channel'"
        )
        .fetchall()
    )
    assert len(messages) == 1
    assert "no chat channel is configured" in messages[0][0]
    assert {q.id for q in QuestionList(tmp_path).list_open()} == {first.id, second.id}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["owner_question", "owner_review"])
async def test_owner_question_and_review_reach_telegram(tmp_path, monkeypatch, kind):
    """Exercise ask -> router -> Telegram push, mocking only the Telegram SDK."""
    channel = _channel()
    channel["config"] = {
        "api_id": 123,
        "phone": "+123456789",
        "chat_ids": ["-100123"],
    }
    monkeypatch.setenv("TELEGRAM_API_HASH", "test-hash")
    _configure(tmp_path, [channel])
    client = SimpleNamespace(
        start=AsyncMock(), send_message=AsyncMock(), disconnect=AsyncMock()
    )
    monkeypatch.setitem(
        sys.modules,
        "telethon",
        SimpleNamespace(TelegramClient=Mock(return_value=client)),
    )

    ql = QuestionList(tmp_path)
    q = _ask(ql, "Approve this choice?\nLong review details", context={"kind": kind})

    client.send_message.assert_awaited_once()
    chat_id, text = client.send_message.await_args.args
    assert chat_id == -100123
    assert q.id in text and "Approve this choice?" in text
    assert "Long review details" not in text and "\n" not in text
    assert f"/?view=inbox&element={q.id}" in text
    client.disconnect.assert_awaited_once()
    assert ql.get(q.id) == q


def test_push_once_within_window(tmp_path, deliveries):
    _configure(tmp_path, [_channel()])
    ql = QuestionList(tmp_path)
    first = _ask(ql)
    assert _ask(ql).id == first.id
    ql.update_many({first.id: {"status": "answered"}})
    second = _ask(QuestionList(tmp_path), "  PICK ONE?  ")
    assert second.id != first.id
    assert push_owner_question(tmp_path, second) == "suppressed"
    assert len(deliveries) == 1
    event = deliveries[0][1]
    assert isinstance(event, LifecycleEvent)
    assert event.event_type == "owner_question" and event.element_id == first.id
    assert event.metadata["inbox_link"] == f"/?view=inbox&element={first.id}"
    assert QuestionList(tmp_path).list_open() == [second]


def test_each_channel_uses_its_own_dedup_window(tmp_path, monkeypatch, deliveries):
    _configure(
        tmp_path,
        [
            _channel("short", dedup_window_seconds=60),
            _channel("long", dedup_window_seconds=3600),
        ],
    )
    now = [10000]
    monkeypatch.setattr(owner_push, "time", SimpleNamespace(time=lambda: now[0]))
    q = _ask(QuestionList(tmp_path), context={"kind": "review"})
    assert len(deliveries) == 2

    now[0] += 60
    assert push_owner_question(tmp_path, q) == "pushed"
    assert [channel_id for channel_id, _ in deliveries] == [
        "telegram:short",
        "telegram:long",
        "telegram:short",
    ]
    now[0] = 13600
    assert push_owner_question(tmp_path, q) == "pushed"
    assert len(deliveries) == 5


@pytest.mark.parametrize(
    "failure", [False, RuntimeError("offline")], ids=["false", "exception"]
)
def test_failed_channel_retries_without_repeating_success(
    tmp_path, monkeypatch, failure
):
    _configure(tmp_path, [_channel("retry"), _channel("working")])
    attempts = []

    async def push(self, event):
        name = self._config.name
        attempts.append(name)
        if name == "retry" and attempts.count(name) == 1:
            if isinstance(failure, Exception):
                raise failure
            return failure
        return True

    monkeypatch.setattr(TelegramChatChannel, "push", push)
    q = _ask(QuestionList(tmp_path))
    assert attempts == ["retry", "working"]
    assert push_owner_question(tmp_path, q) == "pushed"
    assert attempts == ["retry", "working", "retry"]
    assert push_owner_question(tmp_path, q) == "suppressed"
    assert QuestionList(tmp_path).get(q.id) == q


@pytest.mark.parametrize(
    "response",
    [
        {"mode": "silent"},
        {"include_severities": ["error"]},
        {"comment_on": ["deployed"]},
    ],
    ids=["silent", "severity", "event-type"],
)
def test_router_filters_leave_question_in_inbox(tmp_path, deliveries, response):
    _configure(tmp_path, [_channel(**response)])
    q = _ask(QuestionList(tmp_path))
    assert deliveries == []
    assert QuestionList(tmp_path).get(q.id) == q


def test_team_question_is_not_pushed(tmp_path, deliveries):
    _configure(tmp_path, [_channel()])
    q = QuestionList(tmp_path).ask("a", "Choose?", ["x"], audience="team")
    assert deliveries == []
    assert QuestionList(tmp_path).get(q.id) == q


@pytest.mark.parametrize("configured", [False, True], ids=["one-finding", "one-push"])
def test_concurrent_repeats_are_suppressed(tmp_path, monkeypatch, configured):
    _configure(tmp_path, [_channel()] if configured else [])
    sent = []

    async def push(self, event):
        await asyncio.sleep(0.01)
        sent.append(event)
        return True

    monkeypatch.setattr(TelegramChatChannel, "push", push)
    q = Question(id="Q-1", question="Choose?", source="SRC-1", audience="owner")
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: push_owner_question(tmp_path, q), range(4)))
    if configured:
        assert len(sent) == 1
        assert sorted(outcomes) == ["pushed", "suppressed", "suppressed", "suppressed"]
    else:
        assert outcomes == ["inbox_only"] * 4
        assert len(load_events(tmp_path, kinds=["owner_push/no-chat-channel"])) == 1


def test_shared_lifecycle_push_still_uses_router(tmp_path, deliveries):
    _configure(tmp_path, [_channel()])
    assert push_lifecycle_event(tmp_path, "gate", "COM-2437", "Review needed") is True
    assert deliveries[0][1].message == "Review needed"
