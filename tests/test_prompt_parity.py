"""Prompt templates exist for all ten languages with en.yaml's keys and placeholders."""

from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from src.config.prompt_loader import PromptLoader
from src.config.translation_parity import (
    SUPPORTED_LANGUAGES,
    methodology_differences,
    methodology_file,
    placeholders,
    prompt_differences,
    verify_prompt_completeness,
    verify_prompt_parity,
)
from src.tracing import implements_module, verifies

implements_module("COM-1545", "COM-1546", "COM-1548", "COM-1544", "COM-2321")


PROMPTS = Path(__file__).resolve().parent.parent / "data" / "prompts"


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
def test_prompt_parity(lang):
    path = PROMPTS / f"{lang}.yaml"
    assert path.is_file(), f"{path} is missing"
    assert prompt_differences(PROMPTS / "en.yaml", path) == []


def test_prompt_parity_detects_missing_key_and_placeholder(tmp_path):
    en = tmp_path / "en.yaml"
    en.write_text("a: 'x {n}'\nb: 'y'\n", encoding="utf-8")
    other = tmp_path / "de.yaml"
    other.write_text("a: 'x'\n", encoding="utf-8")
    diffs = prompt_differences(en, other)
    assert "missing key b" in diffs
    assert any(d.startswith("placeholders of a") for d in diffs)
    assert placeholders("{n!r} {m:>3}") == ["m:>3", "n!r"]


def test_language_selection_refuses_unsupported(tmp_path):
    (tmp_path / "en.yaml").write_text("a: x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        PromptLoader(prompts_dir=tmp_path, language="xx")
    loader = PromptLoader(
        prompts_dir=tmp_path, language="fr"
    )  # supported, file missing
    assert loader.get("a") == "x"
    with pytest.raises(ValueError):
        loader.set_language("xx")


@pytest.mark.parametrize("lang", [x for x in SUPPORTED_LANGUAGES if x != "en"])
def test_prompt_parity_verify(lang):
    assert verify_prompt_parity(PROMPTS, lang) == []


@pytest.mark.parametrize("lang", [x for x in SUPPORTED_LANGUAGES if x != "en"])
def test_prompt_completeness(lang):
    assert verify_prompt_completeness(PROMPTS, lang) == []


def test_prompt_completeness_detects_truncated_template(tmp_path):
    body = "## Rules\n\n" + "".join(f"{i}. rule number {i} text\n" for i in range(1, 9))
    (tmp_path / "en.yaml").write_text(
        "task: |\n" + "".join(f"  {l}\n" for l in body.splitlines()), encoding="utf-8"
    )
    (tmp_path / "de.yaml").write_text(
        "task: |\n  ## Regeln\n\n  1. Regel\n", encoding="utf-8"
    )
    out = verify_prompt_completeness(tmp_path, "de")
    assert any(m.startswith("de: task: size") for m in out)
    assert any(m.startswith("de: task: numbered rules 1, expected 8") for m in out)


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
@verifies(
    "COM-1544",
    note="every language methodology matches waterfall.yaml in structure and values.",
)
def test_methodology_parity(lang):
    """"""
    from src.config.methodology import MethodologyManager

    if MethodologyManager().find("waterfall") is None:
        pytest.skip("waterfall methodology pack is not installed")
    methods = PROMPTS.parent / "methodologies"
    path = methods / methodology_file(lang)
    assert path.is_file(), f"{path} is missing"
    assert methodology_differences(methods / "waterfall.yaml", path) == [], lang


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
@verifies("COM-1544", note="values and flags cannot drift behind identical keys.")
def test_methodology_parity_reports_value_paths(tmp_path, lang):
    """"""
    reference = {
        "aspects": [
            {
                "name": "modules",
                "element_types": [
                    {
                        "name": "component",
                        "id": "COM",
                        "attributes": [
                            {"name": "kind", "type": "string", "required": False}
                        ],
                    }
                ],
                "relationship_types": [
                    {
                        "name": "depends_on",
                        "source_aspects": ["modules", "scenarios"],
                        "target_aspects": ["modules", "scenarios"],
                        "cardinality": "many-to-many",
                        "is_structural": False,
                    }
                ],
            }
        ],
    }
    changed = deepcopy(reference)
    component = changed["aspects"][0]["element_types"][0]
    component["id"] = "OTHER"
    component["attributes"][0].update(type="number", required=True)
    relationship = changed["aspects"][0]["relationship_types"][0]
    relationship.update(
        source_aspects=["implementation", "metrics", "data"],
        target_aspects=["modules"],
        cardinality="1-to-many",
        is_structural=0,  # False == 0 in Python, but these YAML types differ.
    )
    en = tmp_path / "reference.yaml"
    other = tmp_path / methodology_file(lang)
    en.write_text(yaml.safe_dump(reference), encoding="utf-8")
    other.write_text(yaml.safe_dump(changed), encoding="utf-8")

    assert methodology_differences(en, other) == [
        "value differs at aspects.modules.element_types.component.attributes.kind.required: expected False, got True",
        "value differs at aspects.modules.element_types.component.attributes.kind.type: expected 'string', got 'number'",
        "value differs at aspects.modules.element_types.component.id: expected 'COM', got 'OTHER'",
        "value differs at aspects.modules.relationship_types.depends_on.cardinality: expected 'many-to-many', got '1-to-many'",
        "value differs at aspects.modules.relationship_types.depends_on.is_structural: expected False, got 0",
        "value differs at aspects.modules.relationship_types.depends_on.source_aspects[0]: expected 'modules', got 'implementation'",
        "value differs at aspects.modules.relationship_types.depends_on.source_aspects[1]: expected 'scenarios', got 'metrics'",
        "extra aspects.modules.relationship_types.depends_on.source_aspects[2]",
        "missing aspects.modules.relationship_types.depends_on.target_aspects[1]",
    ]


@verifies("COM-1544", note="translated labels pass; other tag values still matter.")
def test_methodology_parity_ignores_only_translated_text_and_language_tags(tmp_path):
    """"""
    en = tmp_path / "waterfall.yaml"
    other = tmp_path / "waterfall-de.yaml"
    en.write_text(
        "title: Rules\ndescription: Example\nlabel: Rule\ntags: [software]\n",
        encoding="utf-8",
    )
    other.write_text(
        "title: Regeln\ndescription: Beispiel\nlabel: Regel\ntags: [software, de]\n",
        encoding="utf-8",
    )
    assert methodology_differences(en, other) == []
    other.write_text(
        "title: Regeln\ndescription: Beispiel\nlabel: Regel\ntags: [other, de]\n",
        encoding="utf-8",
    )
    assert methodology_differences(en, other) == [
        "value differs at tags[0]: expected 'software', got 'other'"
    ]


@verifies(
    "COM-3043", note="methodology_differences validates text-layer paths and fields."
)
def test_methodology_parity_validates_text_layer(tmp_path):
    """"""
    en = tmp_path / "waterfall.yaml"
    other = tmp_path / "waterfall-de.yaml"
    en.write_text(
        "name: waterfall\ndescription: Example\naspects:\n  - name: sources\n    title: Sources\n",
        encoding="utf-8",
    )
    other.write_text(
        "base: waterfall.yaml\nlanguage: de\ntexts:\n  description: Beispiel\n  aspects.sources.title: Quellen\n",
        encoding="utf-8",
    )
    assert methodology_differences(en, other) == []

    other.write_text(
        "base: wrong.yaml\nlanguage: de\ntexts:\n  aspects.missing.title: X\n  aspects.sources.name: bad\n",
        encoding="utf-8",
    )
    assert methodology_differences(en, other) == [
        "value differs at base: expected 'waterfall.yaml', got 'wrong.yaml'",
        "extra aspects.missing.title",
        "non-text field at aspects.sources.name",
    ]


@pytest.mark.parametrize("lang", SUPPORTED_LANGUAGES)
@verifies("COM-2321", note="each language's prompt drift names the nested key.")
def test_prompt_parity_reports_nested_paths(tmp_path, lang):
    """"""
    en = tmp_path / "reference.yaml"
    other = tmp_path / f"{lang}.yaml"
    en.write_text("task:\n  body: 'Do {thing!r}'\n  rules: Rules\n", encoding="utf-8")
    other.write_text("task:\n  body: 'Do {other}'\n  extra: Extra\n", encoding="utf-8")
    assert prompt_differences(en, other) == [
        "missing key task.rules",
        "extra key task.extra",
        "placeholders of task.body: expected ['thing!r'], got ['other']",
    ]


def _write_pair(folder, en_name, copy_name, en_text, copy_text):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / en_name).write_text(en_text, encoding="utf-8")
    (folder / copy_name).write_text(copy_text, encoding="utf-8")


def _drift_fixture(tmp_path, monkeypatch):
    """Bundled catalog and prompts in tmp_path/data, both in sync."""
    import src.config.translation_parity as parity

    bundled = tmp_path / "data"
    monkeypatch.setattr(parity, "data_path", lambda rel="": bundled / rel)
    monkeypatch.setattr(parity, "_DRIFT_CACHE", {})
    methodology = "aspects:\n  - name: modules\n    title: Modules\n"
    _write_pair(
        bundled / "methodologies",
        "waterfall.yaml",
        "waterfall-de.yaml",
        methodology,
        methodology.replace("Modules", "Module"),
    )
    _write_pair(
        bundled / "prompts", "en.yaml", "de.yaml", "a: 'x {n}'\n", "a: 'y {n}'\n"
    )
    return parity, bundled


def _drift_messages(report):
    return [w.message for w in report.warnings if "translation_drift" in w.message]


@verifies("COM-2321.report_translation_drift", note="run_validate warns for a")
def test_validate_warning(tmp_path, monkeypatch):
    """
    drifted copy in the bundled catalog and in a user folder, not for synced ones."""
    import os

    from src.config.methodology import load_methodology
    from src.mcp.validator import validate
    from src.storage.filesystem import FilesystemStorage

    _, bundled = _drift_fixture(tmp_path, monkeypatch)
    project = tmp_path / "project"
    user = project / "methodologies"
    _write_pair(user, "mine.yaml", "mine-fr.yaml", "flag: true\n", "flag: true\n")
    (project / "methodology.yaml").write_text(
        'name: drift\nversion: "1.0"\naspects:\n  - name: modules\n    title: M\n',
        encoding="utf-8",
    )
    methodology = load_methodology(project / "methodology.yaml")

    report = validate(FilesystemStorage(project), methodology, fix=False)
    assert _drift_messages(report) == []

    drifted = [bundled / "methodologies" / "waterfall-de.yaml", user / "mine-fr.yaml"]
    drifted[0].write_text("aspects:\n  - name: other\n", encoding="utf-8")
    drifted[1].write_text("flag: false\n", encoding="utf-8")
    for path in drifted:  # a later mtime even on coarse-grained filesystems
        os.utime(path, ns=(path.stat().st_mtime_ns + 10**9,) * 2)

    report = validate(FilesystemStorage(project), methodology, fix=False)
    messages = _drift_messages(report)
    assert any(str(drifted[0]) in m and "aspects.other" in m for m in messages)
    assert any(str(drifted[1]) in m and "value differs at flag" in m for m in messages)
    assert all(w.severity == "warning" for w in report.warnings)
    assert not any("translation_drift" in e.message for e in report.errors)


@verifies("COM-2321.report_translation_drift", note="start logs the warnings;")
def test_start_cache(tmp_path, monkeypatch, caplog):
    """
    a second start with unchanged mtimes re-reads no file."""
    import logging

    import src.config.methodology as methodology_module

    parity, bundled = _drift_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(methodology_module, "_DRIFT_WARNED", set())
    (bundled / "prompts" / "de.yaml").write_text("b: 'y'\n", encoding="utf-8")
    reads = []
    real_load = parity._load
    monkeypatch.setattr(parity, "_load", lambda p: reads.append(p) or real_load(p))
    path = tmp_path / "project" / "methodology.yaml"
    path.parent.mkdir()
    path.write_text(
        'name: drift\nversion: "1.0"\naspects:\n  - name: modules\n    title: M\n',
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger=methodology_module.logger.name):
        methodology_module.load_methodology(path)
    assert reads, "the first start reads the language copies"
    logged = [
        r.getMessage() for r in caplog.records if "translation_drift" in r.getMessage()
    ]
    assert any("de.yaml" in m and "missing key a" in m for m in logged)

    reads.clear()
    warnings = methodology_module.log_translation_drift(path)
    assert reads == []
    assert any("missing key a" in w for w in warnings)
