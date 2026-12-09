"""A new CLI session starts from the observation block (REQ-084)."""

from src.agents.compaction import OBSERVATION_BLOCK
from src.providers.base import Message, MessageRole
from src.providers.claude_code_provider import _flatten_messages


def test_new_session_transcript_starts_at_observation_block():
    messages = [
        Message(role=MessageRole.SYSTEM, content="sys"),
        Message(role=MessageRole.USER, content="old"),
        Message(role=MessageRole.USER, content="obs", name=OBSERVATION_BLOCK),
        Message(role=MessageRole.USER, content="new"),
    ]
    system, prompt = _flatten_messages(messages)
    assert system == "sys"
    assert prompt == "User: obs\n\nUser: new"


def test_without_block_whole_history_is_sent():
    messages = [
        Message(role=MessageRole.USER, content="a"),
        Message(role=MessageRole.ASSISTANT, content="b"),
    ]
    assert _flatten_messages(messages)[1] == "User: a\n\nAssistant: b"


def test_resume_sends_only_new_turn_not_block():
    from src.providers.claude_code_provider import _flatten_messages as f

    messages = [
        Message(role=MessageRole.USER, content="obs", name=OBSERVATION_BLOCK),
        Message(role=MessageRole.USER, content="new"),
    ]
    assert f(messages[-1:])[1] == "User: new"
