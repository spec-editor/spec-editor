"""Resource book: per-project shares of a subscription window."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from src.tracing import implements_module

implements_module("COM-1358", note="(compute_project_shares)")


def compute_project_shares(
    projects: Sequence[str],
    limit: float,
    *,
    minimum: float = 0.0,
    weights: Mapping[str, float] | None = None,
) -> dict[str, float]:
    """Share of an account's common ``limit`` per project, in the owner's order.

    Each project gets ``minimum`` guaranteed; the rest is split equally or by ``weights``.
    The shares never sum above ``limit``. One project is a no-op: it gets the whole limit.
    """
    if len(projects) <= 1:
        return dict.fromkeys(projects, limit)
    minimum = min(minimum, limit / len(projects))
    rest = limit - minimum * len(projects)
    w = {p: float((weights or {}).get(p, 1.0)) for p in projects}
    total = sum(w.values()) or 1.0
    return {p: minimum + rest * w[p] / total for p in projects}
