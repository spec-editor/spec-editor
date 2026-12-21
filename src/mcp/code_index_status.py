"""Semantic code index status as structured data."""

from __future__ import annotations

import json
import time
from typing import Any

from src.config.project_runtime_paths import project_cache_dir
from src.tracing import implements, implements_module

implements_module("COM-393", "COM-3152")


#: An index whose last successful build is older than this is stale.
STALE_AFTER_SECONDS = 24 * 3600


@implements("COM-393", "COM-3152")
def code_index_status(project_path: str, now: float | None = None) -> dict[str, Any]:
    """Read ``.spec-editor/cache/index_status.json`` and the index files.

    Returns the last successful build time and age, chunk count, embeddings
    file size, the building flag with progress, the last build result and a
    stale flag. Never runs a search.


    """
    if not project_path:
        return {"status": "error", "message": "project_path is required"}
    now = time.time() if now is None else now
    root = project_cache_dir(project_path)
    try:
        raw = json.loads((root / "index_status.json").read_text("utf-8"))
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError) as exc:
        return {"status": "error", "message": f"unreadable index status: {exc}"}

    last = raw.get("last_result") or {}
    ok = bool(last.get("success"))
    finished = last.get("finished_at")
    built_at = finished if ok and isinstance(finished, (int, float)) else None
    age = None if built_at is None else max(0.0, now - built_at)
    emb = root / "embeddings.npy"
    chunks = last.get("chunks") if ok else None
    return {
        "status": "ok",
        "built_at": built_at,
        "age_seconds": age,
        "chunks": chunks,
        "embeddings_bytes": emb.stat().st_size if emb.exists() else 0,
        "building": bool(raw.get("in_progress")),
        "progress": raw.get("progress") if raw.get("in_progress") else None,
        "last_result": (
            {"success": True, "finished_at": finished}
            if ok
            else {"success": False, "error": last.get("error"), "finished_at": finished}
            if last
            else None
        ),
        "stale": age is None or age > STALE_AFTER_SECONDS or (bool(last) and not ok),
    }
