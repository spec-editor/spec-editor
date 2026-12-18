"""Unit tests for backend module library catalog search, semantic ranking, and MCPHandler tool."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import pytest
import yaml

from src.code_index import semantic_search
from src.config.methodology import (
    RequirementsModule,
    RequirementsModuleElement,
    RequirementsModuleReferenceCode,
    load_methodology,
)
from src.mcp.module_library_catalog import (
    discover_requirements_modules,
    score_module_project_fit,
    search_module_library,
    search_module_library_tool,
)
from src.mcp.server_constants import _READ_ONLY_TOOLS, _READ_TOOLS
from src.mcp.server_handler import MCPHandler
from src.tracing import verifies

_PROJECT_METHODOLOGY_YAML = """\
name: waterfall
version: "1.4"
modification: 2
aspects:
  - name: sources
    title: Sources
    element_types:
      - name: source
        title: Source
  - name: modules
    title: Modules
    element_types:
      - name: module
        title: Module
      - name: component
        title: Component
    relationship_types:
      - name: depends_on
        title: Depends On
        source_aspects: [modules]
        target_aspects: [modules]
  - name: user_interface
    title: User Interface
    element_types:
      - name: widget
        title: Widget
  - name: data_entities
    title: Data Entities
    element_types:
      - name: entity
        title: Entity
  - name: non_functional
    title: Non-Functional
    element_types:
      - name: requirement
        title: Requirement
"""


def _write_sample_project(tmp_path: Path) -> Path:
    project = tmp_path / "sample-project"
    (project / "aspects" / "modules").mkdir(parents=True)
    (project / "aspects" / "user_interface").mkdir(parents=True)
    (project / "aspects" / "sources").mkdir(parents=True)
    (project / "src").mkdir(parents=True)

    (project / "methodology.yaml").write_text(
        _PROJECT_METHODOLOGY_YAML, encoding="utf-8"
    )
    (project / "aspects" / "modules" / "COM-001.md").write_text(
        "---\n"
        "id: COM-001\n"
        "element_type: component\n"
        "title: Core Service\n"
        "status: reviewed\n"
        "---\n\n"
        "Core service component.\n",
        encoding="utf-8",
    )
    (project / "aspects" / "user_interface" / "WID-001.md").write_text(
        "---\n"
        "id: WID-001\n"
        "element_type: widget\n"
        "title: Dashboard Shell\n"
        "status: reviewed\n"
        "---\n\n"
        "Main shell widget.\n",
        encoding="utf-8",
    )
    (project / "src" / "service.py").write_text(
        "def run_service() -> bool:\n    return True\n", encoding="utf-8"
    )
    return project


def _make_module(
    module_id: str,
    *,
    name: str,
    description: str,
    methodology: str = "waterfall",
    modification: int = 2,
    author: str = "sample-author",
    price_usd: float = 20.0,
    rating: float = 4.6,
    tags: list[str] | None = None,
    aspect: str = "modules",
    element_type: str = "component",
    language: str = "python",
    code_content: str = "def execute_step() -> bool:\n    return True\n",
) -> RequirementsModule:
    return RequirementsModule(
        id=module_id,
        name=name,
        version="1.0.0",
        methodology=methodology,
        methodology_modification=modification,
        description=description,
        author=author,
        price_usd=price_usd,
        rating=rating,
        tags=tags or [],
        elements=[
            RequirementsModuleElement(
                id="EL-001",
                aspect=aspect,
                element_type=element_type,
                title=f"{name} Element",
                content=description,
            )
        ],
        reference_code=[
            RequirementsModuleReferenceCode(
                path="src/impl.py",
                language=language,
                description=f"Reference code for {name}.",
                content=code_content,
            )
        ],
    )


def _install_fake_embeddings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install a deterministic 3D semantic embedding model in ``semantic_search``."""

    class FakeTextEmbedding:
        def __init__(self, **kwargs):
            pass

        def embed(self, texts):
            vectors = []
            for raw in texts:
                t = raw.lower()
                # Dimension 0: payment / billing / invoice / checkout meaning
                if any(k in t for k in ("payment", "invoicing")):
                    vectors.append([0.96, 0.0, 0.28])
                elif any(k in t for k in ("stripe", "subscription", "charge")):
                    vectors.append([1.0, 0.0, 0.0])
                # Dimension 1: feedback / screenshot / bug report meaning
                elif any(
                    k in t for k in ("feedback", "defect", "screenshot", "annotation")
                ):
                    vectors.append([0.0, 1.0, 0.0])
                # Dimension 2: authentication / sso / token meaning
                elif any(k in t for k in ("oauth", "jwt", "authentication", "login")):
                    vectors.append([0.0, 0.0, 1.0])
                else:
                    vectors.append([0.0, 0.0, 0.0])
            return vectors

    fake_mod = types.ModuleType("fastembed")
    fake_mod.TextEmbedding = FakeTextEmbedding
    monkeypatch.setitem(sys.modules, "fastembed", fake_mod)
    monkeypatch.setattr(semantic_search, "_model", None)
    monkeypatch.setattr(semantic_search, "_extra_installed", lambda: True)


@verifies("WID-168")
def test_semantic_ranking_and_project_fit_scoring_over_requirements_modules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Semantic search ranks RequirementsModule entries by meaning and project fit."""
    _install_fake_embeddings(monkeypatch)
    project = _write_sample_project(tmp_path)
    methodology = load_methodology(project / "methodology.yaml")

    billing_compatible = _make_module(
        "billing-mod2",
        name="Stripe Recurring Charge Processor",
        description="Handles subscription card charges and tax reconciliation.",
        methodology="waterfall",
        modification=2,
        author="billing-team",
        price_usd=30.0,
        rating=4.8,
        tags=["stripe", "subscriptions"],
        aspect="modules",
        element_type="component",
        language="python",
        code_content="def charge_customer_card(amount: int) -> dict:\n    return {'amount': amount}\n",
    )
    billing_wrong_mod = _make_module(
        "billing-mod1",
        name="Stripe Recurring Charge Prior Mod",
        description="Handles subscription card charges for modification 1.",
        methodology="waterfall",
        modification=1,
        author="billing-team",
        price_usd=25.0,
        rating=4.9,
        tags=["stripe", "subscriptions"],
    )
    billing_wrong_methodology = _make_module(
        "billing-agile",
        name="Agile Subscription Charges",
        description="Handles subscription card charges in agile models.",
        methodology="agile",
        modification=2,
        author="agile-labs",
        price_usd=15.0,
        rating=4.2,
        aspect="unknown_aspect",
        element_type="story",
    )
    feedback_compatible = _make_module(
        "feedback-mod2",
        name="Screenshot Defect Drawer",
        description="Captures visual screenshot annotations from reviewers.",
        methodology="waterfall",
        modification=2,
        author="ux-tools",
        price_usd=10.0,
        rating=4.9,
        aspect="user_interface",
        element_type="widget",
    )

    # Verify individual project-fit scores directly
    fit_high = score_module_project_fit(
        billing_compatible,
        methodology,
        project_aspects={"modules", "user_interface"},
        project_languages={"python"},
    )
    fit_partial = score_module_project_fit(
        billing_wrong_mod,
        methodology,
        project_aspects={"modules", "user_interface"},
        project_languages={"python"},
    )
    fit_incompatible = score_module_project_fit(
        billing_wrong_methodology,
        methodology,
        project_aspects={"modules", "user_interface"},
        project_languages={"python"},
    )

    assert fit_high["compatible"] is True
    assert fit_high["level"] == "high"
    assert fit_high["score"] == 1.0
    assert fit_high["methodology_match"] is True
    assert fit_high["modification_match"] is True

    assert fit_partial["compatible"] is False
    assert fit_partial["level"] == "partial"
    assert fit_partial["methodology_match"] is True
    assert fit_partial["modification_match"] is False
    assert 0.40 <= fit_partial["score"] < fit_high["score"]

    assert fit_incompatible["compatible"] is False
    assert fit_incompatible["level"] == "incompatible"
    assert fit_incompatible["methodology_match"] is False
    assert fit_incompatible["score"] < fit_partial["score"]

    # Query shares zero words with "Stripe Recurring Charge" — matched purely by semantic vector
    catalog = [
        billing_wrong_methodology,
        feedback_compatible,
        billing_wrong_mod,
        billing_compatible,
    ]
    result = search_module_library(
        project,
        query="online payment processing and invoicing",
        modules=catalog,
    )

    assert result["status"] == "ok"
    assert result["semantic_status"] == "ok"
    assert result["project"]["methodology"] == "waterfall"
    assert result["project"]["methodology_modification"] == 2

    returned_ids = [entry["id"] for entry in result["modules"]]
    # Unrelated feedback module is excluded by semantic threshold; billing modules are ranked by semantic + fit
    assert "feedback-mod2" not in returned_ids
    assert returned_ids == ["billing-mod2", "billing-mod1", "billing-agile"]

    top = result["modules"][0]
    assert top["id"] == "billing-mod2"
    assert top["methodology"] == "waterfall"
    assert top["methodology_modification"] == 2
    assert top["author"] == "billing-team"
    assert top["price_usd"] == 30.0
    assert top["rating"] == 4.8
    assert top["semantic_score"] > 0.9
    assert top["fit"]["compatible"] is True
    assert top["fit_score"] == 1.0

    # compatible_only filters out mismatched modification and methodology entries
    compat_only = search_module_library(
        project,
        query="online payment processing and invoicing",
        modules=catalog,
        compatible_only=True,
    )
    assert [m["id"] for m in compat_only["modules"]] == ["billing-mod2"]


@verifies("WID-168")
def test_catalog_browse_and_no_embeddings_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Empty query orders catalog by project fit + rating; missing embeddings extra degrades cleanly."""
    project = _write_sample_project(tmp_path)
    mod_a = _make_module(
        "mod-a",
        name="Feedback Capture Widget",
        description="Collects reviewer defect reports.",
        methodology="waterfall",
        modification=2,
        rating=4.5,
        price_usd=12.0,
    )
    mod_b = _make_module(
        "mod-b",
        name="Audit Trail Recorder",
        description="Appends signed compliance logs.",
        methodology="waterfall",
        modification=2,
        rating=4.9,
        price_usd=18.0,
    )
    mod_c = _make_module(
        "mod-c",
        name="Other Methodology Module",
        description="Agile backlog tracker.",
        methodology="agile",
        modification=1,
        rating=5.0,
        aspect="unknown",
        element_type="unknown",
    )

    browse = search_module_library(project, query="", modules=[mod_c, mod_a, mod_b])
    assert [m["id"] for m in browse["modules"]] == ["mod-b", "mod-a", "mod-c"]

    monkeypatch.setattr(semantic_search, "_extra_installed", lambda: False)
    lexical_res = search_module_library(
        project,
        query="compliance logs",
        modules=[mod_a, mod_b, mod_c],
    )
    assert lexical_res["status"] == "ok"
    assert lexical_res["semantic_status"] == "not_installed"
    assert [m["id"] for m in lexical_res["modules"]] == ["mod-b"]


@verifies("WID-168")
def test_search_module_library_mcp_handler_readonly_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """search_module_library is exposed as a read-only MCP tool in MCPHandler."""
    _install_fake_embeddings(monkeypatch)
    project = _write_sample_project(tmp_path)

    pkg_dir = project / "modules" / "custom-feedback"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "module.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "custom-feedback",
                "name": "Custom Defect Screenshot Widget",
                "version": "1.3.0",
                "methodology": "waterfall",
                "methodology_modification": 2,
                "description": "Annotated screenshot feedback drawer for QA reviewers.",
                "author": "qa-guild",
                "price_usd": 19.0,
                "rating": 4.95,
                "tags": ["feedback", "screenshot"],
                "elements": [
                    {
                        "id": "WID-CF-1",
                        "aspect": "user_interface",
                        "element_type": "widget",
                        "title": "Screenshot Annotation Overlay",
                        "content": "Draws feedback markers over UI screenshots.",
                    }
                ],
                "reference_code": [
                    {
                        "path": "src/overlay.py",
                        "language": "python",
                        "description": "Screenshot feedback overlay helper.",
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (pkg_dir / "src").mkdir()
    (pkg_dir / "src" / "overlay.py").write_text(
        "def capture_feedback_annotation(note: str) -> dict:\n    return {'note': note}\n",
        encoding="utf-8",
    )

    discovered = discover_requirements_modules(project / "modules")
    assert [m.id for m in discovered] == ["custom-feedback"]
    assert discovered[0].rating == 4.95

    assert "search_module_library" in _READ_TOOLS
    assert "search_module_library" in _READ_ONLY_TOOLS

    handler = MCPHandler(project_path=project, writable=False)
    listed = handler.handle_request("tools/list")["tools"]
    schema = next((t for t in listed if t["name"] == "search_module_library"), None)
    assert schema is not None
    assert schema["annotations"]["readOnlyHint"] is True
    assert schema["annotations"]["idempotentHint"] is True
    assert "project_path" in schema["inputSchema"]["properties"]
    assert "query" in schema["inputSchema"]["properties"]

    call_resp = handler.handle_request(
        "tools/call",
        {
            "name": "search_module_library",
            "arguments": {
                "project_path": str(project),
                "query": "defect screenshot annotation",
            },
        },
    )
    assert not call_resp.get("isError"), call_resp
    payload = json.loads(call_resp["content"][0]["text"])
    assert payload["status"] == "ok"
    assert payload["count"] >= 1
    first = payload["modules"][0]
    assert first["id"] == "custom-feedback"
    assert first["methodology"] == "waterfall"
    assert first["methodology_modification"] == 2
    assert first["author"] == "qa-guild"
    assert first["price_usd"] == 19.0
    assert first["rating"] == 4.95
    assert first["fit"]["compatible"] is True
    assert first["fit"]["level"] == "high"

    direct = search_module_library_tool(
        str(project),
        query="defect screenshot annotation",
        catalog_dir=str(project / "modules"),
    )
    assert [m["id"] for m in direct["modules"]] == ["custom-feedback"]
