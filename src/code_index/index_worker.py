"""The mark of the code-index worker, set before the cycle plugin package is imported.

A spawned worker unpickles its pool initializer by name, which imports the
initializer's package first. This one lives outside the plugin package, so the
mark is set before the package ``__init__``, which reads it, runs.
"""

from __future__ import annotations

import pkgutil

from src.tracing import implements_module

implements_module("COM-2633")

_marked = False


def is_index_worker() -> bool:
    """True only in a process that :func:`start_index_worker` marked."""
    return _marked


def start_index_worker(parent_watch: str, parent_pid: int) -> None:
    """Pool initializer: mark this process, then start its parent watch (COM-2615).

    ``parent_watch`` is a ``module:function`` name, not the function: the plugin
    package that holds it may be imported only after the mark is set.
    """
    global _marked
    _marked = True
    pkgutil.resolve_name(parent_watch)(parent_pid)
