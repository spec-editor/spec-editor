""""""

import pytest

from scripts.release_check_load_p95 import main
from src.journal.load_p95 import load_tool_p95
from src.journal.writer import JournalWriter
from src.tracing import implements_module, verifies

implements_module("REQ-099", note="p95 of the screen-load tools over 30 min.")


@verifies("REQ-099")
def test_load_tool_p95(tmp_path):
    w = JournalWriter(tmp_path)
    for dur in (100, 200, 3000):
        w.append(
            "mcp/tool_called", {"tool": "economy_get", "duration_ms": dur, "ok": True}
        )
    w.append(
        "mcp/tool_called", {"tool": "read_element", "duration_ms": 9999, "ok": True}
    )
    out = load_tool_p95(tmp_path)
    assert out["economy_get"] == {"calls": 3, "p95_ms": 3000.0, "ok": False}
    assert out["inbox"] == {"calls": 0, "p95_ms": None, "ok": True}
    assert "read_element" not in out


@pytest.mark.parametrize("side", ["blue", "candidate"])
@pytest.mark.parametrize("slow_tool", ["list_all_elements", "run_metrics"])
@verifies("REQ-099")
def test_release_report_all_load_tools(tmp_path, capsys, side, slow_tool):
    tools = (
        "economy_get",
        "pool_records_get",
        "agent_health",
        "inbox",
        "list_all_elements",
        "run_metrics",
    )
    for name in ("blue", "candidate"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "project.yaml").write_text(f"key: test-{name}\n")
        writer = JournalWriter(tmp_path / name)
        for tool in tools:
            writer.append(
                "mcp/tool_called",
                {
                    "tool": tool,
                    "duration_ms": 3000 if (name, tool) == (side, slow_tool) else 100,
                    "ok": True,
                },
            )

    assert (
        main(
            [
                "--blue",
                str(tmp_path / "blue"),
                "--candidate",
                str(tmp_path / "candidate"),
            ]
        )
        == 1
    )
    rows = [line.split() for line in capsys.readouterr().out.splitlines()]
    assert {(row[0], row[1]) for row in rows} == {
        (name, tool) for name in ("blue", "candidate") for tool in tools
    }
    assert len(rows) == 12
    for row in rows:
        slow = (row[0], row[1]) == (side, slow_tool)
        assert row[2:8] == [
            "p95",
            "3000" if slow else "100",
            "ms",
            "over",
            "1",
            "calls",
        ]
        assert row[8:] == (["(OVER", "2000", "ms)"] if slow else ["(ok)"])
