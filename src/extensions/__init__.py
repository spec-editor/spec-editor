"""Core extension-point registry.

The core declares narrow protocols for everything it calls in delivery, Ops,
delegation, attribution, skills memory, stats/priors and provider selection.
A plugin registers its implementations with :func:`register_extension` at load
time; without a plugin every point resolves to an empty implementation whose
calls do nothing and return an empty result.


"""

from __future__ import annotations

from src.extensions.points import POINTS, NullExtension
from src.extensions.registry import (
    get_extension,
    register_extension,
    registered_points,
    reset_extensions,
)
from src.tracing import implements_module

implements_module("COM-637")


__all__ = [
    "POINTS",
    "NullExtension",
    "get_extension",
    "register_extension",
    "registered_points",
    "reset_extensions",
]
