"""Host contract test: snapshot relationships match the plugin contract Relationship."""

import json
import re
import time
from pathlib import Path

import jsonschema
import pytest

from src.config.methodology import load_methodology
from src.mcp.atlas_snapshot import build_snapshot_content
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements_module, verifies
from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH
from tests.own_model import skip_if_no_own_model, skip_without_own_model

implements_module("COM-1585", "COM-3183")


ROOT = Path(__file__).resolve().parent.parent
CONTRACTS = ROOT / "plugins/atlas/src/contracts.ts"


def _contract_fields() -> tuple[set[str], set[str]]:
    """(all fields, optional fields) of the plugin contract Relationship."""
    contracts = CONTRACTS.read_text(encoding="utf-8")
    ref = re.search(r"export type \{\s*Relationship\s*\} from '([^']+)'", contracts)
    assert ref, "contracts.ts does not export Relationship"
    body = (CONTRACTS.parent / (ref.group(1) + ".ts")).read_text(encoding="utf-8")
    match = re.search(r"export type Relationship = \{(.*)\}", body, re.S)
    assert match, "Relationship type not found"
    fields: set[str] = set()
    optional: set[str] = set()
    for name, opt in re.findall(r"(\w+)(\??):", match.group(1)):
        fields.add(name)
        if opt:
            optional.add(name)
    return fields, optional


def _snapshot(project: Path) -> dict:
    method = project / "methodology.yaml"
    if not method.is_file():
        method = SAMPLE_METHODOLOGY_PATH
    return json.loads(
        json.dumps(
            build_snapshot_content(
                FilesystemStorage(project), load_methodology(method), project
            )
        )
    )


def _assert_relationship_contract(snap: dict) -> None:
    fields, optional = _contract_fields()
    schema = _schema()
    relationship = schema["$defs"]["Relationship"]
    assert fields == relationship["properties"].keys(), (
        "plugin TypeScript/schema contract drift"
    )
    validator = jsonschema.Draft202012Validator(
        {
            **relationship,
            "$defs": schema["$defs"],
            "required": sorted((fields - optional) | {"unresolved"}),
            "additionalProperties": False,
        }
    )
    loaded = {e["id"] for e in snap["elements"]}
    rels = snap["relationships"]
    assert rels
    for rel in rels:
        validator.validate(rel)
        assert "type" not in rel
        assert rel["relationshipType"], rel
        assert rel["origin"] in {"relationship", "parent", "code"}, rel
        assert isinstance(rel["unresolved"], bool), rel
        assert rel["unresolved"] is (rel["target"] not in loaded), rel


@pytest.mark.parametrize(
    "project", [ROOT / "data/examples/bookstore", ROOT], ids=["bookstore", "self"]
)
@verifies("COM-1585.build_snapshot_content", "COM-1890")
def test_relationship_fields_match_plugin_contract(project: Path) -> None:
    """"""
    skip_if_no_own_model(project)
    _assert_relationship_contract(_snapshot(project))


def test_relationship_fields_reject_renames() -> None:
    """A renamed required or optional field cannot pass the real snapshot contract."""
    snap = _snapshot(ROOT / "data/examples/bookstore")
    record = {
        **snap["relationships"][0],
        "role": "owner",
        "sourceRef": "aspects/MOD-001.md",
        "metadata": {},
    }
    snap["relationships"] = [record]
    _assert_relationship_contract(snap)
    for field in record:
        renamed = dict(record)
        renamed[f"{field}_renamed"] = renamed.pop(field)
        with pytest.raises(jsonschema.ValidationError):
            _assert_relationship_contract({**snap, "relationships": [renamed]})


def _schema() -> dict:
    return json.loads(
        (ROOT / "crates/viz-core/schema/snapshot.schema.json").read_text(
            encoding="utf-8"
        )
    )


@pytest.mark.parametrize(
    "project", [ROOT / "data/examples/bookstore", ROOT], ids=["bookstore", "self"]
)
@verifies("COM-1522", "COM-1890")
def test_snapshot_schema_valid(project: Path) -> None:
    """"""
    skip_if_no_own_model(project)
    schema = _schema()
    jsonschema.validate(
        _snapshot(project), {**schema["$defs"]["Snapshot"], "$defs": schema["$defs"]}
    )


@skip_without_own_model
@verifies("COM-1586")
def test_capture_info_values() -> None:
    """"""
    capture = _snapshot(ROOT)["capture"]
    assert capture.keys() == {
        "durationMs",
        "files",
        "parallelWorkers",
        "consistency",
        "operationReferences",
        "sourceKind",
    }
    assert capture["consistency"] == "consistent"
    assert capture["operationReferences"] == "none"
    assert capture["sourceKind"] == "spec-editor"
    assert capture["durationMs"] < 1000


@skip_without_own_model
@verifies("COM-1587")
def test_code_location_rel_path() -> None:
    """"""
    locations = _snapshot(ROOT)["codeLocations"]
    for loc in locations:
        assert (
            not loc["path"].startswith("Annotation(")
            and not Path(loc["path"]).is_absolute()
        )
        assert {"symbol", "repoLabel", "confirmed"} <= loc.keys()


@verifies("COM-1587", note="reuse annotations until the declared code tree changes.")
def test_code_location_cache(tmp_path, monkeypatch) -> None:
    """"""
    from src.code_index import bindings
    from src.mcp import atlas_snapshot
    from src.storage.models import Element

    # Exercise the core cache on a bounded project, independent of the owner's
    # growing model, runtime database and installed delivery plugin.
    monkeypatch.setattr(atlas_snapshot, "has_extension", lambda name: False)
    (tmp_path / "local.yaml").write_text("code:\n  repos:\n    - paths: [src]\n")
    source = tmp_path / "src"
    source.mkdir()
    (source / "first.py").write_text('@implements("MOD-1")\ndef first(): pass\n')
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(id="MOD-1", aspect="modules", element_type="module", title="Module")
    )
    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    scans = []
    scan = bindings.scan_markers

    def record_scan(text, path, **kwargs):
        scans.append(path)
        return scan(text, path, **kwargs)

    monkeypatch.setattr(bindings, "scan_markers", record_scan)
    first = build_snapshot_content(storage, method, tmp_path)
    assert [loc["path"] for loc in first["codeLocations"]] == ["src/first.py"]
    assert scans == [str(source / "first.py")]
    start = time.perf_counter()
    second = build_snapshot_content(storage, method, tmp_path)
    assert time.perf_counter() - start < 1
    assert second["codeLocations"] == first["codeLocations"]
    assert scans == [str(source / "first.py")]

    (source / "second.py").write_text('@implements("MOD-1")\ndef second(): pass\n')
    bindings.refresh_held_index(tmp_path)
    refreshed = build_snapshot_content(storage, method, tmp_path)
    assert {loc["path"] for loc in refreshed["codeLocations"]} == {
        "src/first.py",
        "src/second.py",
    }
    assert scans == [str(source / "first.py"), str(source / "second.py")]


class _FixtureStorage:
    """Elements with the given attributes: by default one with table_name, one with a foreign attribute."""

    def __init__(self, attributes: list[dict] | None = None) -> None:
        self.attributes = attributes or [
            {"table_name": "orders", "primary_key": True, "foreign_key": False},
            {"kind": "not-a-projection-input"},
        ]

    def model_revision(self) -> str:
        return "rev-1"

    def list_all(self) -> list:
        from types import SimpleNamespace

        return [
            SimpleNamespace(
                id=f"FIX-{n}",
                aspect="data",
                element_type="entity",
                title=f"FIX-{n}",
                status="draft",
                parent=None,
                children=[],
                tags=[],
                source_path="",
                content_hash=None,
                attributes=attrs,
                relationships={},
            )
            for n, attrs in enumerate(self.attributes, 1)
        ]


def _fixture_snapshot(storage: _FixtureStorage) -> dict:
    return build_snapshot_content(
        storage, load_methodology(SAMPLE_METHODOLOGY_PATH), ROOT
    )


def _assert_projection_contract(snap: dict) -> None:
    """The whole snapshot and every element projection validate against snapshot.schema.json."""
    schema = _schema()
    jsonschema.validate(snap, {**schema["$defs"]["Snapshot"], "$defs": schema["$defs"]})
    inputs = {**schema["$defs"]["ProjectionInputs"], "$defs": schema["$defs"]}
    assert inputs["additionalProperties"] is False
    validator = jsonschema.Draft202012Validator(inputs)
    for element in snap["elements"]:
        validator.validate(element["projection"])


@pytest.mark.parametrize(
    "project",
    [None, ROOT / "data/examples/bookstore", ROOT],
    ids=["fixture", "bookstore", "self"],
)
@verifies("COM-1522", "COM-1890")
def test_projection_inputs_contract(project: Path | None) -> None:
    """"""
    skip_if_no_own_model(project)
    if project is not None:
        _assert_projection_contract(_snapshot(project))
        return
    snap = _fixture_snapshot(_FixtureStorage())
    _assert_projection_contract(snap)
    first, second = (e["projection"] for e in snap["elements"])
    assert first == {"table_name": "orders", "primaryKey": True, "foreignKey": False}
    assert second == {}
    assert snap["capture"]["sourceKind"] == "spec-editor"


@verifies("COM-1522")
def test_er_key_normalised() -> None:
    """"""
    snap = _fixture_snapshot(
        _FixtureStorage(
            [
                {
                    "er": {"primaryKey": True, "foreignKey": True},
                    "primary_key": False,
                    "foreign_key": False,
                },
                {"er": {"primary_key": True, "foreign_key": False}},
                {"primary_key": False, "foreign_key": True},
            ]
        )
    )
    _assert_projection_contract(snap)
    assert [e["projection"] for e in snap["elements"]] == [
        {"primaryKey": True, "foreignKey": True},
        {"primaryKey": True, "foreignKey": False},
        {"primaryKey": False, "foreignKey": True},
    ]


@verifies("COM-1617.pin_snapshot_version")
def test_schema_version_const():
    """

    SCHEMA_VERSION equals the schema const and the plugin's declared accepted version.
    """
    from src.mcp.atlas_snapshot import SCHEMA_PATH, SCHEMA_VERSION

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    const = schema["$defs"]["Snapshot"]["properties"]["schemaVersion"]["const"]
    declared = re.search(
        r"Accepted snapshot schemaVersion: (\d+)",
        (ROOT / "plugins/atlas/PROVENANCE.md").read_text(encoding="utf-8"),
    )
    assert declared, (
        "PROVENANCE.md does not declare the accepted snapshot schemaVersion"
    )
    assert SCHEMA_VERSION == const == int(declared.group(1))


@verifies("COM-1617.pin_snapshot_version")
def test_schema_version_const_copy_guard_names_both(tmp_path):
    """"""
    from src.mcp.atlas_snapshot import SCHEMA_VERSION, check_bundle_version

    plugin = ROOT / "plugins/atlas"
    assert check_bundle_version(plugin) == SCHEMA_VERSION
    (tmp_path / "PROVENANCE.md").write_text(
        "Accepted snapshot schemaVersion: 7\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match=rf"const {SCHEMA_VERSION}.*accepted 7"):
        check_bundle_version(tmp_path)


@verifies("COM-1664")
def test_bundle_version_no_const(tmp_path):
    """"""
    from src.mcp.atlas_snapshot import check_bundle_version

    docs = tmp_path / "docs.schema.json"
    docs.write_text(
        json.dumps(
            {
                "$defs": {
                    "Snapshot": {"properties": {"schemaVersion": {"type": "integer"}}}
                }
            }
        )
    )
    (tmp_path / "PROVENANCE.md").write_text(
        "Accepted snapshot schemaVersion: 1\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="plugin docs schema pins no schemaVersion"):
        check_bundle_version(tmp_path, docs)
    crates = tmp_path / "crates.schema.json"
    crates.write_text(
        json.dumps(
            {"$defs": {"Snapshot": {"properties": {"schemaVersion": {"const": 1}}}}}
        )
    )
    assert check_bundle_version(tmp_path, crates) == 1


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@verifies("COM-1664")
def test_check_bundle_version_guard_before_deletion(tmp_path):
    """

    A mismatch on the Codex revision schema raises before any file of the tree is deleted or extracted.
    """
    import subprocess

    from src.mcp.atlas_snapshot import check_bundle_version

    codex = tmp_path / "codex"
    schema_rel = "crates/viz-core/schema/snapshot.schema.json"
    (codex / schema_rel).parent.mkdir(parents=True)
    (codex / schema_rel).write_text(
        json.dumps(
            {"$defs": {"Snapshot": {"properties": {"schemaVersion": {"const": 2}}}}}
        )
    )
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(codex)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "rev"], check=True)

    tree = tmp_path / "plugin"
    tree.mkdir()
    (tree / "PROVENANCE.md").write_text(
        "Accepted snapshot schemaVersion: 1\n", encoding="utf-8"
    )
    (tree / "old.txt").write_bytes(b"previous file\n")
    before = _tree_bytes(tree)

    shown = subprocess.run(
        [*git, "show", f"HEAD:{schema_rel}"], check=True, capture_output=True, text=True
    ).stdout
    schema_file = tmp_path / "rev.schema.json"
    schema_file.write_text(shown, encoding="utf-8")

    with pytest.raises(ValueError, match=r"const 2.*accepted 1"):
        check_bundle_version(tree, schema_file)
        (tree / "old.txt").unlink()  # the copy step; never reached
    assert _tree_bytes(tree) == before


def _linked_snapshot() -> dict:
    from src.storage.models import RelationshipEntry

    storage = _FixtureStorage()
    original = storage.list_all

    def list_all() -> list:
        first, second = original()
        first.relationships = {
            "depends_on": [
                RelationshipEntry(target=second.id, role=""),
                RelationshipEntry(target="GONE-1", role=""),
            ]
        }
        return [first, second]

    storage.list_all = list_all
    return _fixture_snapshot(storage)


@verifies("COM-1585")
def test_relationship_unresolved_flag() -> None:
    """"""
    snap = _linked_snapshot()
    flags = {r["target"]: r["unresolved"] for r in snap["relationships"]}
    assert flags == {"FIX-2": False, "GONE-1": True}
    assert all(isinstance(r["unresolved"], bool) for r in snap["relationships"])
    assert [d["code"] for d in snap["diagnostics"]] == ["dangling_relationship"]
    _assert_projection_contract(snap)


@verifies(
    "COM-1585",
    note="the e2e fixture keeps DEPLOY-1 with its commit reference as a dangling case.",
)
def test_fixture_dangling_commit_relationship_fields(
    tmp_path: Path, monkeypatch
) -> None:
    """"""
    monkeypatch.syspath_prepend(str(ROOT))
    from scripts.e2e_fixture import build_project
    from src import tracing

    # build_project binds tracing; restore the test process's project afterwards.
    monkeypatch.setattr(tracing, "_process_project", None)
    project = build_project(tmp_path / "project")
    out = tmp_path / "snapshot.json"
    out.write_text(json.dumps(_snapshot(project)), encoding="utf-8")
    snap = json.loads(out.read_text(encoding="utf-8"))
    _assert_relationship_contract(snap)
    _assert_projection_contract(snap)
    loaded = {e["id"] for e in snap["elements"]}
    assert "DEPLOY-1" in loaded
    assert "abc1234" not in loaded
    commit = next(
        r
        for r in snap["relationships"]
        if r["source"] == "DEPLOY-1" and r["relationshipType"] == "commit"
    )
    assert commit["target"] == "abc1234"
    assert commit["unresolved"] is True
    assert commit["origin"] == "relationship"
    assert any(
        d["code"] == "dangling_relationship"
        and "DEPLOY-1 -> abc1234 (commit)" in d["message"]
        for d in snap["diagnostics"]
    )


@verifies("COM-1664")
def test_guard_tree_schema_revision_lacks_crates(tmp_path):
    """

    The guard reads the live tree schema; a docs-shaped schema without a const gives ValueError, not KeyError.
    """
    from src.mcp.atlas_snapshot import check_bundle_version

    (tmp_path / "PROVENANCE.md").write_text(
        "Accepted snapshot schemaVersion: 1\n", encoding="utf-8"
    )
    docs = tmp_path / "docs.schema.json"
    docs.write_text(
        json.dumps({"$defs": {"Snapshot": {"properties": {"schemaVersion": {}}}}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="plugin docs schema pins no schemaVersion"):
        check_bundle_version(tmp_path, docs)


@verifies("COM-1664")
def test_guard_tree_const_mismatch(tmp_path):
    """

    The live tree const differing from PROVENANCE.md raises ValueError and leaves the tree untouched.
    """
    from src.mcp.atlas_snapshot import SCHEMA_VERSION, check_bundle_version

    (tmp_path / "PROVENANCE.md").write_text(
        f"Accepted snapshot schemaVersion: {SCHEMA_VERSION + 1}\n", encoding="utf-8"
    )
    (tmp_path / "old.txt").write_bytes(b"x\n")
    before = _tree_bytes(tmp_path)
    with pytest.raises(ValueError, match="mismatch"):
        check_bundle_version(tmp_path)
    assert _tree_bytes(tmp_path) == before


@skip_without_own_model
@verifies("COM-1587")
def test_code_location_availability() -> None:
    """"""
    locations = _snapshot(ROOT)["codeLocations"]
    for loc in locations:
        assert loc["availability"] == (
            "present" if (ROOT / loc["path"]).is_file() else "missing"
        )


@verifies(
    "REQ-233",
    note="the snapshot carries operation events of an element with run-time operations.",
)
def test_snapshot_trace_events(tmp_path) -> None:
    """"""
    from src.journal.store import append_op_events

    events = [
        {
            "element_id": "FIX-1",
            "operation": "save",
            "event": "ops/save",
            "level": "info",
            "message": "Saved",
            "outcome": "ok",
            "run_id": "r1",
            "ts": "2026-10-25T10:00:00Z",
        },
        {
            "element_id": "NOT-IN-MODEL",
            "operation": "x",
            "event": "ops/x",
            "level": "info",
            "message": "Unknown element",
            "outcome": "ok",
            "run_id": "r1",
            "ts": "2026-10-25T10:00:01Z",
        },
    ]
    append_op_events(tmp_path, events)
    snap = build_snapshot_content(
        _FixtureStorage(),
        load_methodology(SAMPLE_METHODOLOGY_PATH),
        tmp_path,
    )
    assert snap["operationEvents"] == [
        {
            "elementId": "FIX-1",
            "operation": "save",
            "event": "ops/save",
            "level": "info",
            "outcome": "ok",
            "runId": "r1",
            "ts": "2026-10-25T10:00:00Z",
        }
    ]
    _assert_projection_contract(snap)


@verifies("COM-1522", note="the start-up phases build the first snapshot.")
def test_snapshot_built_in_warmup(tmp_path, monkeypatch):
    """"""
    from src.mcp import atlas_snapshot, server

    built = []
    monkeypatch.setattr(atlas_snapshot, "snapshot_bytes", lambda *a: built.append(a))
    monkeypatch.setattr(
        server, "restore_projections_on_start", lambda p: None, raising=False
    )

    class _H:
        def _get_state(self, path):
            return {
                "storage": "s",
                "methodology": type("M", (), {"methodology": "m"})(),
                "project_path": path,
            }

    from src.mcp import gc_maintain

    monkeypatch.setattr(gc_maintain, "gc_maintain", lambda *a, **k: None)
    monkeypatch.setattr(gc_maintain, "startup_fold", lambda f: None)
    monkeypatch.setattr(
        "src.config.project_identity.ensure_project_identity", lambda *a, **k: None
    )
    monkeypatch.setattr(server, "_startup_stream_store", lambda p: None)
    monkeypatch.setattr("src.tracing.bind_process_project", lambda p: None)
    monkeypatch.setattr("src.tracing.resolve_native_core", lambda *a, **k: None)
    server._run_startup_phases(tmp_path, _H())
    assert built and built[0][0] == "s"


@verifies(
    "COM-1522", note="a capture holding only timingsMs lacks the required capture keys."
)
def test_capture_timings_only_rejected() -> None:
    """"""
    snap = _fixture_snapshot(_FixtureStorage())
    snap["capture"] = {"timingsMs": {"total": 1.0}}
    schema = _schema()
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(
            snap, {**schema["$defs"]["Snapshot"], "$defs": schema["$defs"]}
        )


@verifies(
    "COM-1522", note="the first request after the warm-up is served from the cache."
)
def test_warmup_first_request_from_cache(monkeypatch):
    """"""
    import src.mcp.atlas_snapshot as mod

    builds = []
    real = mod.build_snapshot_content
    monkeypatch.setattr(
        mod, "build_snapshot_content", lambda *a: builds.append(1) or real(*a)
    )
    monkeypatch.setattr(mod, "_CACHE", {})
    storage = _FixtureStorage()
    method = load_methodology(SAMPLE_METHODOLOGY_PATH)
    warm = mod.snapshot_bytes(storage, method, ROOT)  # the start-up phase
    assert mod.snapshot_bytes(storage, method, ROOT) == warm
    assert len(builds) == 1


@verifies("COM-1617")
def test_snapshot_schema_loads_without_repo_tree(tmp_path):
    """Built wheel ships snapshot.schema.json and atlas_snapshot loads it without the repo tree."""
    import importlib.util
    import shutil
    import subprocess
    import sys
    from zipfile import ZipFile

    from src.mcp.atlas_snapshot import SCHEMA_PATH, SCHEMA_VERSION

    assert (
        SCHEMA_PATH.read_bytes()
        == (ROOT / "crates/viz-core/schema/snapshot.schema.json").read_bytes()
    )

    pkg_root = tmp_path / "pkg"
    (pkg_root / "spec_editor/mcp").mkdir(parents=True)
    for name in ("pyproject.toml", "setup.py", "MANIFEST.in", "VERSION"):
        shutil.copy2(ROOT / name, pkg_root / name)
    (pkg_root / "README.md").write_text("Wheel schema test\n", encoding="utf-8")
    (pkg_root / "spec_editor/__init__.py").write_text("", encoding="utf-8")
    (pkg_root / "spec_editor/mcp/__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(
        ROOT / "src/mcp/atlas_snapshot.py",
        pkg_root / "spec_editor/mcp/atlas_snapshot.py",
    )
    shutil.copy2(
        ROOT / "src/mcp/snapshot.schema.json",
        pkg_root / "spec_editor/mcp/snapshot.schema.json",
    )

    dist_dir = tmp_path / "dist"
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"from setuptools.build_meta import build_wheel; build_wheel({str(dist_dir)!r})",
        ],
        cwd=pkg_root,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    wheel = next(dist_dir.glob("*.whl"))

    site_dir = tmp_path / "site-packages"
    with ZipFile(wheel) as archive:
        assert "spec_editor/mcp/snapshot.schema.json" in archive.namelist()
        archive.extractall(site_dir)

    installed_module = site_dir / "spec_editor/mcp/atlas_snapshot.py"
    spec = importlib.util.spec_from_file_location(
        "_wheel_atlas_snapshot", installed_module
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert (
        site_dir / "spec_editor/mcp/snapshot.schema.json"
    ).resolve() == mod.SCHEMA_PATH
    assert mod.SCHEMA_PATH.is_file()
    assert mod.SCHEMA_VERSION == SCHEMA_VERSION
    assert mod.RELATIONSHIP_FIELDS


_ARCHIMATE_ASPECTS = frozenset(
    {"motivation", "strategy", "business", "application", "technology"}
)


def _discover_archimate_example_projects() -> list[tuple[Path, object]]:
    examples_dir = ROOT / "data/examples"
    found: list[tuple[Path, object]] = []
    if not examples_dir.is_dir():
        return found
    default_archimate = ROOT / "data/methodologies/archimate.yaml"
    for candidate in sorted(examples_dir.iterdir()):
        if (
            not candidate.is_dir()
            or candidate.name == "bookstore"
            or not (candidate / "aspects").is_dir()
        ):
            continue
        method_file = candidate / "methodology.yaml"
        if method_file.is_file():
            method = load_methodology(method_file)
            if method.name == "archimate":
                found.append((candidate, method))
            continue
        aspect_dirs = {
            entry.name for entry in (candidate / "aspects").iterdir() if entry.is_dir()
        }
        if aspect_dirs & _ARCHIMATE_ASPECTS:
            found.append((candidate, load_methodology(default_archimate)))
    return found


def _build_archimate_demo_project(project_dir: Path) -> tuple[Path, object]:
    from src.mcp.validator import validate
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    archimate_path = ROOT / "data/methodologies/archimate.yaml"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "methodology.yaml").write_text(
        archimate_path.read_text(encoding="utf-8"), encoding="utf-8"
    )
    method = load_methodology(project_dir / "methodology.yaml")
    storage = FilesystemStorage(project_dir)

    elements = [
        Element(
            id="SRC-1",
            aspect="sources",
            element_type="source",
            title="Harborlight Freight Co. enterprise architecture charter",
            status=ElementStatus.REVIEWED,
            attributes={"kind": "feature"},
            content="Fictional freight logistics enterprise architecture model.",
        ),
        Element(
            id="GOAL-1",
            aspect="motivation",
            element_type="goal",
            title="Same-day shipment booking confirmation",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "horizon": "12m",
                "acceptance": [
                    {"id": "AC-1", "expected": "Bookings confirmed same day"}
                ],
            },
        ),
        Element(
            id="GOAL-2",
            aspect="motivation",
            element_type="goal",
            title="Transparent customs clearance tracking",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "horizon": "12m",
                "acceptance": [
                    {"id": "AC-1", "expected": "Customs status visible online"}
                ],
            },
        ),
        Element(
            id="CAP-1",
            aspect="strategy",
            element_type="capability",
            title="Freight Booking Management",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "maturity": "managed",
                "acceptance": [
                    {"id": "AC-1", "expected": "End-to-end booking capability"}
                ],
            },
            relationships={
                "realization": [RelationshipEntry(target="GOAL-1", role="realizes")],
                "composition": [RelationshipEntry(target="CAP-2", role="composes")],
            },
        ),
        Element(
            id="CAP-2",
            aspect="strategy",
            element_type="capability",
            title="Quote and Tariff Calculation",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "maturity": "defined",
                "acceptance": [{"id": "AC-1", "expected": "Tariff quotes computed"}],
            },
        ),
        Element(
            id="CAP-3",
            aspect="strategy",
            element_type="capability",
            title="Customs and Carrier Settlement",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "maturity": "managed",
                "acceptance": [
                    {"id": "AC-1", "expected": "Customs declarations settled"}
                ],
            },
            relationships={
                "realization": [RelationshipEntry(target="GOAL-2", role="realizes")],
            },
        ),
        Element(
            id="ACT-1",
            aspect="business",
            element_type="business_actor",
            title="Customer Operations Department",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "organization_unit": "Customer Operations",
                "location": "Harbor City",
            },
            relationships={
                "composition": [RelationshipEntry(target="ACT-2", role="position")],
            },
        ),
        Element(
            id="ACT-2",
            aspect="business",
            element_type="business_actor",
            title="Dispatch Coordinator Position",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "organization_unit": "Customer Operations",
                "location": "Harbor City",
            },
            relationships={
                "assignment": [RelationshipEntry(target="ROL-1", role="assigned_to")],
            },
        ),
        Element(
            id="ACT-3",
            aspect="business",
            element_type="business_actor",
            title="Operations Management Unit",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "organization_unit": "Operations Management",
                "location": "Harbor City",
            },
            relationships={
                "assignment": [RelationshipEntry(target="ROL-2", role="assigned_to")],
            },
        ),
        Element(
            id="ACT-4",
            aspect="business",
            element_type="business_actor",
            title="Shipper Counterparty Organisation",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "organization_unit": "External Counterparty",
                "location": "Regional",
            },
            relationships={
                "assignment": [RelationshipEntry(target="ROL-3", role="assigned_to")],
            },
        ),
        Element(
            id="ACT-5",
            aspect="business",
            element_type="business_actor",
            title="Customs Broker Partner",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "organization_unit": "External Counterparty",
                "location": "Port Zone",
            },
            relationships={
                "assignment": [RelationshipEntry(target="ROL-4", role="assigned_to")],
            },
        ),
        Element(
            id="ROL-1",
            aspect="business",
            element_type="business_role",
            title="Booking Coordinator",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "responsibility": "Validates and confirms shipment bookings",
                "raci_default": "R",
            },
            relationships={
                "assignment": [
                    RelationshipEntry(target="PRC-1", role="R"),
                    RelationshipEntry(target="ACTV-1", role="R"),
                    RelationshipEntry(target="ACTV-2", role="R"),
                    RelationshipEntry(target="ACTV-3", role="C"),
                ]
            },
        ),
        Element(
            id="ROL-2",
            aspect="business",
            element_type="business_role",
            title="Operations Supervisor",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "responsibility": "Accountable for booking and customs SLA",
                "raci_default": "A",
            },
            relationships={
                "assignment": [
                    RelationshipEntry(target="PRC-1", role="A"),
                    RelationshipEntry(target="PRC-2", role="A"),
                    RelationshipEntry(target="ACTV-1", role="A"),
                    RelationshipEntry(target="ACTV-2", role="A"),
                    RelationshipEntry(target="ACTV-3", role="A"),
                ]
            },
        ),
        Element(
            id="ROL-3",
            aspect="business",
            element_type="business_role",
            title="Freight Shipper",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "responsibility": "Submits cargo details and shipping instructions",
                "raci_default": "C",
            },
            relationships={
                "assignment": [
                    RelationshipEntry(target="ACTV-1", role="C"),
                    RelationshipEntry(target="ACTV-3", role="I"),
                ]
            },
        ),
        Element(
            id="ROL-4",
            aspect="business",
            element_type="business_role",
            title="Licensed Customs Broker",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "responsibility": "Prepares and files customs declarations",
                "raci_default": "R",
            },
            relationships={
                "assignment": [
                    RelationshipEntry(target="PRC-2", role="R"),
                    RelationshipEntry(target="ACTV-1", role="I"),
                    RelationshipEntry(target="ACTV-2", role="C"),
                    RelationshipEntry(target="ACTV-3", role="R"),
                ]
            },
        ),
        Element(
            id="OBJ-1",
            aspect="business",
            element_type="business_object",
            title="Shipment Booking Dossier",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={"data_classification": "internal"},
        ),
        Element(
            id="EVT-1",
            aspect="business",
            element_type="business_event",
            title="Booking Request Received",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={"bpmn_event_kind": "start"},
            relationships={
                "triggering": [RelationshipEntry(target="ACTV-1", role="starts")],
            },
        ),
        Element(
            id="PRC-1",
            aspect="business",
            element_type="business_process",
            title="Shipment Booking Process",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            children=["ACTV-1", "GTW-1", "ACTV-2"],
            attributes={
                "bpmn_kind": "process",
                "trigger": "Booking Request Received",
                "owner_role": "ROL-2",
                "acceptance": [
                    {"id": "AC-1", "expected": "Carrier slot booked and confirmed"}
                ],
            },
            relationships={
                "realization": [RelationshipEntry(target="CAP-1", role="realizes")],
                "flow": [RelationshipEntry(target="PRC-2", role="booking_dossier")],
            },
        ),
        Element(
            id="ACTV-1",
            aspect="business",
            element_type="business_activity",
            title="Validate Shipment Request",
            status=ElementStatus.REVIEWED,
            parent="PRC-1",
            derived_from=["SRC-1"],
            attributes={
                "bpmn_task_kind": "user",
                "raci": {"R": "ROL-1", "A": "ROL-2", "C": "ROL-3", "I": "ROL-4"},
            },
            relationships={
                "triggering": [RelationshipEntry(target="GTW-1", role="next")],
                "access": [RelationshipEntry(target="OBJ-1", role="read_write")],
            },
        ),
        Element(
            id="GTW-1",
            aspect="business",
            element_type="business_gateway",
            title="Tariff Approval Gateway",
            status=ElementStatus.REVIEWED,
            parent="PRC-1",
            derived_from=["SRC-1"],
            attributes={"bpmn_gateway_kind": "exclusive"},
            relationships={
                "triggering": [RelationshipEntry(target="ACTV-2", role="approved")],
            },
        ),
        Element(
            id="ACTV-2",
            aspect="business",
            element_type="business_activity",
            title="Confirm Carrier Slot",
            status=ElementStatus.REVIEWED,
            parent="PRC-1",
            derived_from=["SRC-1"],
            attributes={
                "bpmn_task_kind": "service",
                "raci": {"R": "ROL-1", "A": "ROL-2", "C": "ROL-4"},
            },
            relationships={
                "access": [RelationshipEntry(target="OBJ-1", role="write")],
            },
        ),
        Element(
            id="PRC-2",
            aspect="business",
            element_type="business_process",
            title="Customs Clearance Process",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            children=["ACTV-3"],
            attributes={
                "bpmn_kind": "process",
                "trigger": "Confirmed booking dossier",
                "owner_role": "ROL-2",
                "acceptance": [
                    {"id": "AC-1", "expected": "Customs declaration cleared"}
                ],
            },
            relationships={
                "realization": [RelationshipEntry(target="CAP-3", role="realizes")],
            },
        ),
        Element(
            id="ACTV-3",
            aspect="business",
            element_type="business_activity",
            title="Submit Customs Declaration",
            status=ElementStatus.REVIEWED,
            parent="PRC-2",
            derived_from=["SRC-1"],
            attributes={
                "bpmn_task_kind": "user",
                "raci": {"R": "ROL-4", "A": "ROL-2", "C": "ROL-1", "I": "ROL-3"},
            },
            relationships={
                "access": [RelationshipEntry(target="OBJ-1", role="read")],
            },
        ),
        Element(
            id="DAT-1",
            aspect="application",
            element_type="data_object",
            title="Shipment Record",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={"schema_ref": "schemas/shipment.json", "retention": "7y"},
        ),
        Element(
            id="SVC-1",
            aspect="application",
            element_type="application_service",
            title="Online Booking Service",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "sla": "99.9%",
                "acceptance": [{"id": "AC-1", "expected": "Serves booking process"}],
            },
            relationships={
                "serving": [
                    RelationshipEntry(target="PRC-1", role="serves"),
                    RelationshipEntry(target="ROL-1", role="serves"),
                ],
                "access": [RelationshipEntry(target="DAT-1", role="read_write")],
            },
        ),
        Element(
            id="APP-1",
            aspect="application",
            element_type="application_component",
            title="Booking Portal Application",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "runtime": "Node.js",
                "acceptance": [
                    {"id": "AC-1", "expected": "Realizes online booking service"}
                ],
            },
            relationships={
                "realization": [RelationshipEntry(target="SVC-1", role="realizes")],
            },
        ),
        Element(
            id="APP-2",
            aspect="application",
            element_type="application_component",
            title="Customs Gateway Application",
            status=ElementStatus.REVIEWED,
            derived_from=["SRC-1"],
            attributes={
                "runtime": "Python",
                "acceptance": [
                    {"id": "AC-1", "expected": "Supports customs clearance process"}
                ],
            },
            relationships={
                "serving": [RelationshipEntry(target="PRC-2", role="serves")],
                "realization": [RelationshipEntry(target="PRC-2", role="automates")],
                "access": [RelationshipEntry(target="DAT-1", role="read")],
            },
        ),
    ]
    for element in elements:
        storage.write_element(element)

    report = validate(storage, method, fix=False)
    assert report.errors == [], report.errors
    return project_dir, method


@verifies("COM-3183", "COM-3183.verify_archimate_demo_visualization")
def test_archimate_demo_snapshot_schema_valid(tmp_path: Path) -> None:
    if not (ROOT / "data/methodologies/archimate.yaml").is_file():
        pytest.skip("archimate methodology pack is not installed")
    """build_snapshot_content produces a schema-valid Atlas snapshot for the ArchiMate 3.2 demo project."""
    from src.mcp.atlas_snapshot import validate_snapshot

    schema = _schema()
    projects = [
        *_discover_archimate_example_projects(),
        _build_archimate_demo_project(tmp_path / "harborlight-freight"),
    ]
    for project_dir, method in projects:
        snap = json.loads(
            json.dumps(
                build_snapshot_content(
                    FilesystemStorage(project_dir), method, project_dir
                )
            )
        )
        jsonschema.validate(
            snap, {**schema["$defs"]["Snapshot"], "$defs": schema["$defs"]}
        )
        validate_snapshot(snap)
        _assert_relationship_contract(snap)
        _assert_projection_contract(snap)
        assert snap["methodologyName"] == "archimate"
        assert snap["methodology"]["name"] == "archimate"
        assert snap["elements"]
        assert snap["relationships"]
        assert snap["diagnostics"] == []
        element_aspects = {e["aspect"] for e in snap["elements"]}
        assert {"motivation", "strategy", "business", "application"} <= element_aspects
