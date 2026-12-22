"""COM-923: write_elements batch — incremental index update, no rebuild."""

import pytest

from src.agents.tools import write_elements_tool
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-923")


# Tool writes are refused without an identified caller (SRC-BUG-796).
pytestmark = pytest.mark.usefixtures("identified_tool_caller")


async def test_write_elements_incremental(tmp_path, monkeypatch):
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)
    rebuilds = []
    monkeypatch.setattr(storage, "_rebuild_index", lambda *a, **k: rebuilds.append(1))
    items = [
        {
            "aspect": "modules",
            "element_type": "module",
            "title": f"M{i}",
            "intent": "create",
        }
        for i in range(50)
    ] + [{"aspect": "nope", "element_type": "x", "title": "bad", "intent": "create"}]
    r = await write_elements_tool(storage, methodology, items)
    assert r["written"] == 50 and r["failed"] == 1 and r["status"] == "partial"
    assert len(rebuilds) == 0 or len(rebuilds) == 1  # at most the one batch refresh
    assert all(
        storage.exists(x["element_id"]) for x in r["results"] if x["status"] == "ok"
    )
