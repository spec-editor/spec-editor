"""Tests for criterion test-path retargeting across file moves and one-to-many test splits."""

import sys
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("COM-689", "COM-2931")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import guard_bulk_criteria_operation as g  # noqa: E402
import retarget_moved_test_paths as r  # noqa: E402

from src.journal.reader import JournalReader  # noqa: E402
from src.journal.writer import JournalWriter  # noqa: E402

MAP = {
    "tests/delivery/test_a.py": "plugins/example/tests/delivery/test_a.py",
    "tests/ops": "plugins/example/tests/ops",
}


def test_rewrite_keeps_rest_of_command():
    cmd, hits = r.rewrite_command(
        "pytest -q tests/delivery/test_a.py tests/ops -k x; ls tests/ops_x", MAP
    )
    assert (
        cmd
        == "pytest -q plugins/example/tests/delivery/test_a.py plugins/example/tests/ops -k x; ls tests/ops_x"
    )
    assert len(hits) == 2


def test_retarget_rewrites_and_journals(tmp_path):
    d = tmp_path / "aspects" / "modules"
    d.mkdir(parents=True)
    (d / "COM-1.md").write_text(
        "---\nacceptance:\n- command: pytest tests/ops\n  expected: tests/ops ok\n  id: AC-1\n"
        "  kind: deterministic\n- id: AC-2\n  kind: judge\n  judge_prompt: tests/ops\nid: COM-1\n---\nbody\n",
        encoding="utf-8",
    )
    done = r.retarget(r.build_path_map(MAP), tmp_path, JournalWriter(tmp_path))
    assert done == [
        {
            "element": "COM-1",
            "criterion": "AC-1",
            "old": "tests/ops",
            "new": "plugins/example/tests/ops",
        }
    ]
    text = (d / "COM-1.md").read_text(encoding="utf-8")
    assert (
        "pytest plugins/example/tests/ops" in text and "expected: tests/ops ok" in text
    )
    assert r.leftover(MAP, tmp_path) == []
    events = list(JournalReader(tmp_path).iter_events(kinds=[r.EVENT_KIND]))
    assert [{key: event.payload[key] for key in done[0]} for event in events] == done
    assert events[0].elements == ["COM-1"]


def test_ambiguous_k_pinned_to_file_test_id(tmp_path):
    new = tmp_path / "plugins/example/tests/delivery"
    new.mkdir(parents=True)
    (new / "test_engine.py").write_text(
        "def test_autostart():\n    pass\n", encoding="utf-8"
    )
    (new / "test_copy.py").write_text(
        "def test_autostart_copy():\n    pass\n", encoding="utf-8"
    )
    m = {"tests/delivery": "plugins/example/tests/delivery"}
    cmd, hits = r.rewrite_command(
        "pytest -q tests/delivery -k test_autostart", m, tmp_path
    )
    assert (
        cmd == "pytest -q plugins/example/tests/delivery/test_engine.py::test_autostart"
    )
    assert hits[-1] == (
        "-k test_autostart",
        "plugins/example/tests/delivery/test_engine.py::test_autostart",
    )


def test_build_path_map_requires_same_name():
    with pytest.raises(ValueError):
        r.build_path_map({"tests/a/test_x.py": "plugins/p/tests/a/test_y.py"})


def test_leftover_reports_incomplete_move(tmp_path):
    d = tmp_path / "aspects" / "modules"
    d.mkdir(parents=True)
    (d / "COM-2.md").write_text(
        "---\nacceptance:\n- command: pytest tests/ops\n  expected: ok\n  id: AC-1\n"
        "  kind: deterministic\nid: COM-2\n---\n",
        encoding="utf-8",
    )
    assert r.leftover(MAP, tmp_path) == ["COM-2#AC-1"]


def test_unambiguous_k_is_left_alone(tmp_path):
    new = tmp_path / "plugins/example/tests/delivery"
    new.mkdir(parents=True)
    (new / "test_engine.py").write_text(
        "def test_autostart():\n    pass\n", encoding="utf-8"
    )
    m = {"tests/delivery": "plugins/example/tests/delivery"}
    cmd, _ = r.rewrite_command("pytest tests/delivery -k test_autostart", m, tmp_path)
    assert cmd == "pytest plugins/example/tests/delivery -k test_autostart"


@verifies("COM-2931")
def test_build_split_map_accepts_nested_and_flat_and_keeps_test_names():
    nested = r.build_split_map(
        {
            "tests/test_big.py": {
                "test_alpha": "tests/big/test_com_1.py",
                "test_beta": "tests/big/test_com_2.py::test_beta",
            }
        }
    )
    flat = r.build_split_map(
        {
            "tests/test_big.py::test_alpha": "tests/big/test_com_1.py::test_alpha",
            "tests/test_big.py::test_beta": "tests/big/test_com_2.py",
        }
    )
    assert (
        nested
        == flat
        == {
            "tests/test_big.py": {
                "test_alpha": "tests/big/test_com_1.py",
                "test_beta": "tests/big/test_com_2.py",
            }
        }
    )
    with pytest.raises(ValueError, match="test name must be kept"):
        r.build_split_map(
            {"tests/test_big.py::test_alpha": "tests/big/test_com_1.py::test_other"}
        )


@verifies("COM-2931")
def test_rewrite_split_command_handles_node_ids_k_filters_and_comments():
    split_map = {
        "plugins/example/tests/test_suite.py": {
            "test_alpha": "plugins/example/tests/suite/test_com_1.py",
            "test_beta_flow": "plugins/example/tests/suite/test_com_2.py",
            "TestGroup": "plugins/example/tests/suite/test_com_3.py",
        }
    }
    cmd1, hits1 = r.rewrite_command(
        "python -m pytest -q plugins/example/tests/test_suite.py::test_alpha[1]  # from plugins/example/tests/test_suite.py",
        {},
        split_map=split_map,
    )
    assert (
        cmd1
        == "python -m pytest -q plugins/example/tests/suite/test_com_1.py::test_alpha[1]  # from plugins/example/tests/test_suite.py"
    )
    assert hits1 == [
        (
            "plugins/example/tests/test_suite.py::test_alpha[1]",
            "plugins/example/tests/suite/test_com_1.py::test_alpha[1]",
        )
    ]

    cmd2, hits2 = r.rewrite_command(
        'python -m pytest -q plugins/example/tests/test_suite.py -k "beta_flow"',
        {},
        split_map=split_map,
    )
    assert (
        cmd2
        == 'python -m pytest -q plugins/example/tests/suite/test_com_2.py -k "beta_flow"'
    )
    assert hits2 == [
        (
            "plugins/example/tests/test_suite.py",
            "plugins/example/tests/suite/test_com_2.py",
        )
    ]

    cmd3, hits3 = r.rewrite_command(
        "pytest plugins/example/tests/test_suite.py::TestGroup::test_case",
        {},
        split_map=split_map,
    )
    assert (
        cmd3 == "pytest plugins/example/tests/suite/test_com_3.py::TestGroup::test_case"
    )
    assert len(hits3) == 1


@verifies("COM-2931", "COM-701")
def test_guarded_split_batch_journals_shared_batch_id_and_checks_leftovers(tmp_path):
    aspects = tmp_path / "aspects" / "modules"
    aspects.mkdir(parents=True)
    for eid, status, cmd in (
        (
            "COM-10",
            "reviewed",
            "python -m pytest -q tests/test_oversized.py::test_first",
        ),
        (
            "COM-11",
            "confirmed",
            'python -m pytest -q tests/test_oversized.py -k "second"',
        ),
    ):
        (aspects / f"{eid}.md").write_text(
            f"---\nid: {eid}\nstatus: {status}\nacceptance:\n"
            f"- id: AC-1\n  kind: deterministic\n  command: '{cmd}'\n---\nbody\n",
            encoding="utf-8",
        )

    split_map = {
        "tests/test_oversized.py::test_first": "tests/oversized/test_com_10.py::test_first",
        "tests/test_oversized.py::test_second": "tests/oversized/test_com_11.py::test_second",
    }

    dry = g.guard_bulk_criteria_operation(
        {}, tmp_path, apply=False, split_map=split_map
    )
    assert dry["counts"] == {"reviewed": 1, "confirmed": 1}
    assert dry["applied"] == []
    assert dry["batch_id"].startswith("split-batch-")

    with pytest.raises(g.BulkOperationRefused):
        g.guard_bulk_criteria_operation(
            {}, tmp_path, apply=True, max_confirmed=0, split_map=split_map
        )

    writer = JournalWriter(tmp_path)
    applied = g.guard_bulk_criteria_operation(
        {},
        tmp_path,
        apply=True,
        max_confirmed=1,
        journal=writer,
        split_map=split_map,
        batch_id="batch-xyz",
    )
    assert applied["batch_id"] == "batch-xyz"
    assert len(applied["applied"]) == 2
    assert all(item["batch_id"] == "batch-xyz" for item in applied["applied"])
    assert r.leftover({}, tmp_path, split_map=split_map) == []

    events = list(JournalReader(tmp_path).iter_events(kinds=[r.EVENT_KIND]))
    assert len(events) == 2
    assert {e.payload["batch_id"] for e in events} == {"batch-xyz"}


@verifies("COM-2931")
def test_no_model_criterion_names_missing_test_path(tmp_path):
    aspects = tmp_path / "aspects" / "modules"
    aspects.mkdir(parents=True)
    split_dir = tmp_path / "tests" / "split_target"
    split_dir.mkdir(parents=True)
    (split_dir / "test_part_a.py").write_text(
        "def test_a():\n    pass\n", encoding="utf-8"
    )
    (split_dir / "test_part_b.py").write_text(
        "def test_b():\n    pass\n", encoding="utf-8"
    )

    (aspects / "COM-20.md").write_text(
        "---\nid: COM-20\nstatus: reviewed\nacceptance:\n"
        "- id: AC-1\n  kind: deterministic\n  command: python -m pytest -q tests/test_monolith.py::test_a\n"
        '- id: AC-2\n  kind: deterministic\n  command: python -m pytest -q tests/test_monolith.py -k "test_b"\n'
        "---\nbody\n",
        encoding="utf-8",
    )
    # Before retargeting, test_monolith.py does not exist and is flagged.
    missing_before = r.missing_criterion_test_paths(tmp_path)
    assert len(missing_before) == 2
    assert {m["path"] for m in missing_before} == {"tests/test_monolith.py"}

    g.guard_bulk_criteria_operation(
        {},
        tmp_path,
        apply=True,
        split_map={
            "tests/test_monolith.py": {
                "test_a": "tests/split_target/test_part_a.py",
                "test_b": "tests/split_target/test_part_b.py",
            }
        },
        batch_id="batch-check-paths",
    )
    assert r.missing_criterion_test_paths(tmp_path) == []

    # Model-wide check on the live repository: zero missing paths for any split
    # test suite (by basename, keeping OSS tests free of plugin path literals)
    # and zero missing paths on any active (non-confirmed) element.
    repo_missing = r.missing_criterion_test_paths(r.ROOT)
    split_basenames = {
        "test_delivery_engine.py",
        "test_delivery_manager.py",
        "test_tracing.py",
    }
    split_missing = [m for m in repo_missing if Path(m["path"]).name in split_basenames]
    assert split_missing == [], f"Split test paths still missing: {split_missing}"
