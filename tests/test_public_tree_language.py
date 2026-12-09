"""CI gate: the public tree carries no Cyrillic outside the language-data allowlist.

The single check and its allowlist live in scripts/check_public_tree.py.


"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

from src.config.translation_parity import SUPPORTED_LANGUAGES, methodology_file
from src.tracing import implements_module, verifies

implements_module("REQ-094")


ROOT = Path(__file__).resolve().parent.parent

_spec = importlib.util.spec_from_file_location(
    "check_public_tree", ROOT / "scripts" / "check_public_tree.py"
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


def test_public_tree_has_no_cyrillic_outside_allowlist():
    offenders = [f"{where}: {why}" for where, why in audit.cyrillic_findings()]
    assert not offenders, (
        f"{len(offenders)} Cyrillic line(s) in the public tree:\n"
        + "\n".join(offenders[:50])
    )


@verifies("COM-2095", note="the public audit checks all language variants.")
def test_public_tree_has_no_methodology_structure_findings():
    """"""
    assert [
        finding
        for finding in audit.translation_findings()
        if finding[1].startswith("methodology structure:")
    ] == []


@verifies("COM-1544", note="the audit fails on values and prints each path and file.")
def test_translation_completeness_prints_each_value_path(tmp_path, monkeypatch, capsys):
    """"""
    prompts = tmp_path / "data" / "prompts"
    methods = tmp_path / "data" / "methodologies"
    prompts.mkdir(parents=True)
    methods.mkdir(parents=True)
    reference = {
        "relationship_types": [
            {
                "name": "depends_on",
                "source_aspects": ["modules", "scenarios"],
                "cardinality": "many-to-many",
            }
        ],
    }
    for lang in SUPPORTED_LANGUAGES:
        (prompts / f"{lang}.yaml").write_text("task: 'Do {thing}'\n", encoding="utf-8")
        (methods / methodology_file(lang)).write_text(
            yaml.safe_dump(reference), encoding="utf-8"
        )
    (methods / "_kernel.yaml").write_text("{}\n", encoding="utf-8")
    english_before = (methods / "waterfall.yaml").read_bytes()
    reference["relationship_types"][0].update(
        source_aspects=["implementation", "metrics"], cardinality="1-to-many"
    )
    (methods / "waterfall-de.yaml").write_text(
        yaml.safe_dump(reference), encoding="utf-8"
    )
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    differences = audit.check_translation_completeness()
    paths = [
        "relationship_types.depends_on.cardinality",
        "relationship_types.depends_on.source_aspects[0]",
        "relationship_types.depends_on.source_aspects[1]",
    ]
    assert len(differences) == len(paths)
    for (file, difference), path in zip(differences, paths, strict=True):
        assert file == "data/methodologies/waterfall-de.yaml"
        assert f"value differs at {path}:" in difference

    # Exercise the named completeness operation through the audit's CLI output.
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    monkeypatch.setattr(audit, "public_tree_files", lambda: [])
    monkeypatch.setattr(audit, "git", lambda *args: "")
    monkeypatch.setattr(audit.sys, "argv", ["check_public_tree.py"])
    assert audit.main() == 1
    output = capsys.readouterr().out
    assert all(path in output for path in paths)
    assert output.count("data/methodologies/waterfall-de.yaml") == len(paths)
    assert (methods / "waterfall.yaml").read_bytes() == english_before


@verifies("COM-1544", note="a changed file pulls in its language counterparts only.")
def test_changed_translations_audit_counterparts_only(tmp_path, monkeypatch):
    """"""
    prompts = tmp_path / "data" / "prompts"
    methods = tmp_path / "data" / "methodologies"
    prompts.mkdir(parents=True)
    methods.mkdir(parents=True)
    for lang in SUPPORTED_LANGUAGES:
        (prompts / f"{lang}.yaml").write_text("task: 'Do {thing}'\n", encoding="utf-8")
        (methods / methodology_file(lang)).write_text("types: [a]\n", encoding="utf-8")
    (methods / "_kernel.yaml").write_text("{}\n", encoding="utf-8")
    (prompts / "ko.yaml").unlink()
    (methods / "waterfall-de.yaml").write_text("types: [b]\n", encoding="utf-8")
    monkeypatch.setattr(audit, "ROOT", tmp_path)

    assert audit.check_changed_translations(["README.md"]) == []
    # A changed English prompt pulls every prompt file, not the methodologies.
    assert [
        f for f, _ in audit.check_changed_translations(["data/prompts/en.yaml"])
    ] == ["data/prompts/ko.yaml"]
    found = audit.check_changed_translations(["data/methodologies/waterfall-fr.yaml"])
    assert [f for f, _ in found] == ["data/methodologies/waterfall-de.yaml"]
    assert "value differs at types[0]" in found[0][1]


def test_fixture_cyrillic_flagged(tmp_path, monkeypatch):
    """A Cyrillic line in a run_logs fixture is reported; the allowlist is honoured."""
    fixtures = tmp_path / "tests" / "agents" / "fixtures" / "run_logs"
    fixtures.mkdir(parents=True)
    (fixtures / "bad.jsonl").write_text(
        '{"response": "\u043f\u0440\u0438\u0432\u0435\u0442"}\n', encoding="utf-8"
    )
    (fixtures / "ok.jsonl").write_text('{"response": "hello"}\n', encoding="utf-8")
    prompts = tmp_path / "data" / "prompts"
    prompts.mkdir(parents=True)
    (prompts / "ru.yaml").write_text(
        "k: \u043f\u0440\u0438\u0432\u0435\u0442\n", encoding="utf-8"
    )
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    found = audit.cyrillic_findings()
    assert [w for w, _ in found] == ["tests/agents/fixtures/run_logs/bad.jsonl:1"]


def test_cyrillic_per_line_outside_allowlist(tmp_path, monkeypatch):
    """Test fixture and plugins/atlas source are both named; the locales path is not."""
    ru = "\u043f\u0440\u0438\u0432\u0435\u0442"
    files = {
        "tests/agents/fixtures/run_logs/a.jsonl": f'ok\n{{"r": "{ru}"}}\n',
        "plugins/atlas/src/ui/Panel.tsx": f"const a = 1;\nconst b = /{ru}/;\n",
        "plugins/atlas/src/voice/locales/ru.json": f'{{"hi": "{ru}"}}\n',
    }
    for rel, body in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    found = [w for w, _ in audit.cyrillic_findings(sorted(files))]
    assert sorted(found) == [
        "plugins/atlas/src/ui/Panel.tsx:2",
        "tests/agents/fixtures/run_logs/a.jsonl:2",
    ]


def test_audit_prints_backup_paths_and_exits_nonzero(tmp_path, monkeypatch, capsys):
    """One file each of *.bak, *.bak_*, *.orig, *~ and *.py-E fails the audit."""
    names = ["a.bak", "b.bak_1", "c.orig", "d~", "e.py-E"]
    for n in names:
        (tmp_path / n).write_text("x\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "".join(f"{n}\0" for n in names))
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit.sys, "argv", ["check_public_tree.py"])
    assert audit.main() == 1
    out = capsys.readouterr().out
    assert all(n in out for n in names)
    for n in names:
        (tmp_path / n).unlink()
    (tmp_path / "ok.md").write_text("fine\n")
    monkeypatch.setattr(audit, "git", lambda *a: "ok.md\0")
    assert audit.main() == 0
