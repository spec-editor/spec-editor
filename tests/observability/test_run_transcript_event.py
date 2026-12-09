"""COM-034 — every LLM call publishes a ``run/transcript`` journal event."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.agents.role_alias import fold_role
from src.journal import reset_journal_cache
from src.journal.context import emit as journal_emit
from src.llm.gateway import LlmGateway
from src.providers.base import LLMResponse, LLMUsage, Message, MessageRole
from src.tracing import implements_module, verifies

implements_module("COM-034")


DECISIONS = {
    "analyst-manager": "analysis/decision",
    "run_analyst": "analysis/applied",
    "project-manager": "gate/decision",
    "tester": "evaluation/run",
    "devops": "gate/decision",
}


class _Stub:
    provider_key = "claude-code"
    account_id = ""
    model = "stub"

    def __init__(self, answer: Any = "fine") -> None:
        self.answer = answer

    async def complete(self, messages: list[Message], **_: Any) -> LLMResponse:
        if isinstance(self.answer, Exception):
            raise self.answer
        return LLMResponse(
            content=self.answer,
            usage=LLMUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            cost_usd=0.0,
        )


def _msgs() -> list[Message]:
    return [Message(role=MessageRole.USER, content="go")]


def _events(project: Path) -> list[dict]:
    from src.journal.reader import JournalReader

    return [
        event.model_dump(mode="json") for event in JournalReader(project).iter_events()
    ]


@pytest.fixture
def project(tmp_path: Path):
    reset_journal_cache()
    yield tmp_path
    reset_journal_cache()


@pytest.mark.parametrize("role", list(DECISIONS))
@verifies("REQ-376", note="REQ-167: aliases are input-only in journal roles.")
async def test_transcript_event_links_decision_by_run_id(project: Path, role: str):
    gateway = LlmGateway(project_path=project)
    with gateway.run(role, task_id="T-1", provider=_Stub()) as run:
        await run.complete(_msgs())
        journal_emit(DECISIONS[role], {"verdict": "ok"})

    events = _events(project)
    [transcript] = [e for e in events if e["kind"] == "run/transcript"]
    payload = transcript["payload"]

    assert payload["role"] == fold_role(role)
    assert payload["run_id"] == run.run_id
    assert payload["task_id"] == "T-1"
    assert payload["path"] == f"logs/llm-runs/{role}/{run.run_id}.jsonl"
    assert (project / payload["path"]).is_file()
    decision = [e for e in events if e["kind"] == DECISIONS[role]]
    assert decision and decision[0]["run_id"] == transcript["run_id"]


@pytest.mark.parametrize("answer", ["bad", RuntimeError("down")])
async def test_event_published_on_format_error_and_failure(project: Path, answer):
    gateway = LlmGateway(project_path=project)
    with gateway.run("tester", task_id="T-2", provider=_Stub(answer)) as run:
        try:
            await run.complete(_msgs(), validate=lambda r: ["refused"])
        except RuntimeError:
            pass
    kinds = [e for e in _events(project) if e["kind"] == "run/transcript"]
    assert [e["run_id"] for e in kinds] == [run.run_id]
    payload = kinds[0]["payload"]
    assert (project / payload["path"]).is_file()
