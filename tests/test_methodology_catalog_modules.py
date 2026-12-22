"""Tests for COM-3093: modular industry methodology catalogue including paid modules."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from src.config.methodology import MethodologyManager
from src.config.methodology_catalog import (
    INDUSTRY_DOMAINS,
    MethodologyEntitlementError,
    describe_catalog,
    list_industry_methodologies,
    list_methodology_versions,
    load_industry_methodology_module,
    load_methodology_version,
)
from src.tracing import verifies


def _write_yaml(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _module_doc(
    *,
    name: str,
    domain: str,
    industry: str,
    aspect_name: str,
    aspect_title: str,
    element_type: str,
    paid: bool = False,
    price_usd: float = 0.0,
    entitlement: str | None = None,
    provider: str = "sample-partner",
) -> dict:
    return {
        "name": name,
        "version": "1.0",
        "domain": domain,
        "description": f"Modular {industry} methodology.",
        "tags": [industry],
        "module": {
            "module_id": name,
            "industry": industry,
            "paid": paid,
            "price_usd": price_usd,
            "entitlement": entitlement,
            "provider": provider,
        },
        "aspects": [
            {
                "name": aspect_name,
                "title": aspect_title,
                "element_types": [
                    {
                        "name": element_type,
                        "title": element_type.replace("_", " ").title(),
                    }
                ],
                "relationship_types": [],
            }
        ],
    }


def _populate_industry_modules(modules_dir: Path) -> None:
    _write_yaml(
        modules_dir / "medicine" / "methodology.yaml",
        _module_doc(
            name="medicine",
            domain="medicine",
            industry="medicine",
            aspect_name="hazards",
            aspect_title="Clinical Hazards",
            element_type="hazard",
            paid=True,
            price_usd=99.0,
            entitlement="partner-medicine",
        ),
    )
    _write_yaml(
        modules_dir / "medicine" / "methodology-de.yaml",
        {
            "base": "methodology.yaml",
            "language": "de",
            "texts": {
                "description": "Modulare Methodik fuer Medizin.",
                "aspects.hazards.title": "Klinische Risiken",
            },
        },
    )
    _write_yaml(
        modules_dir / "fintech" / "methodology.yaml",
        _module_doc(
            name="fintech",
            domain="fintech",
            industry="fintech",
            aspect_name="regulatory_controls",
            aspect_title="Regulatory Controls",
            element_type="control",
            paid=True,
            price_usd=149.0,
            entitlement="partner-fintech",
        ),
    )
    _write_yaml(
        modules_dir / "games" / "methodology.yaml",
        _module_doc(
            name="games",
            domain="games",
            industry="games",
            aspect_name="game_mechanics",
            aspect_title="Game Mechanics",
            element_type="mechanic",
            paid=False,
            price_usd=0.0,
            entitlement=None,
            provider="community",
        ),
    )
    _write_yaml(
        modules_dir / "internal_systems" / "methodology.yaml",
        _module_doc(
            name="internal_systems",
            domain="internal systems",
            industry="internal_systems",
            aspect_name="business_processes",
            aspect_title="Business Processes",
            element_type="process",
            paid=False,
            price_usd=0.0,
            entitlement=None,
            provider="community",
        ),
    )


@verifies(
    "COM-3093",
    "COM-3093.list_industry_methodologies",
    "COM-3093.load_industry_methodology_module",
)
def test_industry_methodology_modules_and_paid_metadata(tmp_path: Path):
    modules_dir = tmp_path / "industry_modules"
    _populate_industry_modules(modules_dir)

    manager = MethodologyManager(modules_dirs=[modules_dir])

    # Bundled waterfall versions (COM-1313) remain discoverable and loadable alongside modules.
    all_entries = describe_catalog(manager)
    if manager.find("waterfall") is not None:
        waterfall_entries = [
            e for e in all_entries if e.title == "waterfall" and e.error is None
        ]
        assert {e.language for e in waterfall_entries} >= {"en", "ru"}
        assert all(not e.is_module and not e.paid for e in waterfall_entries)

        versions = list_methodology_versions(manager)
        assert any(v.title == "waterfall" and v.language == "en" for v in versions)
        waterfall_ru = load_methodology_version(manager, "waterfall", "ru")
        assert "ru" in waterfall_ru.tags

    # Industry methodology modules are discovered with domain, aspects, languages, and paid metadata.
    modules = list_industry_methodologies(manager)
    by_id = {m.module_id: m for m in modules}
    assert set(by_id) == set(INDUSTRY_DOMAINS)

    med = by_id["medicine"]
    assert med.industry == "medicine"
    assert med.domain == "medicine"
    assert "hazards" in med.aspects
    assert med.languages == ["en", "de"]
    assert med.paid is True
    assert med.price_usd == 99.0
    assert med.entitlement == "partner-medicine"
    assert med.provider == "sample-partner"

    fintech = by_id["fintech"]
    assert fintech.paid is True
    assert fintech.price_usd == 149.0
    assert fintech.entitlement == "partner-fintech"
    assert "regulatory_controls" in fintech.aspects

    games = by_id["games"]
    assert games.paid is False
    assert games.price_usd == 0.0
    assert games.entitlement is None
    assert "game_mechanics" in games.aspects

    internal = by_id["internal_systems"]
    assert internal.paid is False
    assert "business_processes" in internal.aspects

    # Filtering by industry and paid flag.
    free_only = list_industry_methodologies(manager, include_paid=False)
    assert {m.module_id for m in free_only} == {"games", "internal_systems"}

    internal_only = list_industry_methodologies(manager, industry="internal systems")
    assert [m.module_id for m in internal_only] == ["internal_systems"]

    # Loading free modules succeeds even with empty entitlements.
    loaded_games = load_industry_methodology_module(
        manager, "games", entitlements=set()
    )
    assert loaded_games.name == "games"
    assert loaded_games.module is not None
    assert loaded_games.module.paid is False
    assert any(a.name == "game_mechanics" for a in loaded_games.aspects)

    # Loading paid modules enforces entitlement when entitlements are provided.
    with pytest.raises(MethodologyEntitlementError, match="partner-medicine"):
        load_industry_methodology_module(manager, "medicine", entitlements=set())

    loaded_med_de = load_industry_methodology_module(
        manager,
        "medicine",
        language="de",
        entitlements={"partner-medicine"},
    )
    assert loaded_med_de.name == "medicine"
    assert "de" in loaded_med_de.tags
    assert loaded_med_de.module is not None
    assert loaded_med_de.module.paid is True
    assert loaded_med_de.module.price_usd == 99.0
    assert loaded_med_de.module.entitlement == "partner-medicine"
    assert any(a.name == "hazards" for a in loaded_med_de.aspects)

    # Missing module or missing language raises FileNotFoundError.
    with pytest.raises(FileNotFoundError):
        load_industry_methodology_module(manager, "nonexistent")
    with pytest.raises(FileNotFoundError):
        load_industry_methodology_module(
            manager, "medicine", language="fr", entitlements={"partner-medicine"}
        )
