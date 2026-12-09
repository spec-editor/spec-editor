"""Source markers cannot target code (COM-2564, SRC-BUG-1700)."""

import ast
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.tracing import implements_module, verifies

implements_module("COM-2564", note="a source id is never a marker target.")

_ROOT = Path(__file__).resolve().parents[1]
_MARKERS = {"implements", "implements_module", "verifies"}


def _checkout_plugin_packages() -> list[str]:
    """Packages of this checkout's plugins, found on disk and never named."""
    return sorted(p.parent.name for p in (_ROOT / "plugins").glob("*/src/*/plugin.py"))


def _entry_modules() -> list[str]:
    """Core entry points plus each checkout plugin's full_system module."""
    plugin_entries = sorted(
        f"{p.parent.name}.full_system"
        for p in (_ROOT / "plugins").glob("*/src/*/full_system.py")
    )
    return ["src.providers.factory", *plugin_entries, "src.mcp.server"]


@verifies("COM-2564", note="strict and lenient text match; no storage is constructed.")
def test_reject_source_marker_builds_no_storage(monkeypatch):
    """"""
    from src import tracing
    from src.storage import filesystem

    constructed = []

    def _forbidden(*args, **kwargs):
        constructed.append(True)
        raise AssertionError("FilesystemStorage must not be constructed at import time")

    monkeypatch.setattr(filesystem, "FilesystemStorage", _forbidden)
    monkeypatch.setattr(filesystem, "_shared_storage_cache", {})
    monkeypatch.setattr(tracing, "_marker_warnings", [])
    monkeypatch.setattr(tracing, "_SOURCE_MARKERS_STRICT", True)

    assert tracing._derived_elements("SRC-BUG-1") == []

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError, match="SRC-BUG-1") as strict:
        tracing.reject_source_marker(("SRC-BUG-1",))

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    assert tracing.reject_source_marker(("SRC-BUG-1", "COM-9996")) == ("COM-9996",)
    assert str(strict.value) in tracing._marker_warnings[0]
    assert constructed == []


@pytest.mark.parametrize("marker", sorted(_MARKERS))
@verifies("COM-2564", "COM-546")
def test_source_marker_fails_module_load_or_warns(marker, tmp_path, monkeypatch):
    """Strict failure and lenient warning identify the file, source and replacements."""
    from src import tracing

    monkeypatch.setattr(tracing, "_derived_elements", lambda _: ["COM-9996", "REQ-048"])
    monkeypatch.setattr(tracing, "_marker_warnings", [])
    path = tmp_path / "marked.py"
    declaration = (
        f'{marker}("SRC-BUG-1")\n'
        if marker == "implements_module"
        else f'@{marker}("SRC-BUG-1")\ndef target():\n    return 42\n'
    )
    path.write_text(f"from src.tracing import {marker}\n{declaration}")

    def load():
        spec = importlib.util.spec_from_file_location("marked", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "strict")
    with pytest.raises(ValueError) as strict:
        load()
    message = str(strict.value)
    assert all(
        part in message for part in (str(path), "SRC-BUG-1", "COM-9996", "REQ-048")
    )

    monkeypatch.setenv("SPEC_EDITOR_IMPLEMENTS_MODE", "soft")
    with pytest.warns(UserWarning) as caught:
        module = load()
        tracing.report_marker_warnings()
    assert message in str(caught[0].message)
    if marker == "implements_module":
        assert module.__implements_module__["ids"] == ()
    elif marker == "implements":
        assert module.target() == 42
        assert module.target.__implements_ids__ == ()
        assert module.target.__implements__ is None
    else:
        assert module.target() == 42
        assert module.target.__verifies__ == ()


@verifies("COM-2564")
def test_derived_elements_uses_only_held_product_storage(monkeypatch, tmp_path):
    from src import tracing
    from src.storage import filesystem

    source = "SRC-BUG-1"
    held = SimpleNamespace(
        list_all=lambda: [
            SimpleNamespace(id="REQ-048", derived_from=[source]),
            SimpleNamespace(id="COM-9996", derived_from=[source]),
            SimpleNamespace(id="COM-9997", derived_from=["SRC-BUG-2"]),
            SimpleNamespace(id="SRC-BUG-3", derived_from=[source]),
        ]
    )
    product = str(tracing._product_root().resolve())
    cache = {str(tmp_path.resolve()): held}
    monkeypatch.setattr(filesystem, "_shared_storage_cache", cache)
    assert tracing._derived_elements(source) == []
    cache[product] = held
    assert tracing._derived_elements(source) == ["COM-9996", "REQ-048"]


@verifies("COM-2564")
def test_derived_elements_never_imports_storage(monkeypatch):
    import builtins

    from src import tracing

    monkeypatch.delitem(sys.modules, "src.storage.filesystem", raising=False)
    attempted = []
    original = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name.startswith(("src.storage", "src.journal", "src.hooks", "spec_editor_")):
            attempted.append(name)
            raise AssertionError(f"import-time lookup imported {name}")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    assert tracing._derived_elements("SRC-BUG-1") == []
    assert attempted == []


@verifies("COM-2564")
def test_source_markers_are_strict_in_ci(monkeypatch):
    from src import tracing

    monkeypatch.delenv("SPEC_EDITOR_IMPLEMENTS_MODE", raising=False)
    monkeypatch.setenv("CI", "1")
    with pytest.raises(ValueError, match="SRC-BUG-1"):
        tracing.implements("SRC-BUG-1")(lambda: 42)


def _source_markers(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        if name not in _MARKERS:
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and str(arg.value).startswith("SRC-"):
                found.append(f"{path.relative_to(_ROOT)}:{node.lineno} {arg.value}")
    return found


@verifies("COM-2564", note="no marker call in src/ or plugins/ names a source id.")
def test_no_marker_call_names_a_source_id():
    """"""
    offenders = []
    roots = [
        _ROOT / "src",
        *sorted(p for p in (_ROOT / "plugins").iterdir() if p.is_dir()),
    ]
    from src.code_index.migrate_markers import _python_files

    for path in sorted(_python_files(roots)):
        offenders.extend(_source_markers(path))
    assert not offenders, "source ids used as marker targets:\n" + "\n".join(
        offenders[:50]
    )


@pytest.mark.parametrize("module", _entry_modules())
@verifies(
    "COM-2564",
    note="each module imports first in a fresh interpreter, every plugin registered.",
)
def test_first_import_in_fresh_interpreter(module):
    """Use this checkout's plugins, even when an installed editable build differs."""
    code = (
        f"import {module}\n"
        "from src.hooks import get_plugins\n"
        "registered = {type(p).__module__ for p in get_plugins()}\n"
        f"missing = {{f'{{pkg}}.plugin' for pkg in {_checkout_plugin_packages()!r}}} - registered\n"
        "assert not missing, f'plugins not registered: {sorted(missing)}'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        env={
            **os.environ,
            "SPEC_EDITOR_IMPLEMENTS_MODE": "strict",
            "PYTHONPATH": os.pathsep.join(
                [
                    str(_ROOT),
                    *map(str, sorted((_ROOT / "plugins").glob("*/src"))),
                    os.environ.get("PYTHONPATH", ""),
                ]
            ),
        },
    )
    assert result.returncode == 0, result.stderr[-2000:]
