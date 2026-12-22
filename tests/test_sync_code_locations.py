"""Integration coverage for declared code-location reporting, repair and refusal."""

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from src.mcp.server import MCPHandler
from src.storage.code_locations import (
    StaleCodeLocationError,
    resolve_code_location_anchor,
    stale_report,
    sync_code_locations,
)
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, Provenance
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

implements_module("COM-1803")


ROOT = Path(__file__).resolve().parent.parent


def _el(eid, locs):
    return Element(
        id=eid,
        title=eid,
        aspect="modules",
        element_type="component",
        content="x",
        attributes={"code_locations": locs},
    )


@pytest.fixture
def storage(tmp_path):
    shutil.copy(SAMPLE_METHODOLOGY_PATH, tmp_path / "methodology.yaml")
    return FilesystemStorage(tmp_path)


@pytest.fixture(params=["string", "mapping"])
def location(request):
    def entry(path):
        if request.param == "mapping":
            return {"path": path, "line": 7, "symbol": "example"}
        return path

    return entry


@pytest.fixture
def stale_storage(storage, tmp_path, location):
    """Start with valid declarations, then move one file and delete another."""
    (tmp_path / "old").mkdir()
    (tmp_path / "old/moved.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone.py").write_text("x", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")
    storage.write_element(_el("COM-1", [location("ok.py")]), intent="create")
    storage.write_element(
        _el(
            "COM-2", [location("old/moved.py"), location("gone.py"), location("ok.py")]
        ),
        intent="create",
    )
    storage.write_element(_el("COM-3", []), intent="create")
    assert stale_report(storage, tmp_path) == {"count": 0, "elements": {}}

    (tmp_path / "new").mkdir()
    (tmp_path / "old/moved.py").rename(tmp_path / "new/moved.py")
    (tmp_path / "gone.py").unlink()
    return storage


@verifies("COM-1803")
def test_sync_code_locations_report_counts_elements(stale_storage, tmp_path):
    """"""
    before = {path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")}

    assert stale_report(stale_storage, tmp_path) == {
        "count": 1,
        "elements": {"COM-2": ["old/moved.py", "gone.py"]},
    }
    assert {
        path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")
    } == before


@verifies("COM-1803")
def test_sync_code_locations_repairs_and_persists(stale_storage, tmp_path, location):
    """"""
    assert stale_report(stale_storage, tmp_path)["count"] == 1

    assert sync_code_locations(stale_storage, tmp_path) == {
        "repointed": {"COM-2": {"old/moved.py": "new/moved.py"}},
        "removed": {"COM-2": ["gone.py"]},
        "count": 0,
    }

    reopened = FilesystemStorage(tmp_path)
    assert reopened.read_element("COM-2").attributes["code_locations"] == [
        location("new/moved.py"),
        location("ok.py"),
    ]
    assert reopened.read_element("COM-1").attributes["code_locations"] == [
        location("ok.py")
    ]
    assert reopened.read_element("COM-3").attributes["code_locations"] == []
    assert stale_report(reopened, tmp_path) == {"count": 0, "elements": {}}
    assert sync_code_locations(reopened, tmp_path) == {
        "repointed": {},
        "removed": {},
        "count": 0,
    }


@pytest.mark.parametrize("intent", ["create", "update"])
@verifies("COM-1803")
def test_sync_code_locations_write_refuses_nonexistent_file(
    storage, tmp_path, location, intent
):
    """"""
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")
    if intent == "update":
        storage.write_element(_el("COM-4", [location("ok.py")]), intent="create")
    before = {path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")}

    with pytest.raises(
        StaleCodeLocationError, match=r"COM-4:.*nonexistent file: nope\.py"
    ):
        storage.write_element(
            _el("COM-4", [location("ok.py"), location("nope.py")]),
            intent=intent,
        )

    assert {
        path: path.read_bytes() for path in (tmp_path / "aspects").rglob("*.md")
    } == before
    reopened = FilesystemStorage(tmp_path)
    if intent == "update":
        assert reopened.read_element("COM-4").attributes["code_locations"] == [
            location("ok.py")
        ]
    else:
        assert not reopened.exists("COM-4")
    assert stale_report(reopened, tmp_path) == {"count": 0, "elements": {}}


@verifies("COM-1803")
def test_mcp_stale_paths_report_and_repair(storage, tmp_path):
    """MCP tools expose stale_report and sync_code_locations for code_locations and provenance.source."""
    (tmp_path / "old").mkdir()
    (tmp_path / "old/moved_loc.py").write_text("x", encoding="utf-8")
    (tmp_path / "old/moved_prov.py").write_text("x", encoding="utf-8")
    (tmp_path / "old/ambig.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone_loc.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone_prov.py").write_text("x", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")

    storage.write_element(
        _el("COM-10", ["old/moved_loc.py", "gone_loc.py", "ok.py"]),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-11",
            title="COM-11",
            aspect="modules",
            element_type="component",
            content="x",
            provenance=Provenance(source="old/moved_prov.py:12"),
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-12",
            title="COM-12",
            aspect="modules",
            element_type="component",
            content="x",
            provenance=Provenance(source="gone_prov.py:5"),
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-13",
            title="COM-13",
            aspect="modules",
            element_type="component",
            content="x",
            attributes={"code_locations": ["ok.py"]},
            provenance=Provenance(source="ok.py:1"),
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-14",
            title="COM-14",
            aspect="modules",
            element_type="component",
            content="x",
            provenance=Provenance(source="old/ambig.py:3"),
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-15",
            title="COM-15",
            aspect="modules",
            element_type="component",
            content="x",
            provenance=Provenance(source="kpi_template:throughput"),
        ),
        intent="create",
    )

    # Move unique files, create two copies for ambiguous move, delete gone files.
    (tmp_path / "new").mkdir()
    (tmp_path / "dup_a").mkdir()
    (tmp_path / "dup_b").mkdir()
    (tmp_path / "old/moved_loc.py").rename(tmp_path / "new/moved_loc.py")
    (tmp_path / "old/moved_prov.py").rename(tmp_path / "new/moved_prov.py")
    (tmp_path / "old/ambig.py").unlink()
    (tmp_path / "dup_a/ambig.py").write_text("x", encoding="utf-8")
    (tmp_path / "dup_b/ambig.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone_loc.py").unlink()
    (tmp_path / "gone_prov.py").unlink()

    ro_handler = MCPHandler(project_path=tmp_path, writable=False)
    ro_tools = {t["name"] for t in ro_handler.handle_request("tools/list")["tools"]}
    assert "stale_code_paths" in ro_tools
    assert "sync_code_locations" not in ro_tools

    blocked = ro_handler.handle_request(
        "tools/call", {"name": "sync_code_locations", "arguments": {}}
    )
    assert blocked.get("isError") is True

    rw_handler = MCPHandler(project_path=tmp_path, writable=True)
    rw_tools = {t["name"] for t in rw_handler.handle_request("tools/list")["tools"]}
    assert "stale_code_paths" in rw_tools
    assert "sync_code_locations" in rw_tools

    report_resp = rw_handler.handle_request(
        "tools/call", {"name": "stale_code_paths", "arguments": {}}
    )
    assert "isError" not in report_resp
    report_data = json.loads(report_resp["content"][0]["text"])
    assert report_data == {
        "count": 4,
        "elements": {
            "COM-10": ["old/moved_loc.py", "gone_loc.py"],
            "COM-11": ["old/moved_prov.py"],
            "COM-12": ["gone_prov.py"],
            "COM-14": ["old/ambig.py"],
        },
    }

    sync_resp = rw_handler.handle_request(
        "tools/call", {"name": "sync_code_locations", "arguments": {}}
    )
    assert "isError" not in sync_resp
    sync_data = json.loads(sync_resp["content"][0]["text"])
    assert sync_data == {
        "repointed": {
            "COM-10": {"old/moved_loc.py": "new/moved_loc.py"},
            "COM-11": {"old/moved_prov.py": "new/moved_prov.py"},
        },
        "removed": {},
        "count": 3,
        "elements": {
            "COM-10": ["gone_loc.py"],
            "COM-12": ["gone_prov.py"],
            "COM-14": ["old/ambig.py"],
        },
    }

    # Verify persistence on disk.
    reopened = FilesystemStorage(tmp_path)
    assert reopened.read_element("COM-10").attributes["code_locations"] == [
        "new/moved_loc.py",
        "gone_loc.py",
        "ok.py",
    ]
    assert reopened.read_element("COM-11").provenance.source == "new/moved_prov.py:12"
    assert reopened.read_element("COM-12").provenance.source == "gone_prov.py:5"
    assert reopened.read_element("COM-14").provenance.source == "old/ambig.py:3"

    # Subsequent MCP stale_code_paths report keeps deleted and ambiguous files reported.
    after_resp = rw_handler.handle_request(
        "tools/call", {"name": "stale_code_paths", "arguments": {}}
    )
    assert "isError" not in after_resp
    assert json.loads(after_resp["content"][0]["text"]) == {
        "count": 3,
        "elements": {
            "COM-10": ["gone_loc.py"],
            "COM-12": ["gone_prov.py"],
            "COM-14": ["old/ambig.py"],
        },
    }


@verifies("COM-1803")
def test_validate_stale_paths_and_fix(storage, tmp_path):
    """validate warns on stale code_locations and provenance.source; validate --fix repairs moved files and keeps deleted ones reported."""
    from click.testing import CliRunner

    from src.cli.commands import cli

    (tmp_path / "old").mkdir()
    (tmp_path / "old/moved_loc.py").write_text("x", encoding="utf-8")
    (tmp_path / "old/moved_prov.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone_loc.py").write_text("x", encoding="utf-8")
    (tmp_path / "gone_prov.py").write_text("x", encoding="utf-8")
    (tmp_path / "ok.py").write_text("x", encoding="utf-8")

    storage.write_element(
        Element(
            id="MOD-1",
            title="MOD-1",
            aspect="modules",
            element_type="module",
            content="x",
            relationships={"consists_of": [{"role": "member", "target": "COM-20"}]},
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-20",
            title="COM-20",
            aspect="modules",
            element_type="component",
            parent="MOD-1",
            content="x",
            attributes={"code_locations": ["old/moved_loc.py", "gone_loc.py", "ok.py"]},
            relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-21",
            title="COM-21",
            aspect="modules",
            element_type="component",
            parent="MOD-1",
            content="x",
            provenance=Provenance(source="old/moved_prov.py:15"),
            relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-22",
            title="COM-22",
            aspect="modules",
            element_type="component",
            parent="MOD-1",
            content="x",
            provenance=Provenance(source="gone_prov.py:8"),
            relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
        ),
        intent="create",
    )
    storage.write_element(
        Element(
            id="COM-23",
            title="COM-23",
            aspect="modules",
            element_type="component",
            parent="MOD-1",
            content="x",
            attributes={"code_locations": ["ok.py"]},
            provenance=Provenance(source="kpi_template:throughput"),
            relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
        ),
        intent="create",
    )

    # Move two files uniquely and delete two files.
    (tmp_path / "new").mkdir()
    (tmp_path / "old/moved_loc.py").rename(tmp_path / "new/moved_loc.py")
    (tmp_path / "old/moved_prov.py").rename(tmp_path / "new/moved_prov.py")
    (tmp_path / "gone_loc.py").unlink()
    (tmp_path / "gone_prov.py").unlink()

    runner = CliRunner()

    # E1: spec-editor validate reports both moved and deleted paths as warnings with element and path.
    res = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    stale_warnings = [
        w for w in data["model"]["warnings"] if "stale_code_path" in w["message"]
    ]
    reported = {(w["element_id"], w["field"], w["message"]) for w in stale_warnings}
    assert any(
        eid == "COM-20" and field == "code_locations" and "old/moved_loc.py" in msg
        for eid, field, msg in reported
    )
    assert any(
        eid == "COM-20" and field == "code_locations" and "gone_loc.py" in msg
        for eid, field, msg in reported
    )
    assert any(
        eid == "COM-21" and field == "provenance.source" and "old/moved_prov.py" in msg
        for eid, field, msg in reported
    )
    assert any(
        eid == "COM-22" and field == "provenance.source" and "gone_prov.py" in msg
        for eid, field, msg in reported
    )
    assert not any(eid == "COM-23" for eid, _, _ in reported)

    # Dry run does not mutate files.
    dry_res = runner.invoke(
        cli, ["validate", "-p", str(tmp_path), "--fix", "--dry-run"]
    )
    assert dry_res.exit_code == 0, dry_res.output
    assert FilesystemStorage(tmp_path).read_element("COM-20").attributes[
        "code_locations"
    ] == ["old/moved_loc.py", "gone_loc.py", "ok.py"]

    # E2 & A1: spec-editor validate --fix repairs moved files and keeps deleted files reported.
    fix_res = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--fix"])
    assert fix_res.exit_code == 0, fix_res.output
    assert "repointed" in fix_res.output
    assert "new/moved_loc.py" in fix_res.output
    assert "new/moved_prov.py" in fix_res.output
    assert "gone_loc.py" in fix_res.output
    assert "gone_prov.py" in fix_res.output
    assert "old/moved_loc.py" not in fix_res.output.split("Warnings:", 1)[-1]
    assert "old/moved_prov.py" not in fix_res.output.split("Warnings:", 1)[-1]

    # Verify repaired paths persisted on disk and deleted paths kept.
    reopened = FilesystemStorage(tmp_path)
    assert reopened.read_element("COM-20").attributes["code_locations"] == [
        "new/moved_loc.py",
        "gone_loc.py",
        "ok.py",
    ]
    assert reopened.read_element("COM-21").provenance.source == "new/moved_prov.py:15"
    assert reopened.read_element("COM-22").provenance.source == "gone_prov.py:8"

    # Subsequent validate only reports the remaining deleted files.
    after_res = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--json"])
    assert after_res.exit_code == 0, after_res.output
    after_stale = [
        w
        for w in json.loads(after_res.output)["model"]["warnings"]
        if "stale_code_path" in w["message"]
    ]
    assert len(after_stale) == 2
    assert any(
        w["element_id"] == "COM-20" and "gone_loc.py" in w["message"]
        for w in after_stale
    )
    assert any(
        w["element_id"] == "COM-22" and "gone_prov.py" in w["message"]
        for w in after_stale
    )


@verifies("COM-2968")
def test_symbol_anchor_survives_line_shift(storage, tmp_path):
    """Inserting ten lines above a modelled function keeps its symbol and @implements anchors pointing at that function."""
    from src.agents.tools import read_element

    (tmp_path / "src").mkdir()
    billing_py = tmp_path / "src/billing.py"
    billing_py.write_text(
        "# billing module\n\ndef create_invoice(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )
    marked_py = tmp_path / "src/marked.py"
    marked_py.write_text(
        "from src.tracing import implements\n\n\n@implements('COM-41')\ndef apply_discount(total: int) -> int:\n    return total\n",
        encoding="utf-8",
    )

    el_symbol = Element(
        id="COM-40",
        title="Invoice Creation",
        aspect="modules",
        element_type="component",
        content="Creates invoices.",
        provenance=Provenance(
            source="src/billing.py:3",
            symbol="src/billing.py::create_invoice",
        ),
    )
    el_marker = Element(
        id="COM-41",
        title="Discount Application",
        aspect="modules",
        element_type="component",
        content="Applies discounts.",
        provenance=Provenance(source="src/marked.py:4"),
    )
    storage.write_element(el_symbol, intent="create")
    storage.write_element(el_marker, intent="create")

    initial = resolve_code_location_anchor(el_symbol, tmp_path)
    assert initial["is_stale"] is False
    assert initial["resolved"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "line": 3,
            "location": "src/billing.py:3",
        }
    ]

    # Insert ten lines above the modelled functions.
    padding = "".join(f"# inserted line {i}\n" for i in range(1, 11))
    billing_py.write_text(
        padding + billing_py.read_text(encoding="utf-8"), encoding="utf-8"
    )
    marked_py.write_text(
        padding + marked_py.read_text(encoding="utf-8"), encoding="utf-8"
    )

    shifted = resolve_code_location_anchor(el_symbol, tmp_path)
    assert shifted["is_stale"] is False
    assert shifted["stale"] == []
    assert shifted["resolved"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "line": 13,
            "location": "src/billing.py:13",
        }
    ]

    shifted_marker = resolve_code_location_anchor(el_marker, tmp_path)
    assert shifted_marker["is_stale"] is False
    assert any(
        entry["kind"] == "marker"
        and entry["path"] == "src/marked.py"
        and entry["symbol"] == "apply_discount"
        and entry["line"] == 14
        for entry in shifted_marker["resolved"]
    )

    assert stale_report(storage, tmp_path) == {"count": 0, "elements": {}}

    read_res = asyncio.run(read_element(storage, "COM-40"))
    assert read_res["code_location_anchors"]["is_stale"] is False
    assert read_res["code_location_anchors"]["resolved"][0]["line"] == 13
    assert (
        read_res["code_location_anchors"]["resolved"][0]["symbol"] == "create_invoice"
    )


@verifies("COM-2968")
def test_renamed_symbol_reported_as_stale(storage, tmp_path):
    """Renaming or moving an anchored symbol reports the element as stale naming the old symbol and never silently points at another line."""
    from click.testing import CliRunner

    from src.agents.tools import read_element
    from src.cli.commands import cli

    (tmp_path / "src").mkdir()
    billing_py = tmp_path / "src/billing.py"
    billing_py.write_text(
        "# billing module\n\ndef create_invoice(amount: int) -> int:\n    return amount\n\nclass Ledger:\n    def record(self, amount: int) -> None:\n        pass\n",
        encoding="utf-8",
    )

    storage.write_element(
        Element(
            id="MOD-1",
            title="MOD-1",
            aspect="modules",
            element_type="module",
            content="Billing module.",
            relationships={"consists_of": [{"role": "member", "target": "COM-30"}]},
        ),
        intent="create",
    )
    el_renamed = Element(
        id="COM-30",
        title="Invoice Creation",
        aspect="modules",
        element_type="component",
        parent="MOD-1",
        content="Creates invoices.",
        provenance=Provenance(
            source="src/billing.py:3",
            symbol="src/billing.py::create_invoice",
        ),
        relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
    )
    el_moved = Element(
        id="COM-31",
        title="Ledger Recording",
        aspect="modules",
        element_type="component",
        parent="MOD-1",
        content="Records ledger entries.",
        provenance=Provenance(
            source="src/billing.py:7",
            symbol="src/billing.py::Ledger.record",
        ),
        relationships={"depends_on": [{"role": "dep", "target": "MOD-1"}]},
    )
    storage.write_element(el_renamed, intent="create")
    storage.write_element(el_moved, intent="create")

    assert resolve_code_location_anchor(el_renamed, tmp_path)["is_stale"] is False
    assert resolve_code_location_anchor(el_moved, tmp_path)["is_stale"] is False
    assert stale_report(storage, tmp_path) == {"count": 0, "elements": {}}

    # Rename create_invoice -> issue_invoice, place an unrelated function on line 3,
    # and move Ledger.record into another file.
    billing_py.write_text(
        "# billing module\n\ndef unrelated_helper() -> None:\n    pass\n\ndef issue_invoice(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )
    (tmp_path / "src/ledger.py").write_text(
        "class Ledger:\n    def record(self, amount: int) -> None:\n        pass\n",
        encoding="utf-8",
    )

    renamed_res = resolve_code_location_anchor(el_renamed, tmp_path)
    assert renamed_res["is_stale"] is True
    assert renamed_res["resolved"] == []
    assert renamed_res["stale"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "reason": "symbol_not_found",
        }
    ]

    moved_res = resolve_code_location_anchor(el_moved, tmp_path)
    assert moved_res["is_stale"] is True
    assert moved_res["resolved"] == []
    assert moved_res["stale"] == [
        {
            "anchor": "src/billing.py::Ledger.record",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "Ledger.record",
            "reason": "symbol_not_found",
        }
    ]

    assert stale_report(storage, tmp_path) == {
        "count": 2,
        "elements": {
            "COM-30": ["src/billing.py::create_invoice"],
            "COM-31": ["src/billing.py::Ledger.record"],
        },
    }

    read_res = asyncio.run(read_element(storage, "COM-30"))
    assert read_res["code_location_anchors"]["is_stale"] is True
    assert read_res["code_location_anchors"]["resolved"] == []
    assert read_res["code_location_anchors"]["stale"][0]["symbol"] == "create_invoice"

    runner = CliRunner()
    val_res = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--json"])
    assert val_res.exit_code == 0, val_res.output
    warnings = json.loads(val_res.output)["model"]["warnings"]
    assert any(
        w["element_id"] == "COM-30"
        and w["field"] == "provenance.symbol"
        and "stale_code_path" in w["message"]
        and "src/billing.py::create_invoice" in w["message"]
        for w in warnings
    )
    assert any(
        w["element_id"] == "COM-31"
        and w["field"] == "provenance.symbol"
        and "stale_code_path" in w["message"]
        and "src/billing.py::Ledger.record" in w["message"]
        for w in warnings
    )


@verifies("COM-2968")
def test_reengineer_symbol_anchor_survives_ten_line_shift(storage, tmp_path):
    """Running reengineer on a fixture and inserting ten lines above a modelled function keeps resolve_code_location_anchor pointing at that function."""
    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.tools import read_element, system_caller
    from src.config.methodology import load_methodology

    (tmp_path / "src").mkdir()
    billing_py = tmp_path / "src/billing.py"
    billing_py.write_text(
        "# billing module\n\ndef create_invoice(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )

    methodology = load_methodology(tmp_path / "methodology.yaml")

    async def analyst(_name, _context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Invoice Creation",
                    "content": "Creates invoices.",
                    "provenance_source": "src/billing.py:3",
                }
            ]
        }

    with system_caller(tmp_path):
        asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                tmp_path,
                analyst,
                str(tmp_path),
                phases=("structure",),
                max_passes=1,
            )
        )

    reloaded = FilesystemStorage(tmp_path)
    modelled = [
        reloaded.read_element(s.id)
        for s in reloaded.list_all()
        if s.aspect != "sources"
    ]
    assert len(modelled) == 1
    el = modelled[0]
    assert el.provenance is not None
    assert el.provenance.symbol == "src/billing.py::create_invoice"

    initial = resolve_code_location_anchor(el, tmp_path)
    assert initial["is_stale"] is False
    assert initial["resolved"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "line": 3,
            "location": "src/billing.py:3",
        }
    ]

    # Insert ten lines above the modelled function.
    padding = "".join(f"# inserted line {i}\n" for i in range(1, 11))
    billing_py.write_text(
        padding + billing_py.read_text(encoding="utf-8"), encoding="utf-8"
    )

    shifted = resolve_code_location_anchor(el, tmp_path)
    assert shifted["is_stale"] is False
    assert shifted["stale"] == []
    assert shifted["resolved"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "line": 13,
            "location": "src/billing.py:13",
        }
    ]

    assert stale_report(reloaded, tmp_path) == {"count": 0, "elements": {}}

    read_res = asyncio.run(read_element(reloaded, el.id))
    assert read_res["code_location_anchors"]["is_stale"] is False
    assert read_res["code_location_anchors"]["resolved"][0]["line"] == 13
    assert (
        read_res["code_location_anchors"]["resolved"][0]["symbol"] == "create_invoice"
    )


@verifies("COM-2968")
def test_reengineer_renamed_symbol_reported_as_stale(storage, tmp_path):
    """Running reengineer on a fixture and renaming the modelled function reports the old symbol as stale and never silently points at another line."""
    from click.testing import CliRunner

    from src.agents.open_core_analysis import run_open_core_reengineer
    from src.agents.tools import read_element, system_caller
    from src.cli.commands import cli
    from src.config.methodology import load_methodology

    (tmp_path / "src").mkdir()
    billing_py = tmp_path / "src/billing.py"
    billing_py.write_text(
        "# billing module\n\ndef create_invoice(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )

    methodology = load_methodology(tmp_path / "methodology.yaml")

    async def analyst(_name, _context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Invoice Creation",
                    "content": "Creates invoices.",
                    "provenance_source": "src/billing.py:3",
                }
            ]
        }

    with system_caller(tmp_path):
        asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                tmp_path,
                analyst,
                str(tmp_path),
                phases=("structure",),
                max_passes=1,
            )
        )

    reloaded = FilesystemStorage(tmp_path)
    modelled = [
        reloaded.read_element(s.id)
        for s in reloaded.list_all()
        if s.aspect != "sources"
    ]
    assert len(modelled) == 1
    el = modelled[0]
    assert el.provenance is not None
    assert el.provenance.symbol == "src/billing.py::create_invoice"
    assert resolve_code_location_anchor(el, tmp_path)["is_stale"] is False

    # Rename create_invoice -> issue_invoice and put an unrelated function on line 3.
    billing_py.write_text(
        "# billing module\n\ndef unrelated_helper() -> None:\n    pass\n\ndef issue_invoice(amount: int) -> int:\n    return amount\n",
        encoding="utf-8",
    )

    renamed = resolve_code_location_anchor(el, tmp_path)
    assert renamed["is_stale"] is True
    assert renamed["resolved"] == []
    assert renamed["stale"] == [
        {
            "anchor": "src/billing.py::create_invoice",
            "kind": "symbol",
            "path": "src/billing.py",
            "symbol": "create_invoice",
            "reason": "symbol_not_found",
        }
    ]

    assert stale_report(reloaded, tmp_path) == {
        "count": 1,
        "elements": {el.id: ["src/billing.py::create_invoice"]},
    }

    read_res = asyncio.run(read_element(reloaded, el.id))
    assert read_res["code_location_anchors"]["is_stale"] is True
    assert read_res["code_location_anchors"]["resolved"] == []
    assert read_res["code_location_anchors"]["stale"][0]["symbol"] == "create_invoice"

    runner = CliRunner()
    val_res = runner.invoke(cli, ["validate", "-p", str(tmp_path), "--json"])
    assert val_res.exit_code == 0, val_res.output
    warnings = json.loads(val_res.output)["model"]["warnings"]
    assert any(
        w["element_id"] == el.id
        and w["field"] == "provenance.symbol"
        and "stale_code_path" in w["message"]
        and "src/billing.py::create_invoice" in w["message"]
        for w in warnings
    )
