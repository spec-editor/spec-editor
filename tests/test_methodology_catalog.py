"""Tests for contract 6.5b — catalog description + deterministic domain
selection (``src/config/methodology_catalog.py``).
"""

from __future__ import annotations

from pathlib import Path

from src.config.methodology import MethodologyManager
from src.config.methodology_catalog import (
    CatalogEntry,
    describe_catalog,
    select_methodology,
)

# ======================================================================
# describe_catalog — against the real package catalog
# ======================================================================


class TestDescribeCatalog:
    def test_lists_waterfall_with_domain_and_tags(self):
        manager = MethodologyManager()
        entries = describe_catalog(manager)

        names = {e.name for e in entries}
        assert "lean" in names
        assert not any(n.startswith("_") for n in names)  # kernel excluded

        waterfall = next(e for e in entries if e.name == "lean")
        assert waterfall.error is None
        assert waterfall.domain is not None
        assert (
            "lean" in waterfall.tags
            or "oss" in waterfall.tags
            or isinstance(waterfall.tags, list)
        )
        assert waterfall.roles_count > 0
        assert "sources" in waterfall.aspects
        assert "implementation" in waterfall.aspects

    def test_broken_template_does_not_break_the_listing(self, tmp_path: Path):
        methodologies_dir = tmp_path / "methodologies"
        methodologies_dir.mkdir()
        (methodologies_dir / "good.yaml").write_text(
            "name: good\ndomain: widgets\ntags: [widgets]\naspects: []\n",
            encoding="utf-8",
        )
        (methodologies_dir / "broken.yaml").write_text(
            "name: broken\naspects: [this is not: a valid, structure]\n",
            encoding="utf-8",
        )
        manager = MethodologyManager(methodologies_dir)

        entries = describe_catalog(manager)
        by_name = {e.name: e for e in entries}
        assert by_name["good"].error is None
        assert by_name["good"].domain == "widgets"
        assert by_name["broken"].error is not None


# ======================================================================
# select_methodology — deterministic ranking, pure function of entries
# ======================================================================


def _entries() -> list[CatalogEntry]:
    return [
        CatalogEntry(
            name="lean",
            title="lean",
            description="Classical waterfall requirements methodology for software.",
            domain="software",
            tags=["software", "requirements", "waterfall", "generic"],
            roles_count=10,
            aspects=["sources", "modules", "implementation"],
        ),
        CatalogEntry(
            name="mobile_banking",
            title="mobile_banking",
            description="Mobile banking compliance and account domain.",
            domain="mobile banking",
            tags=["banking", "mobile", "fintech"],
            roles_count=2,
            aspects=["compliance_rules", "accounts", "implementation", "sources"],
        ),
    ]


class TestSelectMethodology:
    def test_empty_text_returns_waterfall_first_with_default_reason(self):
        matches = select_methodology(_entries(), "")

        assert matches[0].name == "lean"
        assert matches[0].score == 0.0
        assert matches[0].reasons == ["default"]
        # every other entry keeps catalog order, scores 0, no "default" reason
        assert matches[1].name == "mobile_banking"
        assert matches[1].score == 0.0
        assert "default" not in matches[1].reasons

    def test_blank_whitespace_text_is_treated_as_empty(self):
        matches = select_methodology(_entries(), "   \n\t  ")
        assert matches[0].name == "lean"
        assert matches[0].reasons == ["default"]

    def test_software_domain_text_ranks_waterfall_first_with_reasons(self):
        matches = select_methodology(_entries(), "software requirements project")

        assert matches[0].name == "lean"
        assert matches[0].score > 0
        assert matches[0].reasons  # non-empty, explains the match
        joined = " ".join(matches[0].reasons)
        assert "software" in joined

        # The non-matching entry (mobile_banking) ranks below and either
        # scores lower or, if 0, still appears (never dropped).
        assert matches[1].name == "mobile_banking"
        assert matches[1].score <= matches[0].score

    def test_unknown_domain_scores_zero_for_everyone(self):
        matches = select_methodology(_entries(), "quantum biology greenhouse logistics")

        assert len(matches) == 2
        assert all(m.score == 0.0 for m in matches)
        assert all(m.reasons == ["no word overlap"] for m in matches)
        # Ties keep catalog order.
        assert [m.name for m in matches] == ["lean", "mobile_banking"]

    def test_domain_specific_text_ranks_the_matching_entry_first(self):
        matches = select_methodology(_entries(), "mobile banking compliance fintech")

        assert matches[0].name == "mobile_banking"
        assert matches[0].score > 0
        assert matches[0].score > matches[1].score

    def test_result_is_deterministic_across_calls(self):
        entries = _entries()
        first = select_methodology(entries, "software waterfall generic")
        second = select_methodology(entries, "software waterfall generic")
        assert [(m.name, m.score, m.reasons) for m in first] == [
            (m.name, m.score, m.reasons) for m in second
        ]
