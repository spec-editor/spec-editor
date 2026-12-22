"""Engine-written records survive the public tools in every waterfall variant."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from src.agents.tools import read_element, run_validate_tool, write_element_tool
from src.config.methodology import load_methodology, upgrade_project_methodology
from src.config.translation_parity import methodology_differences
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module

implements_module("COM-2095.declare_engine_attributes", "COM-2099.check_estimate_scope")


pytestmark = [
    pytest.mark.usefixtures("identified_tool_caller"),
    pytest.mark.skipif(
        not (
            Path(__file__).resolve().parents[1]
            / "data"
            / "methodologies"
            / "waterfall.yaml"
        ).is_file(),
        reason="waterfall methodology pack is not installed",
    ),
]

_DIR = Path(__file__).resolve().parents[1] / "data" / "methodologies"
_NAMES = ["waterfall", *(p.stem for p in sorted(_DIR.glob("waterfall-*.yaml")))]
_TS = "2026-11-01T00:00:00+00:00"
_RECORDS = {
    "observation": {"text": "Seen in the field", "source": "SRC-001", "added_at": _TS},
    "analysis": {"analyst": "analyst", "ts": _TS, "source_points": []},
    "draft_analysis": {
        "answer": "No further analysis needed",
        "fingerprint": "current-version",
        "settled": "current-version",
        "source_id": "SRC-001",
    },
    "parked": {
        "by": "human:owner",
        "element_id": "COM-391",
        "reason": "Deferred by the owner",
        "until": None,
        "release": None,
        "plan_id": "plan-1",
    },
    "conflict_decisions": [{"question_id": "Q-1", "decided_by": "human:owner"}],
    "analysis_finished_by": {
        "author": "operator",
        "source_id": "SRC-001",
        "at": _TS,
        "fingerprint": "current-version",
    },
}
_DRAFT = {"draft_analysis", "analysis_finished_by", "conflict_decisions"}
# Types and records seen in the live model. Keep this independent of the declarations so
# removing an attribute from all translations cannot make the test pass.
_EXPECTED = {
    "sources.source": {
        "analysis",
        "draft_analysis",
        "parked",
        "conflict_decisions",
        "analysis_finished_by",
    },
    "modules.module": {"observation"},
    "modules.component": {"observation", "analysis", "parked", *_DRAFT},
    "user_scenarios.high_level_scenario": {"observation"},
    "user_scenarios.detailed_scenario": {"observation", "draft_analysis", "parked"},
    "user_scenarios.step": {"observation", "draft_analysis"},
    "user_interface.section": {"observation"},
    "user_interface.screen": {"observation", *_DRAFT},
    "user_interface.widget": {"observation", *_DRAFT},
    "user_interface.control": {"observation", "parked", *_DRAFT},
    "data_entities.entity": {"observation"},
    "data_entities.field": {"observation"},
    "non_functional.requirement": {"observation", "parked", *_DRAFT},
}
# SRC-BUG-1204 F2/F3: freeze the reported types and record combinations here,
# without depending on the live model or deriving coverage from the YAML.
_F2_WITHOUT_ESTIMATE = {
    **dict.fromkeys(("FIE-027", "FIE-032", "FIE-033"), "data_entities.field"),
    **dict.fromkeys(
        ("REQ-040", "REQ-041", "REQ-044", "REQ-045", "REQ-047", "REQ-054", "REQ-056"),
        "non_functional.requirement",
    ),
    **dict.fromkeys(("WID-074", "WID-076"), "user_interface.widget"),
}
_F3_RECORDS = {
    "COM-321": ("modules.component", {"draft_analysis"}),
    "COM-544": ("modules.component", {"draft_analysis"}),
    "COM-579": ("modules.component", {"draft_analysis"}),
    "WID-064": ("user_interface.widget", {"draft_analysis"}),
    "REQ-062": ("non_functional.requirement", {"draft_analysis"}),
    "COM-391": ("modules.component", {"parked"}),
    "WID-063": ("user_interface.widget", {"conflict_decisions"}),
    "COM-530": (
        "modules.component",
        {"draft_analysis", "conflict_decisions", "analysis_finished_by"},
    ),
}


def _raw(name):
    from src.config.methodology import _is_language_layer, merge_language_layer

    data = yaml.safe_load((_DIR / f"{name}.yaml").read_text(encoding="utf-8"))
    if _is_language_layer(data):
        base = yaml.safe_load((_DIR / "waterfall.yaml").read_text(encoding="utf-8"))
        return merge_language_layer(base, data)
    return data


def _declared(raw):
    return {
        (f"{aspect['name']}.{etype['name']}", attr["name"]): attr
        for aspect in raw["aspects"]
        for etype in aspect["element_types"]
        for attr in etype.get("attributes", [])
        if attr["name"] in _RECORDS
    }


@pytest.mark.parametrize("name", _NAMES)
def test_engine_attributes_declared_all_variants(name):
    """Check raw YAML: loader-added declarations cannot mask missing data."""
    declared = _declared(_raw(name))
    base = _declared(_raw("waterfall"))
    for qualified, names in _EXPECTED.items():
        for attr in names:
            key = (qualified, attr)
            assert key in declared, f"{name}: {key} not declared"
            expected_type = "list" if attr == "conflict_decisions" else "object"
            assert declared[key]["type"] == expected_type, (name, key)
    assert declared.keys() == base.keys()
    for key, attr in declared.items():
        structure = {k: v for k, v in attr.items() if k not in ("title", "description")}
        assert structure == {
            k: v for k, v in base[key].items() if k not in ("title", "description")
        }
        assert attr["title"].strip()
        if name != "waterfall":
            assert attr["title"] != base[key]["title"], (name, key)


@pytest.mark.parametrize("name", _NAMES[1:])
def test_engine_attributes_all_variants_structure(name):
    """A change to any one methodology must keep the entire structure in sync."""
    assert methodology_differences(_DIR / "waterfall.yaml", _DIR / f"{name}.yaml") == []


@pytest.fixture(params=_NAMES)
def project(tmp_path, request):
    """Upgrade an existing project copy before exercising the public tool path."""
    raw = _raw(request.param)
    for aspect in raw["aspects"]:
        for etype in aspect["element_types"]:
            etype["attributes"] = [
                a for a in etype.get("attributes", []) if a["name"] not in _RECORDS
            ]
    # Preserve the project's own declarations during the merge.
    raw["aspects"][0]["element_types"][0]["attributes"].append(
        {"name": "project_note", "type": "string", "title": "Project note"}
    )
    target = tmp_path / "methodology.yaml"
    target.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    lang = (
        request.param.removeprefix("waterfall-")
        if request.param != "waterfall"
        else "en"
    )
    merged = upgrade_project_methodology(tmp_path, _DIR, lang)
    expected = _declared(_raw(request.param))
    assert {(f"{a}.{t}", attr) for a, t, attr in merged} == expected.keys()
    upgraded = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert _declared(upgraded) == expected
    assert any(
        a["name"] == "project_note"
        for a in upgraded["aspects"][0]["element_types"][0]["attributes"]
    )
    before = target.read_bytes()
    assert upgrade_project_methodology(tmp_path, _DIR, lang) == []
    assert target.read_bytes() == before

    methodology = load_methodology(target)
    storage = FilesystemStorage(tmp_path)
    elements = []
    ids = {qualified: f"TEST-{i:03}" for i, qualified in enumerate(_EXPECTED, start=1)}
    ids["sources.source"] = "SRC-001"
    for qualified, names in _EXPECTED.items():
        aspect, etype = qualified.split(".")
        allowed = methodology.requirement_form.allowed_parent_types(aspect, etype)
        parent = ids[allowed[0]] if allowed and allowed[0] != qualified else None
        element = Element(
            id=ids[qualified],
            aspect=aspect,
            element_type=etype,
            parent=parent,
            title=f"Example {qualified}",
            content="Preserve the required behavior.",
            derived_from=["SRC-001"] if aspect != "sources" else [],
            tags=["reviewed"],
            attributes={k: deepcopy(_RECORDS[k]) for k in sorted(names)},
        )
        storage.write_element(element)
        elements.append(element.id)
    return storage, methodology, elements


@pytest.fixture
def listed_elements(project):
    """Minimal F2/F3 snapshots, including the stored creation estimate of REQ-147."""
    storage, methodology, elements = project
    templates = dict(zip(_EXPECTED, elements, strict=True))
    cases = {
        **{eid: (qualified, set()) for eid, qualified in _F2_WITHOUT_ESTIMATE.items()},
        "REQ-147": ("non_functional.requirement", set()),
        **_F3_RECORDS,
    }
    for eid, (qualified, records) in cases.items():
        template = storage.read_element(templates[qualified])
        attributes = {
            key: deepcopy(_RECORDS[key]) for key in sorted({"observation", *records})
        }
        if eid in {"REQ-147", "REQ-062", "WID-063", "WID-064"}:
            attributes["estimate"] = {
                "size": "M" if eid in {"REQ-062", "WID-064"} else "S",
                "novelty": "new" if eid == "REQ-147" else "edit",
                "modules": [templates["modules.module"]],
                "risk": "low" if eid == "REQ-147" else "high",
            }
        if eid == "WID-064":
            # The engine has not settled this draft; an optional record field
            # must not be filled in by an unrelated write.
            attributes["draft_analysis"].pop("settled")
        storage.write_element(
            template.model_copy(
                deep=True,
                update={
                    "id": eid,
                    "status": ElementStatus.CONFIRMED,
                    "title": f"Reported element {eid}",
                    "attributes": attributes,
                },
            )
        )
    return storage, methodology, cases


async def test_engine_attributes_declared_round_trip(project):
    storage, methodology, elements = project
    for eid in elements:
        before = await read_element(storage, eid)
        result = await write_element_tool(
            storage,
            methodology,
            id=eid,
            intent="update",
            title=before["title"],
            content=before["content"],
            attributes=deepcopy(before["attributes"]),
        )
        assert result["status"] == "ok", result
        assert await read_element(storage, eid) == before


@pytest.mark.parametrize(
    "qualified", ["non_functional.requirement", "modules.component"]
)
async def test_engine_attributes_declared_observation_text_update(project, qualified):
    storage, methodology, elements = project
    eid = elements[list(_EXPECTED).index(qualified)]
    before = await read_element(storage, eid)
    expected = deepcopy(before)
    expected["attributes"]["observation"]["text"] = "Changed text"
    result = await write_element_tool(
        storage,
        methodology,
        id=eid,
        intent="update",
        attributes={"observation": expected["attributes"]["observation"]},
    )
    assert result["status"] == "ok", result
    assert await read_element(storage, eid) == expected


async def test_engine_attributes_declared_no_undeclared_attribute(listed_elements):
    storage, methodology, _ = listed_elements
    report = await run_validate_tool(storage, methodology)
    assert "warnings" in report, report
    defects = [
        issue
        for issue in report["warnings"] + report["errors"]
        if issue["message"].startswith(("attribute_undeclared:", "attribute_type:"))
    ]
    assert defects == []


async def test_engine_written_attributes_declared_round_trip(listed_elements):
    """F3: all stored engine records can be sent back through write_element."""
    storage, methodology, _ = listed_elements
    for eid in _F3_RECORDS:
        before = await read_element(storage, eid)
        result = await write_element_tool(
            storage,
            methodology,
            id=eid,
            intent="update",
            title=before["title"],
            content=before["content"],
            attributes=deepcopy(before["attributes"]),
        )
        assert result["status"] == "ok", (eid, result)
        assert await read_element(storage, eid) == before, eid


@pytest.mark.parametrize("send_all_attributes", [False, True])
async def test_observation_text_listed_elements(listed_elements, send_all_attributes):
    """F2/F3: observation.text is the only changed value on all 21 reported elements."""
    storage, methodology, cases = listed_elements
    for eid in cases:
        before = await read_element(storage, eid)
        expected = deepcopy(before)
        expected["attributes"]["observation"]["text"] = "Updated observation text"
        attributes = expected["attributes"]
        if not send_all_attributes:
            attributes = {"observation": attributes["observation"]}
        result = await write_element_tool(
            storage,
            methodology,
            id=eid,
            intent="update",
            title=before["title"],
            content=before["content"],
            attributes=deepcopy(attributes),
        )
        assert result["status"] == "ok", (eid, result)
        assert await read_element(storage, eid) == expected, eid


async def test_estimate_scope_update_without_estimate(project):
    """COM-2099: metadata is writable; an analysis requirement change needs an estimate."""
    storage, methodology, elements = project
    eid = elements[list(_EXPECTED).index("non_functional.requirement")]
    before = await read_element(storage, eid)
    assert "estimate" not in before["attributes"]
    result = await write_element_tool(
        storage, methodology, id=eid, intent="update", tags=["metadata updated"]
    )
    assert result["status"] == "ok", result
    after = await read_element(storage, eid)
    assert after == {**before, "tags": ["metadata updated"]}

    result = await write_element_tool(
        storage,
        methodology,
        id=eid,
        intent="update",
        content="A changed requirement must carry its estimate.",
    )
    assert result["status"] == "error", result
    assert result["field"] == "estimate", result
    assert await read_element(storage, eid) == after
