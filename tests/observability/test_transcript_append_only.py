"""REQ-007 — LLM call logs are append-only with a per-record size cap.

* lines already in ``logs/llm-runs/<role>/<run_id>.jsonl`` stay byte-for-byte
  the same after later writes — no rewrite, no delete, no rotation;
* ``prompt.system``, ``prompt.user`` and ``response`` longer than the limit
  are cut, and the line says so with ``truncated: true`` and
  ``original_length``, while still being one valid JSON line;
* a filesystem error does not fail the LLM call; a warning goes to the
  journal instead;
* retention removes only whole transcripts older than ``keep_days`` whose
  plan is closed.


"""

from __future__ import annotations

import json
from pathlib import Path

from src.journal import reset_journal_cache
from src.journal.context import run_context
from src.journal.reader import JournalReader
from src.llm.gateway import LlmGateway
from src.llm.llm_run_recorder import (
    DEFAULT_MAX_FIELD_BYTES,
    WRITE_FAILED_KIND,
    LlmRunRecorder,
)
from src.providers.base import LLMResponse, LLMUsage, Message, MessageRole
from src.tracing import implements_module

implements_module("REQ-007")


def _record(recorder: LlmRunRecorder, index: int, **overrides) -> Path:
    fields = {
        "role": "tester",
        "agent": "tester-1",
        "run_id": "RUN-A",
        "task_id": f"T-{index}",
        "model": "sonnet",
        "prompt": {"system": "s", "user": f"u{index}"},
        "response": f"r{index}",
        "usage": {},
        "cost": 0.0,
        "emit_event": False,
    }
    fields.update(overrides)
    return recorder.record_attempt(**fields)


def _housekeeping():
    """The plugin's log housekeeping, or a skip when no plugin provides it."""
    from src.extensions.symbols import plugin_module
    from tests.needs_plugin import plugin_or_skip

    plugin_or_skip("ops.housekeeping", "apply_log_retention")
    return plugin_module("ops.housekeeping")


def test_earlier_lines_are_never_changed_or_removed(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path, max_field_bytes=64)
    path = _record(recorder, 0)
    before = path.read_bytes()

    for index in range(1, 50):
        _record(recorder, index, response="x" * 10_000)
        after = path.read_bytes()
        assert after.startswith(before), "an earlier line was rewritten or lost"
        before = after

    assert sorted(p.name for p in path.parent.glob("*.jsonl")) == [path.name]
    lines = before.decode("utf-8").splitlines()
    assert [json.loads(line)["task_id"] for line in lines] == [
        f"T-{i}" for i in range(50)
    ]


def test_long_fields_are_truncated_with_a_marker(tmp_path: Path) -> None:
    assert DEFAULT_MAX_FIELD_BYTES == 256 * 1024
    recorder = LlmRunRecorder(tmp_path, max_field_bytes=100)
    path = _record(
        recorder,
        1,
        prompt={"system": "short", "user": "\u044e" * 500},
        response="r" * 1000,
    )

    (line,) = path.read_text(encoding="utf-8").splitlines()
    rec = json.loads(line)
    assert rec["truncated"] is True
    assert rec["original_length"] == {"prompt.user": 1000, "response": 1000}
    assert rec["prompt"]["system"] == "short"
    assert len(rec["prompt"]["user"].encode("utf-8")) <= 100
    assert rec["prompt"]["user"] == "\u044e" * 50
    assert rec["response"] == "r" * 100


def test_short_record_carries_no_truncation_marker(tmp_path: Path) -> None:
    path = _record(LlmRunRecorder(tmp_path), 1)
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert "truncated" not in rec
    assert "original_length" not in rec


class _Provider:
    provider_key = "claude-code"
    account_id = ""
    model = "stub-model"

    async def complete(self, messages: list[Message], **_) -> LLMResponse:
        return LLMResponse(
            content="answer",
            usage=LLMUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            cost_usd=0.0,
        )


async def test_filesystem_error_does_not_fail_the_call(bound_project: Path) -> None:
    project = bound_project
    blocker = project / "llm-runs"
    blocker.write_text("not a directory", encoding="utf-8")
    gateway = LlmGateway(recorder=LlmRunRecorder(blocker))

    reset_journal_cache()
    try:
        with run_context(project_path=project, run_id="RUN-FS"):
            with gateway.run("tester", task_id="T-1", provider=_Provider()) as run:
                response = await run.complete(
                    [
                        Message(role=MessageRole.SYSTEM, content="be terse"),
                        Message(role=MessageRole.USER, content="go"),
                    ]
                )
        assert response.content == "answer"

        events = [e.model_dump() for e in JournalReader(project).iter_events()]
        warnings = [e for e in events if e["kind"] == WRITE_FAILED_KIND]
        assert warnings, "expected a write-failed warning in the journal"
        assert warnings[0]["payload"]["level"] == "warning"
        assert warnings[0]["payload"]["role"] == "tester"
        assert warnings[0]["payload"]["error"]
    finally:
        reset_journal_cache()


def test_retention_removes_only_whole_old_transcripts_of_closed_plans(
    tmp_path: Path,
) -> None:
    """Retention deletes whole transcripts past keep_days whose plan is closed.

    No transcript is rotated or cut: a kept file keeps every byte, and its lines
    are never touched.
    """
    import os
    import time

    housekeeping = _housekeeping()

    recorder = LlmRunRecorder(tmp_path / "logs" / "llm-runs", max_field_bytes=64)
    paths = {
        run_id: _record(recorder, 0, run_id=run_id, response="x" * 10_000)
        for run_id in ("PLAN-OPEN__T1", "PLAN-DONE__T1", "PLAN-DONE__T2")
    }
    old = time.time() - 30 * 86400
    for run_id in ("PLAN-OPEN__T1", "PLAN-DONE__T1"):
        os.utime(paths[run_id], (old, old))
    before = {run_id: path.read_bytes() for run_id, path in paths.items()}

    housekeeping.apply_log_retention(
        tmp_path,
        open_plans=frozenset({"PLAN-OPEN"}),
        config=housekeeping.LogRetentionConfig(keep_days=7),
    )

    assert not paths["PLAN-DONE__T1"].exists(), (
        "old transcript of a closed plan is deleted"
    )
    for run_id in ("PLAN-OPEN__T1", "PLAN-DONE__T2"):
        assert paths[run_id].read_bytes() == before[run_id], "a kept transcript was cut"
    assert sorted(p.name for p in paths["PLAN-OPEN__T1"].parent.glob("*.jsonl")) == [
        "PLAN-DONE__T2.jsonl",
        "PLAN-OPEN__T1.jsonl",
    ]


def test_system_prompt_within_limit_is_recorded_whole_without_marker(
    tmp_path: Path,
) -> None:
    system = "S" * 100
    recorder = LlmRunRecorder(tmp_path, max_field_bytes=100)
    path = _record(recorder, 1, prompt={"system": system, "user": "u"}, response="r")
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["prompt"]["system"] == system
    assert "truncated" not in rec
    assert "original_length" not in rec


def test_raised_max_field_bytes_keeps_a_system_prompt_over_256_kib_whole(
    tmp_path: Path,
) -> None:
    system = "S" * (300 * 1024)
    default_path = _record(
        LlmRunRecorder(tmp_path / "default"), 1, prompt={"system": system, "user": "u"}
    )
    cut = json.loads(default_path.read_text(encoding="utf-8"))
    assert cut["truncated"] is True
    assert cut["original_length"]["prompt.system"] == len(system)

    raised = LlmRunRecorder(tmp_path / "raised", max_field_bytes=512 * 1024)
    path = _record(raised, 1, prompt={"system": system, "user": "u"})
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["prompt"]["system"] == system
    assert "truncated" not in rec


def test_gateway_recorder_is_built_with_the_logging_setting(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SPEC_EDITOR__LOG_MAX_FIELD_BYTES", str(1024 * 1024))
    gateway = LlmGateway(project_path=tmp_path)
    system = "S" * (300 * 1024)
    path = _record(gateway.recorder, 1, prompt={"system": system, "user": "u"})
    rec = json.loads(path.read_text(encoding="utf-8"))
    assert rec["prompt"]["system"] == system
    assert "truncated" not in rec


def test_retention_never_deletes_open_plan_or_recent_transcripts(
    tmp_path: Path,
) -> None:
    import os
    import time

    housekeeping = _housekeeping()

    recorder = LlmRunRecorder(tmp_path / "logs" / "llm-runs")
    paths = {
        run_id: _record(recorder, 0, run_id=run_id)
        for run_id in ("PLAN-OPEN__T1", "PLAN-DONE__NEW")
    }
    old = time.time() - 365 * 86400
    os.utime(paths["PLAN-OPEN__T1"], (old, old))
    before = {run_id: path.read_bytes() for run_id, path in paths.items()}

    housekeeping.apply_log_retention(
        tmp_path,
        open_plans=frozenset({"PLAN-OPEN"}),
        config=housekeeping.LogRetentionConfig(keep_days=7),
    )

    for run_id, path in paths.items():
        assert path.read_bytes() == before[run_id]
