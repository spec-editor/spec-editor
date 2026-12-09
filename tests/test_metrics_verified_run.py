"""Verified (run): partial invalidation per revision and the run_metrics fields.

REQ-105 AC-1: deploy r1, ok events for A and B, code/changed for A in r2,
deploy r2 -> A unverified, B verified.
CON-059 AC-2: run_metrics scoped to an aspect returns the dashboard figures,
``*`` the whole-model ones.



"""

from __future__ import annotations

import asyncio

from src.agents.tools import run_metrics_tool
from src.journal.store import append_op_event
from src.journal.writer import JournalWriter
from src.mcp.metrics import compute_metrics
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies

implements_module("REQ-105", "CON-059")


HOST = "HOST-local"


def _el(eid, aspect, status=ElementStatus.REVIEWED):
    return Element(
        id=eid, aspect=aspect, element_type="requirement", title=eid, status=status
    )


def _ok(project, element_id, ts, *, origin="live"):
    append_op_event(
        project,
        {
            "ts": ts,
            "element_id": element_id,
            "operation": "run",
            "event": "op/done",
            "level": "info",
            "message": "run",
            "run_id": "r",
            "outcome": "ok",
            "host": HOST,
            "origin": origin,
        },
    )


def _deploy(journal, revision, ts):
    journal.append(
        "host/deployed",
        {"host": HOST, "commit": f"c{revision}abcdef0", "deployed_at": ts},
        ts=ts,
    )


def _project(tmp_path):
    """A and B each @implements one operation in their own file; REQ-901 has none."""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-901", "modules"))
    store.write_element(_el("MOD-902", "modules", ElementStatus.DRAFT))
    store.write_element(_el("REQ-901", "requirements"))
    src = tmp_path / "src"
    src.mkdir()
    for name, eid in (("mod_a.py", "MOD-901"), ("mod_b.py", "MOD-902")):
        (src / name).write_text(
            f'@implements("{eid}.run")\ndef run():\n    pass\n', encoding="utf-8"
        )
    journal = JournalWriter(tmp_path)
    _deploy(journal, 1, "2026-10-07T10:00:00.000Z")
    _ok(tmp_path, "MOD-901.run", "2026-10-07T10:05:00+00:00")
    _ok(tmp_path, "MOD-902.run", "2026-10-07T10:05:00+00:00")
    journal.append(
        "code/changed",
        {"commit": "c2abcdef0", "files": ["src/mod_a.py"]},
        ts="2026-10-07T10:07:00.000Z",
    )
    _deploy(journal, 2, "2026-10-07T10:10:00.000Z")
    return store


@verifies("REQ-105")
def test_verified_run_revision_invalidation_only_for_changed_elements(tmp_path):
    """"""
    store = _project(tmp_path)

    mods = {
        c.aspect_id: c for c in compute_metrics(store, host=HOST).coverage_by_aspect
    }["modules"]
    assert mods.verified_run_ratio == 0.5  # B verified, A invalidated by r2
    assert mods.verified_run_unverified_since.revision == "c2abcde"
    assert mods.verified_run_unverified_since.element_ids == ["MOD-901"]

    # An ok event of A after r2 reached the host verifies it again.
    _ok(tmp_path, "MOD-901.run", "2026-10-07T10:15:00+00:00")
    mods = {
        c.aspect_id: c for c in compute_metrics(store, host=HOST).coverage_by_aspect
    }["modules"]
    assert mods.verified_run_ratio == 1.0
    assert mods.verified_run_unverified_since is None


@verifies("CON-059")
def test_run_metrics_verified_run_revision_fields_per_aspect_and_whole_model(tmp_path):
    """"""
    store = _project(tmp_path)

    mods = asyncio.run(run_metrics_tool(store, HOST, "modules"))
    assert mods["host"] == HOST
    assert mods["requirements"] == 2
    assert mods["reviewed_ratio"] == 0.5
    assert mods["verified_design_ratio"] == 0.0
    assert mods["verified_run_ratio"] == 0.5
    assert mods["verified_run_na"] is False
    assert mods["verified_run_unverified_since"] == {
        "revision": "c2abcde",
        "element_ids": ["MOD-901"],
    }

    reqs = asyncio.run(run_metrics_tool(store, HOST, "requirements"))
    assert reqs["requirements"] == 1
    assert reqs["verified_run_na"] is True
    assert reqs["verified_run_ratio"] is None

    whole = asyncio.run(run_metrics_tool(store, HOST, "*"))
    assert whole["requirements"] == 3
    assert whole["reviewed_ratio"] == 0.6667
    assert whole["verified_run_ratio"] == 0.5
    assert whole["verified_run_na"] is False
    assert whole["verified_run_unverified_since"]["element_ids"] == ["MOD-901"]


@verifies("REQ-105")
def test_verified_run_revision_element_set_from_logged_addresses(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-011", "modules"))
    store.write_element(_el("MOD-004", "modules"))
    store.write_element(_el("REQ-901", "requirements"))
    _ok(tmp_path, "MOD-011.read_element", "2026-10-07T10:05:00+00:00")

    cov = {c.aspect_id: c for c in compute_metrics(store, host=HOST).coverage_by_aspect}
    assert cov["modules"].verified_run_ratio == 1.0  # MOD-011 counted, MOD-004 n/a
    assert cov["modules"].verified_run_na is False
    assert cov["requirements"].verified_run_ratio is None
    assert cov["requirements"].verified_run_na is True


@verifies("REQ-106", note='no code/changed snapshot -> "unknown", never 0.')
def test_verified_run_revision_unknown_without_snapshot(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-011", "modules"))
    _ok(tmp_path, "MOD-011.read_element", "2026-10-07T10:05:00+00:00")
    _ok(tmp_path, "MOD-011.read_element", "2026-10-07T10:06:00+00:00")
    store.write_element(_el("MOD-012", "modules"))
    append_op_event(
        tmp_path,
        {
            "ts": "2026-10-07T10:07:00+00:00",
            "element_id": "MOD-012.x",
            "operation": "x",
            "event": "op/done",
            "level": "info",
            "message": "x",
            "run_id": "r",
            "outcome": "error:ValueError",
            "host": HOST,
            "origin": "live",
        },
    )
    mods = {
        c.aspect_id: c for c in compute_metrics(store, host=HOST).coverage_by_aspect
    }["modules"]
    assert mods.verified_run_unverified_since.revision == "unknown"


@verifies("REQ-105", note="partial invalidation keeps B, drops A until a new ok event.")
def test_verified_run_revision_event_before_change_or_undeployed_does_not_count(
    tmp_path,
):
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("MOD-901", "modules"))
    store.write_element(_el("MOD-902", "modules"))
    src = tmp_path / "src"
    src.mkdir()
    for name, eid in (("mod_a.py", "MOD-901"), ("mod_b.py", "MOD-902")):
        (src / name).write_text(
            f'@implements("{eid}.run")\ndef run():\n    pass\n', encoding="utf-8"
        )
    journal = JournalWriter(tmp_path)
    _deploy(journal, 1, "2026-10-07T10:00:00.000Z")
    _ok(tmp_path, "MOD-901.run", "2026-10-07T10:05:00+00:00")
    _ok(tmp_path, "MOD-902.run", "2026-10-07T10:05:00+00:00")
    journal.append(
        "code/changed",
        {"commit": "c2abcdef0", "files": ["src/mod_a.py"]},
        ts="2026-10-07T10:07:00.000Z",
    )

    def _mods():
        cov = compute_metrics(store, host=HOST).coverage_by_aspect
        return {c.aspect_id: c for c in cov}["modules"]

    # r2 not deployed yet: A is unverified, B keeps its earlier event.
    assert _mods().verified_run_ratio == 0.5
    assert _mods().verified_run_unverified_since.element_ids == ["MOD-901"]

    # r2 deployed; an ok event older than the deploy still does not verify A.
    _deploy(journal, 2, "2026-10-07T10:10:00.000Z")
    _ok(tmp_path, "MOD-901.run", "2026-10-07T10:08:00+00:00")
    assert _mods().verified_run_ratio == 0.5
    assert _mods().verified_run_unverified_since.element_ids == ["MOD-901"]


@verifies("REQ-105", note="no operation in the set -> empty ratio flagged n/a.")
def test_verified_run_revision_na_when_no_operations_anywhere(tmp_path):
    """"""
    store = FilesystemStorage(tmp_path)
    store.write_element(_el("REQ-901", "requirements"))

    cov = {c.aspect_id: c for c in compute_metrics(store, host=HOST).coverage_by_aspect}
    assert cov["requirements"].verified_run_ratio is None
    assert cov["requirements"].verified_run_na is True
    assert cov["requirements"].verified_run_unverified_since is None

    whole = asyncio.run(run_metrics_tool(store, HOST, "*"))
    assert whole["verified_run_ratio"] is None
    assert whole["verified_run_na"] is True
    assert whole["verified_run_unverified_since"] is None
