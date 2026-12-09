"""COM-077: the evidence package comes out of the log, never out of the claim.

Three run logs are pinned — a clean run, a run that never called the test
command it claimed to have passed, and a run that stopped — plus the reading
rules that decide what counts: equal hashes are not a change, an unknown exit
code is not a pass, and a ``stopped_*`` token written in an agent's prose is
not a stop record.


"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.agents.evidence import (
    CommandKind,
    EvidencePackage,
    classify_command,
    collect_evidence,
    command_paths,
    parse_run_log,
)
from src.tracing import implements_module

implements_module("COM-077")


TEST_COMMAND = "pytest tests/agents/test_evidence_collector.py"


def _tool(tool: str, **fields: object) -> dict[str, object]:
    """One ``kind="tool"`` run-log record, as the recorder writes them."""
    record: dict[str, object] = {
        "ts": "2026-09-24T10:00:00Z",
        "kind": "tool",
        "role": "coding",
        "agent": "coder-1",
        "run_id": "run-1",
        "task_id": "TASK-1",
        "tool": tool,
        "args": {},
        "ok": True,
        "error": "",
    }
    record.update(fields)
    return record


def _bash(command: str, exit_code: int | None = 0, **fields: object) -> dict:
    record = _tool("Bash", args={"command": command}, **fields)
    if exit_code is not None:
        record["exit_code"] = exit_code
    return record


def _edit(path: str, before: str | None, after: str | None) -> dict:
    return _tool(
        "Edit",
        args={"file_path": path, "hash_before": before, "hash_after": after},
    )


def _task_done(status: str, summary: str) -> dict:
    return _tool(
        "mcp__spec-editor__task_done", args={"status": status, "summary": summary}
    )


# ── Fixture logs ──


def successful_run() -> list[dict]:
    """Two files edited, tests/lint/types all green, ``task_done(ok)``."""
    return [
        _edit("src/agents/evidence/collector.py", "aaa111", "bbb222"),
        _edit("tests/agents/test_evidence_collector.py", "ccc333", "ddd444"),
        _bash(TEST_COMMAND, 0),
        _bash("ruff check src/agents/evidence/collector.py", 0),
        _bash("mypy src/agents/evidence/collector.py", 0),
        _task_done("ok", "Implemented the collector, all tests pass."),
    ]


def run_without_tests() -> list[dict]:
    """A file edited and ``task_done(ok)`` claiming tests that never ran."""
    return [
        _edit("src/agents/evidence/collector.py", "aaa111", "bbb222"),
        _bash("git status --short", 0),
        _task_done("ok", "Done — all tests pass."),
    ]


def stopped_run() -> list[dict]:
    """A run that ran out of turns after a failing test command."""
    return [
        _edit("src/agents/evidence/collector.py", "aaa111", "bbb222"),
        _bash(TEST_COMMAND, 1, ok=False),
        {
            "ts": "2026-09-24T10:05:00Z",
            "kind": "model",
            "role": "coding",
            "run_id": "run-1",
            "task_id": "TASK-1",
            "stop_reason": "stopped_max_turns",
            "error": "error_max_turns: the run exceeded its turn budget",
        },
        _task_done("ok", "Finished the change."),
    ]


def _write_log(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "run-1.jsonl"
    path.write_text(
        "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
        encoding="utf-8",
    )
    return path


# ── The successful run ──


def test_successful_run_collects_every_section(tmp_path: Path) -> None:
    evidence = collect_evidence(_write_log(tmp_path, successful_run()))

    assert evidence.run_id == "run-1"
    assert evidence.role == "coding"
    assert evidence.task_id == "TASK-1"
    assert evidence.records_read == 6
    assert evidence.records_skipped == 0

    assert evidence.changed_paths == (
        "src/agents/evidence/collector.py",
        "tests/agents/test_evidence_collector.py",
    )
    changed = evidence.changed_files[0]
    assert (changed.hash_before, changed.hash_after) == ("aaa111", "bbb222")
    assert changed.tools == ("edit",)

    assert [command.kind for command in evidence.commands] == [
        CommandKind.TEST,
        CommandKind.LINT,
        CommandKind.TYPECHECK,
    ]
    assert evidence.ran_successfully(TEST_COMMAND)
    assert evidence.checks_passed(CommandKind.LINT)
    assert evidence.checks_passed(CommandKind.TYPECHECK)
    assert evidence.typechecks[0].files == ("src/agents/evidence/collector.py",)

    assert not evidence.stopped
    assert evidence.stop_reasons == ()
    assert evidence.error_max_turns is False

    assert len(evidence.task_done) == 1
    assert evidence.task_done[0].claims_done


def test_exit_code_is_read_from_the_log_not_inferred(tmp_path: Path) -> None:
    evidence = collect_evidence(_write_log(tmp_path, successful_run()))

    assert [command.exit_code for command in evidence.commands] == [0, 0, 0]


# ── The run that never ran the tests ──


def test_run_without_tests_has_no_test_evidence() -> None:
    evidence = parse_run_log(run_without_tests())

    assert evidence.task_done[0].claims_done  # the claim is there
    assert evidence.tests == ()  # the evidence is not
    assert evidence.find_command(TEST_COMMAND) == ()
    assert not evidence.ran_successfully(TEST_COMMAND)
    assert not evidence.checks_passed(CommandKind.LINT)
    assert not evidence.checks_passed(CommandKind.TYPECHECK)
    assert evidence.changed_paths == ("src/agents/evidence/collector.py",)
    assert not evidence.stopped


# ── The stopped run ──


def test_stopped_run_flags_both_markers() -> None:
    evidence = parse_run_log(stopped_run())

    assert evidence.stop_reasons == ("stopped_max_turns",)
    assert evidence.error_max_turns is True
    assert evidence.stopped
    assert evidence.tests[0].exit_code == 1
    assert not evidence.tests[0].passed
    assert not evidence.ran_successfully(TEST_COMMAND)
    assert evidence.task_done[0].claims_done  # claimed ok all the same


def test_stop_marker_in_agent_prose_is_not_evidence() -> None:
    """A self-report is not a log record — neither to create nor to erase one."""
    evidence = parse_run_log(
        [_task_done("ok", "I was not stopped_stall'd and hit no error_max_turns.")]
    )

    assert evidence.stop_reasons == ()
    assert evidence.error_max_turns is False
    assert not evidence.stopped


# ── Reading rules ──


def test_equal_hashes_are_not_a_change() -> None:
    evidence = parse_run_log([_edit("src/agents/evidence/collector.py", "aaa", "aaa")])

    assert len(evidence.files) == 1
    assert evidence.changed_files == ()


def test_repeated_edits_keep_first_before_and_last_after() -> None:
    path = "src/agents/evidence/collector.py"
    evidence = parse_run_log(
        [
            _edit(path, "aaa", "bbb"),
            _tool("Write", args={"path": path, "hash_after": "ccc"}),
        ]
    )

    assert len(evidence.files) == 1
    assert (evidence.files[0].hash_before, evidence.files[0].hash_after) == (
        "aaa",
        "ccc",
    )
    assert evidence.files[0].tools == ("edit", "write")


def test_path_without_hashes_is_not_file_evidence() -> None:
    evidence = parse_run_log([_tool("Read", args={"file_path": "src/main.py"})])

    assert evidence.files == ()


def test_tool_success_does_not_supply_a_missing_exit_code() -> None:
    evidence = parse_run_log(
        [_bash(TEST_COMMAND, None), _bash("ruff check src/main.py", None, ok=False)]
    )

    test_command, lint_command = evidence.commands
    assert test_command.exit_code is None
    assert lint_command.exit_code is None
    assert not test_command.passed
    assert not lint_command.passed


def test_unknown_exit_code_is_never_a_pass() -> None:
    evidence = parse_run_log([_bash(TEST_COMMAND, None, ok=None)])

    assert evidence.tests[0].exit_code is None
    assert not evidence.tests[0].passed
    assert not evidence.ran_successfully(TEST_COMMAND)


def test_find_command_matches_inside_a_compound_line() -> None:
    evidence = parse_run_log([_bash(f"cd /repo &&  {TEST_COMMAND} -q", 0)])

    assert evidence.ran_successfully(TEST_COMMAND)
    assert evidence.find_command("pytest tests/nope.py") == ()


def test_broken_lines_are_counted_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "run-1.jsonl"
    path.write_text(
        "not json\n" + json.dumps(_bash(TEST_COMMAND, 0)) + "\n\n[1, 2]\n",
        encoding="utf-8",
    )

    evidence = collect_evidence(path)

    assert evidence.records_read == 1
    assert evidence.records_skipped == 2
    assert evidence.ran_successfully(TEST_COMMAND)


def test_missing_log_is_an_empty_package(tmp_path: Path) -> None:
    evidence = collect_evidence(tmp_path / "absent.jsonl")

    assert evidence == EvidencePackage()
    assert not evidence.stopped
    assert evidence.changed_files == ()


def test_command_classification_and_paths() -> None:
    assert classify_command("ruff format src/main.py") is CommandKind.FORMAT
    assert classify_command("make lint") is CommandKind.LINT
    assert classify_command("npm run typecheck") is CommandKind.TYPECHECK
    assert classify_command("ruff check . && pytest -q") is CommandKind.TEST
    assert classify_command("git status") is CommandKind.OTHER
    assert classify_command("echo 'ruff check src/a.py'") is CommandKind.OTHER
    assert classify_command("python -m pytest tests/x.py") is CommandKind.TEST

    assert command_paths("mypy --strict src/a.py tests/") == ("src/a.py", "tests")
    assert command_paths("pytest -q --cov=src/agents") == ("src/agents",)
    assert command_paths("make lint") == ()


@pytest.mark.parametrize(
    "command",
    [
        f"echo '{TEST_COMMAND}'",
        f"{TEST_COMMAND}.other",
        f"printf '%s' '{TEST_COMMAND}'",
    ],
)
def test_mentions_are_not_test_invocations(command: str) -> None:
    evidence = parse_run_log([_bash(command, 0)])
    assert not evidence.ran_successfully(TEST_COMMAND)


def test_a_new_file_keeps_its_absent_before_hash() -> None:
    evidence = parse_run_log([_edit("a.py", None, "1"), _edit("a.py", "1", "2")])
    assert evidence.changed_files[0].hash_before is None
    assert evidence.changed_files[0].hash_after == "2"


def test_a_deleted_file_is_changed() -> None:
    evidence = parse_run_log([_edit("a.py", "1", "2"), _edit("a.py", "2", None)])
    assert evidence.changed_files[0].hash_after is None


@pytest.mark.parametrize("reason", ["timeout", "cancelled", "provider_error"])
def test_other_emergency_terminations_are_collected(reason: str) -> None:
    evidence = parse_run_log([{"kind": "model", "outcome": reason}])
    assert evidence.stop_reasons == (reason,)
    assert evidence.stopped


def test_exit_code_in_tool_arguments_is_not_a_result() -> None:
    evidence = parse_run_log(
        [_tool("Bash", args={"command": TEST_COMMAND, "exit_code": 0})]
    )
    assert not evidence.ran_successfully(TEST_COMMAND)


@pytest.mark.parametrize("code", [False, 0.5, "not a code"])
def test_invalid_exit_codes_do_not_pass(code: object) -> None:
    record = _bash(TEST_COMMAND, None)
    record["exit_code"] = code
    evidence = parse_run_log([record])
    assert not evidence.ran_successfully(TEST_COMMAND)
