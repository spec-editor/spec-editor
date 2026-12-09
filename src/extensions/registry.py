"""Registry of extension implementations."""

from __future__ import annotations

import inspect
import logging
from typing import Any

from src.extensions.points import POINTS, NullExtension, protocol_methods
from src.tracing import implements, implements_module

implements_module("COM-637")


_NULL: dict[str, NullExtension] = {
    point: NullExtension(protocol) for point, protocol in POINTS.items()
}
_registered: dict[str, Any] = {}
_refused: dict[str, list[str]] = {}
_discovery_attempted = False


def _discover_plugins_once() -> None:
    """Load the installed plugins (once), so their extensions register.

    A plugin registers its implementations when it is instantiated. A process
    that asks for an extension before anything has loaded the plugins (a
    script, a worker started on its own) gets them loaded here; with no plugin
    allowed by the active profile nothing registers and the empty
    implementation answers.
    """
    global _discovery_attempted
    if _discovery_attempted:
        return
    _discovery_attempted = True
    try:
        from src.hooks import get_plugins

        get_plugins()
    except Exception:  # discovery must never break a core call
        logging.getLogger(__name__).debug(
            "extension_plugin_discovery_failed", exc_info=True
        )


def _shape(func: Any) -> list[tuple[str, Any, bool]]:
    params = [
        p for p in inspect.signature(func).parameters.values() if p.name != "self"
    ]
    return [(p.name, p.kind, p.default is not p.empty) for p in params]


@implements("COM-1495")
def verify_extension_signatures(point: str, implementation: Any) -> list[str]:
    """Compare each plugin method with the point's protocol declaration.

    Returns one refusal per mismatch, naming the method and the difference.


    """
    protocol = POINTS[point]
    refusals: list[str] = []
    for name in sorted(protocol_methods(protocol)):
        method = getattr(implementation, name, None)
        if method is None:
            refusals.append(f"{name}: method missing")
            continue
        declared, actual = _shape(getattr(protocol, name)), _shape(method)
        if declared == actual:
            continue
        d_names = [n for n, _, _ in declared]
        a_names = [n for n, _, _ in actual]
        missing, extra = set(d_names) - set(a_names), set(a_names) - set(d_names)
        diff = []
        if missing:
            diff.append(f"lacks {', '.join(sorted(missing))}")
        if extra:
            diff.append(f"unexpected {', '.join(sorted(extra))}")
        refusals.append(
            f"{name}: {'; '.join(diff) or 'parameter kinds or defaults differ'}"
        )
    return refusals


def register_extension(point: str, implementation: Any) -> None:
    """Register a plugin implementation for a declared point."""
    protocol = POINTS.get(point)
    if protocol is None:
        raise ValueError(f"unknown extension point: {point!r}")
    if not isinstance(implementation, protocol):
        raise TypeError(
            f"{type(implementation).__name__} does not implement {protocol.__name__}"
        )
    refusals = verify_extension_signatures(point, implementation)
    if refusals:
        _refused[point] = refusals
        raise TypeError(
            f"extension {point!r} refused: signature mismatch: " + "; ".join(refusals)
        )
    _refused.pop(point, None)
    _registered[point] = implementation


def get_extension(point: str) -> Any:
    """Return the registered implementation, or the empty one."""
    if point not in POINTS:
        raise ValueError(f"unknown extension point: {point!r}")
    if point not in _registered:
        _discover_plugins_once()
    return _registered.get(point, _NULL[point])


def has_extension(point: str) -> bool:
    """True when a plugin implements ``point`` (not the empty one)."""
    return not isinstance(get_extension(point), NullExtension)


def refused_extensions() -> dict[str, list[str]]:
    """Points whose plugin was refused at load: ``{point: ["method: difference"]}``."""
    return {point: list(items) for point, items in _refused.items()}


def registered_points() -> list[str]:
    return sorted(_registered)


def reset_extensions() -> None:
    """Forget every registration; plugins are not rediscovered afterwards."""
    global _discovery_attempted
    _registered.clear()
    _refused.clear()
    _discovery_attempted = True
