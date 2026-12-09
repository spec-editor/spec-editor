""""""

import json

from src.journal.tool_usage import tool_usage
from src.journal.writer import JournalWriter
from src.tracing import implements_module

implements_module("COM-1048", note="tool_usage per role x tool.")


def test_tool_usage_per_role_tool(tmp_path):
    w = JournalWriter(tmp_path)
    for dur in (10, 30):
        w.append(
            "mcp/tool_called",
            {
                "tool": "read_element",
                "role": "analyst",
                "task_id": "T1",
                "duration_ms": dur,
                "ok": True,
                "kind": "read",
            },
            agent="analyst",
            elements=["COM-1"],
        )
    w.append(
        "llm/call-finished",
        {
            "role": "analyst",
            "prompt_tokens": 5,
            "completion_tokens": 5,
            "cost_usd": 0.5,
        },
        agent="analyst",
    )
    w.append(
        "task/done",
        {
            "task_id": "T1",
            "run_log": {
                "prompt_tokens": 1,
                "completion_tokens": 2,
                "total_cost_usd": 0.1,
            },
        },
    )
    d = tmp_path / "logs" / "llm-runs" / "coder"
    d.mkdir(parents=True)
    (d / "R1.jsonl").write_text(
        json.dumps(
            {
                "ts": "2999-01-01T00:00:00Z",
                "kind": "tool",
                "role": "coder",
                "run_id": "R1",
                "task_id": "T1",
                "tool": "write_element",
                "ok": True,
            }
        )
        + "\n"
    )
    out = tool_usage(
        tmp_path, since="2000-01-01T00:00:00Z", until="3000-01-01T00:00:00Z"
    )
    rows = {(r["role"], r["tool"]): r for r in out["tools"]}
    assert rows[("analyst", "read_element")]["calls"] == 2
    assert rows[("analyst", "read_element")]["read_share"] == 1.0
    assert rows[("coder", "write_element")]["p50_ms"] is None
    role = {r["role"]: r for r in out["roles"]}["analyst"]
    assert role["tokens"] == 10 and role["cost_usd"] == 0.5
    assert {r["role"]: r for r in out["roles"]}["coder"]["tokens"] is None
    task = out["tasks"][0]
    assert task["calls"] == 3 and task["tokens"] == 3 and task["cost_usd"] == 0.1
    assert out["top_elements"][0] == {"element": "COM-1", "reads": 2}
