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


@pytest.mark.parametrize("tool", ["profile_list", "profile_get", "profile_capture"])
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
