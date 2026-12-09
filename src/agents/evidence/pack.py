"""COM-076: the four sections of the run's evidence pack, filled in.

:mod:`src.agents.evidence.collector` reads a run log into the raw evidence —
every hashed path, every shell call, every stop marker. This module turns that
reading into the pack the requirement names, whose four sections are the only
thing anything downstream is allowed to judge a run by:

``changed_files``
    The before/after content hashes of the paths the run touched. The hashes
    come only from the run log. A path whose two hashes are equal is *not* a
    changed file and does not appear: an edit that rewrote a file with its own bytes
    changed nothing, whatever the agent says it did.

``tests``
    One entry per test command named by the task's acceptance criteria — the
    criteria drive the section, not the log, so a command that was never run
    is present and uncredited rather than absent. Each entry says whether a
    ``Bash`` call of it was actually recorded, the exit code that call came
    back on, and whether it is credited: only an exit code of 0 credits a
    command, and a call whose code the log never wrote is not a pass.

``checks``
    Formatting, lint and type checks over the changed files, read only from
    recorded shell calls (``source="log"``). A check the log has that does not
    cover any changed file is not a check of
    this work and is left out.

``stop_reasons``
    Every ``stopped_*`` token the log carries, plus ``error_max_turns`` when
    that marker is present. An empty tuple is the claim that the run ended on
    none of them.

The pack is built only from run-log records. The agent's own final
text and its ``task_done`` call are not inputs here — the whole point of the
pack is to be the thing those claims get checked against, so admitting them
would make the check circular.

:func:`save_pack` writes the pack next to the task as
``<task_id>.evidence.json`` and :func:`load_pack` reads it back, which is what
"saved with the task and available for audit" comes to.



"""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import subprocess
import sysconfig
from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from os import PathLike
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from src.agents.evidence.collector import (
    CommandKind,
    EvidencePackage,
    collect_evidence,
)
from src.tracing import implements, implements_module

implements_module("COM-076", "REQ-010")


__all__ = [
    "CHECKABLE_SUFFIXES",
    "DEFAULT_FORMAT_COMMAND",
    "DEFAULT_LINT_COMMAND",
    "DEFAULT_TYPECHECK_COMMAND",
    "ERROR_MAX_TURNS_REASON",
    "PACK_SUFFIX",
    "ChangeKind",
    "CheckResult",
    "CheckSource",
    "EvidencePack",
    "FileChange",
    "TestOutcome",
    "build_pack",
    "changed_files",
    "check_results",
    "collect_pack",
    "covers_paths",
    "format_changed_files",
    "hash_file",
    "load_pack",
    "save_pack",
    "shell_check_runner",
    "snapshot_hashes",
    "stop_reasons",
    "acceptance_tests",
]

#: How ``error_max_turns`` is named inside :attr:`EvidencePack.stop_reasons`,
#: so one flat list answers "did this run end abnormally".
ERROR_MAX_TURNS_REASON = "error_max_turns"

#: Standard check commands used by callers recording verification.
DEFAULT_LINT_COMMAND = "ruff check"
DEFAULT_TYPECHECK_COMMAND = "mypy"
DEFAULT_FORMAT_COMMAND = "ruff format"

#: Only files of these kinds are handed to the lint/type commands above —
#: running them over a YAML file would produce a failure that says nothing
#: about the work.
CHECKABLE_SUFFIXES: frozenset[str] = frozenset({".py", ".pyi"})

#: The pack is stored beside the task file under this suffix.
PACK_SUFFIX = ".evidence.json"

#: A check runner: a command line in, the exit code it returned out, or
#: ``None`` when the command could not be run at all.
CheckRunner = Callable[[str], int | None]


class ChangeKind(StrEnum):
    """What happened to a file, read off its pair of hashes."""

    CREATED = "created"
    MODIFIED = "modified"
    DELETED = "deleted"


class CheckSource(StrEnum):
    """Check evidence is read only from the run log."""

    LOG = "log"


@implements("COM-076")
class FileChange(BaseModel):
    """One changed file: its path and its content hash before and after.

    Only genuinely changed files are ever built — :func:`changed_files` drops
    the equal-hash ones — so every instance carries a real difference.


    """

    model_config = ConfigDict(frozen=True)

    path: str
    hash_before: str | None = None
    hash_after: str | None = None

    @property
    def kind(self) -> ChangeKind:
        """Created, deleted, or modified, by which of the hashes is absent."""
        if self.hash_before is None:
            return ChangeKind.CREATED
        if self.hash_after is None:
            return ChangeKind.DELETED
        return ChangeKind.MODIFIED


@implements("COM-076")
class TestOutcome(BaseModel):
    """One acceptance-criterion test command, and what the log says of it.

    :attr:`invoked` and :attr:`credited` are two different questions and the
    pack keeps both: a command can be invoked and uncredited (it came back
    non-zero, or the log wrote no code for it), but never credited without
    being invoked.


    """

    model_config = ConfigDict(frozen=True)

    command: str
    #: Whether a ``Bash`` call of this command is recorded in the run log.
    invoked: bool = False
    #: The exit code of the last recorded call, ``None`` if there was none.
    exit_code: int | None = None
    #: Credited only by a recorded call that returned 0.
    credited: bool = False


@implements("COM-076")
class CheckResult(BaseModel):
    """One lint or type check over the changed files."""

    model_config = ConfigDict(frozen=True)

    kind: CommandKind
    command: str
    exit_code: int | None = None
    #: The paths the check named; empty means it ran over the whole tree.
    files: tuple[str, ...] = ()
    source: CheckSource = CheckSource.LOG

    @property
    def passed(self) -> bool:
        """``True`` iff the check returned 0. An unknown code is not a pass."""
        return self.exit_code == 0


@implements("COM-076")
class EvidencePack(BaseModel):
    """The four sections COM-076 requires, and nothing the agent claimed."""

    model_config = ConfigDict(frozen=True)

    task_id: str = ""
    run_id: str = ""
    role: str = ""
    changed_files: tuple[FileChange, ...] = ()
    tests: tuple[TestOutcome, ...] = ()
    checks: tuple[CheckResult, ...] = ()
    #: ``stopped_*`` tokens and ``error_max_turns``; empty when the run ended
    #: normally.
    stop_reasons: tuple[str, ...] = ()

    @property
    def changed_paths(self) -> tuple[str, ...]:
        return tuple(change.path for change in self.changed_files)

    @property
    def uncredited_tests(self) -> tuple[TestOutcome, ...]:
        """The acceptance criteria's commands this run did not earn."""
        return tuple(test for test in self.tests if not test.credited)

    @property
    def tests_credited(self) -> bool:
        """``True`` iff every criterion command ran and returned 0."""
        return bool(self.tests) and not self.uncredited_tests

    @property
    def checks_passed(self) -> bool:
        """``True`` iff lint and type check both ran over the changes and passed."""
        kinds = {check.kind for check in self.checks if check.passed}
        return (
            all(check.passed for check in self.checks)
            and CommandKind.LINT in kinds
            and CommandKind.TYPECHECK in kinds
        )

    @property
    def stopped(self) -> bool:
        """``True`` when the run ended on a stop marker of any kind."""
        return bool(self.stop_reasons)

    def checks_of(self, kind: CommandKind) -> tuple[CheckResult, ...]:
        return tuple(check for check in self.checks if check.kind is kind)


# ── Hashes ──


@implements("COM-076")
def hash_file(path: str | PathLike[str]) -> str | None:
    """The sha256 of a file's content, or ``None`` when it is not there.

    A path that does not exist (or cannot be read) hashes to ``None``, which
    is how a file created or deleted by the run is told from one that was
    merely edited.


    """
    file = Path(path)
    try:
        return hashlib.sha256(file.read_bytes()).hexdigest()
    except OSError:
        return None


@implements("COM-076")
def snapshot_hashes(
    paths: Iterable[str], root: str | PathLike[str] = "."
) -> dict[str, str | None]:
    """Content hashes of ``paths`` as they are right now, relative to ``root``.

    Callers can record these hashes in the run log. The pack itself never
    reads snapshots or the working tree. Paths are kept as given.


    """
    base = Path(root)
    return {path: hash_file(base / path) for path in paths}


# ── The four sections ──


@implements("COM-076")
def changed_files(package: EvidencePackage) -> tuple[FileChange, ...]:
    """Use only recorded before/after hashes; equal hashes are unchanged."""
    return tuple(
        FileChange(
            path=evidence.path,
            hash_before=evidence.hash_before,
            hash_after=evidence.hash_after,
        )
        for evidence in package.files
        if evidence.hash_before != evidence.hash_after
    )


@implements("COM-076")
def acceptance_tests(
    package: EvidencePackage, test_commands: Iterable[str]
) -> tuple[TestOutcome, ...]:
    """The ``tests`` section: each criterion command against the log's calls.

    One entry per command named by the acceptance criteria, in the order they
    were named, duplicates dropped. Matching is
    :meth:`~src.agents.evidence.collector.EvidencePackage.find_command`'s — a
    recorded ``cd repo && pytest tests/x.py`` is a call of ``pytest
    tests/x.py`` — and the exit code kept is the last call's, because that is
    the state the run was left in.


    """
    results: list[TestOutcome] = []
    seen: set[str] = set()
    for command in test_commands:
        wanted = str(command or "").strip()
        if not wanted or wanted in seen:
            continue
        seen.add(wanted)
        calls = package.find_command(wanted)
        results.append(
            TestOutcome(
                command=wanted,
                invoked=bool(calls),
                exit_code=calls[-1].exit_code if calls else None,
                credited=bool(calls) and calls[-1].passed,
            )
        )
    return tuple(results)


@implements("COM-076")
def check_results(
    package: EvidencePackage,
    paths: Iterable[str],
) -> tuple[CheckResult, ...]:
    """Read formatting, lint and type checks on affected paths from the log."""
    changed = tuple(paths)
    return tuple(
        CheckResult(
            kind=recorded.kind,
            command=recorded.command,
            exit_code=recorded.exit_code,
            files=recorded.files,
        )
        for recorded in package.commands
        if recorded.kind
        in {CommandKind.FORMAT, CommandKind.LINT, CommandKind.TYPECHECK}
        and covers_paths(recorded.files, changed)
    )


@implements("COM-076")
def stop_reasons(package: EvidencePackage) -> tuple[str, ...]:
    """The ``stop_reasons`` section: every abnormal-ending marker found.

    ``error_max_turns`` is folded into the same list under
    :data:`ERROR_MAX_TURNS_REASON`, so a caller asks one question instead of
    two and cannot forget the second.


    """
    reasons = list(package.stop_reasons)
    if package.error_max_turns and ERROR_MAX_TURNS_REASON not in reasons:
        reasons.append(ERROR_MAX_TURNS_REASON)
    return tuple(reasons)


@implements("COM-076")
def covers_paths(check_paths: tuple[str, ...], changed: Iterable[str]) -> bool:
    """Whether a check over ``check_paths`` spoke about the changed files.

    A check that named no path ran over the whole tree and therefore covers
    every changed file; one that named paths covers a changed file it names
    directly or contains as a directory.


    """
    changed_paths = tuple(changed)
    if not changed_paths:
        return False
    if not check_paths:
        return True
    return any(
        path == changed_path or changed_path.startswith(f"{path.rstrip('/')}/")
        for path in check_paths
        for changed_path in changed_paths
    )


# ── Building and keeping the pack ──


@implements("COM-076")
def build_pack(
    package: EvidencePackage,
    test_commands: Iterable[str] = (),
    task_id: str = "",
) -> EvidencePack:
    """Build the four sections exclusively from parsed run-log evidence."""
    changes = changed_files(package)
    return EvidencePack(
        task_id=task_id or package.task_id,
        run_id=package.run_id,
        role=package.role,
        changed_files=changes,
        tests=acceptance_tests(package, test_commands),
        checks=check_results(package, (change.path for change in changes)),
        stop_reasons=stop_reasons(package),
    )


@implements("COM-076")
def format_changed_files(
    paths: Iterable[str],
    root: str | PathLike[str] = ".",
    runner: CheckRunner | None = None,
) -> int | None:
    """Run ``ruff format`` over the changed Python files still under ``root``.

    Returns the formatter's exit code, or ``None`` when there was no Python
    file to format (or the formatter could not be run).


    """
    base = Path(root)
    targets = [
        path
        for path in dict.fromkeys(paths)
        if Path(path).suffix in CHECKABLE_SUFFIXES and (base / path).is_file()
    ]
    if not targets:
        return None
    run = runner or shell_check_runner(base)
    return run(f"{DEFAULT_FORMAT_COMMAND} {shlex.join(targets)}")


@implements("COM-076")
def collect_pack(
    source: str | PathLike[str] | Iterable[str | Mapping[str, object]],
    test_commands: Iterable[str] = (),
    task_id: str = "",
    root: str | PathLike[str] | None = None,
    runner: CheckRunner | None = None,
) -> EvidencePack:
    """The evidence pack of a run log, given the log and the criteria's commands.

    The one call the pipeline makes when a worker's run ends: read the log,
    fill the four sections. A log that does not exist yields an empty pack,
    which is the honest answer — no log, no evidence.

    With ``root`` (the run's working tree) the Python files the run changed
    are formatted with ``ruff format`` before the pack is returned, i.e.
    before any done verdict is taken on it, so no task leaves an unformatted
    file. The pack itself is still read only from the log.


    """
    pack = build_pack(
        collect_evidence(source),
        test_commands=test_commands,
        task_id=task_id,
    )
    if root is not None:
        format_changed_files(pack.changed_paths, root, runner)
    return pack


@implements("COM-076")
def save_pack(pack: EvidencePack, directory: str | PathLike[str]) -> Path:
    """Write ``pack`` beside the task as ``<task_id>.evidence.json``."""
    target = Path(directory) / f"{pack.task_id or pack.run_id or 'run'}{PACK_SUFFIX}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(pack.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return target


@implements("COM-076")
def load_pack(path: str | PathLike[str]) -> EvidencePack | None:
    """Read back a saved pack, or ``None`` when there is none to read."""
    file = Path(path)
    if not file.is_file():
        return None
    try:
        return EvidencePack.model_validate_json(file.read_text(encoding="utf-8"))
    except ValueError:
        return None


@implements("COM-076")
def shell_check_runner(
    root: str | PathLike[str] = ".", timeout: float = 300.0
) -> CheckRunner:
    """A runner that executes a check command and returns its exit code.

    No shell: the command is split and run directly under ``root``, and a
    command that cannot be run at all (missing binary, timeout) returns
    ``None`` rather than a code nobody earned. A tool that is not on ``PATH``
    is taken from the running interpreter's scripts directory, so an engine
    started without activating its environment still formats.

    """

    def run(command: str) -> int | None:
        try:
            argv = shlex.split(command)
            if argv and shutil.which(argv[0]) is None:
                scripts = sysconfig.get_path("scripts")
                argv[0] = shutil.which(argv[0], path=scripts) or argv[0]
            completed = subprocess.run(  # noqa: S603 — checks the caller chose
                argv,
                cwd=str(root),
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        return completed.returncode

    return run
