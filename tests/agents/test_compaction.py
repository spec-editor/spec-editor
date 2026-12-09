"""ContextCompactor tests — smart context compaction."""

from src.agents.compaction import ContextCompactor
from src.providers.base import Message, MessageRole


class TestContextCompactor:
    """ContextCompactor: plan, result, token budget."""

    def test_initial_state(self):
        """New compactor is empty."""
        c = ContextCompactor()
        assert c.calls == 0
        assert c.total_tokens == 0
        assert not c.should_compact([])

    def test_record_plan_captures_first_message(self):
        """record_plan saves only the first message."""
        c = ContextCompactor()
        c.record_plan("Will create modules and UI")
        c.record_plan("This is already second — ignored")
        assert "Will create modules and UI" in c._first_plan

    def test_record_tool_call_counts_aspects(self):
        """record_tool_call counts aspects for write_element."""
        c = ContextCompactor()
        c.record_tool_call("write_element", {"aspect": "modules"})
        c.record_tool_call("write_element", {"aspect": "modules"})
        c.record_tool_call("write_element", {"aspect": "user_interface"})
        c.record_tool_call("add_relationship", {})
        assert c._aspect_counts["modules"] == 2
        assert c._aspect_counts["user_interface"] == 1
        assert c._tool_counts["add_relationship"] == 1

    def test_compact_preserves_system_prompt(self):
        """After compaction, the system prompt is preserved."""
        c = ContextCompactor()
        messages = [
            Message(role=MessageRole.SYSTEM, content="SYSTEM"),
            Message(
                role=MessageRole.ASSISTANT,
                content="plan: create modules",
                tool_calls=[],
                name="Agent 1",
            ),
        ]
        c.record_llm_call(10, 5)
        c.record_plan("plan: create modules")
        result = c.compact(messages, reason="test")
        assert result[0].role == MessageRole.SYSTEM
        assert result[0].content == "SYSTEM"

    def test_compact_includes_plan_in_summary(self):
        """Summary contains the plan."""
        c = ContextCompactor()
        messages = [
            Message(role=MessageRole.SYSTEM, content="SYS"),
            Message(
                role=MessageRole.ASSISTANT,
                content="final answer",
                tool_calls=[],
                name="Agent 1",
            ),
        ]
        c.record_llm_call(10, 5)
        c.record_plan("build modules")
        result = c.compact(messages, reason="test")
        summary = result[1].content  # second message is the summary
        assert "build modules" in summary
        assert "[Context compacted:" in summary

    def test_reset_clears_all_counters(self):
        """reset() zeros all counters."""
        c = ContextCompactor()
        c.record_llm_call(10, 5)
        c.record_plan("plan")
        c.record_tool_call("write_element", {"aspect": "m"})
        c.reset()
        assert c.calls == 0
        assert c.total_tokens == 0
        assert not c._first_plan
        assert not c._aspect_counts


def _hist(n: int) -> list[Message]:
    msgs = [Message(role=MessageRole.SYSTEM, content="SYS")]
    for i in range(n):
        msgs.append(Message(role=MessageRole.USER, content=f"fact-{i}", name="user"))
        msgs.append(
            Message(role=MessageRole.ASSISTANT, content=f"ack-{i}", tool_calls=[])
        )
    return msgs


def test_observation_step_prefix_byte_identical():
    c = ContextCompactor()
    first = c.compact(_hist(4), reason="a")
    block1 = first[1].content
    second = c.compact(first + _hist(3)[1:], reason="b")
    assert second[0].content == "SYS"
    assert second[1].content.startswith(block1)


def test_observation_block_early_fact_after_two_steps():
    c = ContextCompactor()
    first = c.compact(_hist(4), reason="a")
    second = c.compact(first + _hist(3)[1:], reason="b")
    third = c.compact(second + _hist(3)[1:], reason="c")
    assert "fact-0" in third[1].content


def test_prune_only_above_threshold():
    c = ContextCompactor(observe_threshold=100, prune_threshold=400)
    out = c.compact(_hist(2), reason="a")
    assert "fact-0" in out[1].content
    for _ in range(6):
        out = c.compact(out + _hist(6)[1:], reason="x")
    assert "fact-0" not in out[1].content


def test_unobserved_tail_threshold_triggers_step():
    c = ContextCompactor(observe_threshold=50)
    assert not c.should_compact(_hist(1))
    assert c.should_compact(_hist(10))


async def test_unobserved_tail_threshold_background_prefix_identical():
    c = ContextCompactor(observe_threshold=50, prune_threshold=10**6)
    msgs = c.compact(_hist(2), reason="a")
    block1 = msgs[1].content
    msgs = msgs + _hist(10)[1:]
    same = c.step(msgs)
    assert same is msgs  # step only started; turn path not blocked
    await c._pending
    out = c.step(msgs + [Message(role=MessageRole.USER, content="new", name="user")])
    assert out[0].content == "SYS"
    assert out[1].content.startswith(block1)
    assert out[-1].content == "new"


def test_pruning_higher_threshold_drops_stale_first():
    c = ContextCompactor(observe_threshold=100)
    assert c._prune_threshold > 100
    text = "\n".join(
        ["[2026-10-05] [Context compacted: x] | Tokens: 1"]
        + [f"[2026-10-05] user: fact-{i}" for i in range(3)]
    )
    c._prune_threshold = len(text)
    out = c._prune(text)
    assert "Context compacted" not in out and "fact-2" in out
