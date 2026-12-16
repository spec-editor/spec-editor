"""First-run funnel step recording for the project journal.

Records anonymized first-run lifecycle events in the local project journal:
- init completed (``funnel/init-completed``)
- MCP client connected (``funnel/mcp-connected``)
- account pool accepted or refused at engine startup
  (``funnel/pool-accepted``, ``funnel/pool-refused``)
- web UI view opened (``funnel/ui-view-opened``)

No credentials, file paths, or raw error messages are ever persisted.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3076", "MOD-002.record_first_run_step")

FIRST_RUN_INIT_KIND = "funnel/init-completed"
FIRST_RUN_MCP_CONNECTED_KIND = "funnel/mcp-connected"
FIRST_RUN_POOL_ACCEPTED_KIND = "funnel/pool-accepted"
FIRST_RUN_POOL_REFUSED_KIND = "funnel/pool-refused"
FIRST_RUN_UI_VIEW_KIND = "funnel/ui-view-opened"

FIRST_RUN_STEP_KINDS: frozenset[str] = frozenset(
    {
        FIRST_RUN_INIT_KIND,
        FIRST_RUN_MCP_CONNECTED_KIND,
        FIRST_RUN_POOL_ACCEPTED_KIND,
        FIRST_RUN_POOL_REFUSED_KIND,
        FIRST_RUN_UI_VIEW_KIND,
    }
)

POOL_REFUSAL_CATEGORIES: frozenset[str] = frozenset(
    {
        "empty_pool",
        "insufficient_coding_accounts",
        "missing_credentials",
        "duplicate_config_dir",
        "invalid_pool_config",
    }
)

_VIEW_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CLIENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}$")

_STEP_TO_KIND: dict[str, str] = {
    "init_completed": FIRST_RUN_INIT_KIND,
    FIRST_RUN_INIT_KIND: FIRST_RUN_INIT_KIND,
    "mcp_connected": FIRST_RUN_MCP_CONNECTED_KIND,
    FIRST_RUN_MCP_CONNECTED_KIND: FIRST_RUN_MCP_CONNECTED_KIND,
    "pool_accepted": FIRST_RUN_POOL_ACCEPTED_KIND,
    FIRST_RUN_POOL_ACCEPTED_KIND: FIRST_RUN_POOL_ACCEPTED_KIND,
    "pool_refused": FIRST_RUN_POOL_REFUSED_KIND,
    FIRST_RUN_POOL_REFUSED_KIND: FIRST_RUN_POOL_REFUSED_KIND,
    "ui_view_opened": FIRST_RUN_UI_VIEW_KIND,
    FIRST_RUN_UI_VIEW_KIND: FIRST_RUN_UI_VIEW_KIND,
}


def sanitize_view_id(value: Any) -> str | None:
    """Return a validated view identifier or ``None`` if unsafe/empty."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or not _VIEW_ID_RE.match(cleaned):
        return None
    return cleaned


def sanitize_client_name(value: Any) -> str:
    """Return a sanitized MCP client name (no paths or control chars)."""
    if not isinstance(value, str):
        return "unknown"
    cleaned = " ".join(value.strip().split())
    if not cleaned or "/" in cleaned or "\\" in cleaned:
        return "unknown"
    if not _CLIENT_NAME_RE.match(cleaned):
        return "unknown"
    return cleaned


@implements("COM-3076")
def classify_pool_refusal(exc_or_message: BaseException | str | None) -> str:
    """Map a pool configuration error to a closed refusal category token.

    Never returns raw error text, file paths, account ids, or credentials.
    """
    text = str(exc_or_message or "").lower()
    if not text:
        return "invalid_pool_config"
    if "empty or absent" in text or "nothing to run on" in text:
        return "empty_pool"
    if "usable for" in text or "at least" in text and "coding" in text:
        return "insufficient_coding_accounts"
    if "share one" in text or ("duplicate" in text and "config_dir" in text):
        return "duplicate_config_dir"
    if "declares neither" in text or "ambient login" in text:
        return "missing_credentials"
    return "invalid_pool_config"


@implements("COM-3076", "MOD-002.record_first_run_step")
def record_first_run_step(
    project_path: str | Path | None,
    step: str,
    *,
    client_name: str | None = None,
    reason_category: str | None = None,
    view_id: str | None = None,
) -> dict[str, Any] | None:
    """Record a first-run funnel step in the local project journal.

    Best-effort and never raises. Returns the recorded event summary dict,
    or ``None`` if the step/payload is invalid or writing was skipped.
    """
    if project_path is None:
        return None
    kind = _STEP_TO_KIND.get(step)
    if kind is None:
        return None

    payload: dict[str, Any]
    if kind == FIRST_RUN_INIT_KIND:
        payload = {}
    elif kind == FIRST_RUN_MCP_CONNECTED_KIND:
        payload = {"client_name": sanitize_client_name(client_name)}
    elif kind == FIRST_RUN_POOL_ACCEPTED_KIND:
        payload = {"status": "accepted"}
    elif kind == FIRST_RUN_POOL_REFUSED_KIND:
        cat = (
            reason_category
            if isinstance(reason_category, str)
            and reason_category in POOL_REFUSAL_CATEGORIES
            else "invalid_pool_config"
        )
        payload = {"status": "refused", "reason_category": cat}
    elif kind == FIRST_RUN_UI_VIEW_KIND:
        safe_view = sanitize_view_id(view_id)
        if safe_view is None:
            return None
        payload = {"view_id": safe_view}
    else:
        return None

    try:
        from src.journal import get_journal

        writer = get_journal(project_path)
        if writer is None:
            return None
        writer.append(kind, payload)
        return {"kind": kind, **payload}
    except Exception:
        return None
