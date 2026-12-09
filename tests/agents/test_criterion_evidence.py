"""The criterion's evidence: the shared ignore list (COM-267), its order (COM-268)."""

from __future__ import annotations

import pytest

from src.agents.evidence.criterion_pack import (
    COLLECTION_ORDER,
    EvidenceSource,
    SearchOnlyEvidenceError,
    build_criterion_evidence,
    collect_criterion_evidence,
    read_text_evidence,
    reject_search_only,
)
from src.agents.evidence.ignored_paths import (
    IGNORED_DIRECTORIES,
    filter_index_results,
    guard_code_index_handler,
    is_ignored,
    keep_project_paths,
)

# The directories SRC-BUG-090 named, with a file each that a ranking loves.
VENDORED = (
    ".vscode-test/vscode-darwin/Contents/workbench.desktop.main.js",
    "node_modules/mermaid/dist/mermaid.min.js",
    "packages/frontend/dist/bundle.js",
    "out/extension.js",
    "packages/frontend/.next/static/chunks/main.js",
)

PROJECT = (
    "src/agents/evidence/criterion_close.py",
    "src/agents/evidence/criterion_pack.py",
)


class TestSharedIgnoreList:
    """COM-267: one list, declared once, applied by index and pack alike."""

    def test_shared_ignore_list_names_every_required_directory(self) -> None:
        for wanted in (
            ".vscode-test",
            "node_modules",
            "dist",
            "out",
            "packages/frontend/.next",
        ):
            assert wanted in IGNORED_DIRECTORIES

    @pytest.mark.parametrize("path", VENDORED)
    def test_shared_ignore_list_matches_the_vendored_paths(self, path: str) -> None:
        assert is_ignored(path) is True

    @pytest.mark.parametrize(
        "path",
        [
            *PROJECT,
            "src/distribution/plan.py",  # "dist" only as part of a name
            "src/outbox/queue.py",  # "out" only as part of a name
        ],
    )
    def test_shared_ignore_list_keeps_project_paths(self, path: str) -> None:
        assert is_ignored(path) is False
        assert keep_project_paths([path]) == (path,)

    def test_shared_ignore_list_is_what_the_code_index_answers_through(self) -> None:
        """The index side: the same list, applied to a ranked answer."""
        hits = [
            {"path": VENDORED[0], "score": 9.9},
            {"path": PROJECT[0], "score": 0.1},
        ]

        filtered = filter_index_results({"results": hits})

        assert [hit["path"] for hit in filtered["results"]] == [PROJECT[0]]

    def test_shared_ignore_list_applies_through_the_index_handler_guard(self) -> None:
        def plugin_search(query: str) -> list[dict[str, object]]:
            assert query == "criterion"
            return [{"path": path, "score": 1.0} for path in (*VENDORED, *PROJECT)]

        guarded = guard_code_index_handler(plugin_search)

        assert [hit["path"] for hit in guarded("criterion")] == list(PROJECT)


class TestEvidencePackVendoredExcluded:
    """COM-267: no vendored fragment in the pack, at any ranking."""

    def test_evidence_pack_vendored_excluded_from_every_source(self) -> None:
        pack = build_criterion_evidence(
            element_id="COM-267",
            criterion_id="AC-1",
            plan_task_paths=[VENDORED[0], PROJECT[0]],
            run_changed_paths=[VENDORED[1]],
            run_log_paths=[VENDORED[2]],
            search_hits=[{"path": VENDORED[4], "score": 99.0}, {"path": PROJECT[1]}],
        )

        assert pack.paths == (PROJECT[0], PROJECT[1])
        assert pack.incomplete is False

    def test_evidence_pack_vendored_excluded_even_when_ranked_first(self) -> None:
        pack = build_criterion_evidence(
            search_hits=[{"path": path, "score": 100.0} for path in VENDORED]
            + [{"path": PROJECT[0], "score": 0.0}],
        )

        assert pack.paths == (PROJECT[0],)

    def test_evidence_pack_vendored_excluded_leaves_an_incomplete_pack(self) -> None:
        """Nothing project-owned left: marked incomplete, never topped up."""
        pack = build_criterion_evidence(
            element_id="COM-267",
            criterion_id="AC-2",
            plan_task_paths=[VENDORED[1]],
            search_hits=[{"path": path} for path in VENDORED],
        )

        assert pack.fragments == ()
        assert pack.incomplete is True
        assert pack.incomplete_reason


class TestEvidenceOrderPlanPathsFirst:
    """COM-268: plan paths, changed files, run logs, then search."""

    def test_evidence_order_plan_paths_first(self) -> None:
        pack = build_criterion_evidence(
            element_id="COM-268",
            criterion_id="AC-2",
            plan_task_paths=["src/plan_task.py"],
            run_changed_paths=["src/edited.py"],
            run_log_paths=["logs/llm-runs/coder/run-1.jsonl"],
            search_hits=[{"path": "src/found_by_search.py", "score": 42.0}],
        )

        assert pack.paths == (
            "src/plan_task.py",
            "src/edited.py",
            "logs/llm-runs/coder/run-1.jsonl",
            "src/found_by_search.py",
        )
        assert pack.sources == (
            EvidenceSource.PLAN_TASK_PATH,
            EvidenceSource.RUN_CHANGED_FILE,
            EvidenceSource.RUN_LOG,
            EvidenceSource.SEARCH,
        )

    def test_evidence_order_plan_paths_first_is_the_declared_order(self) -> None:
        assert COLLECTION_ORDER[:2] == (
            EvidenceSource.VERIFICATION_PLAN,
            EvidenceSource.PLAN_TASK_PATH,
        )
        assert COLLECTION_ORDER[-1] is EvidenceSource.SEARCH

    def test_evidence_order_plan_paths_first_keeps_the_stronger_source(self) -> None:
        pack = build_criterion_evidence(
            plan_task_paths=["src/shared.py"],
            search_hits=[{"path": "src/shared.py", "score": 100.0}],
        )

        assert pack.paths == ("src/shared.py",)
        assert pack.sources == (EvidenceSource.PLAN_TASK_PATH,)


class TestEvidenceSearchIsSupplement:
    """COM-268: search hits are an addition, never the whole pack."""

    def test_evidence_search_is_supplement_never_the_only_source(self) -> None:
        search_only = build_criterion_evidence(
            element_id="COM-079",
            criterion_id="AC-1",
            search_hits=[{"path": "src/main.py"}],
        )

        with pytest.raises(SearchOnlyEvidenceError):
            reject_search_only(
                search_only,
                plan_task_paths=["src/plan_task.py"],
                run_changed_paths=["src/edited.py"],
            )

    def test_evidence_search_is_supplement_build_is_repeated(self) -> None:
        packs = [
            build_criterion_evidence(search_hits=[{"path": "src/main.py"}]),
            build_criterion_evidence(
                plan_task_paths=["src/plan_task.py"],
                search_hits=[{"path": "src/main.py"}],
            ),
        ]
        attempts: list[int] = []

        def collect():
            attempts.append(1)
            return packs[len(attempts) - 1]

        pack = collect_criterion_evidence(collect, plan_task_paths=["src/plan_task.py"])

        assert len(attempts) == 2
        assert pack.sources[0] is EvidenceSource.PLAN_TASK_PATH

    def test_evidence_search_is_supplement_and_a_search_only_pack_is_refused(
        self,
    ) -> None:
        def collect():
            return build_criterion_evidence(search_hits=[{"path": "src/main.py"}])

        with pytest.raises(SearchOnlyEvidenceError):
            collect_criterion_evidence(collect, run_changed_paths=["src/edited.py"])

    def test_evidence_search_is_supplement_when_nothing_else_was_known(self) -> None:
        """No plan paths and no changed files: search alone is allowed."""
        pack = collect_criterion_evidence(
            lambda: build_criterion_evidence(search_hits=[{"path": "src/main.py"}])
        )

        assert pack.paths == ("src/main.py",)


class TestEvidenceTextOnly:
    """COM-657: a binary among the changed files never crashes evidence collection."""

    def test_binary_changed_file_is_not_collected(self) -> None:
        pack = build_criterion_evidence(run_changed_paths=["bin/tool.o", "src/main.py"])

        assert pack.paths == ("src/main.py",)

    def test_undecodable_text_file_is_skipped_and_recorded(self, tmp_path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "bad.py").write_bytes(b"\xcf\xfa\xed\xfe\x00\xff")
        (tmp_path / "src" / "good.py").write_text("x = 1\n", encoding="utf-8")
        pack = build_criterion_evidence(run_changed_paths=["src/bad.py", "src/good.py"])

        read = read_text_evidence(tmp_path, pack)

        assert read.paths == ("src/good.py",)
        assert read.skipped == ("src/bad.py",)
