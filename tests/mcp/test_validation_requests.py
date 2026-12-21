"""Cancellation, retries and persisted mutation identity for SRC-BUG-547."""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import pytest

from src.mcp.validation_requests import ValidationNotStartedError, ValidationRequests
from src.tracing import implements_module, verifies

implements_module(
    "CON-020",
    note="a cancelled or timed-out wait reattaches on retry.; one execution; fixes and refines applied once.",
)


async def test_disconnect_retry_and_other_clients_apply_fix_and_refine_once(tmp_path):
    requests = ValidationRequests(tmp_path)
    entered, release = threading.Event(), threading.Event()
    effects = []

    def execute():
        effects.append("fix")
        entered.set()
        assert release.wait(5)
        effects.append("refine")
        return {"fixed": 1, "errors": [], "warnings": []}

    run = requests.start("first-click", execute)
    assert await asyncio.to_thread(entered.wait, 2)
    waiter = asyncio.create_task(requests.wait(run, None))
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    # Both a retry and another client's click join the same mutation.
    with ThreadPoolExecutor(max_workers=6) as pool:
        joined = list(
            pool.map(
                lambda i: ValidationRequests(tmp_path).start(str(i), execute), range(12)
            )
        )
    assert joined == [run] * 12
    with pytest.raises(TimeoutError, match="same execution"):
        await requests.wait(run, 0.01)
    assert effects == ["fix"]
    release.set()
    expected = await requests.wait(run, 2)
    # A fresh coordinator (or server process) reads the saved report.
    restarted = ValidationRequests(tmp_path)
    assert restarted.start("first-click", execute) == run
    assert await restarted.wait(run, 0) == expected
    assert effects == ["fix", "refine"]
    # Once complete, a new explicit click is allowed to validate again.
    next_run = restarted.start("new-explicit-click", lambda: {"fixed": 0})
    assert next_run != run
    assert await restarted.wait(next_run, 2) == {"fixed": 0}


async def test_partial_failure_is_recorded_and_never_replayed(tmp_path):
    requests = ValidationRequests(tmp_path)
    effects = []

    def execute():
        effects.append("fix")
        raise RuntimeError("refine queue write uncertain")

    run = requests.start("first", execute)
    with pytest.raises(RuntimeError, match="Review any applied fixes/refines"):
        await requests.wait(run, 2)
    for request_id in ("first", "new-client"):
        assert ValidationRequests(tmp_path).start(request_id, execute) == run
        with pytest.raises(RuntimeError, match="will not be replayed"):
            await requests.wait(run, 0)
    assert effects == ["fix"]


async def test_preparation_failure_releases_capacity_without_replaying_the_failed_request(
    tmp_path,
):
    requests = ValidationRequests(tmp_path)

    def prepare_failed():
        raise ValidationNotStartedError("queue lookup unavailable")

    run = requests.start("failed-click", prepare_failed)
    with pytest.raises(ValidationNotStartedError, match="Safe to try again"):
        await requests.wait(run, 2)
    assert requests.start("failed-click", lambda: pytest.fail("must not replay")) == run
    next_run = requests.start("new-explicit-click", lambda: {"fixed": 1})
    assert next_run != run
    assert await requests.wait(next_run, 2) == {"fixed": 1}


async def test_interrupted_process_cannot_replay_uncertain_mutations(tmp_path):
    import subprocess
    import sys

    code = """
import os, sys, time
from pathlib import Path
from src.mcp.validation_requests import ValidationRequests
root = Path(sys.argv[1])
def interrupted():
    (root / 'applied-fix').write_text('once')
    os._exit(0)
ValidationRequests(root).start('click', interrupted)
time.sleep(5)
"""
    child = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-c", code, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=4,
    )
    assert child.returncode == 0, child.stderr
    assert (tmp_path / "applied-fix").read_text() == "once"
    requests = ValidationRequests(tmp_path)
    run = requests.start("click", lambda: pytest.fail("must not replay"))
    with pytest.raises(RuntimeError, match="interrupted"):
        await requests.wait(run, 0)
    assert requests.start("retry", lambda: pytest.fail("must not execute")) == run


async def test_lock_is_shared_with_other_processes(tmp_path):
    import subprocess
    import sys

    requests = ValidationRequests(tmp_path)
    release = threading.Event()
    run = requests.start("first", lambda: (release.wait(5), {"fixed": 1})[1])
    try:
        code = (
            "from src.mcp.validation_requests import ValidationRequests; "
            "import sys; r=ValidationRequests(sys.argv[1]); "
            "print(r.start('other-process', lambda: {'fixed': 99})); "
            "assert r.result(sys.argv[2]) is None"
        )
        child = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", code, str(tmp_path), run],
            capture_output=True,
            text=True,
            timeout=4,
        )
        assert child.returncode == 0, child.stderr
        assert child.stdout.strip() == run
    finally:
        release.set()
        assert await requests.wait(run, 2) == {"fixed": 1}


@pytest.mark.parametrize("refine_fails", [False, True])
async def test_real_validation_repairs_a_dangling_child_and_queues_refines_once(
    tmp_path, monkeypatch, refine_fails
):
    import src.tracing as tracing
    from src.agents import tools
    from src.config.methodology import Methodology
    from src.storage.filesystem import FilesystemStorage

    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    (tmp_path / "project.yaml").write_text(
        "key: validation-test\nid: validation-test\n"
    )
    folder = tmp_path / "aspects" / "sources"
    folder.mkdir(parents=True)
    (folder / "SRC-1.md").write_text(
        "---\naspect: sources\nelement_type: source\nid: SRC-1\n"
        "title: Test\nstatus: draft\nchildren: [SRC-missing]\n---\nA source.\n"
    )
    storage = FilesystemStorage(tmp_path)
    queued = []

    class Delivery:
        def analysis_queued_sources(self, path):
            return set()

        def queue_acceptance_refines(self, report, storage, path):
            queued.append(report.fixed)
            if refine_fails:
                raise RuntimeError("refine response lost after enqueue")

    monkeypatch.setattr(tools, "get_extension", lambda name: Delivery())
    methodology = Methodology(name="test")
    if refine_fails:
        for _ in range(2):
            with pytest.raises(RuntimeError, match="will not be replayed"):
                await tools.run_validate_tool(storage, methodology, request_id="click")
    else:
        first = await tools.run_validate_tool(storage, methodology, request_id="click")
        assert first["fixed"] == 1
        replay = await tools.run_validate_tool(storage, methodology, request_id="click")
        assert replay == first
    assert storage.read_element("SRC-1").children == []
    assert queued == [1]


async def test_concurrent_clicks_share_one_execution(tmp_path):
    requests = ValidationRequests(tmp_path)
    release, effects = threading.Event(), []

    def execute():
        effects.append("fix")
        assert release.wait(5)
        return {"fixed": 1}

    with ThreadPoolExecutor(max_workers=8) as pool:
        runs = list(
            pool.map(
                lambda i: ValidationRequests(tmp_path).start(f"id-{i}", execute),
                range(16),
            )
        )
    assert len(set(runs)) == 1
    assert not list((tmp_path / ".spec-editor").glob("*.lock"))
    release.set()
    assert await requests.wait(runs[0], 2) == {"fixed": 1}
    assert effects == ["fix"]


async def test_wait_is_bounded_returns_running(tmp_path):
    requests = ValidationRequests(tmp_path)
    release = threading.Event()

    def execute():
        assert release.wait(5)
        return {"fixed": 1}

    run = requests.start("a", execute)
    with pytest.raises(TimeoutError):
        await requests.wait(run, 0.01)
    assert requests.state(run) == "running"
    release.set()
    assert await requests.wait(run, 2) == {"fixed": 1}


async def test_failed_run_released_by_acknowledge(tmp_path):
    def boom():
        raise RuntimeError("refine lost")

    requests = ValidationRequests(tmp_path, failed_hold=3600)
    run = requests.start("a", boom)
    with pytest.raises(RuntimeError, match="refine lost"):
        await requests.wait(run, 2)
    assert requests.start("b", lambda: pytest.fail("held")) == run
    # acknowledge_failed ends the hold and starts exactly one new run.
    gate = threading.Event()

    def slow():
        assert gate.wait(5)
        return {"fixed": 2}

    with ThreadPoolExecutor(max_workers=4) as pool:
        new = list(
            pool.map(
                lambda i: ValidationRequests(tmp_path, failed_hold=3600).start(
                    f"ack-{i}", slow, acknowledge_failed=True
                ),
                range(4),
            )
        )
    assert len(set(new)) == 1 and new[0] != run
    gate.set()
    assert await requests.wait(new[0], 2) == {"fixed": 2}


async def test_failed_run_released_after_hold(tmp_path):
    def boom():
        raise RuntimeError("refine lost")

    requests = ValidationRequests(tmp_path, failed_hold=3600)
    run2 = requests.start("c", boom)
    with pytest.raises(RuntimeError):
        await requests.wait(run2, 2)
    expired = ValidationRequests(tmp_path, failed_hold=0).start(
        "d", lambda: {"fixed": 3}
    )
    assert expired != run2
    assert await requests.wait(expired, 2) == {"fixed": 3}


# The validation work runs in a spawned child (COM-2751), so every callable
# handed to it is a module-level function, or a partial of one.
def _counting_validate(calls_file):
    with calls_file.open("a") as fh:
        fh.write("1\n")
    return {"errors": ["e1"], "warnings": ["w1"]}


def _coverage_breach():
    return {
        "metrics": {"coverage": {"value": 0.5, "elements": []}},
        "breached": ["coverage"],
    }


def _recorded_coverage_breach(metric_file):
    with metric_file.open("a") as fh:
        fh.write("1\n")
    return _coverage_breach()


def _observed_validate(project, reports_file):
    """The default validation, with each run_validate report saved to a file."""
    from types import SimpleNamespace

    from src.agents import tools
    from src.mcp.continuous_validation import default_validate

    delivery = SimpleNamespace(
        analysis_queued_sources=lambda _: set(),
        queue_acceptance_refines=lambda *_: None,
    )
    original = tools.run_validate_tool

    async def observed(*args, **kwargs):
        result = await original(*args, **kwargs)
        with reports_file.open("a") as fh:
            fh.write(json.dumps(result, default=str) + "\n")
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tools, "get_extension", lambda _: delivery)
        patch.setattr(tools, "run_validate_tool", observed)
        return default_validate(project)


@verifies("COM-2038.run_continuous_validation", note="24 fake-clock hours, 24 records.")
def test_run_continuous_validation_hourly(bound_project):
    """"""
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.mcp.continuous_validation import (
        CONTINUOUS_VALIDATION_KIND,
        run_continuous_validation,
    )

    calls_file = bound_project / "validate_calls.txt"  # the run is in a child process

    start = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(
        hours=24
    )
    for minute in range(0, 24 * 60, 10):  # tick every 10 minutes
        run_continuous_validation(
            bound_project,
            metrics=_coverage_breach,
            validate=partial(_counting_validate, calls_file),
            tick_at=start + timedelta(minutes=minute),
        )
    records = list(
        JournalReader(bound_project).iter_events(kinds=[CONTINUOUS_VALIDATION_KIND])
    )
    assert len(records) == 24
    assert len(calls_file.read_text().splitlines()) == 24
    last = records[-1].payload
    stored = json.loads((bound_project / last["report"]).read_text(encoding="utf-8"))
    assert stored["errors"] == ["e1"] and stored["warnings"] == ["w1"]
    assert last["error_count"] == 1 and last["warning_count"] == 1
    assert (
        last["breached"] == ["coverage"]
        and stored["metrics"]["coverage"]["value"] == 0.5
    )
    assert last["run_at"] == (start + timedelta(hours=23)).isoformat()


@verifies(
    "COM-2038",
    "COM-2143",
    note="the hourly record contains run_validate's six kinds.; the project catalog overrides the shipped skill.",
)
def test_continuous_validation_uses_run_validate_rules(bound_project):
    """ """
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    import yaml

    from src.journal.reader import JournalReader
    from src.mcp.continuous_validation import (
        CONTINUOUS_VALIDATION_KIND,
        run_continuous_validation,
    )
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    root = Path(__file__).resolve().parents[2]
    definition = yaml.safe_load(
        (root / "data/methodologies/waterfall.yaml").read_text()
    )
    for aspect in definition["aspects"]:
        for link in aspect.get("relationship_types", []):
            link["required"] = link["name"] == "applies_to"
    methodology_path = bound_project / "methodology.yaml"
    methodology_path.write_text(yaml.safe_dump(definition))
    storage = shared_storage(bound_project)
    elements = [
        Element(id="SRC-1", aspect="sources", element_type="source", title="Origin"),
        Element(id="MOD-1", aspect="modules", element_type="module", title="Isolated"),
        Element(
            id="MOD-2",
            aspect="modules",
            element_type="module",
            title="Dangling",
            derived_from=["SRC-1"],
            relationships={
                "depends_on": [
                    {"role": "dep", "target": "MOD-404"},
                    {"role": "dep", "target": "MOD-405"},
                ]
            },
        ),
        Element(
            id="STP-1",
            aspect="user_scenarios",
            element_type="step",
            title="First",
            parent="DSC-1",
            derived_from=["SRC-1"],
            relationships={"next_step": [{"role": "next", "target": "STP-2"}]},
        ),
        Element(
            id="STP-2",
            aspect="user_scenarios",
            element_type="step",
            title="Second",
            parent="DSC-2",
            derived_from=["SRC-1"],
        ),
        Element(
            id="DSC-1",
            aspect="user_scenarios",
            element_type="detailed_scenario",
            title="One",
            derived_from=["SRC-1"],
        ),
        Element(
            id="DSC-2",
            aspect="user_scenarios",
            element_type="detailed_scenario",
            title="Two",
            derived_from=["SRC-1"],
        ),
        Element(
            id="NFR-1",
            aspect="non_functional",
            element_type="requirement",
            title="Quality",
            derived_from=["SRC-1"],
        ),
    ]
    for element in elements:
        storage.write_element(element)
    reports_file = bound_project / "reports.jsonl"  # the run is in a child process
    metric_file = bound_project / "metric_calls.txt"
    validate = partial(_observed_validate, bound_project, reports_file)
    quality = partial(_recorded_coverage_breach, metric_file)

    def run_counts():
        reports = [json.loads(x) for x in reports_file.read_text().splitlines()]
        return reports, len(metric_file.read_text().splitlines())

    now = datetime.now(UTC) - timedelta(hours=2)
    payload = run_continuous_validation(
        bound_project, metrics=quality, validate=validate, tick_at=now
    )
    reports, metric_calls = run_counts()
    assert len(reports) == metric_calls == 1
    assert payload["errors"] == reports[0]["errors"]
    assert payload["warnings"] == reports[0]["warnings"]
    findings = [
        entry
        for entry in payload["errors"] + payload["warnings"]
        if entry["message"].startswith("traceability_")
    ]
    assert {entry["message"].split(":", 1)[0] for entry in findings} == {
        "traceability_cross_process_next_step",
        "traceability_inactive_target",
        "traceability_no_relationship",
        "traceability_no_derived_from",
        "traceability_scenario_no_interacts_with",
        "traceability_nfr_no_applies_to",
    }
    dangling = [
        entry
        for entry in findings
        if entry["message"].startswith("traceability_inactive_target")
    ]
    assert (
        len(dangling) == 2
    )  # one entry per original offending link, before fix=True removes it
    assert all(
        entry["element_id"] == "MOD-2" and entry["field"] == "relationships.depends_on"
        for entry in dangling
    )
    assert all(
        entry["severity"]
        == ("error" if entry["field"] == "relationships.applies_to" else "warning")
        for entry in findings
    )
    assert (
        run_continuous_validation(
            bound_project,
            metrics=quality,
            validate=validate,
            tick_at=now + timedelta(minutes=59),
        )
        is None
    )
    reports, metric_calls = run_counts()
    assert len(reports) == metric_calls == 1
    run_continuous_validation(
        bound_project,
        metrics=quality,
        validate=validate,
        tick_at=now + timedelta(hours=1),
    )
    reports, metric_calls = run_counts()
    assert len(reports) == metric_calls == 2
    records = list(
        JournalReader(bound_project).iter_events(kinds=[CONTINUOUS_VALIDATION_KIND])
    )
    assert len(records) == 2
    assert records[0].payload["report"] == payload["report"]
    assert records[0].payload["run_at"] == payload["run_at"]
    assert records[0].payload["error_count"] == len(payload["errors"])
    assert "errors" not in records[0].payload
    assert payload["run_at"] == now.isoformat() and payload["breached"] == ["coverage"]
    assert payload["metrics"]["coverage"]["value"] == 0.5

    from src.delegation.skill_md import load_skill_catalog, load_skill_md

    for directories in (
        [root / "data/skills"],
        [root / "data/skills", root / "skills"],
    ):
        skill = load_skill_catalog(directories, ["traceability_checker"])[
            "traceability_checker"
        ]
        assert "run_validate" in skill.tools
        assert not {"list_all_elements", "list_aspect"}.intersection(skill.tools)
        assert "rules and their severities live only in run_validate" in skill.prompt
        assert "every MOD has depends_on" not in skill.prompt
    plugin_skill = load_skill_md(root / "plugin-skills/check-traceability/SKILL.md")
    assert "rules and their severities live only in run_validate" in plugin_skill.prompt
    assert "Check that every module has" not in plugin_skill.prompt


@pytest.mark.parametrize("running_loop", [False, True])
@verifies("COM-2038", note="a timed-out tool wait must not journal an empty success.")
def test_hourly_validation_waits_for_completed_run_validate_report(
    bound_project, monkeypatch, running_loop
):
    """"""
    from src.agents import tools
    from src.mcp.continuous_validation import default_validate

    monkeypatch.setattr("src.config.methodology.load_methodology", lambda _: object())
    expected = {
        "errors": [{"element_id": "MOD-1", "message": "traceability_no_derived_from"}],
        "warnings": [],
    }
    requests = ValidationRequests(bound_project)
    run_id = requests.start("hourly", lambda: expected)

    async def pending(*_):
        return {"run_id": run_id, "state": "running"}

    monkeypatch.setattr(tools, "run_validate_tool", pending)
    if running_loop:

        async def call():
            return default_validate(bound_project)

        result = asyncio.run(call())
    else:
        result = default_validate(bound_project)
    assert result == expected


@verifies(
    "COM-2039.raise_validation_findings",
    note="one task per finding, none twice, closed when gone.",
)
def test_raise_validation_findings(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings

    metrics = {"coverage": {"value": 0.5, "elements": ["MOD-1"]}}
    first = raise_validation_findings(
        bound_project, ["REQ-5 has no parent"], ["coverage"], metrics
    )
    assert len(first["raised"]) == 2
    again = raise_validation_findings(
        bound_project, ["REQ-5 has no parent"], ["coverage"], metrics
    )
    assert again == {"raised": [], "closed": []}
    questions = QuestionList(bound_project)
    tasks = [
        q
        for q in questions.list_open()
        if (q.context or {}).get("kind") == FINDING_KIND
    ]
    assert len(tasks) == 2 and {"REQ-5"} <= {
        e for q in tasks for e in q.context["element_ids"]
    }
    later = raise_validation_findings(bound_project, [], ["coverage"], metrics)
    assert len(later["closed"]) == 1
    assert (
        len(
            [
                q
                for q in questions.list_open()
                if (q.context or {}).get("kind") == FINDING_KIND
            ]
        )
        == 1
    )


def _broken_validate():
    raise RuntimeError("storage offline")


@verifies(
    "COM-2041.report_validation_failure",
    note="one operator report with the cause, failure journalled.",
)
def test_report_validation_failure(bound_project):
    """"""
    from datetime import UTC, datetime

    from src.agents.questions import QuestionList
    from src.journal.reader import JournalReader
    from src.mcp.continuous_validation import (
        CONTINUOUS_VALIDATION_KIND,
        run_continuous_validation,
    )

    payload = run_continuous_validation(
        bound_project,
        metrics=_empty_quality,
        validate=_broken_validate,
        tick_at=datetime.now(UTC),
    )
    assert "storage offline" in payload["failed"] and payload["run_at"]
    reports = [
        q
        for q in QuestionList(bound_project).list_open()
        if q.audience == "team" and q.source == "validation-failure"
    ]
    assert len(reports) == 1 and "storage offline" in reports[0].question
    assert reports[0].category == "technical"
    records = list(
        JournalReader(bound_project).iter_events(kinds=[CONTINUOUS_VALIDATION_KIND])
    )
    assert len(records) == 1 and records[0].payload["failed"] == payload["failed"]


@verifies(
    "COM-2040.recreate_validation_store",
    note="an outdated store is dropped, a current one kept.",
)
def test_recreate_validation_store_at_server_start(tmp_path):
    """"""
    from src.mcp.validation_requests import recreate_validation_store

    db = tmp_path / ".spec-editor" / "validation-requests.sqlite3"
    assert recreate_validation_store(db) is None and db.exists()
    assert ValidationRequests(tmp_path).db == db.resolve()


@verifies("COM-2039", note="no second question while the coordinator one is open.")
def test_one_question_per_metric_breach(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import raise_validation_findings

    QuestionList(bound_project).ask(
        "analysis-coordinator",
        "q",
        ["a", "b"],
        audience="team",
        category="technical",
        source="model-quality:coverage",
        context={"kind": "model_quality_breach", "metric": "coverage"},
    )
    result = raise_validation_findings(bound_project, [], ["coverage"], {})
    assert result["raised"] == []
    assert len(QuestionList(bound_project).list_open()) == 1


def _invariant_element(predicate: str, expected: str = "no offending ids"):
    from src.storage.models import Element

    return Element(
        id="MOD-900",
        aspect="modules",
        element_type="module",
        title="guarded",
        content="x",
        attributes={
            "operations": [
                {
                    "name": "write_element",
                    "invariants": [
                        {"name": "inv", "predicate": predicate, "expected": expected}
                    ],
                }
            ]
        },
    )


@verifies(
    "COM-2153.evaluate_invariants",
    note="a breach is one finding naming every id, no LLM.",
)
def test_evaluate_invariants_one_finding_with_all_offending_ids(bound_project):
    """"""
    from src.mcp.invariants import evaluate_invariants

    guarded = _invariant_element("p")
    result = evaluate_invariants(
        bound_project,
        [guarded],
        predicates={"p": lambda root, elements, now: ["A-1", "B-2"]},
    )
    assert result["errors"] == []
    assert [
        (f["element"], f["invariant"], f["offending"]) for f in result["findings"]
    ] == [("MOD-900", "inv", ["A-1", "B-2"])]
    clean = evaluate_invariants(
        bound_project, [guarded], predicates={"p": lambda *a: []}
    )
    assert clean == {"findings": [], "errors": []}


@verifies(
    "COM-2153.evaluate_invariants",
    note="unknown predicate / bad expectation / raising predicate.",
)
def test_evaluate_invariants_unevaluable_is_an_error_never_satisfied(bound_project):
    """"""
    from src.mcp.invariants import evaluate_invariants

    def boom(root, elements, now):
        raise RuntimeError("no journal")

    for element, predicates in (
        (_invariant_element("missing"), {}),
        (_invariant_element("p", expected="something else"), {"p": lambda *a: []}),
        (_invariant_element("p"), {"p": boom}),
    ):
        result = evaluate_invariants(bound_project, [element], predicates=predicates)
        assert result["findings"] == [] and len(result["errors"]) == 1
        assert result["errors"][0]["element"] == "MOD-900"


def _clean_validate():
    return {"errors": [], "warnings": []}


def _two_offenders(root, elements, now):
    return ["A-1", "B-2"]


@verifies(
    "COM-2153",
    note="the hourly run journals one finding per breach and raises it as a task.",
)
def test_hourly_run_evaluate_invariants_raises_finding(bound_project):
    """"""
    from datetime import UTC, datetime

    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import run_continuous_validation
    from src.storage.filesystem import shared_storage

    shared_storage(bound_project).write_element(_invariant_element("p"))
    payload = run_continuous_validation(
        bound_project,
        metrics=_empty_quality,
        validate=_clean_validate,
        tick_at=datetime(2026, 11, 8, 12, 0, tzinfo=UTC),
        predicates={"p": _two_offenders},
    )
    assert [f["offending"] for f in payload["invariants"]] == [["A-1", "B-2"]]
    tasks = [
        q
        for q in QuestionList(bound_project).list_open()
        if (q.context or {}).get("finding_key") == "invariant:MOD-900:inv"
    ]
    assert len(tasks) == 1 and tasks[0].context["element_ids"] == ["A-1", "B-2"]


@verifies("COM-2154.check_parent_lists_child")
def test_check_parent_lists_child():
    """"""
    from datetime import UTC, datetime
    from pathlib import Path

    from src.mcp.invariants import check_parent_lists_child
    from src.storage.models import Element

    def el(id_, parent=None, children=()):
        return Element(
            id=id_,
            aspect="modules",
            element_type="module",
            title=id_,
            content="x",
            parent=parent,
            children=list(children),
        )

    now = datetime.now(UTC)
    ok = [el("MOD-1", children=["COM-1"]), el("COM-1", parent="MOD-1")]
    assert check_parent_lists_child(Path("."), ok, now) == []
    bad = [el("MOD-1"), el("COM-1", parent="MOD-1"), el("COM-2", parent="MOD-1")]
    assert check_parent_lists_child(Path("."), bad, now) == ["COM-1", "COM-2"]


@verifies("COM-2155.check_write_has_event")
def test_check_write_has_event(bound_project):
    """"""
    import os
    from datetime import UTC, datetime

    from src.mcp.invariants import check_write_has_event
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element

    storage = shared_storage(bound_project)
    for id_ in ("MOD-910", "MOD-911"):
        storage.write_element(
            Element(
                id=id_, aspect="modules", element_type="module", title=id_, content="x"
            )
        )
    now = datetime.now(UTC)
    # an out-of-band edit of MOD-911 after its write event
    path = storage._aspects_path / storage._index["MOD-911"]
    future = now.timestamp() + 600
    os.utime(path, (future, future))
    offending = check_write_has_event(
        bound_project, [], datetime.fromtimestamp(future, UTC)
    )
    assert "MOD-911" in offending and "MOD-910" not in offending


@verifies(
    "COM-2039", note="all errors share one question, updated while the kind persists."
)
def test_one_question_per_finding_kind(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings

    first = raise_validation_findings(
        bound_project, ["REQ-5 has no parent", "REQ-6 has no parent"], [], {}
    )
    assert len(first["raised"]) == 1
    again = raise_validation_findings(
        bound_project, ["REQ-5 has no parent", "REQ-7 has no parent"], [], {}
    )
    assert again["raised"] == []
    tasks = [
        q
        for q in QuestionList(bound_project).list_open()
        if (q.context or {}).get("kind") == FINDING_KIND
    ]
    assert len(tasks) == 1 and tasks[0].context["element_ids"] == ["REQ-5", "REQ-7"]
    gone = raise_validation_findings(bound_project, [], [], {})
    assert gone["closed"] == [tasks[0].id]


@verifies("COM-2165", note="a flood raises one owner question and nothing else.")
def test_validation_flood_summary(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FLOOD_KIND, raise_validation_findings

    errors = [f"REQ-{i} has no parent" for i in range(60)]
    first = raise_validation_findings(bound_project, errors, [], {})
    assert len(first["raised"]) == 1
    assert raise_validation_findings(bound_project, errors, [], {})["raised"] == []
    open_ = QuestionList(bound_project).list_open()
    assert [q.audience for q in open_] == ["owner"] and open_[0].context[
        "kind"
    ] == FLOOD_KIND
    assert open_[0].context["count"] == 60


@verifies(
    "COM-2039",
    note="one task per kind naming all elements, updated not duplicated, parked kind skipped.",
)
def test_one_question_per_finding_kind(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings

    first = raise_validation_findings(
        bound_project, ["REQ-1 has no parent", "REQ-2 has no parent"], [], {}
    )
    assert len(first["raised"]) == 1
    questions = QuestionList(bound_project)
    task = questions.get(first["raised"][0])
    assert {"REQ-1", "REQ-2"} <= set(task.context["element_ids"])
    again = raise_validation_findings(
        bound_project, ["REQ-1 has no parent", "REQ-3 has no parent"], [], {}
    )
    assert again["raised"] == []
    tasks = [
        q
        for q in questions.list_open()
        if (q.context or {}).get("kind") == FINDING_KIND
    ]
    assert len(tasks) == 1 and "REQ-3" in tasks[0].question
    questions.park([tasks[0].id])
    assert raise_validation_findings(
        bound_project, ["REQ-1 has no parent"], [], {}
    ) == {"raised": [], "closed": []}


@verifies(
    "COM-2165.summarize_validation_flood",
    note="one owner question, nothing more until answered.",
)
def test_validation_flood_summary(bound_project):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FLOOD_KIND, raise_validation_findings

    elements = [f"REQ-{i}" for i in range(1, 60)]
    out = raise_validation_findings(
        bound_project, [], ["coverage"], {"coverage": {"elements": elements}}
    )
    questions = QuestionList(bound_project)
    open_ = questions.list_open()
    assert len(out["raised"]) == 1 and len(open_) == 1
    assert open_[0].audience == "owner" and open_[0].context["kind"] == FLOOD_KIND
    assert "59" in open_[0].question and "coverage" in open_[0].question
    assert (
        raise_validation_findings(
            bound_project,
            ["REQ-1 has no parent"],
            ["coverage"],
            {"coverage": {"elements": elements}},
        )["raised"]
        == []
    )


def _kind_open(tmp_path, kind):
    from src.agents.questions import QuestionList

    return [
        q
        for q in QuestionList(tmp_path).list_open()
        if (q.context or {}).get("kind") == kind
    ]


@verifies(
    "COM-2038",
    "COM-2039",
    note="each error has a stable work item; metric elements update.",
)
def test_one_question_per_finding_kind(tmp_path):
    """ """
    from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings

    first = raise_validation_findings(
        tmp_path,
        ["REQ-1 has no parent"],
        ["orphans"],
        {"orphans": {"elements": ["MOD-2"]}},
    )
    assert len(first["raised"]) == 2
    again = raise_validation_findings(
        tmp_path,
        ["REQ-1 has no parent", "REQ-3 has no parent", "REQ-4 lacks a title"],
        ["orphans"],
        {"orphans": {"elements": ["MOD-2", "MOD-4"]}},
    )
    assert len(again["raised"]) == 1 and again["closed"] == []
    open_ = _kind_open(tmp_path, FINDING_KIND)
    assert len(open_) == 3
    assert all(q.audience == "team" for q in open_)
    orphans = next(q for q in open_ if q.context["finding_key"] == "metric:orphans")
    assert orphans.context["element_ids"] == ["MOD-2", "MOD-4"]
    later = raise_validation_findings(tmp_path, [], [], {})
    assert len(later["closed"]) == 3
    assert _kind_open(tmp_path, FINDING_KIND) == []


@verifies(
    "COM-2165", note="one owner question past the limit; nothing more until answered."
)
def test_validation_flood_summary(tmp_path, monkeypatch):
    """"""
    from src.mcp import continuous_validation as cv

    monkeypatch.setattr(cv, "_flood_limit", lambda _p: 2)
    errors = [f"REQ-{i} fails rule {i}" for i in range(1, 4)]
    out = cv.raise_validation_findings(tmp_path, errors, [], {})
    flood = _kind_open(tmp_path, cv.FLOOD_KIND)
    assert len(out["raised"]) == 1 and len(flood) == 1
    assert flood[0].audience == "owner"
    assert flood[0].context["count"] == 3
    assert _kind_open(tmp_path, cv.FINDING_KIND) == []
    again = cv.raise_validation_findings(tmp_path, errors, [], {})
    assert again == {"raised": [], "closed": []}
    assert len(_kind_open(tmp_path, cv.FLOOD_KIND)) == 1


def _state_validate(state):
    return {"errors": list(state["errors"]), "warnings": ["REQ-3 is a warning"]}


def _state_metrics(state):
    return {
        "metrics": {
            "coverage": {"value": 0.5, "elements": ["MOD-2"]},
            "orphans": {"value": 1, "elements": ["MOD-3"]},
        },
        "breached": list(state["breached"]),
    }


@verifies("COM-2038", note="each hourly error and breach becomes an analyst work item.")
def test_hourly_findings_to_analysts(bound_project):
    """

    A fake clock drives two runs: the first raises one work item per error and breach, the
    next hour (clean) closes them; a tick inside the hour does nothing.
    """
    from datetime import UTC, datetime, timedelta

    from src.mcp.continuous_validation import (
        FINDING_KIND,
        run_continuous_validation,
    )

    state = {
        "errors": [
            "REQ-1 has no parent",
            {"element_id": "REQ-2", "field": "parent", "message": "Missing parent"},
        ],
        "breached": ["coverage", "orphans"],
    }

    validate = partial(_state_validate, state)
    metrics = partial(_state_metrics, state)

    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(
        hours=3
    )
    payload = run_continuous_validation(
        bound_project, metrics=metrics, validate=validate, tick_at=now
    )
    assert payload["errors"] == state["errors"]
    assert payload["breached"] == state["breached"]
    open_ = _kind_open(bound_project, FINDING_KIND)
    assert len(open_) == 4
    assert all(
        q.audience == "team" and q.agent == "analysis-coordinator" for q in open_
    )
    by_key = {q.context["finding_key"]: q for q in open_}
    errors = [q for key, q in by_key.items() if key.startswith("error:")]
    assert len(errors) == 2
    assert any("has no parent" in q.question for q in errors)
    assert any(
        q.context["element_ids"] == ["REQ-2"] and "Missing parent" in q.question
        for q in errors
    )
    assert by_key["metric:coverage"].context["element_ids"] == ["MOD-2"]
    assert by_key["metric:orphans"].context["element_ids"] == ["MOD-3"]

    assert (
        run_continuous_validation(
            bound_project,
            metrics=metrics,
            validate=validate,
            tick_at=now + timedelta(minutes=30),
        )
        is None
    )
    assert len(_kind_open(bound_project, FINDING_KIND)) == len(open_)

    state["errors"], state["breached"] = [], []
    run_continuous_validation(
        bound_project,
        metrics=metrics,
        validate=validate,
        tick_at=now + timedelta(hours=1),
    )
    remaining = {
        q.context["finding_key"] for q in _kind_open(bound_project, FINDING_KIND)
    }
    assert not remaining


@verifies(
    "COM-2039", note="many errors of one rule share one question; old ones fold in."
)
def test_one_question_per_rule_group(tmp_path):
    """"""
    from src.agents.questions import QuestionList
    from src.mcp.continuous_validation import FINDING_KIND, raise_validation_findings

    old = QuestionList(tmp_path).ask(
        "analysis-coordinator",
        "analysis-coordinator: validation error: REQ-9: REQ-9 has no parent. "
        "Elements concerned: REQ-9. Which bounded change?",
        ["a"],
        audience="team",
        category="technical",
        source="validation-finding:error:abc",
        context={
            "kind": FINDING_KIND,
            "finding_key": "error:abc",
            "element_ids": ["REQ-9"],
        },
    )
    errors = [f"REQ-{i} has no parent" for i in (1, 2, 3)]
    out = raise_validation_findings(tmp_path, errors, [], {})
    groups = _kind_open(tmp_path, FINDING_KIND)
    assert len(out["raised"]) == 1 and len(groups) == 1
    assert groups[0].context["element_ids"] == ["REQ-1", "REQ-2", "REQ-3", "REQ-9"]
    assert old.id in out["closed"]
    assert raise_validation_findings(tmp_path, errors, [], {})["raised"] == []


@verifies("COM-2165", note="the limit counts groups; open groups are still worked off.")
def test_flood_counts_groups(tmp_path, monkeypatch):
    """"""
    from src.mcp import continuous_validation as cv

    monkeypatch.setattr(cv, "_flood_limit", lambda _p: 2)
    many = [f"REQ-{i} has no parent" for i in range(10)]
    cv.raise_validation_findings(tmp_path, many, [], {})
    assert _kind_open(tmp_path, cv.FLOOD_KIND) == []
    assert len(_kind_open(tmp_path, cv.FINDING_KIND)) == 1
    rules = [f"REQ-1 fails rule {i}" for i in range(3)]
    out = cv.raise_validation_findings(tmp_path, rules, [], {})
    assert len(_kind_open(tmp_path, cv.FLOOD_KIND)) == 1
    assert len(out["closed"]) == 1  # the old group is closed despite the flood
    assert _kind_open(tmp_path, cv.FINDING_KIND) == []


@verifies("COM-2165", note="the analysts take the oldest open group first.")
def test_take_oldest_group(tmp_path):
    """"""
    from src.mcp import continuous_validation as cv

    assert cv.take_oldest_group(tmp_path) is None
    cv.raise_validation_findings(tmp_path, ["REQ-1 lacks a"], [], {})
    cv.raise_validation_findings(tmp_path, ["REQ-1 lacks a", "REQ-2 lacks b"], [], {})
    oldest = cv.take_oldest_group(tmp_path)
    assert oldest is not None and "lacks a" in oldest.question


@verifies("COM-2165", note="an open group older than the limit raises one incident.")
def test_group_age_incident(tmp_path):
    """"""
    from datetime import UTC, datetime, timedelta

    from src.mcp import continuous_validation as cv

    cv.raise_validation_findings(tmp_path, ["REQ-1 lacks a"], [], {})
    assert cv.raise_group_age_incident(tmp_path) is False
    later = datetime.now(UTC) + timedelta(hours=30)
    assert cv.group_age_hours(tmp_path, later) > 24
    assert cv.raise_group_age_incident(tmp_path, later) is True
    assert cv.raise_group_age_incident(tmp_path, later) is False


def _store(path, version, rows=0):
    import sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS t (x)")
    for _ in range(rows):
        con.execute("INSERT INTO t VALUES (1)")
    con.execute(f"PRAGMA user_version = {version}")
    con.commit()
    con.close()


def test_recreate_validation_store_creates_missing_with_version(tmp_path):
    import sqlite3

    from src.runtime_stores import VALIDATION_STORE_VERSION

    requests = ValidationRequests(tmp_path)
    con = sqlite3.connect(requests.db)
    assert con.execute("PRAGMA user_version").fetchone()[0] == VALIDATION_STORE_VERSION
    assert con.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    con.close()


def test_stand_own_copy(tmp_path):
    import sqlite3

    from src.runtime_stores import VALIDATION_STORE_VERSION, copy_runtime_stores

    live, stand = tmp_path / "live", tmp_path / "stand"
    _store(live / "runtime" / "events.db", 0, rows=1)
    _store(live / "runtime" / "op_events.db", 1, rows=2)
    _store(
        live / ".spec-editor" / "validation-requests.sqlite3",
        VALIDATION_STORE_VERSION,
        rows=1,
    )
    op_before = (live / "runtime" / "op_events.db").read_bytes()

    assert copy_runtime_stores(live, stand, "rev-a", "rev-a") == live
    assert not stand.exists()

    assert copy_runtime_stores(live, stand, "rev-b", "rev-a") == stand
    for rel in (
        "runtime/events.db",
        "runtime/op_events.db",
        ".spec-editor/validation-requests.sqlite3",
    ):
        assert (stand / rel).is_file()
    assert (
        sqlite3.connect(stand / "runtime" / "op_events.db")
        .execute("SELECT count(*) FROM t")
        .fetchone()[0]
        == 2
    )
    assert (live / "runtime" / "op_events.db").read_bytes() == op_before


@verifies("COM-2040.recreate_validation_store")
async def test_store_version_zero_validation(bound_project):
    """@implements python -m pytest -q -rA tests/mcp/test_validation_requests.py -k store_version_zero_validation"""
    import sqlite3

    from src import runtime_stores
    from src.agents import tools
    from src.config.methodology import Methodology
    from src.journal.reader import JournalReader
    from src.runtime_stores import STORE_ADOPTED_KIND, VALIDATION_STORE_VERSION
    from src.storage.filesystem import FilesystemStorage

    db = bound_project / ".spec-editor" / "validation-requests.sqlite3"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE runs (id TEXT PRIMARY KEY, state TEXT NOT NULL, started REAL NOT NULL, "
        "result TEXT, error TEXT, pid INTEGER, failed_at REAL)"
    )
    con.execute("INSERT INTO runs VALUES ('old', 'done', 1.0, '{}', NULL, NULL, NULL)")
    con.commit()
    con.close()

    runtime_stores._verified.clear()
    db = ValidationRequests(bound_project).db
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA user_version").fetchone()[0] == VALIDATION_STORE_VERSION
    assert "old" in {r[0] for r in con.execute("SELECT id FROM runs")}
    con.close()
    adopted = list(JournalReader(bound_project).iter_events(kinds=[STORE_ADOPTED_KIND]))
    assert [r.payload["store"] for r in adopted] == [str(db)]

    storage = FilesystemStorage(bound_project)
    result = await tools.run_validate_tool(
        storage, Methodology(name="test"), request_id="after-adopt"
    )
    assert "errors" in result
    con = sqlite3.connect(db)
    assert "old" in {r[0] for r in con.execute("SELECT id FROM runs")}
    con.close()


@verifies("COM-2582.copy_runtime_stores")
def test_stand_start_live_journal_read_only(tmp_path, monkeypatch):
    """@implements python -m pytest -q -rA tests/mcp/test_validation_requests.py -k stand_start_live_journal_read_only"""
    import json
    import sqlite3

    import pytest

    from src import runtime_stores
    from src.runtime_stores import StoreVersionError, start_stand_stores

    monkeypatch.delenv("SPEC_EDITOR_RELEASED_REVISION", raising=False)
    live = tmp_path / "live"
    journal = live / "runtime" / "events.db"
    journal.parent.mkdir(parents=True)
    con = sqlite3.connect(journal)
    con.execute(
        "CREATE TABLE journal_events (seq INTEGER PRIMARY KEY, ts TEXT, data TEXT)"
    )
    event = {"kind": "release/deployed", "payload": {"revision": "rev-a"}}
    con.execute(
        "INSERT INTO journal_events (ts, data) VALUES ('t', ?)", [json.dumps(event)]
    )
    con.commit()
    con.close()
    before = journal.read_bytes()

    monkeypatch.setattr(runtime_stores, "_stand_roots", {})
    assert start_stand_stores(live, "rev-a") == live
    root = start_stand_stores(live, "rev-b")
    assert root != live and (root / "runtime" / "events.db").is_file()
    assert journal.read_bytes() == before  # the live journal is never written

    copy = root / "runtime" / "events.db"
    con = sqlite3.connect(copy)
    con.execute("CREATE TABLE journal_meta (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO journal_meta VALUES ('schema_version', '7')")
    con.commit()
    con.close()
    copy_before = copy.read_bytes()
    with pytest.raises(StoreVersionError) as err:
        runtime_stores.check_journal_version(copy)
    assert copy.name in str(err.value) and "7" in str(err.value)
    assert "pid" in str(err.value)
    assert copy.read_bytes() == copy_before


@verifies("COM-2582.copy_runtime_stores")
def test_stand_copy_all_stores(tmp_path):
    """@implements python -m pytest -q -rA tests/mcp/test_validation_requests.py -k stand_copy_all_stores"""
    import sqlite3

    import pytest

    from src import runtime_stores
    from src.runtime_stores import StoreVersionError, copy_runtime_stores

    live, stand = tmp_path / "live", tmp_path / "stand"
    journal = live / "runtime" / "events.db"
    ops = live / "runtime" / "op_events.db"
    validation = live / ".spec-editor" / "validation-requests.sqlite3"
    _store(journal, 0, rows=3)
    _store(ops, 1, rows=2)
    _store(validation, 99, rows=4)
    before = {p: p.read_bytes() for p in (journal, ops, validation)}

    assert copy_runtime_stores(live, stand, "rev-b", "rev-a") == stand

    for rel, rows, version in (
        ("runtime/events.db", 3, 0),
        ("runtime/op_events.db", 2, 1),
        (".spec-editor/validation-requests.sqlite3", 4, 99),
    ):
        con = sqlite3.connect(stand / rel)
        assert con.execute("SELECT count(*) FROM t").fetchone()[0] == rows
        assert con.execute("PRAGMA user_version").fetchone()[0] == version
        con.close()

    copy = stand / ".spec-editor" / "validation-requests.sqlite3"
    copy_before = copy.read_bytes()
    runtime_stores._verified.clear()
    with pytest.raises(StoreVersionError) as err:
        runtime_stores.ensure_store_version(
            copy, runtime_stores.VALIDATION_STORE_VERSION
        )
    assert copy.name in str(err.value)
    assert "99" in str(err.value)
    assert copy.read_bytes() == copy_before

    for path, content in before.items():
        assert path.read_bytes() == content


def _slow_validate():
    import time

    time.sleep(0.2)
    return {"errors": [], "warnings": []}


@verifies("COM-2038.run_continuous_validation", note="run_at, started_at, duration_s.")
def test_validation_record_run_at_duration(bound_project):
    """The record carries run_at (tick time), the start time of the run and duration_s."""
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.mcp.continuous_validation import (
        CONTINUOUS_VALIDATION_KIND,
        run_continuous_validation,
    )

    tick = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    payload = run_continuous_validation(
        bound_project,
        metrics=_empty_quality,
        validate=_slow_validate,
        tick_at=tick,
    )
    assert payload["run_at"] == tick.isoformat()
    started = datetime.fromisoformat(payload["started_at"])
    assert started.tzinfo is not None and started >= tick
    assert payload["duration_s"] >= 0.2
    records = list(
        JournalReader(bound_project).iter_events(kinds=[CONTINUOUS_VALIDATION_KIND])
    )
    assert len(records) == 1
    for field in ("run_at", "started_at", "duration_s"):
        assert records[0].payload[field] == payload[field]


@verifies(
    "COM-2038.run_continuous_validation", note="a 5 s CPU burn does not stall sweeps."
)
def test_validation_does_not_block_engine(bound_project):
    """A sweep overlapping a 5 s CPU-burning validation takes at most twice the median sweep."""
    import statistics
    import threading
    import time
    from datetime import UTC, datetime, timedelta

    from src.mcp.continuous_validation import run_continuous_validation

    def sweep() -> float:
        began = time.perf_counter()
        sum(i * i for i in range(200_000))
        return time.perf_counter() - began

    baseline = statistics.median(sweep() for _ in range(15))

    def validate():
        end = time.monotonic() + 5
        while time.monotonic() < end:  # CPU burn
            sum(i * i for i in range(10_000))
        return {"errors": [], "warnings": []}

    worker = threading.Thread(
        target=run_continuous_validation,
        args=(bound_project,),
        kwargs={
            "metrics": lambda: {"metrics": {}, "breached": []},
            "validate": validate,
            "tick_at": datetime.now(UTC) - timedelta(hours=3),
        },
    )
    worker.start()
    time.sleep(0.5)  # the child is burning now
    overlapping = [sweep() for _ in range(15)]
    worker.join()
    assert max(overlapping) <= max(2 * baseline, 0.05)


@verifies(
    "COM-2038.run_continuous_validation",
    note="a silent child is stopped; failed record with cause.",
)
def test_validation_child_timeout(bound_project, monkeypatch):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k test_validation_child_timeout"""
    import functools
    import time
    from datetime import UTC, datetime, timedelta

    from src.journal.reader import JournalReader
    from src.mcp import continuous_validation as cv

    hang = functools.partial(time.sleep, 60)
    monkeypatch.setattr(cv, "_child_timeout_s", lambda _path: 0.5)
    tick = datetime.now(UTC).replace(microsecond=0) - timedelta(hours=2)
    began = time.monotonic()
    payload = cv.run_continuous_validation(
        bound_project,
        metrics=dict,
        validate=hang,
        tick_at=tick,
    )
    assert time.monotonic() - began < 20
    assert "did not answer within 0.5 s" in payload["failed"]
    assert payload["run_at"] == tick.isoformat()
    assert payload["duration_s"] >= 0.5
    records = list(
        JournalReader(bound_project).iter_events(kinds=[cv.CONTINUOUS_VALIDATION_KIND])
    )
    assert len(records) == 1
    assert records[0].payload["failed"] == payload["failed"]


_REPO_ROOT = Path(__file__).resolve().parents[2]


@verifies("COM-609", "COM-2753.name_port_holder")
@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_linux_port_holder_survives_unreadable_descriptor(monkeypatch, error):
    from types import SimpleNamespace

    from src.mcp import supervisor

    monkeypatch.setattr(supervisor, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(
        supervisor,
        "Path",
        lambda path: SimpleNamespace(
            exists=lambda: path == "/proc/net/tcp",
            read_text=lambda: (
                "header\n0: 0100007F:1F90 00000000:0000 0A 0 0 0 0 0 123\n"
            ),
        ),
    )

    @contextlib.contextmanager
    def descriptors(path):
        assert path == "/proc/42/fd"
        yield iter([SimpleNamespace(path="closed"), SimpleNamespace(path="listener")])

    def readlink(path):
        if path == "closed":
            raise error(path)
        return "socket:[123]"

    monkeypatch.setattr(
        supervisor,
        "os",
        SimpleNamespace(
            listdir=lambda path: ["42"], scandir=descriptors, readlink=readlink
        ),
    )
    assert supervisor._listener_pid(8080) == 42


@verifies("COM-609", "COM-2753.name_port_holder", "COM-2817")
def test_linux_port_holder_reads_proc_cmdline(monkeypatch):
    from types import SimpleNamespace

    from src.mcp import supervisor

    monkeypatch.setattr(supervisor, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(supervisor, "_listener_pid", lambda port: 42)
    monkeypatch.setattr(
        supervisor,
        "Path",
        lambda path: SimpleNamespace(
            read_bytes=lambda: (
                b"/usr/bin/python3\x00-c\x00serve()\x00-p\x00/tmp/proj\x00"
                if path == "/proc/42/cmdline"
                else (_ for _ in ()).throw(FileNotFoundError(path))
            )
        ),
    )

    def _forbid_subprocess(*_args, **_kwargs):
        raise AssertionError("ps must not be invoked on Linux")

    monkeypatch.setattr(supervisor.subprocess, "run", _forbid_subprocess)
    assert supervisor.find_port_holder(8080) == (
        42,
        "/usr/bin/python3 -c serve() -p /tmp/proj",
    )


@contextlib.contextmanager
def _port_holder(project):
    """A real process listening on a loopback port, started with ``-p project``."""
    code = (
        "import socket, time; s = socket.socket(); s.bind(('127.0.0.1', 0)); "
        "s.listen(); print(s.getsockname()[1], flush=True); time.sleep(300)"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", code, "-p", str(project)],
        stdout=subprocess.PIPE,
        text=True,
    )
    # Reaped as soon as it exits: a zombie would still look like a live process.
    reaper = threading.Thread(target=holder.wait, daemon=True)
    try:
        port = int(holder.stdout.readline())
        reaper.start()
        yield holder, port
    finally:
        holder.kill()
        holder.wait(10)
        holder.stdout.close()


@verifies(
    "COM-2753.name_port_holder",
    "COM-2817",
    note="the start failure of a held port names the holder.",
)
def test_start_names_port_holder(bound_project):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k start_names_port_holder"""
    shutil.copy(
        _REPO_ROOT / "data" / "methodologies" / "waterfall.yaml",
        bound_project / "methodology.yaml",
    )
    with _port_holder(bound_project) as (holder, port):
        if sys.platform.startswith("linux"):
            command = " ".join(
                part.decode("utf-8", errors="replace")
                for part in Path(f"/proc/{holder.pid}/cmdline")
                .read_bytes()
                .split(b"\x00")
                if part
            )
        else:
            command = subprocess.run(
                ["ps", "-ww", "-o", "command=", "-p", str(holder.pid)],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        start = (
            "from src.mcp.server import mcp_server; "
            f"mcp_server(path={str(bound_project)!r}, transport='http', "
            f"port={port}, key='t')"
        )
        done = subprocess.run(
            [sys.executable, "-c", start],
            cwd=bound_project,
            env={**os.environ, "PYTHONPATH": str(_REPO_ROOT)},
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert done.returncode == 1, done.stderr
        failure = done.stderr.partition("[spec-editor] startup failed: ")[2]
        assert f"pid {holder.pid}: {command}" in failure, done.stderr
        assert (
            holder.poll() is None
        )  # the server names it; stopping is the supervisor's


#: A module lock with no after-fork reset: a forked child would inherit it held.
_CHILD_PROBE_LOCK = threading.Lock()


def _open_files_among(paths):
    """The ``paths`` this process holds a descriptor of."""
    import os

    wanted = {(os.stat(p).st_dev, os.stat(p).st_ino): p for p in paths}
    held = set()
    for fd in range(4096):
        try:
            stat = os.fstat(fd)
        except OSError:
            continue
        if (stat.st_dev, stat.st_ino) in wanted:
            held.add(wanted[stat.st_dev, stat.st_ino])
    return sorted(held)


def _probe_validation_child(root, databases):
    """The child's validation: take the lock, report, then wait for the parent's rebind."""
    import os
    import time
    from pathlib import Path

    if not _CHILD_PROBE_LOCK.acquire(timeout=5):
        raise RuntimeError("the child inherited a lock held by a parent thread")
    _CHILD_PROBE_LOCK.release()
    report = {"pid": os.getpid(), "held": _open_files_among(databases)}
    (Path(root) / "probe.tmp").write_text(json.dumps(report), encoding="utf-8")
    (Path(root) / "probe.tmp").rename(Path(root) / "probe.json")
    deadline = time.monotonic() + 60
    while not (Path(root) / "rebound").exists():
        if time.monotonic() > deadline:
            raise RuntimeError("the parent never rebound its port")
        time.sleep(0.05)
    return {"errors": [], "warnings": []}


def _empty_quality():
    return {"metrics": {}, "breached": []}


@verifies(
    "COM-2751.spawn_validation_child",
    note="the child inherits no held lock, listening socket or journal database.",
)
def test_validation_child_thread_lock(bound_project):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k validation_child_thread_lock"""
    import functools
    import os
    import socket
    import time
    from datetime import UTC, datetime, timedelta

    from src.journal import store
    from src.mcp import continuous_validation as cv

    journal = store.connect(bound_project)  # held open by the parent
    journal.execute("SELECT count(*) FROM sqlite_master").fetchone()
    databases = [str(store.db_path(bound_project))]
    assert _open_files_among(databases) == databases  # the check sees an open one

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = listener.getsockname()[1]

    lock_held, release = threading.Event(), threading.Event()

    def hold():
        with _CHILD_PROBE_LOCK:
            lock_held.set()
            release.wait(120)

    outcome: dict = {}

    def run():
        outcome["payload"] = cv.run_continuous_validation(
            bound_project,
            metrics=_empty_quality,
            validate=functools.partial(
                _probe_validation_child, str(bound_project), databases
            ),
            tick_at=datetime.now(UTC) - timedelta(hours=2),
        )

    holder = threading.Thread(target=hold)
    holder.start()
    runner = threading.Thread(target=run)
    probe = bound_project / "probe.json"
    try:
        assert lock_held.wait(5)
        runner.start()
        deadline = time.monotonic() + 90
        while not probe.exists() and runner.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert probe.exists(), outcome.get("payload")
        listener.close()
        with socket.socket() as again:  # refused while any process still listens
            again.bind(("127.0.0.1", port))
            again.listen()
        assert runner.is_alive()  # the child was still running during the rebind
        (bound_project / "rebound").touch()
        runner.join(120)
        assert holder.is_alive()  # the lock stayed held until the run returned
    finally:
        listener.close()
        (bound_project / "rebound").touch()
        release.set()
        holder.join(6)
        if runner.ident is not None:
            runner.join(120)
    assert "failed" not in outcome["payload"], outcome["payload"].get("failed")
    report = json.loads(probe.read_text(encoding="utf-8"))
    assert report["pid"] != os.getpid()
    assert report["held"] == []


@verifies(
    "COM-2752.bind_child_to_parent",
    note="a parent killed during the work takes its validation child with it.",
)
def test_validation_child_dies_with_parent(tmp_path):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k validation_child_dies_with_parent"""
    import os
    import signal
    import time

    # The work reports its own pid, so the kill lands while it is running.
    running = tmp_path / "work-running"
    work = (
        "import os, time\n"
        f"with open({str(running) + '.tmp'!r}, 'w') as out: out.write(str(os.getpid()))\n"
        f"os.replace({str(running) + '.tmp'!r}, {str(running)!r})\n"
        "time.sleep(120)\n"
    )
    script = (
        "import functools\n"
        "from src.mcp import continuous_validation as cv\n"
        "if __name__ == '__main__':\n"
        f"    cv._run_in_child(functools.partial(exec, {work!r}), 300)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", script], cwd=_REPO_ROOT)
    child_pid, alive = None, True
    try:
        deadline = time.monotonic() + 60
        while (
            not running.exists()
            and parent.poll() is None
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)
        assert running.exists(), f"the work never ran; parent exit {parent.poll()}"
        child_pid = int(running.read_text())
        os.kill(child_pid, 0)  # alive while the parent lives
        assert child_pid != parent.pid
        parent.send_signal(signal.SIGKILL)
        parent.wait(10)
        deadline = time.monotonic() + 15
        while alive and time.monotonic() < deadline:
            try:
                os.kill(child_pid, 0)
                time.sleep(0.2)
            except ProcessLookupError:
                alive = False
        assert not alive
    finally:
        parent.kill()
        parent.wait(10)
        if child_pid is not None and alive:
            with contextlib.suppress(ProcessLookupError):
                os.kill(child_pid, signal.SIGKILL)


@verifies(
    "COM-2754.derive_run_limit",
    note="the limit follows the measured successful durations in the journal.",
)
def test_run_limit_follows_measured(bound_project):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k run_limit_follows_measured"""
    from src.mcp import continuous_validation as cv
    from src.tracing import emit_op_event

    def record(duration_s, **extra):
        emit_op_event(
            cv.CONTINUOUS_VALIDATION_KIND,
            "info",
            cv.CONTINUOUS_VALIDATION_KIND,
            {"duration_s": duration_s, **extra},
            project_path=bound_project,
            element_id="COM-2038",
            operation="run_continuous_validation",
            delivery=True,
        )

    def limit():
        return cv._child_timeout_s(bound_project)

    factor, window = cv.CHILD_TIMEOUT_FACTOR, cv.CHILD_TIMEOUT_HISTORY
    assert limit() is None  # nothing measured yet
    record(900.0, failed="TimeoutError: stopped")
    assert limit() is None  # a stopped run is not a measurement
    record(10.0)
    assert limit() == 10.0 * factor
    record(40.0)
    assert limit() == 40.0 * factor
    record(900.0, failed="TimeoutError: stopped")
    record(5.0)
    assert limit() == 40.0 * factor  # the longest, not the latest
    record(70.0)
    assert limit() == 70.0 * factor
    for _ in range(window - 1):
        record(2.0)
    for _ in range(window):
        record(900.0, failed="RuntimeError: x")
    assert limit() == 70.0 * factor  # failed runs take no place in the window
    record(2.0)
    assert limit() == 2.0 * factor  # an older measurement leaves the window


@verifies(
    "COM-2753.name_port_holder",
    note="the supervisor stops its own leftover holder before the next start; a foreign one stays.",
)
@pytest.mark.parametrize("leftover", [True, False], ids=["leftover", "foreign"])
def test_supervisor_stops_port_holder(bound_project, tmp_path_factory, leftover):
    """@implements pytest -q -rA tests/mcp/test_validation_requests.py -k supervisor_stops_port_holder"""
    from src.config.project_registry import record_project_port, registry_home
    from src.mcp.restart import RestartConfig
    from src.mcp.supervisor import run_supervisor

    owner = bound_project if leftover else tmp_path_factory.mktemp("other-installation")
    seen = bound_project / "holder-at-start.txt"
    # Stands for the server: records whether the holder still runs when it is started.
    server = (
        "import os, pathlib, sys\n"
        "try:\n"
        "    os.kill(int(sys.argv[2]), 0)\n"
        "    state = 'alive'\n"
        "except ProcessLookupError:\n"
        "    state = 'exited'\n"
        "pathlib.Path(sys.argv[1]).write_text(state)\n"
    )
    with _port_holder(owner) as (holder, port):
        record_project_port(registry_home(), "t", "mcp", port)
        result = run_supervisor(
            [sys.executable, "-c", server, str(seen), str(holder.pid)],
            project_path=bound_project,
            config=RestartConfig(max_crashes=0),
        )
        assert result.codes == [0]
        assert seen.read_text() == ("exited" if leftover else "alive")
        assert (holder.poll() is None) is not leftover
