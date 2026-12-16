""""""

from __future__ import annotations

import builtins
from pathlib import Path

import pytest

from src import profiling
from src.mcp import server as srv
from src.tracing import implements_module, verifies

implements_module(
    "COM-1452", note="capture_profile targets and profile MCP tool schemas."
)


def test_capture_profile_targets_from_server_processes(
    tmp_path: Path, monkeypatch
) -> None:
    servers = [
        {
            "pid": 11,
            "age_seconds": 5.0,
            "parent_alive": True,
            "command": "python -m src.main mcp",
            "ppid": 1,
        },
        {
            "pid": 12,
            "age_seconds": 3.0,
            "parent_alive": True,
            "command": "python -m src.main mcp --green-stand",
            "ppid": 1,
        },
    ]
    monkeypatch.setattr(
        "src.mcp.server_processes.servers_for_project_path",
        lambda path: {"servers": servers, "warning": None},
    )
    opened: list[str] = []
    real_open = builtins.open
    monkeypatch.setattr(
        builtins,
        "open",
        lambda f, *a, **k: (opened.append(str(f)), real_open(f, *a, **k))[1],
    )
    targets = profiling.list_profile_targets(tmp_path)
    assert [(t["pid"], t["role"]) for t in targets] == [
        (11, "control-server"),
        (12, "green-stand"),
    ]
    monkeypatch.setattr("os.getpid", lambda: 12)
    monkeypatch.setattr(profiling, "sample_threads", lambda d: {"profiles": []})
    monkeypatch.setattr(profiling, "persist_profile", lambda *a, **k: {"pid": k["pid"]})
    assert profiling.capture_profile(tmp_path, "green-stand", duration=1)["pid"] == 12
    assert not any("local.yaml" in f for f in opened)


@pytest.mark.parametrize(
    "tool", ["profile_list", "profile_get", "profile_summary", "profile_capture"]
)
def test_profile_tools_unknown_argument_refused(tool: str) -> None:
    schema = srv._PROFILE_TOOL_SCHEMAS[tool]["inputSchema"]
    assert schema["additionalProperties"] is False
    assert srv._is_read_tool(tool) == (tool != "profile_capture")


@verifies("COM-1454")
def test_capture_profile_one_event_one_artefact_at_running_revision(
    tmp_path: Path, monkeypatch
) -> None:
    """"""
    from src import profiling, tracing
    from src.mcp import server

    monkeypatch.setattr(server, "_LOADED_REVISION", "loaded-rev")
    tracing.bind_process_project(tmp_path)
    meta = profiling.persist_profile(
        tmp_path, {"profiles": []}, process="api", duration=1.0, stem="p1"
    )
    assert meta["revision"] == "loaded-rev"
    files = list(profiling._profiles_dir(tmp_path).iterdir())
    assert [f.name for f in files] == ["p1.speedscope.json"]
    listed = profiling.list_profiles(tmp_path)
    assert len(listed) == 1 and listed[0]["revision"] == "loaded-rev"


@verifies("COM-3059")
def test_profile_summary_by_thread_and_function(tmp_path: Path) -> None:
    import json

    from src import tracing
    from src.config.methodology import Methodology
    from src.mcp.server_handler import MCPHandler

    (tmp_path / "methodology.yaml").write_text(
        Methodology(name="sample", version="1.0").model_dump_yaml()
        if hasattr(Methodology, "model_dump_yaml")
        else "name: sample\nversion: '1.0'\naspects: []\n"
    )
    tracing.bind_process_project(tmp_path)
    speedscope = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared": {
            "frames": [
                {"name": "main", "file": "app.py", "line": 1},
                {"name": "compute", "file": "worker.py", "line": 10},
                {"name": "compute", "file": "worker.py", "line": 14},
                {"name": "io_wait", "file": "net.py", "line": 5},
            ]
        },
        "profiles": [
            {
                "type": "sampled",
                "name": "worker-1",
                "unit": "seconds",
                "startValue": 0,
                "endValue": 1,
                "samples": [
                    [0, 1],
                    [0, 2],
                    [0, 3],
                ],
                "weights": [0.1, 0.1, 0.1],
            },
            {
                "type": "sampled",
                "name": "worker-2",
                "unit": "seconds",
                "startValue": 0,
                "endValue": 1,
                "samples": [
                    [0, 3],
                ],
                "weights": [0.1],
            },
        ],
    }
    profiling.persist_profile(
        tmp_path,
        speedscope,
        process="sample-proc",
        duration=1.0,
        stem="p-sum",
    )

    summary = profiling.summarize_profile(tmp_path, "p-sum")
    assert summary["id"] == "p-sum"
    assert summary["total_samples"] == 4
    assert summary["by_thread"] == [
        {"thread": "worker-1", "samples": 3, "share": 0.75},
        {"thread": "worker-2", "samples": 1, "share": 0.25},
    ]
    by_fn = {row["function"]: row for row in summary["by_function"]}
    assert set(by_fn) == {"main", "compute", "io_wait"}
    assert by_fn["compute"]["samples"] == 2
    assert by_fn["compute"]["share"] == 0.5
    assert by_fn["compute"]["self_samples"] == 2
    assert by_fn["compute"]["self_share"] == 0.5
    assert by_fn["io_wait"]["samples"] == 2
    assert by_fn["io_wait"]["self_samples"] == 2
    assert by_fn["main"]["samples"] == 4
    assert by_fn["main"]["share"] == 1.0
    assert by_fn["main"]["self_samples"] == 0
    assert by_fn["main"]["self_share"] == 0.0

    handler = MCPHandler(project_path=tmp_path, writable=False)
    listed = handler.handle_request("tools/list")
    tools_by_name = {t["name"]: t for t in listed["tools"]}
    assert "profile_summary" in tools_by_name
    assert tools_by_name["profile_summary"]["annotations"]["readOnlyHint"] is True

    call_result = handler.handle_request(
        "tools/call",
        {"name": "profile_summary", "arguments": {"profile_id": "p-sum"}},
    )
    assert not call_result.get("isError")
    payload = json.loads(call_result["content"][0]["text"])
    assert payload == summary

    with pytest.raises(ValueError, match="Unknown profile id"):
        profiling.summarize_profile(tmp_path, "missing-id")
