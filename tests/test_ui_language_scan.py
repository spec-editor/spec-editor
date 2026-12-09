"""Unit tests for the interface-language scan wired into CI."""

import json
from pathlib import Path

import pytest

from src.tracing import implements_module
from src.ui.checks import VIOLATION_COMPARABLE_CONTROLS, VIOLATION_MIXED_SCREEN
from src.ui.scan import (
    ScanError,
    collect_labels,
    find_label_sources,
    main,
    normalize_label,
    scan,
)

implements_module("REQ-055")


REPO_ROOT = Path(__file__).resolve().parents[1]


def write_source(root: Path, package: str, payload: dict) -> Path:
    path = root / "packages" / package / "src" / "config" / "ui-presentation.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class TestLabelSourceDiscovery:
    def test_finds_every_package_config_and_skips_build_output(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c"
                }
            },
        )
        write_source(
            tmp_path,
            "other",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c"
                }
            },
        )
        buried = tmp_path / "packages/frontend/node_modules/ui-presentation.json"
        buried.parent.mkdir(parents=True, exist_ok=True)
        buried.write_text("{}", encoding="utf-8")

        found = find_label_sources(tmp_path)

        assert [p.parts[-4] for p in found] == ["frontend", "other"]

    def test_no_label_source_at_all_fails_closed(self, tmp_path):
        with pytest.raises(ScanError):
            scan(tmp_path)

    def test_unparseable_label_source_fails_closed(self, tmp_path):
        path = write_source(tmp_path, "frontend", {"strings": {}})
        path.write_text("{not json", encoding="utf-8")
        with pytest.raises(ScanError):
            scan(tmp_path)


class TestScan:
    def test_single_language_tree_is_clean(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c",
                    "empty": "\u0414\u0430\u043d\u043d\u044b\u0445 \u043d\u0435\u0442",
                },
                "legends": {
                    "traceMap": {
                        "entries": [
                            {
                                "key": "health:ok",
                                "label": "\u0411\u0435\u0437 \u0437\u0430\u043c\u0435\u0447\u0430\u043d\u0438\u0439",
                            }
                        ]
                    }
                },
            },
        )
        assert scan(tmp_path) == []

    def test_a_screen_mixing_languages_is_reported(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "archive": "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                    "obsolete": "Show obsolete",
                }
            },
        )
        violations = scan(tmp_path)
        assert VIOLATION_MIXED_SCREEN in {v.kind for v in violations}
        assert violations[0].screens[0].endswith(":strings")

    def test_a_legend_is_its_own_screen(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c"
                },
                "legends": {
                    "orgGraph": {
                        "entries": [
                            {
                                "key": "agent:ok",
                                "label": "\u0410\u0433\u0435\u043d\u0442 \u0432 \u043d\u043e\u0440\u043c\u0435",
                            },
                            {"key": "agent:bug", "label": "Agent in error"},
                        ]
                    }
                },
            },
        )
        violations = scan(tmp_path)
        assert [v.screens[0].endswith(":legends/orgGraph") for v in violations] == [
            True
        ]

    def test_comparable_controls_across_two_sources(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c"
                }
            },
        )
        write_source(tmp_path, "cycle", {"strings": {"retry": "Retry"}})
        violations = scan(tmp_path)
        comparable = [v for v in violations if v.kind == VIOLATION_COMPARABLE_CONTROLS]
        assert [v.meaning for v in comparable] == ["retry"]

    def test_is_deterministic(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "archive": "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                    "obsolete": "Show obsolete",
                }
            },
        )
        assert scan(tmp_path) == scan(tmp_path)


class TestNormalization:
    def test_placeholders_are_not_labels(self):
        cleaned = normalize_label(
            "«{source}» \u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b \u0437\u0430 {seconds} \u0441."
        )
        assert "source" not in cleaned
        assert "seconds" not in cleaned
        assert (
            "\u043d\u0435 \u043e\u0442\u0432\u0435\u0442\u0438\u043b \u0437\u0430"
            in cleaned
        )

    def test_declared_technical_terms_are_stripped_whole_word(self):
        terms = ("tested_by", "id")
        assert "tested_by" not in normalize_label(
            "\u0421\u0432\u044f\u0437\u044c tested_by: \u043f\u0440\u043e\u0432\u0435\u0440\u043a\u0430",
            terms,
        )
        assert "id" not in normalize_label(
            "\u041f\u043e\u0438\u0441\u043a \u043f\u043e id \u0438\u043b\u0438 \u0437\u0430\u0433\u043e\u043b\u043e\u0432\u043a\u0443…",
            terms,
        )
        # A term is stripped as a token, never as a fragment of a word.
        assert normalize_label("Identity", terms) == "Identity"

    def test_placeholders_and_terms_keep_the_tree_single_language(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "technicalTerms": ["implements", "list_all_elements"],
                "strings": {
                    "counter": "\u041f\u043e\u043a\u0430\u0437\u0430\u043d\u043e {shown} \u0438\u0437 {total} \u0443\u0437\u043b\u043e\u0432",
                    "source": "MCP: list_all_elements",
                },
                "legends": {
                    "traceMap": {
                        "entries": [
                            {
                                "key": "edge",
                                "label": "\u0421\u0432\u044f\u0437\u044c implements: \u0440\u0435\u0430\u043b\u0438\u0437\u0430\u0446\u0438\u044f",
                            }
                        ]
                    }
                },
            },
        )
        assert scan(tmp_path) == []

    def test_technical_terms_must_be_a_list_of_strings(self, tmp_path):
        write_source(
            tmp_path,
            "frontend",
            {
                "technicalTerms": "id",
                "strings": {"a": "\u0410\u0440\u0445\u0438\u0432"},
            },
        )
        with pytest.raises(ScanError):
            scan(tmp_path)


class TestCli:
    def test_clean_tree_exits_zero(self, tmp_path, capsys):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "retry": "\u041f\u043e\u0432\u0442\u043e\u0440\u0438\u0442\u044c"
                }
            },
        )
        assert main([str(tmp_path)]) == 0
        assert "one interface language per screen" in capsys.readouterr().out

    def test_violation_exits_one_and_names_the_screen(self, tmp_path, capsys):
        write_source(
            tmp_path,
            "frontend",
            {
                "strings": {
                    "archive": "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u0430\u0440\u0445\u0438\u0432",
                    "obsolete": "Show obsolete",
                }
            },
        )
        assert main([str(tmp_path)]) == 1
        err = capsys.readouterr().err
        assert "REQ-055" in err
        assert "Show obsolete" in err

    def test_missing_label_source_exits_two(self, tmp_path, capsys):
        assert main([str(tmp_path)]) == 2
        assert "no interface label source" in capsys.readouterr().err


class TestThisRepository:
    """The committed label sources are what CI runs the scan over."""

    def test_the_tree_has_a_label_source(self):
        assert find_label_sources(REPO_ROOT)

    def test_every_screen_is_single_language(self):
        assert scan(REPO_ROOT) == []

    def test_labels_are_collected_per_screen(self):
        screens = collect_labels(REPO_ROOT)
        assert any(screen.endswith(":strings") for screen in screens)
        assert any(":legends/" in screen for screen in screens)
