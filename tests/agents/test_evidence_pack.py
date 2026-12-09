"""COM-076: the four sections are filled only from run-log records.

The pinned case is the requirement's own: a run that changed two files and
called one test command that came back 1. Its pack must show both files with
their before/after hashes, the test command as invoked-and-uncredited with the
code the log wrote, lint and type checks over the changed files, and a
``stop_reasons`` section — while the agent's own "all tests pass" summary
changes nothing anywhere.


"""

from __future__ import annotations

import json
from pathlib import Path

import src.agents.evidence as evidence
from src.agents.evidence import (
    ChangeKind,
    CheckSource,
    CommandKind,
    EvidencePack,
    acceptance_tests,
    build_pack,
    changed_files,
    check_results,
    collect_pack,
    format_changed_files,
    load_pack,
    parse_run_log,
    save_pack,
    stop_reasons,
)
from src.tracing import implements_module

implements_module("COM-076")


TEST_COMMAND = "pytest tests/agents/test_evidence_pack.py"
CHANGED = "src/agents/evidence/pack.py"
ALSO_CHANGED = "tests/agents/test_evidence_pack.py"


def _tool(tool: str, **fields: object) -> dict[str, object]:
    record: dict[str, object] = {
        "ts": "2026-09-24T10:00:00Z",
        "kind": "tool",
        "role": "coding",
        "run_id": "run-7",
        "task_id": "TASK-7",
        "tool": tool,
        "args": {},
        "ok": True,
    }
    record.update(fields)
    return record


def _bash(command: str, exit_code: int | None = 0) -> dict[str, object]:
    record = _tool("Bash", args={"command": command})
    if exit_code is not None:
        record["exit_code"] = exit_code
    return record


def _edit(path: str, before: str | None, after: str | None) -> dict[str, object]:
    return _tool(
        "Edit", args={"file_path": path, "hash_before": before, "hash_after": after}
    )


def failing_test_run() -> list[dict[str, object]]:
    """Two files edited, the criteria's test command run and returning 1."""
    return [
        _edit(CHANGED, "aaa111", "bbb222"),
        _edit(ALSO_CHANGED, "ccc333", "ddd444"),
        _bash(TEST_COMMAND, 1),
        _bash(f"ruff check {CHANGED}", 0),
        _bash(f"mypy {CHANGED}", 0),
        _tool(
            "mcp__spec-editor__task_done",
            args={"status": "ok", "summary": "All tests pass."},
        ),
    ]


# ── The requirement's own case ──


def test_all_four_sections_are_filled_from_the_log() -> None:
    pack = build_pack(parse_run_log(failing_test_run()), [TEST_COMMAND])

    assert (pack.task_id, pack.run_id, pack.role) == ("TASK-7", "run-7", "coding")

    assert pack.changed_paths == (CHANGED, ALSO_CHANGED)
    assert pack.changed_files[0].hash_before == "aaa111"
    assert pack.changed_files[0].hash_after == "bbb222"
    assert pack.changed_files[0].kind is ChangeKind.MODIFIED

    assert len(pack.tests) == 1
    assert pack.tests[0].command == TEST_COMMAND
    assert pack.tests[0].invoked is True
    assert pack.tests[0].exit_code == 1
    assert pack.tests[0].credited is False  # only an exit code of 0 credits
    assert pack.tests_credited is False
    assert pack.uncredited_tests == pack.tests

    assert [check.kind for check in pack.checks] == [
        CommandKind.LINT,
        CommandKind.TYPECHECK,
    ]
    assert all(check.source is CheckSource.LOG for check in pack.checks)
    assert pack.checks_passed is True

    assert pack.stop_reasons == ()
    assert pack.stopped is False


def test_the_self_report_is_not_a_source() -> None:
    """``task_done(ok)`` and "all tests pass" are in the log and change nothing."""
    pack = build_pack(parse_run_log(failing_test_run()), [TEST_COMMAND])

    dumped = json.dumps(pack.model_dump(mode="json"), ensure_ascii=False)
    assert "All tests pass" not in dumped
    assert pack.tests[0].credited is False


def test_a_self_report_of_ok_puts_nothing_positive_in_the_pack() -> None:
    """A run that only *claimed* to have tested leaves nothing to credit.

    The log holds one edit, a ``git status`` and a ``task_done(ok)`` whose
    summary says the tests and the checks passed. None of it may reach the
    pack: dropping the claim from the log must produce the very same pack.
    """
    claimed = [
        _edit(CHANGED, "aaa111", "bbb222"),
        _bash("git status --short", 0),
        _tool(
            "mcp__spec-editor__task_done",
            args={"status": "ok", "summary": "Tests pass, lint clean, types clean."},
        ),
    ]

    pack = build_pack(parse_run_log(claimed), [TEST_COMMAND])

    assert pack.tests[0].invoked is False
    assert pack.tests[0].exit_code is None
    assert pack.tests[0].credited is False
    assert pack.tests_credited is False
    assert pack.checks == ()
    assert pack.checks_passed is False
    assert pack.stop_reasons == ()
    # The claim is not a source: remove it and the evidence is unchanged.
    assert pack == build_pack(parse_run_log(claimed[:-1]), [TEST_COMMAND])


# ── changed_files ──


def test_equal_hashes_are_not_a_change() -> None:
    log = [_edit(CHANGED, "same", "same"), _edit(ALSO_CHANGED, "aaa", "bbb")]

    assert changed_files(parse_run_log(log)) == changed_files(
        parse_run_log([_edit(ALSO_CHANGED, "aaa", "bbb")])
    )


def test_only_logged_hashes_decide_changes(tmp_path: Path) -> None:
    (tmp_path / "edited.py").write_text("unlogged bytes\n", encoding="utf-8")
    (tmp_path / "unlogged.py").write_text("unlogged file\n", encoding="utf-8")
    changes = collect_pack(
        [
            _edit("kept.py", "same", "same"),
            _edit("edited.py", "before", "after"),
            _edit("gone.py", "before", None),
            _edit("added.py", None, "after"),
        ]
    ).changed_files

    assert {change.path: change.kind for change in changes} == {
        "edited.py": ChangeKind.MODIFIED,
        "gone.py": ChangeKind.DELETED,
        "added.py": ChangeKind.CREATED,
    }
    edited = next(change for change in changes if change.path == "edited.py")
    assert (edited.hash_before, edited.hash_after) == ("before", "after")


def test_an_unhashed_path_is_not_evidence_of_a_change() -> None:
    log = [_tool("Edit", args={"file_path": CHANGED})]

    assert changed_files(parse_run_log(log)) == ()


# ── tests ──


def test_a_command_that_was_never_run_is_present_and_uncredited() -> None:
    log = [_edit(CHANGED, "aaa", "bbb"), _bash("git status --short", 0)]

    results = acceptance_tests(parse_run_log(log), [TEST_COMMAND, TEST_COMMAND, ""])

    assert len(results) == 1  # duplicates and blanks dropped
    assert results[0].invoked is False
    assert results[0].exit_code is None
    assert results[0].credited is False


def test_a_command_is_credited_only_by_a_recorded_zero() -> None:
    log = [_bash(f"cd repo && {TEST_COMMAND}", 0), _bash("pytest tests/other.py", 1)]

    results = acceptance_tests(
        parse_run_log(log), [TEST_COMMAND, "pytest tests/other.py"]
    )

    assert [result.credited for result in results] == [True, False]
    assert results[0].invoked is True


def test_a_call_without_an_exit_code_is_not_a_pass() -> None:
    log = [_tool("Bash", args={"command": TEST_COMMAND}, ok=None)]

    results = acceptance_tests(parse_run_log(log), [TEST_COMMAND])

    assert results[0].invoked is True
    assert results[0].exit_code is None
    assert results[0].credited is False


# ── checks ──


def test_missing_checks_are_not_invented() -> None:
    pack = collect_pack(
        [_edit(CHANGED, "aaa", "bbb"), _bash(TEST_COMMAND, 0)],
        [TEST_COMMAND],
    )
    assert pack.checks == ()
    assert pack.checks_passed is False


def test_a_check_that_misses_the_changed_files_is_not_a_check_of_them() -> None:
    package = parse_run_log(
        [_edit(CHANGED, "aaa", "bbb"), _bash("ruff check docs/", 0)]
    )

    assert check_results(package, [CHANGED]) == ()


def test_without_a_runner_nothing_is_executed() -> None:
    package = parse_run_log([_edit(CHANGED, "aaa", "bbb")])

    assert check_results(package, [CHANGED]) == ()


# ── stop_reasons ──


def test_stop_markers_are_collected_into_one_section() -> None:
    log = [
        _bash(TEST_COMMAND, 1),
        {
            "ts": "2026-09-24T10:05:00Z",
            "kind": "model",
            "run_id": "run-7",
            "stop_reason": "stopped_max_turns",
            "error": "error_max_turns: the run exceeded its turn budget",
        },
    ]

    package = parse_run_log(log)

    assert stop_reasons(package) == ("stopped_max_turns", "error_max_turns")
    assert build_pack(package, [TEST_COMMAND]).stopped is True


# ── kept with the task ──


def test_the_pack_is_saved_beside_the_task_and_read_back(tmp_path: Path) -> None:
    pack = collect_pack(failing_test_run(), [TEST_COMMAND])

    saved = save_pack(pack, tmp_path)

    assert saved.name == "TASK-7.evidence.json"
    assert load_pack(saved) == pack
    assert load_pack(tmp_path / "missing.evidence.json") is None


def test_a_run_with_no_log_leaves_an_empty_pack(tmp_path: Path) -> None:
    pack = collect_pack(tmp_path / "nothing.jsonl", [TEST_COMMAND])

    assert pack.changed_files == ()
    assert pack.tests[0].invoked is False
    assert pack.checks == ()
    assert pack == EvidencePack(tests=pack.tests)


def test_format_results_are_collected_from_the_log() -> None:
    pack = collect_pack(
        [
            _edit("a.py", "1", "2"),
            _bash("ruff format a.py", 0),
            _bash("ruff check a.py", 0),
            _bash("mypy a.py", 0),
        ]
    )
    assert pack.checks[0].kind is CommandKind.FORMAT
    assert pack.checks[0].passed
    assert all(check.source is CheckSource.LOG for check in pack.checks)


def test_a_later_failure_removes_test_credit() -> None:
    pack = collect_pack(
        [_bash(TEST_COMMAND, 0), _bash(TEST_COMMAND, 1)], [TEST_COMMAND]
    )
    assert pack.tests[0].invoked
    assert pack.tests[0].exit_code == 1
    assert not pack.tests[0].credited


# ── ruff format before the done verdict ──

UNFORMATTED = "x = {  'a':1 }\n"
FORMATTED = 'x = {"a": 1}\n'


def test_collect_pack_formats_changed_python_files(tmp_path: Path) -> None:
    """A run that left an unformatted Python file has it formatted by ruff."""
    (tmp_path / "changed.py").write_text(UNFORMATTED, encoding="utf-8")
    (tmp_path / "untouched.py").write_text(UNFORMATTED, encoding="utf-8")
    (tmp_path / "notes.md").write_text(UNFORMATTED, encoding="utf-8")

    pack = collect_pack(
        [_edit("changed.py", "aaa", "bbb"), _edit("notes.md", "ccc", "ddd")],
        root=tmp_path,
    )

    assert pack.changed_paths == ("changed.py", "notes.md")
    assert (tmp_path / "changed.py").read_text(encoding="utf-8") == FORMATTED
    # Only the run's own Python files are formatted.
    assert (tmp_path / "untouched.py").read_text(encoding="utf-8") == UNFORMATTED
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == UNFORMATTED


def test_format_runs_only_over_existing_changed_python_files(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    calls: list[str] = []

    def runner(command: str) -> int:
        calls.append(command)
        return 0

    paths = ["a.py", "gone.py", "a.md", "a.py"]
    assert format_changed_files(paths, tmp_path, runner) == 0
    assert calls == ["ruff format a.py"]
    assert format_changed_files(["a.md"], tmp_path, runner) is None
    assert calls == ["ruff format a.py"]


def test_without_a_root_collect_pack_touches_no_file(tmp_path: Path) -> None:
    (tmp_path / "changed.py").write_text(UNFORMATTED, encoding="utf-8")

    collect_pack([_edit("changed.py", "aaa", "bbb")])

    assert (tmp_path / "changed.py").read_text(encoding="utf-8") == UNFORMATTED


# ── the operation's name ──


def test_the_operation_is_named_collect_pack() -> None:
    """The model names the operation as the code does: ``collect_pack``."""
    assert collect_pack.__name__ == "collect_pack"
    assert "collect_pack" in evidence.__all__
    assert evidence.collect_pack is collect_pack
    pack = evidence.collect_pack(failing_test_run(), [TEST_COMMAND])
    assert isinstance(pack, EvidencePack)
    assert pack.changed_paths == (CHANGED, ALSO_CHANGED)
