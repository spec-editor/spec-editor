"""Execution tests for non-mutating provider session fork (COM-3123)."""

from __future__ import annotations

import asyncio
import os
import textwrap
from pathlib import Path

import pytest

from src.providers import account
from src.providers.base import LLMProvider, LLMResponse, Message, MessageRole
from src.providers.claude_code_provider import ClaudeCodeProvider
from src.tracing import verifies

_FAKE_FORK_CLAUDE_SCRIPT = textwrap.dedent(
    """\
    #!/bin/bash
    set -eu
    STORE="${FAKE_CLAUDE_SESSION_STORE:?}"
    RECORD_DIR="${FAKE_CLAUDE_RECORD_DIR:?}"

    # Atomic per-invocation unique id safe under parallel calls.
    CALL_FILE=$(mktemp "$RECORD_DIR/call-XXXXXX")
    CALL_TAG=$(basename "$CALL_FILE")
    printf '%s\\0' "$@" > "$RECORD_DIR/args-$CALL_TAG.txt"
    PROMPT=$(cat)
    printf '%s' "$PROMPT" > "$RECORD_DIR/stdin-$CALL_TAG.txt"

    RESUME_ID=""
    FORK=0
    PREV=""
    for a in "$@"; do
      if [ "$PREV" = "--resume" ]; then
        RESUME_ID="$a"
      fi
      if [ "$a" = "--fork-session" ]; then
        FORK=1
      fi
      PREV="$a"
    done

    if [ -n "$RESUME_ID" ] && [ "$FORK" -eq 1 ]; then
      NEW_ID="fork-$CALL_TAG"
      cp "$STORE/$RESUME_ID.log" "$STORE/$NEW_ID.log"
      printf '\\n%s' "$PROMPT" >> "$STORE/$NEW_ID.log"
      SESSION_ID="$NEW_ID"
    elif [ -n "$RESUME_ID" ]; then
      printf '\\n%s' "$PROMPT" >> "$STORE/$RESUME_ID.log"
      SESSION_ID="$RESUME_ID"
    else
      NEW_ID="sess-$CALL_TAG"
      printf '%s' "$PROMPT" > "$STORE/$NEW_ID.log"
      SESSION_ID="$NEW_ID"
    fi

    cat <<JSON
    {"type":"result","subtype":"success","result":"OK:$SESSION_ID","is_error":false,"stop_reason":"end_turn","num_turns":1,"session_id":"$SESSION_ID","usage":{"input_tokens":10,"output_tokens":2,"cache_read_input_tokens":800,"cache_creation_input_tokens":0}}
    JSON
    exit 0
    """
)


class _UnsupportedForkProvider(LLMProvider):
    async def complete(
        self, messages, tools=None, temperature=0.7, max_tokens=4096
    ) -> LLMResponse:
        return LLMResponse(content="cold")

    def supports_tools(self) -> bool:
        return False


def _read_recorded_args(record_dir: Path) -> list[list[str]]:
    result: list[list[str]] = []
    for path in sorted(record_dir.glob("args-*.txt")):
        parts = path.read_bytes().split(b"\0")
        if parts and parts[-1] == b"":
            parts = parts[:-1]
        result.append([p.decode("utf-8") for p in parts])
    return result


@verifies("COM-3123")
async def test_provider_fork_session_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Parallel callers fork a saved session prefix without mutating the source
    or sibling forks, and providers without fork support report unsupported."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    store_dir = tmp_path / "sessions"
    store_dir.mkdir()
    record_dir = tmp_path / "record"
    record_dir.mkdir()

    script = bin_dir / "claude"
    script.write_text(_FAKE_FORK_CLAUDE_SCRIPT)
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CLAUDE_SESSION_STORE", str(store_dir))
    monkeypatch.setenv("FAKE_CLAUDE_RECORD_DIR", str(record_dir))
    monkeypatch.setattr(
        account,
        "CHILD_ENV_KEYS",
        account.CHILD_ENV_KEYS
        | {"FAKE_CLAUDE_SESSION_STORE", "FAKE_CLAUDE_RECORD_DIR"},
    )

    # Unsupported provider reports False so callers fall back to a cold session.
    unsupported = _UnsupportedForkProvider()
    assert unsupported.fork_provider_session("sess-any") is False
    assert unsupported.session_id == ""

    # Empty session id is rejected on ClaudeCodeProvider.
    source_provider = ClaudeCodeProvider(model="sonnet", timeout_s=15)
    assert source_provider.fork_provider_session("") is False
    assert source_provider.fork_provider_session("   ") is False
    assert source_provider._session_args("sess-1") == ["--resume", "sess-1"]
    assert source_provider._session_args("sess-1", fork=True) == [
        "--resume",
        "sess-1",
        "--fork-session",
    ]

    # Step 1: create the source session prefix.
    assert source_provider.open_session() is True
    await source_provider.complete(
        [
            Message(role=MessageRole.SYSTEM, content="You are the analyst."),
            Message(role=MessageRole.USER, content="ANALYST_PREFIX_PROMPT"),
        ]
    )
    source_id = source_provider.session_id
    assert source_id.startswith("sess-")
    source_before = (store_dir / f"{source_id}.log").read_text()
    assert source_before == "User: ANALYST_PREFIX_PROMPT"

    # Step 2: two parallel sibling callers fork from the saved source session.
    fork_a = ClaudeCodeProvider(model="sonnet", timeout_s=15)
    fork_b = ClaudeCodeProvider(model="sonnet", timeout_s=15)
    assert fork_a.fork_provider_session(source_id) is True
    assert fork_b.fork_provider_session(source_id) is True

    resp_a, resp_b = await asyncio.gather(
        fork_a.complete(
            [Message(role=MessageRole.USER, content="PLAN_FOR_ELEMENT_A")]
        ),
        fork_b.complete(
            [Message(role=MessageRole.USER, content="PLAN_FOR_ELEMENT_B")]
        ),
    )

    assert resp_a.content == f"OK:{fork_a.session_id}"
    assert resp_b.content == f"OK:{fork_b.session_id}"
    assert fork_a.session_id.startswith("fork-")
    assert fork_b.session_id.startswith("fork-")
    assert fork_a.session_id != source_id
    assert fork_b.session_id != source_id
    assert fork_a.session_id != fork_b.session_id

    # Source session was never mutated by either fork.
    assert source_provider.session_id == source_id
    assert (store_dir / f"{source_id}.log").read_text() == source_before

    # Each sibling fork inherited the prefix and only its own turn.
    log_a = (store_dir / f"{fork_a.session_id}.log").read_text()
    log_b = (store_dir / f"{fork_b.session_id}.log").read_text()
    assert "ANALYST_PREFIX_PROMPT" in log_a
    assert "PLAN_FOR_ELEMENT_A" in log_a
    assert "PLAN_FOR_ELEMENT_B" not in log_a
    assert "ANALYST_PREFIX_PROMPT" in log_b
    assert "PLAN_FOR_ELEMENT_B" in log_b
    assert "PLAN_FOR_ELEMENT_A" not in log_b

    # Both forked invocations passed --resume <source_id> --fork-session.
    recorded = _read_recorded_args(record_dir)
    fork_calls = [args for args in recorded if "--fork-session" in args]
    assert len(fork_calls) == 2
    for args in fork_calls:
        assert args[args.index("--resume") + 1] == source_id
        assert "--no-session-persistence" not in args

    # Fork is spent by one call: a subsequent call does not pass --fork-session.
    await fork_a.complete([Message(role=MessageRole.USER, content="FRESH_TURN")])
    recorded_after = _read_recorded_args(record_dir)
    assert len([args for args in recorded_after if "--fork-session" in args]) == 2

    source_provider.close_session()
    fork_a.close_session()
    fork_b.close_session()
