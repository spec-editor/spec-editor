import sys as _sys
from pathlib import Path
from pathlib import Path as _Path

import pytest

from src.tracing import implements, verifies

_HERE = str(_Path(__file__).resolve().parent)
if _HERE not in _sys.path:
    _sys.path.insert(0, _HERE)
from _tracing_helpers import _record_admitted


@verifies("COM-2554", "COM-546", "REQ-010")
def test_migrate_markers(tmp_path, monkeypatch, _in_model):
    """The real command previews, applies, preserves behaviour and is idempotent."""
    import ast
    import asyncio

    from click.testing import CliRunner

    from src import tracing
    from src.cli.commands_migrate import migrate_cmd
    from src.code_index.markers import scan_markers
    from src.code_index.migrate_markers import migrate_markers, rewrite_markers

    monkeypatch.setattr(tracing, "_operation_registry", {})

    sources = {
        "src/sample.py": '''"""Module prose.
@implements COM-1999 -- module remark
"""
from __future__ import annotations
from src.tracing import implements, implements_module
implements_module("COM-2554", note="existing module remark")

example = "@implements COM-777 -- leave this string alone"

class Example:
    """@implements WID-080 -- class remark"""

    @staticmethod
    def answer():
        """@implements COM-546 -- static remark"""
        return 42

@implements("COM-546.calc", read_only=True, storage_level=True, silent=True)
def calculate(value):
    """Calculate a value.
    @implements COM-546.calc, COM-2554 -- trailing remark
    """
    return value + 1

async def asynchronous():
    """@implements COM-2425"""
    return 7
''',
        "plugins/example/src/plugin.py": """# @implements COM-2553 -- plugin remark
def plugin():
    return "plugin"
""",
        "tests/test_sample.py": '''"""@implements COM-546"""
def test_sample():
    """@implements COM-2554 -- verifies remark"""
    return "checked"
''',
    }
    for relative, source in sources.items():
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    untouched = tmp_path / "src" / "untouched.py"
    untouched.write_text("value = 1\n")
    runner = CliRunner()
    before = {
        relative: (
            (tmp_path / relative).read_bytes(),
            (tmp_path / relative).stat().st_mtime_ns,
        )
        for relative in sources
    }
    preview = runner.invoke(migrate_cmd, ["markers", "-p", str(tmp_path), "--dry-run"])
    assert preview.exit_code == 0, preview.output
    assert [
        line for line in preview.output.splitlines() if line.startswith("WOULD ")
    ] == [f"WOULD {relative}" for relative in sorted(sources)]
    assert {
        relative: (
            (tmp_path / relative).read_bytes(),
            (tmp_path / relative).stat().st_mtime_ns,
        )
        for relative in sources
    } == before

    applied = runner.invoke(migrate_cmd, ["markers", "-p", str(tmp_path), "--yes"])
    assert applied.exit_code == 0, applied.output
    assert "Rewrote 3 files" in applied.output
    for relative in sources:
        text = (tmp_path / relative).read_text()
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                assert "@implements " not in (ast.get_docstring(node) or "")
        assert scan_markers(text, relative)
    namespace = {}
    exec((tmp_path / "src/sample.py").read_text(), namespace)
    assert namespace["Example"].answer() == 42
    assert namespace["Example"].__implements_note__ == "class remark"
    assert namespace["Example"].answer.__implements_note__ == "static remark"
    assert namespace["calculate"](4) == 5
    assert namespace["calculate"].__implements_ids__ == ("COM-546.calc", "COM-2554")
    assert namespace["calculate"].__implements_note__ == "trailing remark"
    assert asyncio.run(namespace["asynchronous"]()) == 7
    assert namespace["example"] == "@implements COM-777 -- leave this string alone"
    assert namespace["__implements_module__"] == {
        "ids": ("COM-2554", "COM-1999"),
        "note": "existing module remark; module remark",
    }
    rewritten = (tmp_path / "src/sample.py").read_text()
    assert "read_only=True, storage_level=True, silent=True" in rewritten
    namespace = {}
    exec((tmp_path / "tests/test_sample.py").read_text(), namespace)
    assert namespace["test_sample"]() == "checked"
    assert namespace["test_sample"].__verifies__ == ("COM-2554",)
    assert namespace["test_sample"].__verifies_note__ == "verifies remark"
    namespace = {}
    exec((tmp_path / "plugins/example/src/plugin.py").read_text(), namespace)
    assert namespace["plugin"]() == "plugin"
    assert namespace["plugin"].__implements_note__ == "plugin remark"
    assert migrate_markers(tmp_path, dry_run=True) == []
    assert untouched.read_text() == "value = 1\n"
    # UTF-8 AST columns and a definition at byte zero are both valid rewrites.
    inline = 'def sample(): """@implements COM-546 -- remark"""; return "value"\n'
    assert rewrite_markers(
        rewrite_markers(inline, "src/inline.py"), "src/inline.py"
    ) == rewrite_markers(inline, "src/inline.py")
    unicode_doc = 'def sample():\n    """Caf\u00e9. @implements COM-546 -- remark"""\n    return 1\n'
    ast.parse(rewrite_markers(unicode_doc, "src/unicode.py"))
    # Validate every file before writing the first one.
    pending = tmp_path / "src/a_pending.py"
    pending.write_text('def pending():\n    """@implements COM-546"""\n')
    broken = tmp_path / "src/z_broken.py"
    broken.write_text("# @implements COM-546\ndef broken(:\n")
    before = pending.read_bytes()
    with pytest.raises(SyntaxError):
        migrate_markers(tmp_path)
    assert pending.read_bytes() == before


@pytest.mark.parametrize("punctuation", [".", "", ":", " -- remark"])
@verifies("COM-2554", "COM-546")
def test_migrate_markers_preserves_repeated_ids_and_notes(punctuation, _in_model):
    """Sentence punctuation and repeated markers retain every id and note."""
    import ast

    from src.code_index.migrate_markers import rewrite_markers

    source = (
        '@implements("COM-2554", note="existing remark")\n'
        "def sample():\n"
        f'    """Prose. @implements COM-546{punctuation} '
        "@implements COM-1999 -- module remark\n"
        "    @implements WID-080 -- final remark\n"
        '    """\n'
        "    return 42\n"
    )
    rewritten = rewrite_markers(source, "src/sample.py")
    namespace = {"implements": implements}
    exec(rewritten, namespace)
    sample = namespace["sample"]
    assert sample() == 42
    assert sample.__implements_ids__ == ("COM-2554", "COM-546", "COM-1999", "WID-080")
    notes = ["existing remark"]
    if punctuation == ".":
        notes.append(".")
    elif "remark" in punctuation:
        notes.append("remark")
    assert sample.__implements_note__ == "; ".join(
        [*notes, "module remark", "final remark"]
    )
    doc = ast.get_docstring(
        next(
            node
            for node in ast.walk(ast.parse(rewritten))
            if isinstance(node, ast.FunctionDef)
        )
    )
    assert doc.startswith("Prose. ")
    assert "@implements " not in doc
    assert rewrite_markers(rewritten, "src/sample.py") == rewritten


@pytest.mark.parametrize(
    ("marker", "element_id"),
    [
        ("@implements F65", "F65"),
        ("@implements\n    COM-546", "COM-546"),
    ],
)
@verifies("COM-2554", "REQ-010")
def test_migrate_markers_compact_ids_and_wrapped_lines(marker, element_id, _in_model):
    """The explicit migration preserves compact ids and line-wrapped declarations."""
    import ast

    from src.code_index.migrate_markers import rewrite_markers

    source = f'def sample():\n    """Prose. {marker} -- remark"""\n    return 42\n'
    rewritten = rewrite_markers(source, "src/sample.py")
    namespace = {}
    exec(rewritten, namespace)
    assert namespace["sample"]() == 42
    assert namespace["sample"].__implements_ids__ == (element_id,)
    assert namespace["sample"].__implements_note__ == "remark"
    tree = ast.parse(rewritten)
    sample = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef))
    assert "@implements" not in ast.get_docstring(sample)
    assert rewrite_markers(rewritten, "src/sample.py") == rewritten


@verifies("COM-2554", "COM-546", "COM-1999", "WID-080")
def test_migrate_markers_public_tree_has_no_docstring_markers(tmp_path):
    """The applied migration covers every source root and is idempotent."""
    import ast
    import subprocess
    import sys

    from src import tracing

    root = Path(__file__).resolve().parents[2]
    roots = [
        "src",
        "tests",
        *(
            str(p.relative_to(root))
            for p in (root / "plugins").glob("*/src")
            if p.is_dir()
        ),
    ]
    from src.code_index.migrate_markers import _MARKER, _python_files, rewrite_markers

    paths = [
        str(path.relative_to(root))
        for path in _python_files([root / scope for scope in roots])
    ]
    remaining = []
    for relative in paths:
        source = (root / relative).read_text(encoding="utf-8")
        rewritten = rewrite_markers(source, relative)
        assert rewritten == source, f"marker migration not applied: {relative}"
        tree = ast.parse(rewritten)
        for node in ast.walk(tree):
            if isinstance(
                node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
            ):
                if _MARKER.search(ast.get_docstring(node, clean=False) or ""):
                    remaining.append(f"{relative}:{getattr(node, 'lineno', 1)}")
    assert not remaining, remaining
    # A fresh process catches circular imports that an already-loaded module hides.
    migrated_tracing = tmp_path / "tracing.py"
    migrated_tracing.write_text(
        rewrite_markers((root / "src/tracing.py").read_text(), "src/tracing.py")
    )
    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            "import src; "
            f"src.__path__.insert(0, {str(tmp_path)!r}); "
            "import src.tracing as t; "
            "assert t.get_implementation('COM-547.emit_op_event') is t.emit_op_event; "
            "assert t.emit_op_event.__implements_ids__; "
            "assert not t.emit_op_event.__emits_op_events__",
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert imported.returncode == 0, imported.stderr
    assert "COM-2554" in tracing.__implements_module__["ids"]


@verifies("COM-2554", "COM-546")
def test_migrate_markers_source_marker(tmp_path, _in_model):
    """A source id becomes its derived elements, an id absent from the model stays
    prose, and a package whose copy fails verification is not landed."""
    from src.code_index.migrate_markers import migrate_markers, rewrite_markers

    model = {"SRC-1": ["COM-10", "COM-11"], "COM-546": []}

    def resolve(element_id):
        base = element_id.split(".", 1)[0]
        if model.get(base):
            return model[base]
        return [element_id] if base in model else []

    source = (
        "def sample():\n"
        '    """Prose.\n'
        "    @implements SRC-1 -- from source\n"
        "    @implements COM-546.calc, COM-9999 -- mixed\n"
        "    @implements COM-9998\n"
        '    """\n'
        "    return 1\n"
    )
    rewritten = rewrite_markers(source, "src/sample.py", resolve)
    namespace = {}
    exec(rewritten, namespace)
    assert namespace["sample"].__implements_ids__ == (
        "COM-10",
        "COM-11",
        "COM-546.calc",
    )
    assert "not in model: COM-9999" in namespace["sample"].__implements_note__
    assert "not in model: COM-9998" in rewritten
    assert "@implements COM" not in rewritten

    for package in ("a_good", "b_bad"):
        (tmp_path / "src" / package).mkdir(parents=True)
        (tmp_path / "src" / package / "m.py").write_text(
            'def f():\n    """@implements COM-546"""\n'
        )
    seen = []

    def verify(copy):
        seen.append(copy)
        if (copy / "src/b_bad/m.py").read_text().startswith("from src.tracing"):
            raise ValueError("import failed")

    with pytest.raises(ValueError, match="package src/b_bad not landed"):
        migrate_markers(tmp_path, verify=verify)
    assert "from src.tracing" in (tmp_path / "src/a_good/m.py").read_text()
    assert "@implements COM-546" in (tmp_path / "src/b_bad/m.py").read_text()
    assert len(seen) == 2 and all(not copy.exists() for copy in seen)


@verifies("COM-2554", "COM-546")
def test_migrate_markers_dry_run_and_replacement(tmp_path):
    """A dry run writes nothing and reports the files; the applied rewrite leaves no
    docstring marker, and a replaced source id is written nowhere in the result."""
    from src.code_index.migrate_markers import _MARKER, migrate_markers, rewrite_markers

    model = {"SRC-7": ["COM-70", "COM-71"], "COM-546": []}

    def resolve(element_id):
        base = element_id.split(".", 1)[0]
        return model[base] or [element_id] if base in model else []

    source = 'def f():\n    """@implements SRC-7 -- derived"""\n    return 1\n'
    path = tmp_path / "src" / "m.py"
    path.parent.mkdir()
    path.write_text(source)
    stamp = path.stat().st_mtime_ns
    emitted = []
    assert migrate_markers(tmp_path, dry_run=True, emit=emitted.append) == ["src/m.py"]
    assert emitted == ["WOULD src/m.py"]
    assert path.read_text() == source and path.stat().st_mtime_ns == stamp

    rewritten = rewrite_markers(source, "src/m.py", resolve)
    assert "SRC-7" not in rewritten
    assert "COM-70" in rewritten and "COM-71" in rewritten
    assert not _MARKER.search(rewritten)
    assert rewrite_markers(rewritten, "src/m.py", resolve) == rewritten


@verifies("COM-2554", "COM-546")
def test_migrate_markers_dry_run_and_rerun(tmp_path, _in_model):
    """The dry run changes no file; the applied run rewrites it and a second run,
    dry or not, finds nothing to rewrite."""
    from src.code_index.migrate_markers import _MARKER, migrate_markers

    source = 'def f():\n    """@implements COM-546 -- why"""\n    return 1\n'
    path = tmp_path / "src" / "m.py"
    path.parent.mkdir()
    path.write_text(source)
    emitted = []
    assert migrate_markers(tmp_path, dry_run=True, emit=emitted.append) == ["src/m.py"]
    assert emitted == ["WOULD src/m.py"]
    assert path.read_text() == source

    assert migrate_markers(tmp_path, emit=lambda line: None) == ["src/m.py"]
    migrated = path.read_text()
    assert migrated != source and not _MARKER.search(migrated)
    assert "note='why'" in migrated

    assert migrate_markers(tmp_path, dry_run=True, emit=emitted.append) == []
    assert migrate_markers(tmp_path, emit=emitted.append) == []
    assert path.read_text() == migrated


@verifies("COM-2554", "COM-2554.migrate_markers", "COM-546")
def test_migrate_markers_held_file(tmp_path, _in_model):
    """A file a coder run in flight holds stays unchanged during that run, while
    the other files land; it is rewritten when the run ends, keeping the run's edit."""
    from src.code_index.migrate_markers import _MARKER, migrate_markers

    held_source = 'def held():\n    """@implements COM-546 -- held"""\n    return 1\n'
    free_source = 'def free():\n    """@implements COM-546 -- free"""\n    return 2\n'
    held_path, free_path = tmp_path / "src" / "held.py", tmp_path / "src" / "free.py"
    held_path.parent.mkdir()
    held_path.write_text(held_source)
    free_path.write_text(free_source)
    run_edit = held_source.replace("return 1", "return 3")
    polls = []

    def coder_run_holds(root):
        assert root == tmp_path.resolve()
        polls.append(held_path.read_text())
        if len(polls) == 2:  # the run is still in flight, then publishes its edit
            assert not _MARKER.search(free_path.read_text())
            held_path.write_text(run_edit)
        return {"src/held.py": ["coding-run-1"]} if len(polls) <= 2 else {}

    emitted = []
    assert migrate_markers(
        tmp_path, emit=emitted.append, held=coder_run_holds, poll=0
    ) == ["src/free.py", "src/held.py"]
    # While the run was in flight the migration left the held file unchanged.
    assert polls[:2] == [held_source, held_source] and len(polls) == 3
    assert emitted == [
        "OK src/free.py",
        "HELD src/held.py: rewritten when run coding-run-1 ends",
        "OK src/held.py",
    ]
    rewritten = held_path.read_text()
    assert "return 3" in rewritten and not _MARKER.search(rewritten)
    assert "note='held'" in rewritten
    namespace = {}
    exec(rewritten, namespace)
    assert namespace["held"]() == 3
    assert migrate_markers(tmp_path, emit=emitted.append, held=coder_run_holds) == []


@verifies("COM-2554", "COM-546")
def test_migrate_markers_no_added_events(tmp_path, monkeypatch, _in_model):
    """Merging an old marker preserves the existing storage-level wrapper's events."""
    from src import tracing
    from src.code_index.migrate_markers import rewrite_markers
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element

    events = _record_admitted(monkeypatch)
    monkeypatch.setattr(tracing, "_process_project", tmp_path)
    monkeypatch.setattr(tracing, "_model_operation_read_only", lambda *a, **k: False)
    monkeypatch.setattr(tracing, "get_trace", lambda *a, **k: "info")
    monkeypatch.setenv("SPEC_EDITOR_LOG_BEGIN_END", "1")
    storage = FilesystemStorage(tmp_path)
    storage.write_element(
        Element(id="COM-9990", aspect="common", element_type="requirement", title="t"),
        actor="test",
        intent="create",
    )
    monkeypatch.setattr(tracing, "_operation_registry", {})
    source = (
        "from src.tracing import implements\n"
        '@implements("MOD-004.read_element", storage_level=True)\n'
        "def read(storage, element_id):\n"
        '    """@implements MOD-004.read_element"""\n'
        "    return storage.read_element(element_id)\n"
    )
    namespace = {}
    exec(source, namespace)
    namespace["read"](storage, "COM-9990")  # warm the storage's read caches
    events.clear()
    namespace["read"](storage, "COM-9990")

    def event_kinds():
        return [
            (kind, fields["element_id"], fields["operation"]) for kind, fields in events
        ]

    baseline = event_kinds()
    assert baseline  # the explicit info level admits storage-level events
    rewritten = rewrite_markers(source, "src/reader.py")
    assert rewritten != source
    exec(rewritten, namespace)
    assert namespace["read"].__implements_ids__ == ("MOD-004.read_element",)
    events.clear()
    assert namespace["read"](storage, "COM-9990").id == "COM-9990"
    assert event_kinds() == baseline


@verifies("COM-2554.migrate_markers", "COM-2567")
def test_migrate_markers_no_whitespace_line():
    """Removing a marker removes its whole line; no whitespace-only line is left."""
    import ast

    from src.code_index.migrate_markers import rewrite_markers

    source = (
        "class Box:\n"
        "    def run(self):\n"
        '        """Prose.\n'
        "\n"
        "        @implements COM-546\n"
        '        """\n'
        "\n"
        "    def only(self):\n"
        '        """\n'
        "        @implements COM-1999\n"
        '        """\n'
        "\n"
        "    def note(self):\n"
        "        # @implements WID-080\n"
        "        return 1\n"
    )
    rewritten = rewrite_markers(source, "src/sample.py")
    ast.parse(rewritten)
    assert [line for line in rewritten.splitlines() if line and not line.strip()] == []
    assert "@implements COM" not in rewritten
    assert "# @implements" not in rewritten
    assert "        return 1" in rewritten
