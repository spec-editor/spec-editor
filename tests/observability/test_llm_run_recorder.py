"""COM-033 — the universal LLM run recorder.

Covers the recorder component itself: the fixed field set (never omitted,
``null``/``[]`` when unavailable), append-only retries under one stable
``run_id``, concurrent writers and the no-rotation guarantee (REQ-007). The end-to-end
``all_roles_write_transcript`` case lands once the roles are wired to call
the recorder.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.llm.llm_run_recorder import LlmRunRecorder

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

#: The provider-independent line schema of COM-228 — every field, on every
#: line, for every role and every provider.
MANDATORY = [
    "ts",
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
]


def _lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_record_writes_one_line_with_all_mandatory_fields(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path)

    path = recorder.record_attempt(
        role="run_analyst",
        agent="analyst-3",
        run_id="RUN-1",
        task_id="T-7",
        model="claude-code/sonnet",
        prompt={"system": "be precise", "user": "extract requirements"},
        response="REQ-1: ...",
        usage={"prompt_tokens": 120, "completion_tokens": 40},
        cost=0.0031,
    )

    assert path == tmp_path / "run_analyst" / "RUN-1.jsonl"
    records = _lines(path)
    assert len(records) == 1
    rec = records[0]
    assert set(MANDATORY) <= set(rec)
    assert ISO_UTC.match(rec["ts"])
    assert rec["role"] == "run_analyst" and rec["agent"] == "analyst-3"
    assert rec["run_id"] == "RUN-1" and rec["task_id"] == "T-7"
    assert rec["model"] == "claude-code/sonnet"
    assert rec["prompt"] == {"system": "be precise", "user": "extract requirements"}
    assert rec["response"] == "REQ-1: ..."
    assert rec["usage"]["prompt_tokens"] == 120
    assert rec["cost"] == 0.0031
    assert rec["attempt"] == 1
    assert rec["validation_errors"] == []


def test_accepts_provider_objects_for_prompt_response_and_usage(tmp_path: Path) -> None:
    from src.providers.base import LLMResponse, LLMUsage

    recorder = LlmRunRecorder(tmp_path)
    response = LLMResponse(
        content="ok", usage=LLMUsage(prompt_tokens=5, completion_tokens=2)
    )

    path = recorder.record_attempt(
        role="tester",
        agent="judge",
        run_id="RUN-2",
        task_id=None,
        model=None,
        prompt={"user": "verdict?"},
        response=response,
        usage=response.usage,
        cost=None,
    )

    rec = _lines(path)[0]
    assert rec["response"] == "ok"
    assert rec["prompt"] == {"system": None, "user": "verdict?"}
    assert rec["usage"]["completion_tokens"] == 2
    assert rec["task_id"] is None and rec["model"] is None and rec["cost"] is None


def test_unavailable_values_are_null_never_omitted(tmp_path: Path) -> None:
    """A provider error has no response, no usage and no cost — the line
    still carries every mandatory field, as ``null``/``[]``."""
    recorder = LlmRunRecorder(tmp_path)

    path = recorder.record_attempt(
        role="devops",
        agent="devops-1",
        run_id="RUN-ERR",
        task_id=None,
        model=None,
        prompt=None,
        response=None,
        usage=None,
        cost=None,
        attempt=3,
    )

    rec = _lines(path)[0]
    assert set(MANDATORY) <= set(rec)
    assert rec["task_id"] is None
    assert rec["model"] is None
    assert rec["prompt"] == {"system": None, "user": None}
    assert rec["response"] is None
    assert rec["usage"] is None
    assert rec["cost"] is None
    assert rec["validation_errors"] == []
    assert rec["attempt"] == 3
    # COM-228: the provider-independent fields are absent-as-null too.
    assert rec["provider"] is None
    assert rec["account"] is None
    assert rec["outcome"] is None
    assert rec["tool_calls"] == []


def test_one_attempt_is_one_line_of_the_provider_independent_schema(
    tmp_path: Path,
) -> None:
    """COM-228: provider, account, tool calls and outcome on the same line.

    A tool call is compressed to what it is read by — which tool, what for,
    ok or error — and never to a copy of its arguments or its output.
    """
    recorder = LlmRunRecorder(tmp_path)

    path = recorder.record_attempt(
        role="coder",
        agent="coder-1",
        run_id="RUN-228",
        task_id="T-9",
        model="claude-code/sonnet",
        prompt={"system": "be terse", "user": "fix COM-228"},
        response="done",
        provider="claude-code",
        account="pool-account-2",
        tool_calls=[
            {"name": "read_element", "purpose": '{"id": "COM-228"}', "result": "ok"},
            {"name": "Read", "purpose": "/nope.txt", "ok": False},
            {"tool": "Bash", "args": {"command": "pytest -q"}},
        ],
        outcome="ok",
        usage={"prompt_tokens": 10, "completion_tokens": 2},
        cost=0.004,
        attempt=2,
    )

    records = _lines(path)
    assert len(records) == 1
    rec = records[0]
    assert set(MANDATORY) <= set(rec)
    assert rec["provider"] == "claude-code"
    assert rec["account"] == "pool-account-2"
    assert rec["outcome"] == "ok"
    assert rec["attempt"] == 2
    assert rec["tool_calls"] == [
        {"name": "read_element", "purpose": '{"id": "COM-228"}', "result": "ok"},
        {"name": "Read", "purpose": "/nope.txt", "result": "error"},
        # No verdict reported — unknown stays null rather than a false "ok".
        {"name": "Bash", "purpose": '{"command": "pytest -q"}', "result": None},
    ]


def test_a_tool_calls_purpose_is_bounded(tmp_path: Path) -> None:
    """REQ-007's spirit on the tool-call field: a summary, not a payload."""
    recorder = LlmRunRecorder(tmp_path)

    path = recorder.record_attempt(
        role="coder",
        agent="coder-1",
        run_id="RUN-LONG",
        task_id=None,
        model=None,
        prompt=None,
        response=None,
        tool_calls=[{"name": "Write", "purpose": "x" * 5000}],
    )

    purpose = _lines(path)[0]["tool_calls"][0]["purpose"]
    assert len(purpose) < 5000
    assert purpose.endswith("…")


def test_extra_fields_are_added_beside_the_fixed_schema(tmp_path: Path) -> None:
    """A role with detail of its own (the coder's tool calls) keeps the
    fixed fields intact — ``extra`` can only add, never overwrite."""
    recorder = LlmRunRecorder(tmp_path)

    path = recorder.record_attempt(
        role="coder",
        agent="claude-code",
        run_id="RUN-X",
        task_id="T-1",
        model="sonnet",
        prompt={"system": "s", "user": "u"},
        response=None,
        extra={"tool": "Edit", "turn": 4, "role": "hacked"},
    )

    rec = _lines(path)[0]
    assert rec["tool"] == "Edit" and rec["turn"] == 4
    assert rec["role"] == "coder"


def test_every_attempt_of_one_run_lands_in_one_file(tmp_path: Path) -> None:
    """``run_id`` is stable across a role run: attempts 1..N are separate
    lines of the same file, in order, and nothing else is created."""
    recorder = LlmRunRecorder(tmp_path)
    common = {
        "role": "run_analyst",
        "agent": "analyst-1",
        "run_id": "RUN-N",
        "task_id": "T-9",
        "model": "sonnet",
        "prompt": {"system": "s", "user": "u"},
    }

    for attempt in range(1, 4):
        path = recorder.record_attempt(
            **common,
            response=f"answer {attempt}",
            attempt=attempt,
            validation_errors=["bad json"] if attempt < 3 else None,
        )

    assert list((tmp_path / "run_analyst").glob("*.jsonl")) == [path]
    records = _lines(path)
    assert [r["attempt"] for r in records] == [1, 2, 3]
    assert [r["response"] for r in records] == [f"answer {i}" for i in (1, 2, 3)]
    assert [r["validation_errors"] for r in records] == [["bad json"], ["bad json"], []]
    assert {r["run_id"] for r in records} == {"RUN-N"}


def test_emit_event_false_writes_the_line_without_a_journal_event(
    tmp_path: Path,
) -> None:
    from src.journal import reset_journal_cache
    from src.journal.context import run_context

    project = tmp_path / "project"
    project.mkdir()
    recorder = LlmRunRecorder(project / "logs" / "llm-runs")

    reset_journal_cache()
    try:
        with run_context(project_path=project, run_id="RUN-Q"):
            path = recorder.record_attempt(
                role="coder",
                agent="claude-code",
                run_id="RUN-Q",
                task_id="RUN-Q",
                model="sonnet",
                prompt={"system": "s", "user": "u"},
                response="ok",
                emit_event=False,
            )
        assert len(_lines(path)) == 1
        assert not [
            e for e in _journal_events(project) if e["kind"] == "run/transcript"
        ]
    finally:
        reset_journal_cache()


def test_retry_appends_new_attempt_without_touching_the_first(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path)
    common = {
        "role": "analyst-manager",
        "agent": "am",
        "run_id": "RUN-3",
        "task_id": "T-1",
        "model": "sonnet",
        "prompt": {"system": "s", "user": "u"},
    }

    path = recorder.record_attempt(
        **common,
        response="not json",
        usage={},
        cost=0.001,
        attempt=1,
        validation_errors=["expected JSON object"],
    )
    first_line = path.read_bytes()

    recorder.record_attempt(
        **common, response='{"ok": true}', usage={}, cost=0.002, attempt=2
    )

    records = _lines(path)
    assert [r["attempt"] for r in records] == [1, 2]
    assert records[0]["validation_errors"] == ["expected JSON object"]
    assert records[1]["validation_errors"] == []
    # The attempt-1 line is byte-for-byte the prefix it was before the retry.
    assert path.read_bytes().startswith(first_line)


def test_concurrent_writers_lose_no_line(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path)
    total = 60

    def write(index: int) -> None:
        recorder.record_attempt(
            role="coder",
            agent=f"coder-{index % 4}",
            run_id="RUN-4",
            task_id=f"T-{index}",
            model="sonnet",
            prompt={"system": "s" * 200, "user": "u" * 200},
            response="r" * 500,
            usage={"prompt_tokens": index},
            cost=0.0,
            attempt=index + 1,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(total)))

    records = _lines(tmp_path / "coder" / "RUN-4.jsonl")
    assert len(records) == total
    assert {r["task_id"] for r in records} == {f"T-{i}" for i in range(total)}


def test_run_log_is_never_rotated(tmp_path: Path) -> None:
    """REQ-007: one append-only file per run, whatever its size."""
    recorder = LlmRunRecorder(tmp_path, max_field_bytes=40)

    for index in range(12):
        recorder.record_attempt(
            role="devops",
            agent="devops",
            run_id="RUN-5",
            task_id=f"T-{index}",
            model="sonnet",
            prompt={"system": "s" * 50, "user": "u" * 50},
            response="r" * 50,
            usage={},
            cost=0.0,
        )

    files = sorted((tmp_path / "devops").glob("RUN-5*.jsonl"))
    assert files == [tmp_path / "devops" / "RUN-5.jsonl"]
    seen = [rec["task_id"] for rec in _lines(files[0])]
    assert seen == [f"T-{i}" for i in range(12)]


def test_oversized_single_record_is_written_not_dropped(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path, max_field_bytes=100)

    recorder.record_attempt(
        role="project-manager",
        agent="pm",
        run_id="RUN-6",
        task_id="T-1",
        model="sonnet",
        prompt={"system": "", "user": ""},
        response="x" * 5000,
        usage={},
        cost=0.0,
    )
    path = recorder.record_attempt(
        role="project-manager",
        agent="pm",
        run_id="RUN-6",
        task_id="T-2",
        model="sonnet",
        prompt={"system": "", "user": ""},
        response="y" * 5000,
        usage={},
        cost=0.0,
    )

    seen = [
        rec["task_id"]
        for rotated in sorted((tmp_path / "project-manager").glob("RUN-6*.jsonl"))
        for rec in _lines(rotated)
    ]
    assert seen == ["T-1", "T-2"]
    assert len(_lines(path)) == 2


def _journal_events(project: Path) -> list[dict]:
    from src.journal.reader import JournalReader

    return [e.model_dump() for e in JournalReader(project).iter_events()]


def test_record_publishes_a_run_transcript_journal_event(bound_project: Path) -> None:
    from src.journal import reset_journal_cache
    from src.journal.context import run_context

    project = bound_project
    recorder = LlmRunRecorder(project / "logs" / "llm-runs")

    reset_journal_cache()
    try:
        with run_context(project_path=project, run_id="RUN-9"):
            path = recorder.record_attempt(
                role="coder",
                agent="coder-1",
                run_id="RUN-9",
                task_id="T-3",
                model="sonnet",
                prompt={"system": "s", "user": "u"},
                response="ok",
                usage={},
                cost=0.0,
                attempt=2,
            )

        events = [e for e in _journal_events(project) if e["kind"] == "run/transcript"]
        assert len(events) == 1
        assert events[0]["run_id"] == "RUN-9"
        assert events[0]["agent"] == "coder-1"
        payload = events[0]["payload"]
        # The journal's own envelope; COM-2523 stamps the build on every event.
        assert payload["build_revision"]
        envelope = {"project", "copy", "writer_id", "build_revision"}
        assert {k: v for k, v in payload.items() if k not in envelope} == {
            "role": "coder",
            "run_id": "RUN-9",
            "task_id": "T-3",
            "attempt": 2,
            "path": "logs/llm-runs/coder/RUN-9.jsonl",
        }
    finally:
        reset_journal_cache()


def test_role_and_run_id_are_confined_to_the_base_dir(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path / "llm-runs")

    path = recorder.record_attempt(
        role="../../etc",
        agent="a",
        run_id="../../../passwd",
        task_id="T-1",
        model="m",
        prompt={"system": "", "user": ""},
        response="",
        usage={},
        cost=0.0,
    )

    assert (tmp_path / "llm-runs") in path.parents
    assert ".." not in path.parts


_EVERY_ROLE = (
    "analyst-manager",
    "run_analyst",
    "project-manager",
    "tester",
    "devops",
    "coder",
)


def test_every_role_is_listed_and_expanded_the_same_way(tmp_path: Path) -> None:
    """WID-034: one reader lists and expands any role's runs."""
    recorder = LlmRunRecorder(tmp_path / "llm-runs")
    for role in _EVERY_ROLE:
        for attempt, errors in ((1, ["bad format"]), (2, None)):
            recorder.record_attempt(
                role=role,
                agent=f"{role}-1",
                run_id=f"{role}-run",
                task_id="T-1",
                model="m",
                prompt={"system": "sys", "user": "usr"},
                response="answer",
                cost=0.5,
                attempt=attempt,
                validation_errors=errors,
                emit_event=False,
            )

    runs = recorder.list_runs()
    assert sorted(r["role"] for r in runs) == sorted(_EVERY_ROLE)
    for role in _EVERY_ROLE:
        (row,) = recorder.list_runs(agent=f"{role}-1")
        assert row["run_id"] == f"{role}-run"
        assert row["model"] == "m"
        assert row["attempt"] == 2
        assert row["attempts"] == 2
        assert row["validation_errors"] is True
        assert row["cost"] == 1.0
        assert row["ts"]
        assert recorder.run_summary(role, f"{role}-run") == row

        lines = recorder.read_run(role, f"{role}-run")
        assert [line["attempt"] for line in lines] == [1, 2]
        assert lines[0]["prompt"] == {"system": "sys", "user": "usr"}
        assert lines[0]["response"] == "answer"
        assert lines[0]["validation_errors"] == ["bad format"]


def test_reading_a_role_without_logs_is_empty_not_an_error(tmp_path: Path) -> None:
    recorder = LlmRunRecorder(tmp_path / "missing")

    assert recorder.list_runs() == []
    assert recorder.list_runs(role="analyst-manager") == []
    assert recorder.read_run("analyst-manager", "nope") == []
    assert recorder.run_summary("analyst-manager", "nope") is None
