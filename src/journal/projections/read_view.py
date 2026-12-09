"""Copy-on-access view of a kept projection state, for a read's in-memory fold.

A state is a mapping of sections (mappings or lists) of entries. The view
copies the containers of the sections only; an entry is deep-copied the first
time the fold takes it, so the entries the fold never touches stay shared with
the kept state and cost no copy.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from typing import Any

from src.tracing import implements_module

implements_module(
    "COM-2870", note="read_without_full_copy: copy only the entries a fold takes."
)

_MUTABLE = (dict, list, set)
_ABSENT = object()


class _Section(dict):
    """A mapping section whose shared entries are copied when taken.

    ``dict.values(section)`` reads the entries without a copy; a caller of it
    must not mutate them.
    """

    def __init__(self, shared: dict[Any, Any]) -> None:
        super().__init__(shared)
        self._shared = shared

    def __getitem__(self, key: Any) -> Any:
        value = super().__getitem__(key)
        if isinstance(value, _MUTABLE) and value is self._shared.get(key, _ABSENT):
            value = copy.deepcopy(value)
            super().__setitem__(key, value)
        return value

    # Overriding __iter__ also routes dict(section) and {**section} through
    # __getitem__ instead of CPython's raw copy of the shared entries.
    def __iter__(self) -> Iterator[Any]:
        return super().__iter__()

    def get(self, key: Any, default: Any = None) -> Any:
        return self[key] if key in self else default  # noqa: SIM401 (recursion)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            super().__setitem__(key, default)
        return self[key]

    def pop(self, key: Any, *default: Any) -> Any:
        if key in self:
            self[key]
        return super().pop(key, *default)

    def popitem(self) -> tuple[Any, Any]:
        if self:
            self[next(reversed(self.keys()))]
        return super().popitem()

    def values(self) -> list[Any]:  # type: ignore[override]
        return [self[key] for key in self.keys()]

    def items(self) -> list[tuple[Any, Any]]:  # type: ignore[override]
        return [(key, self[key]) for key in self.keys()]

    def copy(self) -> dict[Any, Any]:
        return dict(self.items())

    def __or__(self, other: Any) -> dict[Any, Any]:
        return self.copy() | other

    def __ror__(self, other: Any) -> dict[Any, Any]:
        return other | self.copy()


class _ListSection(list):
    """A list section whose shared items are copied when taken."""

    def __init__(self, shared: list[Any]) -> None:
        super().__init__(shared)
        # The kept list holds these objects for as long as the view lives.
        self._shared = {id(item) for item in shared if isinstance(item, _MUTABLE)}

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return [self[i] for i in range(*index.indices(len(self)))]
        value = super().__getitem__(index)
        if id(value) in self._shared:
            value = copy.deepcopy(value)
            super().__setitem__(index, value)
        return value

    def __iter__(self) -> Iterator[Any]:
        index = 0
        while index < len(self):
            yield self[index]
            index += 1

    def __reversed__(self) -> Iterator[Any]:
        for index in range(len(self) - 1, -1, -1):
            yield self[index]

    def pop(self, index: Any = -1) -> Any:
        if self:
            self[index]
        return super().pop(index)

    def copy(self) -> list[Any]:
        return list(self)


def read_view(state: dict[str, Any]) -> dict[str, Any]:
    """A state a fold may change without changing ``state``."""
    view: dict[str, Any] = {}
    for name, section in state.items():
        if isinstance(section, dict):
            view[name] = _Section(section)
        elif isinstance(section, list):
            view[name] = _ListSection(section)
        else:
            view[name] = section
    return view


def sealed(state: dict[str, Any]) -> dict[str, Any]:
    """``state`` after the fold, with its sections as plain containers again."""
    for name, section in state.items():
        if isinstance(section, _Section):
            state[name] = dict(dict.items(section))
        elif isinstance(section, _ListSection):
            state[name] = list(list.__iter__(section))
    return state
