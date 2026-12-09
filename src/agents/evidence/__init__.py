"""The run's evidence package: what a run did, read out of its own log.

The log is read into raw evidence by :mod:`src.agents.evidence.collector` and
filled into the four sections of the pack — ``changed_files``, ``tests``,
``checks``, ``stop_reasons`` — by :mod:`src.agents.evidence.pack`.

:mod:`src.agents.evidence.ignored_paths` and
:mod:`src.agents.evidence.criterion_pack` are the other pack — the one a single
*acceptance criterion* is judged by: the shared list of vendored, built and
fixture directories neither the code index nor that pack may draw from
(COM-267), and the fixed collection order — plan task paths, the runs' changed
files, the runs' logs, and only then search (COM-268).

The chain that decides about closing a run — the completion, the verdict, the
tester gate and ``close_run`` — is pipeline logic and lives in the delivery plugin's
evidence package.




"""

from src.agents.evidence.collector import (
    DONE_STATUSES,
    ERROR_MAX_TURNS,
    FILE_TOOLS,
    SHELL_TOOLS,
    TASK_DONE_TOOL,
    CommandEvidence,
    CommandKind,
    EvidencePackage,
    FileEvidence,
    TaskDoneCall,
    classify_command,
    collect_evidence,
    command_paths,
    parse_run_log,
)
from src.agents.evidence.criterion_pack import (
    COLLECTION_ORDER,
    INCOMPLETE_NO_PROJECT_FRAGMENTS,
    PRIMARY_SOURCES,
    CriterionEvidence,
    EvidenceFragment,
    EvidenceSource,
    SearchOnlyEvidenceError,
    build_criterion_evidence,
    collect_criterion_evidence,
    reject_search_only,
    search_fragments,
)
from src.agents.evidence.frontend_gate import (
    FRONTEND_BUILD_COMMAND,
    FRONTEND_PAGES_PREFIX,
    FRONTEND_PREFIX,
    VITEST_DURATION_FIELD,
    VITEST_FULL_SUITE_COMMAND,
    misplaced_test_files,
    touches_frontend,
    vitest_command,
)
from src.agents.evidence.ignored_paths import (
    IGNORED_DIRECTORIES,
    IGNORED_DIRECTORY_SUFFIXES,
    filter_index_results,
    guard_code_index_handler,
    is_ignored,
    is_ignored_dir_name,
    keep_project_fragments,
    keep_project_paths,
)
from src.agents.evidence.pack import (
    CHECKABLE_SUFFIXES,
    DEFAULT_FORMAT_COMMAND,
    DEFAULT_LINT_COMMAND,
    DEFAULT_TYPECHECK_COMMAND,
    ERROR_MAX_TURNS_REASON,
    PACK_SUFFIX,
    ChangeKind,
    CheckResult,
    CheckSource,
    EvidencePack,
    FileChange,
    TestOutcome,
    acceptance_tests,
    build_pack,
    changed_files,
    check_results,
    collect_pack,
    covers_paths,
    format_changed_files,
    hash_file,
    load_pack,
    save_pack,
    shell_check_runner,
    snapshot_hashes,
    stop_reasons,
)
from src.tracing import implements_module

implements_module("COM-076", "COM-267", "COM-268")


__all__ = [
    "CHECKABLE_SUFFIXES",
    "COLLECTION_ORDER",
    "IGNORED_DIRECTORIES",
    "IGNORED_DIRECTORY_SUFFIXES",
    "INCOMPLETE_NO_PROJECT_FRAGMENTS",
    "PRIMARY_SOURCES",
    "CriterionEvidence",
    "EvidenceFragment",
    "EvidenceSource",
    "SearchOnlyEvidenceError",
    "build_criterion_evidence",
    "collect_criterion_evidence",
    "filter_index_results",
    "guard_code_index_handler",
    "is_ignored",
    "is_ignored_dir_name",
    "keep_project_fragments",
    "keep_project_paths",
    "reject_search_only",
    "search_fragments",
    "DEFAULT_FORMAT_COMMAND",
    "DEFAULT_LINT_COMMAND",
    "DEFAULT_TYPECHECK_COMMAND",
    "DONE_STATUSES",
    "ERROR_MAX_TURNS",
    "ERROR_MAX_TURNS_REASON",
    "FILE_TOOLS",
    "FRONTEND_BUILD_COMMAND",
    "FRONTEND_PAGES_PREFIX",
    "FRONTEND_PREFIX",
    "PACK_SUFFIX",
    "SHELL_TOOLS",
    "TASK_DONE_TOOL",
    "ChangeKind",
    "CheckResult",
    "CheckSource",
    "CommandEvidence",
    "CommandKind",
    "EvidencePack",
    "EvidencePackage",
    "FileChange",
    "FileEvidence",
    "TaskDoneCall",
    "TestOutcome",
    "build_pack",
    "changed_files",
    "check_results",
    "classify_command",
    "collect_evidence",
    "collect_pack",
    "command_paths",
    "covers_paths",
    "format_changed_files",
    "hash_file",
    "load_pack",
    "misplaced_test_files",
    "parse_run_log",
    "save_pack",
    "shell_check_runner",
    "snapshot_hashes",
    "stop_reasons",
    "acceptance_tests",
    "touches_frontend",
    "VITEST_DURATION_FIELD",
    "VITEST_FULL_SUITE_COMMAND",
    "vitest_command",
]
