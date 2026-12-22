"""Tests for data/question_ids.py — QuestionStore id allocation.

Regression coverage for SRC-BUG-083: two managers escalating within the
same window used to be able to mint the same "Q-000N" because the id was
derived from a fresh read of the file (line count / max existing id) with
no lock spanning the read-increment-write. These tests exercise the
persistent-counter-under-lock replacement.

Also covers SRC-BUG-092: a fresh questions.counter starting at 0 despite
an existing questions.jsonl used to reissue ids already on disk and then
raise QuestionIdCollisionError out of the store, failing the escalation
that triggered it.






"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.agents.question_ids import QuestionStore
from src.tracing import implements_module, verifies

implements_module("REQ-031", "REQ-032", "REQ-033", "REQ-051", "REQ-052")


def _jsonl_lines(project_path: Path) -> list[dict]:
    path = project_path / "questions.jsonl"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class TestConcurrentAllocation:
    """Two managers escalating "at once" must never collide, no matter
    what's already in questions.jsonl or how many questions are open."""

    def test_two_managers_escalating_concurrently_get_distinct_ids(
        self, tmp_path: Path
    ) -> None:
        # Pad the file with a mix of open and answered rows first, so the
        # "line count" and "open question count" would disagree with the
        # true high-water mark if either were (mis)used as the source.
        seed_store = QuestionStore(tmp_path)
        for i in range(5):
            seed_store.allocate_and_append(
                {"agent": "seed", "question": f"q{i}", "status": "open"}
            )
        seed_store.update("Q-0001", status="answered", answer="done")
        seed_store.update("Q-0003", status="answered", answer="done")
        line_count_before = len(_jsonl_lines(tmp_path))
        open_count_before = sum(
            1 for r in _jsonl_lines(tmp_path) if r.get("status") == "open"
        )
        assert line_count_before == 5
        assert open_count_before == 3  # deliberately != line count

        # Two independent managers, each with their own QuestionStore
        # instance (mirrors two independent processes/managers), racing
        # to escalate at the same time.
        project_manager_store = QuestionStore(tmp_path)
        analyst_manager_store = QuestionStore(tmp_path)

        def escalate(store: QuestionStore, who: str) -> str:
            return store.allocate_and_append(
                {"agent": who, "question": "budget exceeded, please advise"}
            )["id"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(escalate, project_manager_store, "project-manager")
            f2 = pool.submit(escalate, analyst_manager_store, "analyst-manager")
            id1 = f1.result()
            id2 = f2.result()

        assert id1 != id2
        previously_issued = {f"Q-{n:04d}" for n in range(1, 6)}
        assert id1 not in previously_issued
        assert id2 not in previously_issued

    def test_many_concurrent_escalations_all_get_unique_never_reused_ids(
        self, tmp_path: Path
    ) -> None:
        n_workers = 12

        def escalate(i: int) -> str:
            store = QuestionStore(tmp_path)  # fresh instance per "manager"
            return store.allocate_and_append(
                {"agent": f"manager-{i}", "question": "advise?"}
            )["id"]

        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            ids = list(pool.map(escalate, range(n_workers)))

        assert len(ids) == len(set(ids)) == n_workers
        rows = _jsonl_lines(tmp_path)
        assert len(rows) == n_workers
        assert len({r["id"] for r in rows}) == n_workers


class TestQuestionWriteDuplicateIdGuard:
    """The append itself recovers from writing a second line for an id
    that is already on disk — independent of how that id was produced —
    instead of raising QuestionIdCollisionError out of the store
    (REQ-052, SRC-BUG-092)."""

    def test_question_write_collision_is_not_fatal_to_the_caller(
        self, tmp_path: Path
    ) -> None:
        store = QuestionStore(tmp_path)
        first = store.allocate_and_append(
            {"id": "Q-0068", "agent": "project-manager", "question": "first?"}
        )
        assert first["id"] == "Q-0068"

        second = store.allocate_and_append(
            {"id": "Q-0068", "agent": "analyst-manager", "question": "second?"}
        )
        assert second["id"] != "Q-0068"

        rows = _jsonl_lines(tmp_path)
        assert [r["id"] for r in rows].count("Q-0068") == 1
        assert [r["id"] for r in rows].count(second["id"]) == 1
        assert rows[0]["question"] == "first?"
        assert rows[1]["question"] == "second?"

    @verifies("REQ-167", note="legacy input is journaled under its canonical role.")
    def test_question_write_collision_is_journaled_as_an_incident(
        self, tmp_path: Path
    ) -> None:
        from src.journal.reader import JournalReader

        store = QuestionStore(tmp_path)
        store.allocate_and_append(
            {"id": "Q-0068", "agent": "project-manager", "question": "REQ-051 first?"}
        )
        second = store.allocate_and_append(
            {
                "id": "Q-0068",
                "agent": "analyst-manager",
                "question": "[SRC-BUG-092] second?",
            }
        )

        incidents = list(
            JournalReader(tmp_path).iter_events(kinds=["question/id-collision"])
        )
        assert len(incidents) == 1
        payload = incidents[0].payload
        assert payload["collided_id"] == "Q-0068"
        assert payload["replacement_id"] == second["id"]

        assert payload["role"] == "analysis-coordinator"
        assert "SRC-BUG-092" in payload["elements"]


class TestListingAndLookup:
    """Listing and answer_question(id) must agree on exactly one row per id."""

    def test_answered_and_open_pair_have_distinct_ids_and_no_duplicate_rows(
        self, tmp_path: Path
    ) -> None:
        store = QuestionStore(tmp_path)
        deploy_failure = store.allocate_and_append(
            {
                "agent": "project-manager",
                "question": "COM-172 deploy failed, retry or roll back?",
                "status": "open",
            }
        )
        cross_validation_block = store.allocate_and_append(
            {
                "agent": "analyst-manager",
                "question": "SRC-BUG-081 cross-validation blocked, proceed?",
                "status": "open",
            }
        )
        store.update(deploy_failure["id"], status="answered", answer="retry")

        rows = store.list_all()
        ids = [r["id"] for r in rows]

        assert deploy_failure["id"] != cross_validation_block["id"]
        assert len(ids) == len(set(ids))  # no repeated row id

        answered = store.get(deploy_failure["id"])
        open_row = store.get(cross_validation_block["id"])
        assert answered["status"] == "answered"
        assert open_row["status"] == "open"
        assert answered["id"] != open_row["id"]


def _seed_jsonl_without_counter(project_path: Path, *, up_to: int) -> None:
    """Write questions.jsonl with ids Q-0001..Q-{up_to:04d}, with no
    questions.counter file — simulates a store deployed onto an existing
    questions.jsonl that predates the counter file (SRC-BUG-092)."""
    project_path.mkdir(parents=True, exist_ok=True)
    with open(project_path / "questions.jsonl", "w", encoding="utf-8") as f:
        for n in range(1, up_to + 1):
            f.write(json.dumps({"id": f"Q-{n:04d}", "question": f"q{n}"}) + "\n")


class TestQuestionCounterInitialization:
    """questions.counter is seeded from the high-water mark already in
    questions.jsonl when the counter file doesn't exist yet (REQ-051,
    SRC-BUG-092) — no manual operator fix required, on first use or via
    the explicit `migrate` operation."""

    def test_question_counter_initializes_from_existing_questions_jsonl(
        self, tmp_path: Path
    ) -> None:
        _seed_jsonl_without_counter(tmp_path, up_to=98)
        assert not (tmp_path / "questions.counter").exists()

        store = QuestionStore(tmp_path)
        issued = store.allocate_and_append(
            {"agent": "analyst-manager", "question": "advise?"}
        )["id"]

        assert issued not in {f"Q-{n:04d}" for n in range(1, 99)}
        assert int(issued.split("-")[1]) > 98

    def test_question_counter_initializes_when_jsonl_missing_starts_from_zero(
        self, tmp_path: Path
    ) -> None:
        store = QuestionStore(tmp_path)
        issued = store.allocate_and_append(
            {"agent": "analyst-manager", "question": "advise?"}
        )["id"]
        assert issued == "Q-0001"

    def test_question_counter_migrate_seeds_counter_and_journals_it(
        self, tmp_path: Path
    ) -> None:
        from src.journal.reader import JournalReader

        _seed_jsonl_without_counter(tmp_path, up_to=98)
        store = QuestionStore(tmp_path)

        result = store.migrate()
        assert result == {
            "old_value": 0,
            "new_value": 98,
            "questions_considered": 98,
        }
        assert (tmp_path / "questions.counter").read_text().strip() == "98"

        events = list(
            JournalReader(tmp_path).iter_events(kinds=["question-counter/migrate"])
        )
        assert len(events) == 1
        # The journal adds the writer envelope (copy, project, writer_id).
        assert {k: events[0].payload[k] for k in result} == result

        issued = store.allocate_and_append(
            {"agent": "analyst-manager", "question": "advise?"}
        )["id"]
        assert issued == "Q-0099"

    def test_question_counter_migrate_on_existing_counter_is_a_no_op(
        self, tmp_path: Path
    ) -> None:
        store = QuestionStore(tmp_path)
        store.allocate_and_append({"agent": "seed", "question": "q"})  # Q-0001

        result = store.migrate()
        assert result["old_value"] == result["new_value"] == 1
