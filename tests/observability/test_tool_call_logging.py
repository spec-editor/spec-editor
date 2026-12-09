"""COM-156 — an agent's MCP tool calls in the run's call log.

Every tool call lands in the same per-run log as the model calls, with the
tool name, its key arguments (no secrets), ok/error and a duration; the run
record then carries the aggregate: how many calls, per tool, and what they
cost — kept apart from the generation cost — plus the budget-exhaustion
flag of COM-157.
"""

from __future__ import annotations

import json
from pathlib import Path

from src.llm.llm_run_recorder import LlmRunRecorder
from src.llm.tool_call_log import REDACTED, RunCallLog, sanitize_args
from src.providers.coder_task import CoderTask, read_task_elements
from src.providers.mcp_access import TOOL_BUDGET_EXHAUSTED_MESSAGE, ToolCallBudget


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _log(tmp_path: Path, **kwargs) -> RunCallLog:
    return RunCallLog(
        role="run_analyst",
        agent="analyst-3",
        run_id="RUN-1",
        task_id="T-7",
        recorder=LlmRunRecorder(tmp_path),
        **kwargs,
    )


# ──────────────────────────────────────────────────────────────────
# One log for both kinds of call
# ──────────────────────────────────────────────────────────────────


class TestCallLogEntries:
    def test_tool_call_is_written_to_the_run_log(self, tmp_path: Path) -> None:
        log = _log(tmp_path)

        with log.tool_call("read_element", {"element_id": "COM-152"}) as call:
            call.ok = True

        records = _lines(tmp_path / "run_analyst" / "RUN-1.jsonl")
        assert len(records) == 1
        entry = records[0]
        assert entry["kind"] == "tool"
        assert entry["tool"] == "read_element"
        assert entry["args"] == {"element_id": "COM-152"}
        assert entry["ok"] is True
        assert entry["error"] == ""
        assert entry["duration_ms"] >= 0
        assert entry["role"] == "run_analyst" and entry["run_id"] == "RUN-1"
        assert entry["task_id"] == "T-7"

    def test_tool_calls_and_model_calls_share_one_file(self, tmp_path: Path) -> None:
        log = _log(tmp_path)

        with log.tool_call("search_elements", {"query": "mcp"}):
            pass
        log.record_model_call(
            model="claude-code/sonnet",
            prompt={"system": "", "user": "hi"},
            response="ok",
            cost=0.01,
        )

        records = _lines(tmp_path / "run_analyst" / "RUN-1.jsonl")
        assert [r["kind"] for r in records] == ["tool", "model"]

    def test_failed_tool_call_is_logged_with_its_error(self, tmp_path: Path) -> None:
        log = _log(tmp_path)

        log.record_tool_call(
            "run_validate",
            {"aspect": "modules"},
            ok=False,
            error="boom",
            duration_ms=12,
        )

        entry = _lines(tmp_path / "run_analyst" / "RUN-1.jsonl")[0]
        assert entry["ok"] is False
        assert entry["error"] == "boom"
        assert entry["duration_ms"] == 12

    def test_an_exception_in_the_body_is_logged_and_re_raised(
        self, tmp_path: Path
    ) -> None:
        log = _log(tmp_path)

        try:
            with log.tool_call("find_related", {"id": "COM-152"}):
                raise ConnectionError("mcp gone")
        except ConnectionError:
            pass

        entry = _lines(tmp_path / "run_analyst" / "RUN-1.jsonl")[0]
        assert entry["ok"] is False
        assert entry["error"] == "ConnectionError: mcp gone"

    def test_secrets_never_reach_the_log(self, tmp_path: Path) -> None:
        log = _log(tmp_path)

        with log.tool_call(
            "journal_query", {"kind": "run/start", "api_key": "sk-live-42"}
        ):
            pass

        entry = _lines(tmp_path / "run_analyst" / "RUN-1.jsonl")[0]
        assert entry["args"]["kind"] == "run/start"
        assert entry["args"]["api_key"] == REDACTED
        assert "sk-live-42" not in json.dumps(entry)

    def test_long_argument_values_are_truncated(self) -> None:
        clean = sanitize_args({"content": "x" * 5000})

        assert len(clean["content"]) < 300

    def test_a_non_mapping_argument_still_has_a_shape(self) -> None:
        assert sanitize_args("COM-152") == {"value": "COM-152"}
        assert sanitize_args(None) == {}


# ──────────────────────────────────────────────────────────────────
# The run record's aggregate
# ──────────────────────────────────────────────────────────────────


class TestRunRecordAggregate:
    def test_aggregate_counts_calls_and_breaks_them_down_per_tool(
        self, tmp_path: Path
    ) -> None:
        log = _log(tmp_path)

        for element_id in ("COM-152", "COM-153", "COM-155"):
            with log.tool_call("read_element", {"element_id": element_id}):
                pass
        with log.tool_call("search_elements", {"query": "mcp"}):
            pass

        record = log.run_record()

        assert record["tool_calls"] == 4
        assert record["tool_calls_by_tool"] == {"read_element": 3, "search_elements": 1}
        assert record["tool_calls_failed"] == 0

    def test_tool_cost_is_kept_apart_from_generation_cost(self, tmp_path: Path) -> None:
        log = _log(tmp_path)

        with log.tool_call("read_element", {"element_id": "COM-152"}, cost_usd=0.02):
            pass
        log.record_model_call(
            model="claude-code/sonnet",
            prompt={"system": "", "user": "hi"},
            response="ok",
            cost=0.30,
        )

        record = log.run_record()

        assert record["tool_cost_usd"] == 0.02
        assert record["generation_cost_usd"] == 0.30
        assert record["total_cost_usd"] == 0.32
        assert record["model_calls"] == 1

    def test_aggregate_carries_the_budget_exhaustion_flag(self, tmp_path: Path) -> None:
        log = _log(tmp_path, budget=ToolCallBudget(max_calls=1, max_cost_usd=None))

        with log.tool_call("read_element", {"element_id": "COM-152"}):
            pass
        with log.tool_call("read_element", {"element_id": "COM-153"}) as refused:
            refusal = refused.refused

        record = log.run_record()

        assert refusal == TOOL_BUDGET_EXHAUSTED_MESSAGE
        assert record["tool_budget_exhausted"] is True
        assert record["tool_call_limit"] == 1
        assert record["tool_calls_refused"] == 1
        # The refusal is in the log too — the run did try that call.
        assert len(_lines(tmp_path / "run_analyst" / "RUN-1.jsonl")) == 2

    def test_a_run_that_called_nothing_has_an_empty_aggregate(
        self, tmp_path: Path
    ) -> None:
        record = _log(tmp_path).run_record()

        assert record["tool_calls"] == 0
        assert record["tool_calls_by_tool"] == {}
        assert record["tool_cost_usd"] == 0.0
        assert record["tool_budget_exhausted"] is False


# ──────────────────────────────────────────────────────────────────
# The coder's pre-flight reads go through the same log (COM-155/156)
# ──────────────────────────────────────────────────────────────────


class TestCoderReadsAreLogged:
    def test_each_task_element_read_lands_in_the_call_log(self, tmp_path: Path) -> None:
        log = RunCallLog(
            role="coder",
            agent="coder-1",
            run_id="RUN-9",
            recorder=LlmRunRecorder(tmp_path),
        )
        elements = {"COM-155": {"id": "COM-155", "title": "t", "content": "c"}}

        context = read_task_elements(
            CoderTask(goal="wire it", element_ids=("COM-155", "COM-999")),
            lambda eid: elements.get(eid, {"error": "not found"}),
            call_log=log,
        )

        records = _lines(tmp_path / "coder" / "RUN-9.jsonl")
        assert [r["tool"] for r in records] == ["read_element", "read_element"]
        assert [r["ok"] for r in records] == [True, False]
        assert [r["args"]["element_id"] for r in records] == ["COM-155", "COM-999"]
        assert log.run_record()["tool_calls_by_tool"] == {"read_element": 2}
        assert context.run_result()["status"] == "failed"

    def test_reads_past_the_budget_are_refused_not_made(self, tmp_path: Path) -> None:
        calls: list[str] = []
        log = RunCallLog(
            role="coder",
            run_id="RUN-9",
            recorder=LlmRunRecorder(tmp_path),
            budget=ToolCallBudget(max_calls=1, max_cost_usd=None),
        )

        def read(element_id: str) -> dict:
            calls.append(element_id)
            return {"id": element_id, "title": "t", "content": "c"}

        context = read_task_elements(
            CoderTask(goal="wire it", element_ids=("COM-155", "COM-156")),
            read,
            call_log=log,
        )

        assert calls == ["COM-155"]  # the second call was never made
        assert context.unreadable == ("COM-156",)
        assert log.run_record()["tool_budget_exhausted"] is True
