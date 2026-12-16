from __future__ import annotations

from src.tracing import verifies


class _MemoryStorage:
    def __init__(self, elements):
        self._elements = {el.id: el for el in elements}

    def list_all(self):
        return list(self._elements.values())

    def read_element(self, element_id: str):
        return self._elements[element_id]


@verifies("COM-3021", "COM-3021.check_module_observable")
def test_check_module_observable_all_tested_components(tmp_path, monkeypatch):
    from src import tracing
    from src.code_index.bindings import refresh_held_index
    from src.storage.models import Element

    monkeypatch.setattr(tracing, "_operation_registry", {})
    mod_a = Element(
        id="MOD-901",
        aspect="modules",
        element_type="module",
        title="Sample Module A",
        status="tested",
        children=["COM-9001", "COM-9002", "COM-9003", "COM-9004"],
    )
    mod_b = Element(
        id="MOD-902",
        aspect="modules",
        element_type="module",
        title="Sample Module B",
        status="tested",
        children=["COM-9005"],
    )
    runtime_ok = Element(
        id="COM-9001",
        aspect="modules",
        element_type="component",
        title="Observable runtime component",
        status="tested",
        parent="MOD-901",
    )
    no_runtime = Element(
        id="COM-9002",
        aspect="modules",
        element_type="component",
        title="Static wording component",
        status="tested",
        parent="MOD-901",
        attributes={"no_runtime": True},
    )
    plain_marker = Element(
        id="COM-9003",
        aspect="modules",
        element_type="component",
        title="Plain element marker component",
        status="tested",
        parent="MOD-901",
    )
    not_tested = Element(
        id="COM-9004",
        aspect="modules",
        element_type="component",
        title="Reviewed component",
        status="reviewed",
        parent="MOD-901",
    )
    other_module = Element(
        id="COM-9005",
        aspect="modules",
        element_type="component",
        title="Other module component",
        status="tested",
        parent="MOD-902",
    )
    storage = _MemoryStorage(
        [mod_a, mod_b, runtime_ok, no_runtime, plain_marker, not_tested, other_module]
    )

    code = tmp_path / "sample_mod.py"
    code.write_text(
        '@implements("COM-9001.run")\n'
        "def run_ok():\n"
        "    return 1\n\n"
        '@implements("COM-9003")\n'
        "def plain_only():\n"
        "    return 2\n",
        encoding="utf-8",
    )
    refresh_held_index(tmp_path)

    before = tracing.check_module_observable("MOD-901", storage, project_path=tmp_path)
    assert before["passed"] is False
    assert before["tested_count"] == 3
    assert before["observable_count"] == 1
    assert before["no_runtime_count"] == 1
    assert before["unobservable"] == ["COM-9003"]
    assert before["results"]["COM-9003"]["verdict"] == "unobservable"
    assert before["results"]["COM-9002"]["runtime"] is False

    code.write_text(
        '@implements("COM-9001.run")\n'
        "def run_ok():\n"
        "    return 1\n\n"
        '@implements("COM-9003.execute")\n'
        "def execute_ok():\n"
        "    return 2\n",
        encoding="utf-8",
    )
    refresh_held_index(tmp_path)

    after = tracing.check_module_observable("MOD-901", storage, project_path=tmp_path)
    assert after["passed"] is True
    assert after["tested_count"] == 3
    assert after["observable_count"] == 2
    assert after["no_runtime_count"] == 1
    assert after["unobservable"] == []


@verifies(
    "COM-3022",
    "COM-3022.plan_observability_rollout",
    "COM-3022.verify_module_live_marks",
)
def test_rollout_order_and_post_release_live_marks(monkeypatch):
    from src import tracing
    from src.storage.models import Element, RelationshipEntry

    mod_leaf = Element(
        id="MOD-102",
        aspect="modules",
        element_type="module",
        title="Core Shared Dependency",
        status="tested",
        children=["COM-9101", "COM-9102", "COM-9103"],
    )
    mod_mid = Element(
        id="MOD-101",
        aspect="modules",
        element_type="module",
        title="Pipeline Helper Module",
        status="tested",
        relationships={
            "depends_on": [RelationshipEntry(role="depends_on", target="MOD-102")]
        },
    )
    mod_server = Element(
        id="MOD-001",
        aspect="modules",
        element_type="module",
        title="Server Module",
        status="tested",
        relationships={
            "depends_on": [RelationshipEntry(role="depends_on", target="MOD-102")]
        },
    )
    mod_pipeline = Element(
        id="MOD-011",
        aspect="modules",
        element_type="module",
        title="Delivery Pipeline Module",
        status="tested",
        relationships={
            "depends_on": [
                RelationshipEntry(role="depends_on", target="MOD-101"),
                RelationshipEntry(role="depends_on", target="MOD-001"),
            ]
        },
    )
    mod_other = Element(
        id="MOD-999",
        aspect="modules",
        element_type="module",
        title="Unrelated Module",
        status="tested",
    )
    mod_deprecated = Element(
        id="MOD-998",
        aspect="modules",
        element_type="module",
        title="Deprecated Module",
        status="deprecated",
    )
    comp_rt1 = Element(
        id="COM-9101",
        aspect="modules",
        element_type="component",
        title="Runtime component 1",
        status="tested",
        parent="MOD-102",
        attributes={"tested_at": "2026-11-23T10:00:00+00:00"},
    )
    comp_static = Element(
        id="COM-9102",
        aspect="modules",
        element_type="component",
        title="No-runtime component",
        status="tested",
        parent="MOD-102",
        attributes={"no_runtime": True, "tested_at": "2026-11-23T10:00:00+00:00"},
    )
    comp_rt2 = Element(
        id="COM-9103",
        aspect="modules",
        element_type="component",
        title="Runtime component 2",
        status="tested",
        parent="MOD-102",
        attributes={"tested_at": "2026-11-23T10:00:00+00:00"},
    )
    storage = _MemoryStorage(
        [
            mod_leaf,
            mod_mid,
            mod_server,
            mod_pipeline,
            mod_other,
            mod_deprecated,
            comp_rt1,
            comp_static,
            comp_rt2,
        ]
    )

    order = tracing.plan_observability_rollout(storage)
    assert "MOD-998" not in order
    assert set(order) == {"MOD-102", "MOD-001", "MOD-101", "MOD-011", "MOD-999"}
    assert order.index("MOD-102") < order.index("MOD-001")
    assert order.index("MOD-102") < order.index("MOD-101")
    assert order.index("MOD-001") < order.index("MOD-011")
    assert order.index("MOD-101") < order.index("MOD-011")
    assert order.index("MOD-011") < order.index("MOD-999")

    promotion = {
        "ts": "2026-11-23T12:00:00+00:00",
        "payload": {
            "revision": "rev-2026-11-23",
            "host": "HOST-live",
        },
    }

    monkeypatch.setattr(
        tracing,
        "_operation_registry",
        {"COM-9101.handle": lambda: None},
    )
    monkeypatch.setattr(
        tracing,
        "current_code_fingerprint",
        lambda address: f"fp:{address}",
    )

    with_unobservable = tracing.verify_module_live_marks(
        "MOD-102", storage, promotion, observations=[], marks=[]
    )
    assert with_unobservable["passed"] is False
    assert with_unobservable["unobservable"] == ["COM-9103"]
    assert with_unobservable["confirmed"] == ["COM-9102"]
    assert with_unobservable["waiting"] == ["COM-9101"]

    monkeypatch.setattr(
        tracing,
        "_operation_registry",
        {
            "COM-9101.handle": lambda: None,
            "COM-9103.sync": lambda: None,
        },
    )

    stand_only = tracing.verify_module_live_marks(
        "MOD-102",
        storage,
        promotion,
        observations=[],
        marks=[
            {
                "element_id": "COM-9101",
                "operation": "handle",
                "outcome": "ok",
                "code_fingerprint": "fp:COM-9101.handle",
                "level": "stand",
            }
        ],
    )
    assert stand_only["passed"] is False
    assert stand_only["observability"]["passed"] is True
    assert stand_only["unobservable"] == []
    assert stand_only["confirmed"] == ["COM-9102"]
    assert stand_only["waiting"] == ["COM-9101", "COM-9103"]

    live_marks = [
        {
            "element_id": "COM-9101",
            "operation": "handle",
            "outcome": "ok",
            "code_fingerprint": "fp:COM-9101.handle",
            "level": "live",
        },
        {
            "element_id": "COM-9103",
            "operation": "sync",
            "outcome": "ok",
            "code_fingerprint": "fp:COM-9103.sync",
            "level": "live",
        },
    ]
    verified = tracing.verify_module_live_marks(
        "MOD-102",
        storage,
        promotion,
        observations=[],
        marks=live_marks,
    )
    assert verified["passed"] is True
    assert verified["observability"]["passed"] is True
    assert verified["unobservable"] == []
    assert verified["waiting"] == []
    assert verified["findings"] == []
    assert verified["confirmed"] == ["COM-9101", "COM-9102", "COM-9103"]
