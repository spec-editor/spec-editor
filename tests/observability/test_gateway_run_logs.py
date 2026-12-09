"""COM-033/COM-133 — every attempt of every role is recorded by the gateway.

What these tests pin down, end to end through :class:`LlmGateway` rather
than by calling the recorder by hand:

* an attempt is recorded whatever its outcome — a good answer, an answer the
  caller rejects on format, and a provider that raises (COM-033 AC-4). A run
  of three attempts (two rejected, one accepted) is three lines of one file,
  ``attempt`` 1, 2, 3, with the violations on the line of the attempt that
  produced them;
* the recording does not depend on the provider: three stand-in providers —
  ``claude-code``, ``litellm``, ``opencode`` — produce lines of the same
  schema through the same recorder, and nothing provider-specific writes a
  trace of its own (COM-033 AC-5, COM-228);
* each role gets its own ``logs/llm-runs/<role>/<run_id>.jsonl``, and the
  ``run_id`` the gateway mints before the first attempt is the one on the
  role's decision event and on the ``run/transcript`` event — the join
  between a decision and the calls that produced it (COM-133 AC-2/AC-3).



"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.journal import reset_journal_cache
from src.journal.context import emit as journal_emit
from src.llm.gateway import LlmGateway
from src.llm.llm_run_recorder import LlmRunRecorder
from src.providers.base import LLMResponse, LLMUsage, Message, MessageRole
from src.tracing import implements_module

implements_module("COM-033", "COM-133")


#: The roles that call a model, and the decision event each one publishes.
ROLE_DECISIONS = {
    "analyst-manager": "analysis/decision",
    "run_analyst": "analysis/applied",
    "project-manager": "gate/decision",
    "tester": "evaluation/run",
    "devops": "run/end",
}


class StubProvider:
    """A provider that answers from a script — no network, no subprocess.

    ``provider_key``/``account_id`` are what a real client reports about
    itself (:attr:`src.providers.claude_code_provider.ClaudeCodeProvider.provider_key`),
    so the gateway fills the line's ``provider``/``account`` the same way
    for a stand-in as for the real thing.
    """

    def __init__(
        self,
        provider_key: str,
        *,
        answers: list[Any] | None = None,
        account_id: str = "",
        model: str = "stub-model",
    ) -> None:
        self.provider_key = provider_key
        self.account_id = account_id
        self.model = model
        self._answers = list(answers or ["fine"])
        self.calls = 0

    async def complete(self, messages: list[Message], **_: Any) -> LLMResponse:
        self.calls += 1
        answer = self._answers[min(self.calls, len(self._answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return LLMResponse(
            content=str(answer),
            usage=LLMUsage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
            cost_usd=0.001,
            tool_trace=[{"name": "read_element", "purpose": "COM-033", "result": "ok"}],
        )


def _messages(text: str = "go") -> list[Message]:
    return [
        Message(role=MessageRole.SYSTEM, content="be terse"),
        Message(role=MessageRole.USER, content=text),
    ]


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _gateway(tmp_path: Path, **kwargs: Any) -> LlmGateway:
    return LlmGateway(recorder=LlmRunRecorder(tmp_path / "llm-runs"), **kwargs)


def _journal_events(project: Path) -> list[dict]:
    from src.journal.reader import JournalReader

    return [
        event.model_dump(mode="json") for event in JournalReader(project).iter_events()
    ]


class TestEveryOutcomeIsRecorded:
    async def test_three_attempts_two_rejected_on_format_are_three_lines(
        self, tmp_path: Path
    ) -> None:
        """COM-033 AC-4: attempt 1..3 in one file, violations on their own line."""
        provider = StubProvider("claude-code", answers=["nope", "nope", '{"ok":true}'])
        gateway = _gateway(tmp_path)

        def validate(response: LLMResponse) -> list[str]:
            return [] if response.content.startswith("{") else ["not JSON"]

        with gateway.run("tester", task_id="T-1", provider=provider) as run:
            for _ in range(3):
                await run.complete(_messages(), validate=validate)

        records = _lines(run.path)
        assert len(records) == 3
        assert [rec["attempt"] for rec in records] == [1, 2, 3]
        assert [rec["run_id"] for rec in records] == [run.run_id] * 3
        assert records[0]["validation_errors"] == ["not JSON"]
        assert records[1]["validation_errors"] == ["not JSON"]
        assert records[2]["validation_errors"] == []
        assert [rec["outcome"] for rec in records] == [
            "validation_error",
            "validation_error",
            "ok",
        ]

    async def test_a_provider_error_is_recorded_and_then_re_raised(
        self, tmp_path: Path
    ) -> None:
        provider = StubProvider("claude-code", answers=[RuntimeError("CLI exited 1")])
        gateway = _gateway(tmp_path)

        with gateway.run("devops", task_id="T-2", provider=provider) as run:
            with pytest.raises(RuntimeError, match="CLI exited 1"):
                await run.complete(_messages())

        rec = _lines(run.path)[0]
        assert rec["attempt"] == 1
        assert rec["response"] is None
        assert rec["outcome"] == "provider_error"
        assert rec["validation_errors"] == ["RuntimeError: CLI exited 1"]

    async def test_a_refusal_is_a_line_like_any_other(self, tmp_path: Path) -> None:
        provider = StubProvider("claude-code", answers=["I cannot help with that."])
        gateway = _gateway(tmp_path)

        with gateway.run("project-manager", task_id="T-3", provider=provider) as run:
            await run.complete(
                _messages(), validate=lambda r: ["refused: no verdict given"]
            )

        rec = _lines(run.path)[0]
        assert rec["response"] == "I cannot help with that."
        assert rec["validation_errors"] == ["refused: no verdict given"]
        assert rec["outcome"] == "validation_error"


class TestRecordingDoesNotDependOnTheProvider:
    """COM-033 AC-5 — one recorder, one schema, whatever the provider is."""

    @pytest.mark.parametrize("provider_key", ["claude-code", "litellm", "opencode"])
    async def test_each_provider_yields_a_line_of_the_same_schema(
        self, tmp_path: Path, provider_key: str
    ) -> None:
        provider = StubProvider(provider_key, account_id=f"{provider_key}-acct")
        gateway = _gateway(tmp_path / provider_key)

        with gateway.run("run_analyst", task_id="T-4", provider=provider) as run:
            await run.complete(_messages())

        rec = _lines(run.path)[0]
        assert rec["provider"] == provider_key
        assert rec["account"] == f"{provider_key}-acct"
        assert rec["tool_calls"] == [
            {"name": "read_element", "purpose": "COM-033", "result": "ok"}
        ]
        assert _schema(rec) == _EXPECTED_SCHEMA

    async def test_the_three_providers_produce_identical_field_sets(
        self, tmp_path: Path
    ) -> None:
        schemas = []
        for provider_key in ("claude-code", "litellm", "opencode"):
            gateway = _gateway(tmp_path / provider_key)
            with gateway.run(
                "analyst-manager", task_id="T-5", provider=StubProvider(provider_key)
            ) as run:
                await run.complete(_messages())
            schemas.append(_schema(_lines(run.path)[0]))
        assert schemas[0] == schemas[1] == schemas[2] == _EXPECTED_SCHEMA


class TestRunIdJoinsTheLogToTheDecision:
    async def test_every_role_gets_its_own_run_log_under_one_run_id(
        self, bound_project: Path
    ) -> None:
        """COM-133 AC-2/AC-3: one file per role, one ``run_id`` per run."""
        project = bound_project
        gateway = LlmGateway(project_path=project)

        reset_journal_cache()
        try:
            run_ids: dict[str, str] = {}
            for role, decision in ROLE_DECISIONS.items():
                with gateway.run(
                    role, task_id="T-6", provider=StubProvider("claude-code")
                ) as run:
                    await run.complete(_messages())
                    # The role publishes its decision inside the run: the
                    # gateway's ambient run context is what puts the same
                    # run_id on it, without the emitter being handed one.
                    journal_emit(decision, {"verdict": "ok"})
                run_ids[role] = run.run_id
                expected = project / "logs" / "llm-runs" / role / f"{run.run_id}.jsonl"
                assert run.path == expected
                assert _lines(expected)[0]["run_id"] == run.run_id

            events = _journal_events(project)
            for role, decision in ROLE_DECISIONS.items():
                decisions = [
                    event
                    for event in events
                    if event["kind"] == decision and event["run_id"] == run_ids[role]
                ]
                assert decisions, f"{role}: no {decision} under the run's run_id"
            transcripts = {
                event["run_id"] for event in events if event["kind"] == "run/transcript"
            }
            assert set(run_ids.values()) <= transcripts
        finally:
            reset_journal_cache()

    async def test_the_run_id_exists_before_the_first_attempt(
        self, tmp_path: Path
    ) -> None:
        gateway = _gateway(tmp_path)
        provider = StubProvider("claude-code", answers=[RuntimeError("down")])

        with gateway.run("tester", task_id="T-7", provider=provider) as run:
            minted = run.run_id
            with pytest.raises(RuntimeError):
                await run.complete(_messages())

        assert _lines(run.path)[0]["run_id"] == minted


#: Every key of an answered model-call line the gateway writes: the fields
#: COM-228 fixes, plus the gateway's own ``has_tool_calls``, added beside them
#: for every provider alike. Compared as a set on purpose: a provider that
#: quietly dropped or added a field is the defect.
_EXPECTED_SCHEMA = {
    "ts",
    "kind",
    "role",
    "agent",
    "task_id",
    "run_id",
    "attempt",
    "provider",
    "model",
    "account",
    "prompt",
    "tool_calls",
    "outcome",
    "response",
    "usage",
    "cost",
    "validation_errors",
    "timeout",
    "has_tool_calls",
}


def _schema(record: dict) -> set[str]:
    return set(record)
