""""""

import asyncio
from unittest.mock import MagicMock

from src.agents.tools import capture_requirement_tool
from src.tracing import implements_module

implements_module(
    "COM-1626", note="capture from another workspace's chat writes no source."
)


def _storage(tmp_path):
    s = MagicMock()
    s._project_path = tmp_path
    return s


def test_guard_write_project_foreign_chat_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.agents.tools._guard_write_identity",
        lambda *_: {"message": "project/mismatch"},
    )
    st = _storage(tmp_path)
    r = asyncio.run(
        capture_requirement_tool(st, "x", project_key="OTHER", workspace_path="/else")
    )
    assert r["status"] == "skipped" and r["reason"] == "foreign_project"
    st.write_element.assert_not_called()


def test_guard_write_project_unknown_match_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "src.agents.tools._guard_write_identity",
        lambda *_: {"message": "project/mismatch"},
    )
    st = _storage(tmp_path)
    r = asyncio.run(capture_requirement_tool(st, "x"))
    assert r["status"] == "needs_project"
    st.write_element.assert_not_called()
