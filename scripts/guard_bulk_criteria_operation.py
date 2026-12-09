"""Guard for bulk criteria rewrites: dry run by default, stop over N confirmed.

``guard_bulk_criteria_operation(path_map)`` reports, by element status, which
elements a bulk retarget would touch and writes nothing. With ``apply=True`` it
refuses (``BulkOperationRefused``) before the first write when more than
``max_confirmed`` confirmed elements would be touched.
"""

from __future__ import annotations

import sys
import uuid
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from retarget_moved_test_paths import (  # noqa: E402
    _FRONT,
    build_split_map,
    retarget,
    rewrite_command,
)

from src.tracing import implements, implements_module  # noqa: E402

implements_module("COM-701", "COM-2931")

DEFAULT_MAX_CONFIRMED = 10


class BulkOperationRefused(RuntimeError):
    pass


@implements("COM-701", "COM-2931")
def touched_by_status(
    path_map: Mapping[str, str],
    root: Path = ROOT,
    *,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Element ids whose deterministic criteria the map would rewrite, by status."""
    out: dict[str, list[str]] = {}
    norm_split = build_split_map(split_map) if split_map else None
    aspects_dir = root / "aspects"
    if not aspects_dir.exists():
        return out
    for md in sorted(aspects_dir.rglob("*.md")):
        m = _FRONT.match(md.read_text(encoding="utf-8"))
        meta = yaml.safe_load(m.group(1)) if m else None
        if not isinstance(meta, dict):
            continue
        if any(
            c.get("kind") == "deterministic"
            and rewrite_command(
                c.get("command") or "", path_map, split_map=norm_split
            )[1]
            for c in meta.get("acceptance") or []
        ):
            out.setdefault(str(meta.get("status")), []).append(
                str(meta.get("id", md.stem))
            )
    return out


@implements("COM-701", "COM-2931")
def guard_bulk_criteria_operation(
    path_map: Mapping[str, str],
    root: Path = ROOT,
    *,
    apply: bool = False,
    max_confirmed: int = DEFAULT_MAX_CONFIRMED,
    journal=None,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str] | None = None,
    batch_id: str | None = None,
) -> dict:
    """Dry run unless ``apply``; refuse an apply over ``max_confirmed`` confirmed elements."""
    norm_split = build_split_map(split_map) if split_map is not None else None
    effective_batch_id = (
        batch_id
        if batch_id is not None
        else (f"split-batch-{uuid.uuid4().hex[:12]}" if norm_split else None)
    )
    touched = touched_by_status(path_map, root, split_map=norm_split)
    report: dict = {
        "counts": dict(Counter({s: len(v) for s, v in touched.items()})),
        "applied": [],
    }
    if effective_batch_id is not None:
        report["batch_id"] = effective_batch_id
    if not apply:
        return report
    confirmed = len(touched.get("confirmed", []))
    if confirmed > max_confirmed:
        raise BulkOperationRefused(
            f"{confirmed} confirmed elements would be touched (max {max_confirmed})"
        )
    report["applied"] = retarget(
        path_map, root, journal, split_map=norm_split, batch_id=effective_batch_id
    )
    return report
