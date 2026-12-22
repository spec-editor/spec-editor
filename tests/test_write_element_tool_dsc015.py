"""DSC-015: write_element tool on top of the storage — id from the type
prefix, methodology checks, parent hierarchy, parent cycles, title+aspect
de-duplication.


"""

import pytest

from src.agents.tools import write_element_tool
from src.config._data_path import data_path
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("DSC-015")


# Tool writes are refused without an identified caller (SRC-BUG-796).
pytestmark = pytest.mark.usefixtures("identified_tool_caller")


@pytest.fixture
def env(tmp_path):
    (tmp_path / "aspects").mkdir()
    storage = FilesystemStorage(tmp_path)
    methodology = load_methodology(SAMPLE_METHODOLOGY_PATH)

    async def write(**kw):
        return await write_element_tool(storage, methodology, **kw)

    return storage, write


async def test_id_generated_from_type_prefix(env):
    _, write = env
    r = await write(aspect="modules", element_type="module", title="A", intent="create")
    assert r["status"] == "ok" and r["element_id"] == "MOD-001"
    r = await write(
        aspect="user_scenarios",
        element_type="high_level_scenario",
        title="H",
        intent="create",
    )
    assert r["element_id"] == "HLS-001"


async def test_prefix_follows_existing_elements_of_the_type(env):
    storage, write = env
    await write(
        aspect="user_scenarios",
        element_type="high_level_scenario",
        title="H",
        intent="create",
    )
    r = await write(
        id="DSC-007",
        aspect="user_scenarios",
        element_type="detailed_scenario",
        title="D1",
        parent="HLS-001",
        intent="create",
    )
    assert r["status"] == "ok", r
    r = await write(
        aspect="user_scenarios",
        element_type="detailed_scenario",
        title="D2",
        parent="HLS-001",
        intent="create",
    )
    assert r["element_id"] == "DSC-008"


async def test_unknown_aspect_and_type_rejected(env):
    _, write = env
    r = await write(aspect="nope", element_type="module", title="X", intent="create")
    assert r["status"] == "error" and "Unknown aspect" in r["message"]
    r = await write(aspect="modules", element_type="nope", title="X", intent="create")
    assert r["status"] == "error" and "Unknown element_type" in r["message"]


async def test_parent_hierarchy_checked(env):
    _, write = env
    r = await write(
        aspect="modules", element_type="component", title="C", intent="create"
    )
    assert r["status"] == "error" and "MUST have a parent" in r["message"]


async def test_parent_cycle_rejected(env):
    storage, write = env
    await write(aspect="modules", element_type="module", title="A", intent="create")
    await write(
        aspect="modules",
        element_type="module",
        title="B",
        parent="MOD-001",
        intent="create",
    )
    r = await write(id="MOD-001", parent="MOD-002", intent="update")
    assert r["status"] == "error" and "Cycle detected" in r["message"]
    r = await write(id="MOD-001", parent="MOD-001", intent="update")
    assert r["status"] == "error" and "Cycle detected" in r["message"]
    assert storage.read_element("MOD-001").parent is None


async def test_dedup_by_title_and_aspect(env):
    storage, write = env
    await write(aspect="modules", element_type="module", title="Same", intent="create")
    r = await write(
        aspect="modules", element_type="module", title="same", intent="create"
    )
    assert r == {
        "status": "ok",
        "element_id": "MOD-001",
        "aspect": "modules",
        "merged": True,
        "message": "Merged into existing element 'MOD-001'; no new element created",
        "kept_fields": [],
        "substitutions": [],
        "unknown_placeholders": [],
    }
    assert [s.id for s in storage.list_aspect("modules")] == ["MOD-001"]


async def test_update_of_unknown_id_refused_as_not_found(env):
    storage, write = env
    r = await write(id="MOD-099", title="Z", intent="update")
    assert r["status"] == "error"
    assert "MOD-099" in r["message"] and "Unknown aspect" not in r["message"]
    assert not storage.exists("MOD-099")
