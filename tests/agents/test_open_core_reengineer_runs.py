"""The core-only reengineer run: cancelled and repeated runs keep the model."""

import asyncio
import shutil
from pathlib import Path

from src.agents.open_core_analysis import run_open_core_reengineer
from src.agents.tools import system_caller
from src.config.methodology import load_methodology
from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus
from src.tracing import implements_module, verifies

implements_module("COM-2822", "COM-2780", "COM-2787", "COM-3064")


from tests._methodology_fixture import SAMPLE_METHODOLOGY_PATH

METHODOLOGY = SAMPLE_METHODOLOGY_PATH


@verifies("COM-2822.keep_model_across_runs", "COM-2822")
def test_cancelled_and_repeated_runs_keep_elements(tmp_path):
    """"""
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    for number in range(4):  # two prompt batches
        (code / f"m{number}.py").write_text("x = 1\n" * 4000, encoding="utf-8")

    def run(*titles):
        """Answer one element per title; ``None`` cancels the run there."""
        answers = iter(titles)

        async def analyst(name, context):
            title = next(answers)
            if title is None:
                raise asyncio.CancelledError  # what Ctrl-C raises in the call
            sources = [
                line[4:].strip()
                for line in context["source_text"].splitlines()
                if line.startswith("--- ")
            ]
            element = {"aspect": "modules", "element_type": "module"}
            return {
                "elements": [
                    {
                        **element,
                        "title": title,
                        "content": title,
                        "provenance_sources": sources,
                    }
                ]
            }

        with system_caller(tmp_path):
            return asyncio.run(
                run_open_core_reengineer(
                    FilesystemStorage(tmp_path),
                    methodology,
                    code,
                    analyst,
                    str(tmp_path),
                    ("structure",),
                )
            )

    def model():
        storage = FilesystemStorage(tmp_path)
        return {
            storage.read_element(s.id).title: s.id
            for s in storage.list_all()
            if s.aspect != "sources"
        }

    try:
        run("Catalogue", None)
    except asyncio.CancelledError:
        pass
    else:
        raise AssertionError("the cancelled run did not end as cancelled")
    interrupted = model()
    assert set(interrupted) == {"Catalogue"}

    result = run("Catalogue", "Orders")
    assert result["status"] == "ok", result
    assert result["merged"] == [interrupted["Catalogue"]]
    first = model()
    assert set(first) == {"Catalogue", "Orders"}

    assert run("Payments", "Delivery")["status"] == "ok"
    second = model()
    assert set(second) == {"Catalogue", "Orders", "Payments", "Delivery"}
    assert first.items() <= second.items()


@verifies("COM-2780", "COM-2780.keep_element_titles", "COM-2787")
def test_open_core_reengineer_retires_removed_code_and_preserves_confirmed(tmp_path):
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "catalogue.py").write_text("x = 1\n", encoding="utf-8")
    (code / "orders.py").write_text("y = 2\n", encoding="utf-8")

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Catalogue",
            status=ElementStatus.CONFIRMED,
            content="Catalogue module",
            provenance={"source": "catalogue.py:1", "confidence": 1.0},
        )
    )
    storage.write_element(
        Element(
            id="MOD-002",
            aspect="modules",
            element_type="module",
            title="LegacyWorkflow",
            status=ElementStatus.CONFIRMED,
            content="Legacy workflow",
            provenance={"source": "removed.py:1", "confidence": 1.0},
        )
    )

    async def analyst(name, context):
        return {
            "elements": [
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Catalogue",
                    "content": "Catalogue module",
                    "provenance_source": "catalogue.py:1",
                },
                {
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Orders",
                    "content": "Orders module",
                    "status": "confirmed",
                    "provenance_source": "orders.py:1",
                },
            ]
        }

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage, methodology, code, analyst, str(tmp_path), ("structure",)
            )
        )

    assert result["status"] == "ok", result
    assert result["retired"] == ["MOD-002"]

    retired_el = storage.read_element("MOD-002")
    assert retired_el.status == ElementStatus.DEPRECATED
    assert retired_el.title == "LegacyWorkflow"
    assert "removed.py" in retired_el.content
    assert "removed" in retired_el.content.lower()

    kept = storage.read_element("MOD-001")
    assert kept.status == ElementStatus.CONFIRMED

    orders = [
        storage.read_element(s.id) for s in storage.list_all() if s.title == "Orders"
    ]
    assert len(orders) == 1
    assert orders[0].status == ElementStatus.REVIEWED


@verifies("COM-2780", "COM-2780.keep_element_titles", "COM-2787")
def test_open_core_reengineer_guards_tool_changes_and_records_evidence(tmp_path):
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    code = tmp_path / "code"
    code.mkdir()
    (code / "payments.py").write_text("def pay_async():\n    pass\n", encoding="utf-8")

    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(
            id="MOD-001",
            aspect="modules",
            element_type="module",
            title="Payments",
            status=ElementStatus.CONFIRMED,
            content="Processes payments synchronously",
            provenance={"source": "payments.py:1", "confidence": 1.0},
        )
    )

    tool_results: list[dict] = []

    async def analyst(name, context):
        call_tool = context["call_tool"]
        tool_results.append(
            await call_tool(
                "write_element",
                {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Payments",
                    "status": "reviewed",
                    "provenance_source": "payments.py:1",
                },
            )
        )
        tool_results.append(
            await call_tool(
                "write_element",
                {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Payments",
                    "status": "reviewed",
                    "content": "Processes payments asynchronously",
                    "provenance_source": "payments.py:1",
                    "change_reason": "Code uses pay_async(), contradicting sync spec",
                    "change_evidence": "payments.py:1",
                },
            )
        )
        return {}

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage, methodology, code, analyst, str(tmp_path), ("structure",)
            )
        )

    assert result["status"] == "ok", result
    assert tool_results[0]["status"] == "error"
    assert tool_results[1]["status"] == "ok"

    updated = storage.read_element("MOD-001")
    assert updated.status == ElementStatus.REVIEWED
    assert "Code uses pay_async(), contradicting sync spec" in updated.content
    assert "payments.py:1" in updated.content


@verifies("COM-3064", "COM-3064.link_detailed_scenario_targets")
def test_open_core_reengineer_behaviour_phase_links_detailed_scenarios(tmp_path):
    """End-to-end isolated core-only run feeds e2e evidence to behaviour phase,
    reports covered e2e share, and links each detailed_scenario directly to its
    steps' screens and endpoints without leaking links across scenarios."""
    shutil.copy(METHODOLOGY, tmp_path / "methodology.yaml")
    methodology = load_methodology(tmp_path / "methodology.yaml")
    storage = FilesystemStorage(tmp_path)

    code = tmp_path / "code"
    (code / "screens" / "orders").mkdir(parents=True)
    (code / "screens" / "billing").mkdir(parents=True)
    (code / "server").mkdir(parents=True)
    (code / "e2e").mkdir(parents=True)

    (code / "screens" / "orders" / "index.tsx").write_text(
        "export default function OrdersScreen() {\n"
        "  fetch('/api/orders');\n"
        "  return <div />;\n"
        "}\n",
        encoding="utf-8",
    )
    (code / "screens" / "billing" / "index.tsx").write_text(
        "export default function BillingScreen() {\n"
        "  fetch('/api/billing');\n"
        "  return <div />;\n"
        "}\n",
        encoding="utf-8",
    )
    (code / "server" / "api.ts").write_text(
        "app.get('/api/orders', listOrders);\napp.get('/api/billing', listBilling);\n",
        encoding="utf-8",
    )
    (code / "e2e" / "orders.spec.ts").write_text(
        "test('lists orders', async ({ page }) => {\n"
        "  await page.goto('/orders');\n"
        "});\n",
        encoding="utf-8",
    )

    prompts_by_phase: dict[str, list[str]] = {}
    reported: list[str] = []

    async def analyst(name, context):
        text = context["source_text"]
        if "Phase api:" in text:
            prompts_by_phase.setdefault("api", []).append(text)
            return {
                "elements": [
                    {
                        "aspect": "implementation",
                        "element_type": "api_endpoint",
                        "title": "GET /api/orders",
                        "content": "List orders.",
                        "provenance_source": "server/api.ts:1",
                    },
                    {
                        "aspect": "implementation",
                        "element_type": "api_endpoint",
                        "title": "GET /api/billing",
                        "content": "List billing.",
                        "provenance_source": "server/api.ts:2",
                    },
                ]
            }
        if "Phase ui:" in text:
            prompts_by_phase.setdefault("ui", []).append(text)
            return {
                "elements": [
                    {
                        "aspect": "user_interface",
                        "element_type": "section",
                        "title": "Main",
                        "content": "Main section.",
                        "provenance_source": "screens/orders/index.tsx:1",
                    },
                    {
                        "aspect": "user_interface",
                        "element_type": "screen",
                        "title": "Orders Screen",
                        "parent": "Main",
                        "content": "Orders list screen.",
                        "provenance_source": "screens/orders/index.tsx:1",
                    },
                    {
                        "aspect": "user_interface",
                        "element_type": "screen",
                        "title": "Billing Screen",
                        "parent": "Main",
                        "content": "Billing list screen.",
                        "provenance_source": "screens/billing/index.tsx:1",
                    },
                ]
            }
        if "Phase behaviour:" in text:
            prompts_by_phase.setdefault("behaviour", []).append(text)
            by_title = {
                storage.read_element(s.id).title: s.id for s in storage.list_all()
            }
            return {
                "elements": [
                    {
                        "aspect": "user_scenarios",
                        "element_type": "high_level_scenario",
                        "title": "Account Operations",
                        "content": "Manage orders and billing.",
                        "provenance_source": "screens/orders/index.tsx:1",
                    },
                    {
                        "aspect": "user_scenarios",
                        "element_type": "detailed_scenario",
                        "title": "Orders",
                        "parent": "Account Operations",
                        "content": "View orders.",
                        "provenance_source": "screens/orders/index.tsx:1",
                    },
                    {
                        "aspect": "user_scenarios",
                        "element_type": "step",
                        "title": "Open orders list",
                        "parent": "Orders",
                        "content": "Loads orders from API.",
                        "provenance_source": "screens/orders/index.tsx:2",
                    },
                    {
                        "aspect": "user_scenarios",
                        "element_type": "detailed_scenario",
                        "title": "Billing",
                        "parent": "Account Operations",
                        "content": "View billing.",
                        "provenance_source": "screens/billing/index.tsx:1",
                    },
                    {
                        "aspect": "user_scenarios",
                        "element_type": "step",
                        "title": "Open billing list",
                        "parent": "Billing",
                        "content": "Loads billing from API.",
                        "provenance_source": "screens/billing/index.tsx:2",
                    },
                ],
                "links": [
                    {
                        "source": "Open orders list",
                        "rel_type": "interacts_with",
                        "target": by_title["Orders Screen"],
                    },
                    {
                        "source": by_title["GET /api/orders"],
                        "rel_type": "implements",
                        "target": "Open orders list",
                    },
                    {
                        "source": "Open billing list",
                        "rel_type": "interacts_with",
                        "target": by_title["Billing Screen"],
                    },
                    {
                        "source": by_title["GET /api/billing"],
                        "rel_type": "implements",
                        "target": "Open billing list",
                    },
                ],
            }
        return {}

    with system_caller(tmp_path):
        result = asyncio.run(
            run_open_core_reengineer(
                storage,
                methodology,
                code,
                analyst,
                str(tmp_path),
                phases=("api", "ui", "behaviour"),
                report=reported.append,
                max_passes=1,
            )
        )

    assert result["status"] in ("ok", "partial"), result
    assert "e2e/orders.spec.ts" in "\n".join(prompts_by_phase["behaviour"])
    assert result["e2e_tests"]["total"] == 1
    assert result["e2e_tests"]["covered"] == 1
    assert result["e2e_tests"]["share"] == 1.0
    assert any(
        "e2e tests covered by scenarios: 1/1 (100%)" in line for line in reported
    ), reported

    elements_by_title = {
        storage.read_element(s.id).title: storage.read_element(s.id)
        for s in storage.list_all()
    }
    orders_dsc = elements_by_title["Orders"]
    billing_dsc = elements_by_title["Billing"]
    orders_scr = elements_by_title["Orders Screen"]
    billing_scr = elements_by_title["Billing Screen"]
    orders_ep = elements_by_title["GET /api/orders"]
    billing_ep = elements_by_title["GET /api/billing"]

    assert [r.target for r in orders_dsc.relationships.get("interacts_with", [])] == [
        orders_scr.id
    ]
    assert [r.target for r in billing_dsc.relationships.get("interacts_with", [])] == [
        billing_scr.id
    ]
    assert orders_dsc.id in {
        r.target for r in orders_ep.relationships.get("implements", [])
    }
    assert billing_dsc.id not in {
        r.target for r in orders_ep.relationships.get("implements", [])
    }
    assert billing_dsc.id in {
        r.target for r in billing_ep.relationships.get("implements", [])
    }
    assert orders_dsc.id not in {
        r.target for r in billing_ep.relationships.get("implements", [])
    }
