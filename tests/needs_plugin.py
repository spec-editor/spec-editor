"""Skip a public test, or a whole test module, that needs the plugin.

In an install with the core package only, a test of behaviour a plugin
provides skips with the one reason :data:`NEEDS_PLUGIN`; it never fails.
The condition is the late-bound plugin lookup itself
(:func:`src.extensions.symbols.plugin_symbol`): it raises
:class:`~src.extensions.symbols.PluginUnavailableError` only when no plugin
provides the asked-for name, so with a plugin installed these tests run.

``tests/conftest.py`` applies the same rule to a test, a fixture or a module
import that hits the unavailable-plugin error without catching it.

"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from src.extensions import symbols
from src.extensions.symbols import PluginUnavailableError, plugin_symbol
from src.tracing import implements_module, verifies

implements_module("COM-2816")


#: The one skip reason of a test or module that needs the plugin (COM-2816).
NEEDS_PLUGIN = "needs the plugin"


@verifies("COM-2816")
def plugin_or_skip(module: str, name: str) -> Any:
    """The plugin's ``name`` from ``module``, or skip the test: needs the plugin."""
    from src.hooks import active_profile

    if active_profile().name == "oss":
        pytest.skip(NEEDS_PLUGIN)
    try:
        return plugin_symbol(module, name)
    except PluginUnavailableError:
        pytest.skip(NEEDS_PLUGIN)


_TESTS = Path(__file__).resolve().parent
_SYMBOLS = Path(symbols.__file__).resolve()
_ENTRY = re.compile(r"^(\S+\.py):\d+: in ", re.MULTILINE)


def _asked_by_test(paths: list[Path]) -> bool:
    """Whether the frame that asked the plugin lookup is test code.

    Core code that needs the plugin is a core defect, not a plugin test:
    its error stays a failure.
    """
    for caller, callee in zip(paths, paths[1:]):
        if callee == _SYMBOLS and caller != _SYMBOLS:
            return _TESTS in caller.parents
    return False


@verifies("COM-2816")
def failed_for_plugin(excinfo: Any) -> bool:
    """Whether a test failed because it asked for a plugin nobody provides."""
    if excinfo is None or not excinfo.errisinstance(PluginUnavailableError):
        return False
    return _asked_by_test([Path(str(e.path)).resolve() for e in excinfo.traceback])


@verifies("COM-2816")
def module_needs_plugin(text: str, root: Path) -> bool:
    """Whether a module's collection error is a plugin lookup made by test code.

    ``text`` is the collection report; its traceback entries name each file.

    """
    if PluginUnavailableError.__name__ not in text:
        return False
    paths = [(root / p).resolve() for p in _ENTRY.findall(text)]
    return _asked_by_test(paths)
