"""Late-bound access to plugin classes, exceptions and constants.

The core never imports the plugin package. Where it needs a class, an
exception or a constant that the plugin defines, it asks the
``plugin_symbols`` extension point at call time, so nothing is bound while a
core module is being imported.


"""

from __future__ import annotations

from typing import Any

from src.extensions.registry import get_extension
from src.tracing import implements_module

implements_module("COM-637")


_placeholders: dict[tuple[str, str], type[Exception]] = {}


class PluginUnavailableError(ImportError):
    """A plugin symbol was asked for and no plugin provides it."""


def plugin_symbol(module: str, name: str) -> Any:
    """The plugin's ``name`` from ``module`` (relative to the plugin package).

    Raises :class:`PluginUnavailableError` (an ``ImportError``, as a missing
    optional module would) when no plugin is registered or it lacks the name.
    """
    value = get_extension("plugin_symbols").resolve(module, name)
    if value is None:
        raise PluginUnavailableError(
            f"{name} ({module}) is provided by a plugin that is not installed"
        )
    return value


def plugin_exception(module: str, name: str) -> type[Exception]:
    """The plugin's exception class, or a stand-in nothing ever raises.

    Safe in an ``except`` clause with no plugin installed: the stand-in is
    never raised, so the clause simply does not match.
    """
    value = get_extension("plugin_symbols").resolve(module, name)
    if isinstance(value, type) and issubclass(value, BaseException):
        return value  # type: ignore[return-value]
    key = (module, name)
    if key not in _placeholders:
        _placeholders[key] = type(name, (Exception,), {"__module__": __name__})
    return _placeholders[key]


class _PluginModule:
    """A module of the plugin whose names are looked up at use time."""

    def __init__(self, module: str) -> None:
        self._module = module

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        return plugin_symbol(self._module, name)


def plugin_module(module: str) -> Any:
    """Late-bound stand-in for a plugin module: ``plugin_module("a.b").Name``.

    Nothing is looked up until an attribute is read, so a core module can
    hold one at import time without importing the plugin.
    """
    return _PluginModule(module)
