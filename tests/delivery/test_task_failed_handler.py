"""COM-169 AC-1: the deterministic ``task/failed`` handler of the analysis branch.

The handler is the delivery engine's rule E12, which lives in the cycle
plugin. It is reached through :func:`plugin_symbol`, so a checkout without
the plugin skips these tests instead of failing collection.

What is pinned: a CLI timeout of the ``analyst-manager`` task itself (no
manager agent above it) is handled by the engine. A retry is booked without
any LLM call. Delivering the same event again books no second retry. Once
the retries run out, the task is ``blocked`` and an internal escalation is
pushed, with no human question.


"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from src.config._data_path import data_path
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.journal.context import emit as journal_emit
from src.journal.reader import JournalReader
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.needs_plugin import NEEDS_PLUGIN

implements_module("COM-169")


TASK = "analysis::SRC-BUG-074"
SOURCE = "SRC-BUG-074"


def _symbol(module: str, name: str) -> Any:
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("SPEC_EDITOR_JOURNAL", raising=False)
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    (tmp_path / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n"
        "delivery:\n  workers:\n    auto_start: false\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def engine(project: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    delivery_engine = _symbol("pipeline.engine", "DeliveryEngine")
    eng = delivery_engine(project, FilesystemStorage(project))
    eng.pushed = []
    eng.enqueued = []

    async def push(role: str, payload: dict, *, task_id: str | None = None) -> str:
        eng.pushed.append((role, payload, task_id))
        return task_id or "pushed"

    async def enqueue(source_id: str, payload: dict, *, replace: bool = False) -> None:
        eng.enqueued.append((source_id, payload))

    def no_llm(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the task/failed handler must not call an LLM")

    monkeypatch.setattr(eng, "_push_task", push)
    monkeypatch.setattr(eng, "_enqueue_analyze_source", enqueue)
    for builder in ("build_provider_for_role", "build_provider_for_decision"):
        monkeypatch.setattr(f"src.providers.factory.{builder}", no_llm)
    return eng


def _timeout(project: Path) -> None:
    journal_emit(
        "task/failed",
        {
            "task_id": TASK,
            "role": "analyst-manager",
            "error": "analyst-manager CLI call timed out after 180s",
        },
        project_path=project,
        elements=[SOURCE],
    )


def _records(project: Path) -> dict:
    return _symbol("engine.analysis_failed", "load_records")(project)


def _kind(project: Path, kind: str) -> list:
    return list(JournalReader(project).iter_events(kinds=[kind]))


async def _sweep(engine: Any) -> list[dict]:
    fired: list[dict] = []
    await engine._rule_e12({}, fired)
    return fired


@verifies("REQ-167", note="retries retain the canonical journal role.")
async def test_analyst_manager_timeout_is_retried_without_llm(project, engine):
    _timeout(project)

    fired = await _sweep(engine)

    assert [f["task_id"] for f in fired] == [TASK]
    record = _records(project)[TASK]

    assert record.role == "analysis-coordinator"
    assert record.infra_retry_count == 1
    assert record.retry_scheduled
    retry_kind = _symbol("delivery.analysis_retry", "RETRY_SCHEDULED_KIND")
    [scheduled] = _kind(project, retry_kind)
    assert scheduled.payload["retry_number"] == 1
    assert scheduled.payload["delay_minutes"] == 1
    assert scheduled.payload["cause"] == "call_timeout"
    assert scheduled.payload["next_run_at"]
    # Nothing is pushed for the retry yet: it is due in one minute.
    assert engine.pushed == []
    assert engine.enqueued == []


async def test_redelivered_failure_books_no_second_retry(project, engine, monkeypatch):
    _timeout(project)
    await _sweep(engine)

    # Redeliver the same event, as after a crash before the cursor moved.
    monkeypatch.setattr(engine, "_read_cursors", lambda: {})
    assert await _sweep(engine) == []

    assert _records(project)[TASK].infra_retry_count == 1
    retry_kind = _symbol("delivery.analysis_retry", "RETRY_SCHEDULED_KIND")
    assert len(_kind(project, retry_kind)) == 1


async def test_exhausted_retries_block_task_and_escalate_internally(project, engine):
    status = _symbol("delivery.transition_table", "AnalysisTaskStatus")
    for _ in range(4):
        _timeout(project)
        await _sweep(engine)

    record = _records(project)[TASK]
    assert record.status is status.BLOCKED
    assert record.infra_retry_count == 3
    exhausted_kind = _symbol("delivery.analysis_retry", "RETRIES_EXHAUSTED_KIND")
    assert len(_kind(project, exhausted_kind)) == 1
    escalations = [
        p for _role, p, _tid in engine.pushed if p["action"] == "analysis_escalation"
    ]
    assert len(escalations) == 1
    escalation = escalations[0]
    assert escalation["source_task_id"] == TASK
    assert escalation["retries"] == 3
    assert escalation["human_question"] is False
    assert engine.enqueued == []
