"""Tests for async agent questions (QuestionList)."""

import copy
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from src.agents.questions import QuestionList
from src.tracing import verifies


class TestQuestionList:
    """QuestionList: list of questions in questions.jsonl."""

    def test_ask_creates_question(self):
        """ask() creates a question and writes to file."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                agent="Agent 1",
                question="Which color?",
                options=["red", "blue"],
                audience="team",
            )
            assert q.id == "Q-0001"
            assert q.status == "open"
            assert q.agent == "Agent 1"
            assert q.options == ["red", "blue"]

            # Verify it was written to the file
            jsonl_path = Path(tmp) / "questions.jsonl"
            assert jsonl_path.exists()
            with open(jsonl_path) as f:
                data = json.loads(f.readline())
            assert data["id"] == "Q-0001"

    def test_list_open_returns_only_open(self):
        """list_open() returns only open questions."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask("Agent 1", "Question 1", options=["ok"], audience="team")
            ql.ask("Agent 2", "Question 2", options=["ok"], audience="team")
            ql.answer("Q-0001", "Answer 1")

            open_qs = ql.list_open()
            assert len(open_qs) == 1
            assert open_qs[0].id == "Q-0002"

    def test_answer_updates_status(self):
        """answer() changes status to answered and records the answer."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask("Agent 1", "Question", options=["ok"], audience="team")
            q = ql.answer("Q-0001", "My answer")

            assert q is not None
            assert q.status == "answered"
            assert q.answer == "My answer"

            # Verify in the file
            all_qs = ql._all()
            assert all_qs[0].status == "answered"

    def test_answer_not_found(self):
        """answer() for nonexistent ID returns None."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.answer("Q-9999", "answer")
            assert q is None

    def test_answer_already_answered(self):
        """answer() for already-answered question returns None."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask("Agent 1", "Question", options=["ok"], audience="team")
            ql.answer("Q-0001", "First answer")
            q = ql.answer("Q-0001", "Second answer")
            assert q is None

    def test_multiple_questions_increment_ids(self):
        """Question IDs increment."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q1 = ql.ask("A", "Q1", options=["ok"], audience="team")
            q2 = ql.ask("B", "Q2", options=["ok"], audience="team")
            q3 = ql.ask("C", "Q3", options=["ok"], audience="team")
            assert q1.id == "Q-0001"
            assert q2.id == "Q-0002"
            assert q3.id == "Q-0003"

    def test_empty_list_when_no_file(self):
        """list_open() on empty directory returns empty list."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            assert ql.list_open() == []


class TestDefaultStaleReason:
    """default_stale_reason(): what REQ-030 auto-closes without a human."""

    def test_technical_category_alone_is_not_stale(self):
        """REQ-030: category is never a basis for closure (SRC-BUG-173)."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a", question="anything", category="technical", audience="team"
        )
        assert default_stale_reason(q) is None

    def test_sweep_keeps_question_naming_element_id_that_exists(self):
        """REQ-030 AC-2: subject still alive -> stays open, however many times
        the queue is swept, even though the text names an element id."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="Uncertain about SRC-BUG-068 wording",
            source="SRC-BUG-068",
            context={"element_ids": ["SRC-BUG-068"]},
            audience="team",
        )
        assert default_stale_reason(q, element_exists=lambda eid: True) is None

    def test_sweep_keeps_question_naming_plan_id(self):
        """REQ-030 AC-3: PLAN-COM-569-… / COM-569::T1 are not named elements."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="PLAN-COM-569-a7307018 stuck; COM-569::T1 failed",
            source="PLAN-COM-569-a7307018",
            audience="team",
        )
        assert (
            default_stale_reason(
                q,
                element_exists=lambda eid: False,
            )
            is None
        )

    def test_sweep_keeps_question_while_named_element_blocked(self):
        """REQ-071 AC-1: blocked named element -> never auto-closed."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="Hold on COM-537?",
            context={"element_ids": ["COM-537"]},
            audience="team",
        )
        assert (
            default_stale_reason(
                q,
                element_exists=lambda eid: False,
                blocked_elements={"COM-537"},
            )
            is None
        )

    def test_sweep_closes_question_about_deleted_element(self):
        """REQ-030 AC-2: named subject gone -> closed as obsolete."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="What about SRC-BUG-999?",
            context={"element_ids": ["SRC-BUG-999"]},
            audience="team",
        )
        assert default_stale_reason(q, element_exists=lambda eid: False) is not None

    def test_past_remedy_failure_is_stale(self):
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="remedy failed: Failed to change directory",
            category="product",
            audience="team",
        )
        assert default_stale_reason(q) is not None

    def test_live_product_question_is_not_stale(self):
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            agent="a",
            question="should signup allow guests?",
            category="product",
            audience="team",
        )
        assert default_stale_reason(q) is None

    def test_sweep_obsolete_closes_stale_and_keeps_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            from src.agents.questions import default_stale_reason

            ql = QuestionList(Path(tmp))
            stale = ql.ask(
                "a",
                "remedy failed: Failed to change directory",
                options=["ok"],
                audience="team",
            )
            live = ql.ask(
                "a", "should signup allow guests?", options=["ok"], audience="team"
            )

            closed = ql.sweep_obsolete(default_stale_reason)

            assert [q.id for q in closed] == [stale.id]
            assert ql.get(stale.id).status == "obsolete"
            assert ql.get(live.id).status == "open"

    def test_ask_deduplicates_same_category_source_normalized_text(self):
        """REQ-030: a duplicate is refreshed, not appended."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            first = ql.ask(
                "a",
                "Should signup allow guests?",
                source="REQ-001",
                options=["ok"],
                audience="team",
            )
            again = ql.ask(
                "a",
                "  should SIGNUP   allow guests? ",
                source="REQ-001",
                options=["ok"],
                audience="team",
            )
            other = ql.ask(
                "a",
                "Should signup allow guests?",
                source="REQ-002",
                options=["ok"],
                audience="team",
            )

            assert again.id == first.id
            assert other.id != first.id
            assert len(ql.list_open()) == 2

    def test_sweep_closes_question_about_deleted_element_with_reason(self):
        """REQ-030 AC-2: queue-level sweep closes it as obsolete with a reason."""
        from src.agents.questions import default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "What about SRC-BUG-999?",
                context={"element_ids": ["SRC-BUG-999"]},
                options=["ok"],
                audience="team",
            )

            closed = ql.sweep_obsolete(
                lambda question: default_stale_reason(
                    question,
                    element_exists=lambda eid: False,
                )
            )

            assert [c.id for c in closed] == [q.id]
            stored = ql.get(q.id)
            assert stored.status == "obsolete"
            assert stored.answer

    def test_sweep_keeps_question_naming_plan_id_and_existing_element(self):
        """REQ-030 AC-3: PLAN-COM-569-a7307018 + a live element stays open."""
        from src.agents.questions import default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "Plan PLAN-COM-569-a7307018 stuck on COM-537",
                context={"element_ids": ["COM-537"]},
                options=["ok"],
                audience="team",
            )

            for _ in range(2):
                closed = ql.sweep_obsolete(
                    lambda question: default_stale_reason(
                        question,
                        element_exists=lambda eid: eid == "COM-537",
                    )
                )
                assert closed == []
            assert ql.get(q.id).status == "open"

    def test_sweep_keeps_question_while_named_element_blocked_in_queue(self):
        """REQ-071 AC-1: blocked element under this escalation -> stays open."""
        from src.agents.questions import default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "Hold on COM-537?",
                context={"element_ids": ["COM-537"]},
                options=["ok"],
                audience="team",
            )

            closed = ql.sweep_obsolete(
                lambda question: default_stale_reason(
                    question,
                    element_exists=lambda eid: False,
                    blocked_elements={"COM-537"},
                )
            )

            assert closed == []
            assert ql.get(q.id).status == "open"

    def test_stale_when_element_confirmed_or_has_live_plan(self):
        """REQ-030: context element_ids confirmed / live plan -> obsolete."""
        from src.agents.questions import Question, default_stale_reason

        q = Question(
            id="q1",
            source="a",
            question="Plan stuck?",
            context={"element_ids": ["COM-1"], "kind": "stuck_plan"},
            audience="team",
        )
        assert default_stale_reason(q, element_confirmed=lambda e: True)
        assert default_stale_reason(q, has_live_plan=lambda e: True)
        # a live plan says nothing about a question not about the plan
        other = Question(
            id="q3",
            source="a",
            question="Which flow?",
            context={"element_ids": ["COM-1"]},
            audience="team",
        )
        assert default_stale_reason(other, has_live_plan=lambda e: True) is None
        assert (
            default_stale_reason(
                q, element_confirmed=lambda e: False, has_live_plan=lambda e: False
            )
            is None
        )
        # ids in the text alone are never consulted
        text_only = Question(
            id="q2", source="a", question="COM-1 stuck", audience="team"
        )
        assert (
            default_stale_reason(
                text_only,
                element_confirmed=lambda e: True,
                has_live_plan=lambda e: True,
            )
            is None
        )

    def test_sweep_closes_question_when_element_has_live_plan(self):
        """REQ-030 AC-5: a missing-plan question closes once the element
        has a live plan; it stays open while it has none."""
        from src.agents.questions import default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "No plan for COM-537?",
                context={"element_ids": ["COM-537"], "kind": "missing_plan"},
                options=["ok"],
                audience="team",
            )
            live: set[str] = set()

            def sweep():
                return ql.sweep_obsolete(
                    lambda question: default_stale_reason(
                        question,
                        element_exists=lambda eid: True,
                        has_live_plan=lambda eid: eid in live,
                    )
                )

            assert sweep() == []
            live.add("COM-537")
            assert [c.id for c in sweep()] == [q.id]
            stored = ql.get(q.id)
            assert stored.status == "obsolete"
            assert stored.answer

    def test_sweep_closes_question_when_duplicate_file_gone(self):
        """REQ-030 AC-5: a duplicate-file question closes once the element
        is no longer backed by two files; it stays open while it is."""
        from src.agents.questions import DUPLICATE_FILE_KIND, default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "COM-537 has two files",
                context={"element_ids": ["COM-537"], "kind": DUPLICATE_FILE_KIND},
                options=["ok"],
                audience="team",
            )
            duplicated = {"COM-537"}

            def sweep():
                return ql.sweep_obsolete(
                    lambda question: default_stale_reason(
                        question,
                        element_exists=lambda eid: True,
                        has_duplicate_file=lambda eid: eid in duplicated,
                    )
                )

            assert sweep() == []
            duplicated.clear()
            assert [c.id for c in sweep()] == [q.id]
            stored = ql.get(q.id)
            assert stored.status == "obsolete"
            assert stored.answer

    def test_sweep_leaves_open_question_with_no_element_id(self):
        """REQ-030 AC-2: with no id named at all, staleness is never inferred
        from anything else -- the question stays open."""
        from src.agents.questions import default_stale_reason

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "Should the button be blue or green?",
                options=["ok"],
                audience="team",
            )

            closed = ql.sweep_obsolete(
                lambda question: default_stale_reason(
                    question, element_exists=lambda eid: False
                )
            )

            assert closed == []
            assert ql.get(q.id).status == "open"


class TestQuery:
    """QuestionList.query(): the single non-mutating retrieval path (REQ-060)."""

    def test_query_no_filters_returns_every_question_regardless_of_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask("a", "Q1", options=["ok"], audience="team")
            ql.ask("a", "Q2", options=["ok"], audience="team")
            ql.answer("Q-0001", "answered")

            results = ql.query()

            assert {q.id for q in results} == {"Q-0001", "Q-0002"}

    def test_query_filters_by_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask("a", "Q1", options=["ok"], audience="team")
            ql.ask("a", "Q2", options=["ok"], audience="team")
            ql.answer("Q-0001", "answered")

            results = ql.query(status="answered")

            assert [q.id for q in results] == ["Q-0001"]

    def test_query_filters_by_category_source_and_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ql.ask(
                "analyst",
                "gate timeout: provider environment degraded",
                source="SRC-BUG-060",
                options=["ok"],
                audience="team",
            )
            ql.ask(
                "project-manager",
                "Should the button be blue or green?",
                source="WID-1",
                options=["ok"],
                audience="team",
            )

            technical = ql.query(category="technical")
            assert [q.id for q in technical] == ["Q-0001"]

            by_source = ql.query(source="WID-1")
            assert [q.id for q in by_source] == ["Q-0002"]

            by_agent = ql.query(agent="analyst")
            assert [q.id for q in by_agent] == ["Q-0001"]

    def test_query_never_mutates_the_queue(self):
        """REQ-060: reading is never folded with queue hygiene -- a stale
        question stays open until something explicitly sweeps it."""
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            q = ql.ask(
                "a",
                "remedy failed: Failed to change directory",
                options=["ok"],
                audience="team",
            )

            ql.query()
            ql.query(status="open")

            assert ql.get(q.id).status == "open"


@verifies("REQ-059")
class TestListQuestionsDoesNotMutate:
    """REQ-059: reading the queue (list_questions_tool, list_open, query)
    never closes/reclassifies a question, however many times it is read.


    """

    def test_list_questions_does_not_mutate(self):
        """Two consecutive reads of the queue -- via the same tool a UI
        inbox or operator would call -- leave every question's status
        untouched, even one an id/hint would make a hygiene sweep close."""
        import asyncio

        from src.agents.tools_questions import list_questions_tool

        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            stale_looking = ql.ask(
                "analyst",
                "Uncertain about SRC-BUG-068 wording",
                source="SRC-BUG-068",
                context={"element_ids": ["SRC-BUG-068"]},
                options=["ok"],
                audience="team",
            )
            live = ql.ask(
                "a", "should signup allow guests?", options=["ok"], audience="team"
            )

            first = asyncio.run(list_questions_tool(tmp, status="all"))
            second = asyncio.run(list_questions_tool(tmp, status="all"))

            assert first == second
            assert ql.get(stale_looking.id).status == "open"
            assert ql.get(live.id).status == "open"


@verifies("MOD-002")
def test_ask_refuses_empty_options_and_stores_nothing(tmp_path):
    """"""
    import pytest

    from src.agents.questions import QuestionList, QuestionWithoutOptionsError

    ql = QuestionList(tmp_path)
    for opts in (None, []):
        with pytest.raises(QuestionWithoutOptionsError):
            ql.ask("a", "Q?", opts, audience="team")
    assert ql.list_open() == []


@verifies("COM-1139")
def test_ask_question_tool_without_options_returns_refusal(tmp_path):
    """"""
    import asyncio

    from src.agents.questions import QuestionList
    from src.agents.tools_questions import ask_question_tool

    for opts in (None, []):
        result = asyncio.run(ask_question_tool(str(tmp_path), "a", "Q?", opts))
        assert result["status"] == "error"
        assert "options are required" in result["message"]
        assert "question_id" not in result
    assert QuestionList(tmp_path).query() == []


@verifies("COM-1139", note="no call site of ``ask`` in src and an")
def test_every_ask_call_site_passes_options(tmp_path):
    """
    installed plugin's src can pass no options: each hands over a list that is
    non-empty by construction, or forwards its own function's ``options``
    parameter, and then the call sites of that function are held to the rule."""
    import ast
    from pathlib import Path

    import pytest

    from src.agents.questions import QuestionList, QuestionWithoutOptionsError

    root = Path(__file__).resolve().parents[2]
    trees = {
        f.relative_to(root).as_posix(): ast.parse(f.read_text(encoding="utf-8"))
        for base in (root / "src", *sorted(root.glob("plugins/*/src")))
        if base.is_dir()
        for f in sorted(base.rglob("*.py"))
    }
    functions = ast.FunctionDef | ast.AsyncFunctionDef
    constants: dict[str, list[ast.expr]] = {}
    returns: dict[str, list[ast.expr | None]] = {}
    for tree in trees.values():
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign | ast.AnnAssign) and stmt.value is not None:
                for target in getattr(stmt, "targets", None) or [stmt.target]:
                    if isinstance(target, ast.Name):
                        constants.setdefault(target.id, []).append(stmt.value)
            elif isinstance(stmt, functions):
                returns.setdefault(stmt.name, []).extend(
                    n.value for n in ast.walk(stmt) if isinstance(n, ast.Return)
                )

    def assigns(node: ast.AST, name: str) -> bool:
        return isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        )

    def non_empty(expr: ast.expr, func: ast.AST | None) -> bool:
        if isinstance(expr, ast.List | ast.Tuple):
            return any(not isinstance(e, ast.Starred) for e in expr.elts)
        if isinstance(expr, ast.BoolOp) and isinstance(expr.op, ast.Or):
            return non_empty(expr.values[-1], func)
        if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name):
            if expr.func.id in ("list", "tuple") and len(expr.args) == 1:
                return non_empty(expr.args[0], func)
            results = returns.get(expr.func.id, [])
            return bool(results) and all(
                r is not None and non_empty(r, None) for r in results
            )
        if isinstance(expr, ast.Name):
            local = (
                [n.value for n in ast.walk(func) if assigns(n, expr.id)] if func else []
            )
            if local:
                return all(non_empty(v, func) for v in local)
            values = constants.get(expr.id, [])
            return bool(values) and all(non_empty(v, None) for v in values)
        return False

    def forwards(expr: ast.expr, func: ast.AST | None) -> bool:
        """``expr`` is the enclosing function's own parameter, handed on as it came."""
        if not (isinstance(expr, ast.Name) and isinstance(func, functions)):
            return False
        args = func.args
        params = {a.arg for a in args.posonlyargs + args.args + args.kwonlyargs}
        return expr.id in params and not any(assigns(s, expr.id) for s in func.body)

    offenders: list[str] = []
    sites = 0
    seen: set[str] = set()
    pending: list[tuple[str, str, int | None]] = [("ask", "options", 2)]
    while pending:
        callee, keyword, index = pending.pop()
        if callee in seen:
            continue
        seen.add(callee)
        for path, tree in trees.items():
            owner: dict[int, ast.AST] = {}
            for func in ast.walk(tree):  # breadth-first: the innermost function wins
                if isinstance(func, functions):
                    owner.update((id(n), func) for n in ast.walk(func))
            awaited = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Await)}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                if isinstance(node.func, ast.Attribute):
                    name = node.func.attr
                else:
                    name = getattr(node.func, "id", None)
                if name != callee:
                    continue
                if callee == "ask" and (
                    # the agents' own async ``ask(task)`` and injected ``ask``
                    # callbacks are not the question list
                    id(node) in awaited or not isinstance(node.func, ast.Attribute)
                ):
                    continue
                sites += callee == "ask"
                func = owner.get(id(node))
                expr = next((k.value for k in node.keywords if k.arg == keyword), None)
                if expr is None and index is not None and len(node.args) > index:
                    expr = node.args[index]
                where = f"{path}:{node.lineno}"
                if expr is None:
                    offenders.append(f"{where}: {callee} is called without {keyword}")
                elif forwards(expr, func):
                    # the ask_question tool gives the refusal back to its agent
                    if func.name != "ask_question_tool":
                        positional = [
                            a.arg
                            for a in func.args.posonlyargs + func.args.args
                            if a.arg not in ("self", "cls")
                        ]
                        pending.append(
                            (
                                func.name,
                                expr.id,
                                positional.index(expr.id)
                                if expr.id in positional
                                else None,
                            )
                        )
                elif not non_empty(expr, func):
                    offenders.append(f"{where}: {ast.unparse(expr)} can be empty")
    assert offenders == []
    assert sites >= 6

    with pytest.raises(QuestionWithoutOptionsError):
        QuestionList(tmp_path).ask("a", "Q?", options=[], audience="team")


def _seed_closed_questions(path: Path, count: int) -> None:
    """Write ``count`` answered questions about distinct elements."""
    rows = [
        {
            "id": f"Q-{i:04d}",
            "agent": "A",
            "question": f"q{i}",
            "status": "answered",
            "answer": "ok",
            "audience": "team",
            "context": {"element_ids": [f"REQ-{i}"]},
        }
        for i in range(1, count + 1)
    ]
    (path / "questions.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


@verifies("COM-1551")
class TestHasOpenQuestionIndex:
    """"""

    def test_has_open_question_index_is_fast_and_builds_no_model(self, monkeypatch):
        """COM-885.has_open_question: < 0.1 ms per call over 3000 records."""
        import time

        from src.agents import questions as qmod

        with tempfile.TemporaryDirectory() as tmp:
            _seed_closed_questions(Path(tmp), 3000)
            ql = QuestionList(Path(tmp))
            assert ql.has_open_question("REQ-1") is False  # builds the index

            built = []
            orig = qmod.Question.__init__

            def counting(self, *a, **kw):
                built.append(1)
                orig(self, *a, **kw)

            monkeypatch.setattr(qmod.Question, "__init__", counting)
            n = 2000
            start = time.perf_counter()
            for i in range(n):
                ql.has_open_question(f"REQ-{i % 3000}")
            per_call = (time.perf_counter() - start) / n
            assert built == []
            assert per_call < 0.0001

    def test_has_open_question_index_follows_file_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            assert ql.has_open_question("REQ-9") is False
            ql.ask(
                "A",
                "q",
                options=["ok"],
                audience="team",
                context={"element_ids": ["REQ-9"]},
            )
            assert ql.has_open_question("REQ-9") is True

    def test_open_question_no_models_when_none_open(self, monkeypatch):
        """No Question model and no list_all per check with 0 open of 3000."""
        from src.agents import questions as qmod

        with tempfile.TemporaryDirectory() as tmp:
            _seed_closed_questions(Path(tmp), 3000)
            ql = QuestionList(Path(tmp))
            built = []
            orig = qmod.Question.__init__

            def counting(self, *a, **kw):
                built.append(1)
                orig(self, *a, **kw)

            def no_list_all(*a, **kw):
                raise AssertionError("list_all must not be called per check")

            monkeypatch.setattr(qmod.Question, "__init__", counting)
            monkeypatch.setattr(ql._store, "list_all", no_list_all)
            for i in range(1, 50):
                assert ql.has_open_question(f"REQ-{i}") is False
            assert built == []


class TestOperatorOnDuty:
    def _ql(self, tmp, text="criterion_selects_nothing on T-1", category="technical"):
        ql = QuestionList(Path(tmp))
        ql.ask(
            "pm", text, options=["retry", "dismiss"], audience="team", category=category
        )
        return ql

    def test_classify_escalation(self):
        from src.agents.operator_on_duty import classify_escalation, evidence_ok
        from src.agents.questions import Question

        for text, cls in [
            ("ECONNREFUSED", "3a"),
            ("criterion_selects_nothing", "3b"),
            ("cross-validation refused", "3c"),
            ("out of attempts", "3d"),
            ("stale branch", "3e"),
        ]:
            assert classify_escalation(Question(question=text)) == cls
        assert not evidence_ok("3b", [])
        assert evidence_ok("3a", [])

    def test_guard_auto_answer(self):
        from src.agents.operator_on_duty import (
            guard_auto_answer,
            propose_escalation_answer,
        )
        from src.agents.questions import Question

        assert (
            guard_auto_answer(Question(category="product"), confidence=1) == "product"
        )
        assert (
            guard_auto_answer(
                Question(question="x", category="technical"), confidence=0.1
            )
            == "low-confidence"
        )
        assert (
            guard_auto_answer(
                Question(question="x", category="technical"),
                confidence=1,
                spent_day_usd=10,
            )
            == "budget"
        )
        assert (
            guard_auto_answer(
                Question(question="x", category="technical"),
                confidence=1,
                prior_auto_answers=1,
            )
            == "second-in-chain"
        )
        with tempfile.TemporaryDirectory() as tmp:
            ql = self._ql(tmp)
            assert (
                propose_escalation_answer(ql, "Q-0001", confidence=1, evidence=[])
                is None
            )
            ev = [{"command": "pytest", "exit_code": 0}]
            p = propose_escalation_answer(ql, "Q-0001", confidence=1, evidence=ev)
            assert p["class"] == "3b"
            q = ql.list_open()[0]
            assert q.options == ["retry", "dismiss"] and q.context["proposal"]
            assert (
                propose_escalation_answer(ql, "Q-0001", confidence=1, evidence=ev)
                is None
            )

    def test_class_standing_answer_costs_no_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            (Path(tmp) / "standing_decisions.jsonl").write_text(
                json.dumps({"rule": "class:3a", "source": "*", "answer": "retry"})
                + "\n"
            )
            assert ql._standing_answer("class:3a", "any") == "retry"


class TestGuardAutoAnswer:
    """COM-1570.guard_auto_answer"""

    def test_guard_auto_answer_escalates_untouched(self, tmp_path):
        from src.agents.operator_on_duty import (
            evidence_ok,
            guard_auto_answer,
            propose_escalation_answer,
        )

        ql = QuestionList(tmp_path)
        product = ql.ask(
            "a", "Which logo?", options=["x"], audience="team", category="product"
        )
        assert guard_auto_answer(product, confidence=0.9) == "product"
        # ask() never stores a technical owner question (COM-1862); build the row directly.
        owner = copy.copy(product)
        owner.audience, owner.category = "owner", "technical"
        assert guard_auto_answer(owner, confidence=0.9) == "owner"
        tech = ql.ask(
            "a",
            "[team:delivery] stale item",
            options=["retry"],
            audience="team",
            category="technical",
        )
        assert guard_auto_answer(tech, confidence=0.9) is None
        assert (
            guard_auto_answer(tech, confidence=0.9, prior_auto_answers=1)
            == "second-in-chain"
        )
        assert guard_auto_answer(tech, confidence=0.9, spent_day_usd=10.0) == "budget"
        assert (
            guard_auto_answer(tech, confidence=0.9, spent_question_usd=0.5) == "budget"
        )
        assert not evidence_ok("3b", [])
        assert (
            propose_escalation_answer(ql, owner.id, confidence=0.9, evidence=[{"a": 1}])
            is None
        )
        assert [q.options for q in ql.list_open() if q.id == owner.id][0] == ["x"]

    def test_class_standing_answer_costs_no_model_call(self, tmp_path):
        ql = QuestionList(tmp_path)
        (tmp_path / "standing_decisions.jsonl").write_text(
            json.dumps({"rule": "r1", "source": "*", "answer": "retry"}) + "\n"
        )
        assert ql._standing_answer("r1", "any-source") == "retry"


@verifies(
    "COM-1829",
    note="a duty report is journalled for the Ops feed, never stored as a question.",
)
def test_duty_report_not_question(tmp_path, monkeypatch):
    """"""
    from src.agents.duty_service import run_resident_duty_pass
    from src.journal.reader import JournalReader

    class Delivery:
        def duty_snapshot(self, project):
            return {
                "queues": {"coding": {"in_work": 1, "waiting": 0}},
                "rows": [],
                "findings": [],
                "remedies": [],
            }

    (tmp_path / "project.yaml").write_text("key: duty-test\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    monkeypatch.setattr("src.agents.duty_service.get_extension", lambda _: Delivery())
    run_resident_duty_pass(tmp_path, now=1_800_000_000.0)
    assert QuestionList(tmp_path).list_open() == []
    assert list(JournalReader(tmp_path).iter_events(kinds=["duty/report"]))


@verifies(
    "COM-1829",
    note="a delivered-plan notice is journalled, never stored as a question.",
)
def test_delivered_plan_notice_not_question(tmp_path, monkeypatch):
    """"""
    from src.journal.reader import JournalReader

    (tmp_path / "project.yaml").write_text("key: notice-test\n")
    monkeypatch.setattr("src.tracing._process_project", tmp_path)
    ql = QuestionList(tmp_path)
    notice = ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-684] no re-analysis needed: source SRC-684 has delivered plan PLAN-SRC-684",
        options=["ok"],
        source="SRC-684",
        context={"element_ids": ["SRC-684"], "kind": "analysis_escalation"},
        audience="team",
    )
    assert notice.status != "open"
    assert ql.list_open() == []
    assert notice.id == ""  # never persisted
    events = list(JournalReader(tmp_path).iter_events(kinds=["question/notice-logged"]))
    assert events and events[0].payload["source"] == "SRC-684"


def test_team_escalation_audience(tmp_path):
    """COM-1862: a team question keeps audience team; past the window it becomes an incident."""
    from datetime import UTC, datetime, timedelta

    from src.agents.questions import TEAM_ESCALATION_WINDOW

    ql = QuestionList(tmp_path)
    q = ql.ask("a", "[team:delivery] stale item", options=["retry"], audience="team")
    asked = datetime.fromisoformat(q.timestamp)
    if asked.tzinfo is None:
        asked = asked.replace(tzinfo=UTC)
    assert ql.escalate_unanswered_team(asked + timedelta(hours=3, minutes=59)) == []
    assert ql.escalate_unanswered_team(asked + TEAM_ESCALATION_WINDOW) == [q.id]
    assert [r.audience for r in ql.list_open()] == ["team"]
    owner = ql.ask("a", "which logo?", options=["x"], audience="owner")
    assert owner.id not in ql.escalate_unanswered_team(asked + timedelta(days=1))


@verifies(
    "COM-1829",
    note="one open question per source and kind; the second replaces the first.",
)
def test_second_question_replaces_first(tmp_path):
    """"""
    ql = QuestionList(tmp_path)
    first = ql.ask(
        "a",
        "first text",
        options=["x"],
        source="duty",
        context={"kind": "stale"},
        audience="team",
    )
    second = ql.ask(
        "a",
        "second text",
        options=["y"],
        source="duty",
        context={"kind": "stale"},
        audience="team",
    )
    assert second.id == first.id
    open_rows = ql.list_open()
    assert [q.question for q in open_rows] == ["second text"]
    other = ql.ask(
        "a",
        "third",
        options=["z"],
        source="duty",
        context={"kind": "other"},
        audience="team",
    )
    assert other.id != first.id


@verifies(
    "COM-1862",
    note="a team escalation stays team, a source revision adds no second question.",
)
def test_escalation_routing(tmp_path):
    """"""
    from datetime import UTC, datetime, timedelta

    ql = QuestionList(tmp_path)
    ctx = {"kind": "analysis_escalation"}
    first = ql.ask(
        "a",
        "[team:analysis][SRC-1] blocked",
        options=["retry"],
        source="SRC-1",
        context=ctx,
        audience="team",
    )
    again = ql.ask(
        "a",
        "[team:analysis][SRC-1] blocked (rev 2)",
        options=["retry"],
        source="SRC-1",
        context=ctx,
        audience="team",
    )
    assert again.id == first.id and len(ql.list_open()) == 1
    asked = datetime.fromisoformat(again.timestamp)
    if asked.tzinfo is None:
        asked = asked.replace(tzinfo=UTC)
    assert ql.escalate_unanswered_team(asked + timedelta(hours=1)) == []
    assert ql.escalate_unanswered_team(asked + timedelta(hours=4)) == [again.id]
    assert [q.audience for q in ql.list_open()] == ["team"]


@verifies("COM-1862", note="a single-option report never counts in the owner's badge.")
def test_report_goes_to_ops_feed(tmp_path):
    """"""
    from src.mcp.journal_tools import _handled_by_agent

    ql = QuestionList(tmp_path)
    report = ql.ask("a", "[SRC-2] delivered", options=["ok"], audience="owner")
    decision = ql.ask("a", "[SRC-2] choose", options=["x", "y"], audience="owner")
    assert _handled_by_agent(report, set())
    assert not _handled_by_agent(decision, set())


@verifies(
    "COM-2001",
    note="stored technical/[team:]/team-routed questions become team; a second run changes nothing.",
)
def test_migrate_stored_audience_corrects_once(tmp_path):
    """"""
    ql = QuestionList(tmp_path)
    ids = {}
    for key, text, cat, ctx in [
        ("tech", "Fix the pipeline?", "technical", {}),
        ("tag", "[team:delivery] stale", "product", {}),
        ("routed", "Pick one", "product", {"routing_tags": ["team:delivery"]}),
        ("product", "Which logo?", "product", {}),
    ]:
        q = ql.ask("a", text, options=["x"], audience="team", category=cat, context=ctx)
        ql._store.update(q.id, audience="owner", category=cat)
        ids[key] = q.id
    changed = ql.migrate_stored_audience()
    assert sorted(changed) == sorted([ids["tech"], ids["tag"], ids["routed"]])
    audience = {q.id: q.audience for q in ql.list_open()}
    assert audience[ids["product"]] == "owner"
    assert all(audience[ids[k]] == "team" for k in ("tech", "tag", "routed"))
    assert ql.migrate_stored_audience() == []


class TestParkedAndBatchUpdate:
    """COM-2039: parked state and a single-rewrite batch update."""

    def test_parked_question_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            a = ql.ask("Agent 1", "Question A", options=["ok"], audience="team")
            b = ql.ask("Agent 1", "Question B", options=["ok"], audience="team")
            assert ql.park([a.id]) == [a.id]
            assert ql.get(a.id).status == "parked"
            assert [q.id for q in ql.list_open()] == [b.id]
            assert ql.park([a.id]) == []

    def test_update_many_single_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            ql = QuestionList(Path(tmp))
            ids = [
                ql.ask("Agent 1", f"Question {i}", options=["ok"], audience="team").id
                for i in range(3)
            ]
            store = ql._store
            calls = []
            original = store._rewrite_locked
            store._rewrite_locked = lambda rows: (calls.append(1), original(rows))[1]
            updated = ql.update_many(
                {i: {"note": "x"} for i in ids} | {"Q-9999": {"note": "y"}}
            )
            assert len(calls) == 1
            assert {q.id for q in updated} == set(ids)
            assert all(r.get("note") == "x" for r in store.list_all())


def test_rewrite_atomic_and_cleans_tmp_on_failure(tmp_path, monkeypatch):
    """COM-2173: rewrite goes through a temp file + os.replace; failure leaves the file."""
    import os

    ql = QuestionList(tmp_path)
    ql.ask("Agent 1", "Question A", options=["ok"], audience="team")
    store = ql._store
    path = store._jsonl_path
    before = path.read_bytes()

    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", boom)
    try:
        store._rewrite_locked([{"id": "Q-1"}])
    except OSError:
        pass
    assert path.read_bytes() == before
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


@verifies(
    "COM-2173", note="a temp file of a dead process is removed when the lock is taken."
)
def test_rewrite_leftover_tmp(tmp_path):
    """"""
    import os
    import subprocess
    import sys

    ql = QuestionList(tmp_path)
    ql.ask("Agent 1", "Question A", options=["ok"], audience="team")
    store = ql._store
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    stale = tmp_path / f"questions.jsonl.{dead.pid}.tmp"
    stale.write_text("partial")
    live = tmp_path / f"questions.jsonl.{os.getpid()}.tmp"
    live.write_text("mine")
    store.list_all()
    with store._locked():
        pass
    assert not stale.exists()
    assert live.exists()


def _seed(tmp_path):
    ql = QuestionList(tmp_path)
    for n in range(3):
        ql.ask("Agent 1", f"Question {n}", options=["ok"], audience="team")
    store = ql._store
    rows = store.list_all()
    rows[0].update(status="answered", answered_at="2020-01-01T00:00:00+00:00")
    rows[1].update(status="answered", answered_at=datetime.now(UTC).isoformat())
    with store._locked():
        store._rewrite_locked(rows)
    return ql, store


@verifies("COM-2218")
def test_archive_closed_questions(tmp_path):
    """"""
    ql, store = _seed(tmp_path)
    assert store.archive_closed_questions() == 1
    active = {r["id"] for r in store.list_all()}
    archived = {r["id"] for r in store._read_archive()}
    assert len(active) == 2 and len(archived) == 1 and not active & archived
    old_id = next(iter(archived))
    assert store.get(old_id)["id"] == old_id
    assert ql.get(old_id) is not None
    assert len(ql.history()) == 3
    assert store.archive_closed_questions() == 0


@verifies("COM-2219")
def test_update_question_row(tmp_path):
    """"""
    ql, store = _seed(tmp_path)
    store.migrate_questions_to_sqlite()
    import sqlite3

    before = {r["id"]: r for r in store.list_all()}
    target = next(iter(before))
    assert store.update_question_row(target, note="x")["note"] == "x"
    after = {r["id"]: r for r in store.list_all()}
    assert after[target]["note"] == "x"
    assert all(after[i] == before[i] for i in before if i != target)
    assert store.update_question_row("Q-9999", note="y") is None
    conn = sqlite3.connect(store._sqlite_path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


@verifies("COM-2220")
def test_migrate_questions_rollback(tmp_path):
    """"""
    ql, store = _seed(tmp_path)
    store.archive_closed_questions()
    files = {
        p.name: p.read_bytes()
        for p in (store._jsonl_path, store._archive_path, store._counter_path)
    }
    records = store.list_history()
    result = store.migrate_questions_to_sqlite()
    assert (
        result["migrated"] and result["rows"] == result["records"] == len(records) == 3
    )
    assert not store._jsonl_path.exists()
    assert store.list_history() == records
    assert store.migrate_questions_to_sqlite()["migrated"] is False
    new = store.allocate_and_append({"question": "later"})
    assert new["id"] == "Q-0004"
    assert store.rollback_questions_migration() is True
    assert {
        p.name: p.read_bytes()
        for p in (store._jsonl_path, store._archive_path, store._counter_path)
    } == files
    assert not store._sqlite_path.exists()


@verifies("REQ-447")
def test_superseded_without_successor_keeps_question():
    """"""
    from src.agents.questions import Question, default_stale_reason

    q = Question(
        id="Q-1",
        source="a",
        audience="team",
        question="what should E3 do?",
        context={"element_ids": ["E3"], "plan_id": "P-1"},
    )
    live: set[str] = set()
    kwargs = dict(
        plan_superseded=lambda pid: True,
        has_live_plan=lambda eid: eid in live,
    )
    assert default_stale_reason(q, **kwargs) is None
    live.add("E3")
    assert default_stale_reason(q, **kwargs)


def _fake_chat_channel(tmp_path, monkeypatch):
    from src.channels.backends.telegram_chat import TelegramChatChannel

    channels = [
        {
            "type": "telegram",
            "name": "owners",
            "kind": "chat",
            "response": {"mode": "per_event"},
        }
    ]
    (tmp_path / "local.yaml").write_text(json.dumps({"channels": channels}))
    sent = []

    async def push(self, event):
        sent.append(event)
        return True

    monkeypatch.setattr(TelegramChatChannel, "push", push)
    return sent


@verifies("COM-2435.push_owner_question")
def test_owner_question_one_event(tmp_path, monkeypatch):
    """"""
    from src.channels.models import LifecycleEvent

    sent = _fake_chat_channel(tmp_path, monkeypatch)
    ql = QuestionList(tmp_path)
    question = ql.ask(
        "a",
        "Pick one?\nDetails",
        ["x"],
        audience="owner",
        source="SRC-1",
        category="product",
    )
    review = ql.ask(
        "a",
        "Review the plan?",
        ["ok"],
        audience="owner",
        source="SRC-2",
        category="product",
        context={"kind": "owner_review"},
    )

    assert len(sent) == 2
    for event, q in zip(sent, (question, review), strict=True):
        assert isinstance(event, LifecycleEvent)
        assert event.element_id == q.id
        assert "\n" not in event.message
        assert q.question.splitlines()[0] in event.message
        assert f"/?view=inbox&element={q.id}" in event.message
    assert "Details" not in sent[0].message
    assert {q.id for q in QuestionList(tmp_path).list_open()} == {
        question.id,
        review.id,
    }


@verifies("COM-2436.suppress_repeated_owner_push")
def test_repeat_and_no_channel(tmp_path, monkeypatch):
    """"""
    from src.channels.owner_push import push_owner_question
    from src.journal.store import load_events

    chat = tmp_path / "chat"
    chat.mkdir()  # a separate project: the bare one is tmp_path itself
    sent = _fake_chat_channel(chat, monkeypatch)
    first = QuestionList(chat).ask(
        "a", "Pick one?", ["x"], audience="owner", source="SRC-1", category="product"
    )
    assert push_owner_question(chat, first) == "suppressed"
    assert len(sent) == 1

    bare = tmp_path
    ql = QuestionList(bare)
    one = ql.ask(
        "a", "First?", ["x"], audience="owner", source="SRC-1", category="product"
    )
    two = ql.ask(
        "a", "Second?", ["x"], audience="owner", source="SRC-2", category="product"
    )
    assert push_owner_question(bare, one) == "inbox_only"
    assert {q.id for q in QuestionList(bare).list_open()} == {one.id, two.id}
    assert len(load_events(bare, kinds=["owner_push/no-chat-channel"])) == 1
