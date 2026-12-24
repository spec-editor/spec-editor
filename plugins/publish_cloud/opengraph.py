"""OpenGraph preview metadata generator for hosted published snapshots."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from plugins.publish_cloud.storage import ensure_utc, get_publish_cloud_config
from src.tracing import implements, implements_module

implements_module("COM-3234")


def _is_meta_expired(meta: dict[str, Any] | None, now_utc: datetime) -> bool:
    if not isinstance(meta, dict):
        return False
    expires_raw = meta.get("expires_at")
    if not isinstance(expires_raw, str):
        return False
    try:
        expires_dt = ensure_utc(datetime.fromisoformat(expires_raw))
    except ValueError:
        return False
    return now_utc >= expires_dt


def _count_list(value: Any) -> int:
    return len(value) if isinstance(value, list) else 0


def _snapshot_summary(snapshot: dict[str, Any], repo_url: str) -> tuple[str, str]:
    repo_label = repo_url or "Published Snapshot"
    title = f"Spec Snapshot: {repo_label}"

    req_model = snapshot.get("requirements_model")
    elements_count = (
        _count_list(req_model.get("elements")) if isinstance(req_model, dict) else 0
    )
    diagrams_count = _count_list(snapshot.get("atlas_diagrams"))
    traces_count = _count_list(snapshot.get("traces"))
    coverage_count = _count_list(snapshot.get("coverage"))

    description = (
        f"Read-only hosted snapshot for {repo_label}: "
        f"{diagrams_count} diagram(s), {elements_count} model element(s), "
        f"{traces_count} trace(s), {coverage_count} coverage record(s)."
    )
    return title, description


@implements("COM-3234")
def render_opengraph_preview(snapshot_id: str) -> dict[str, str]:
    """Generate OpenGraph preview metadata for a shared published snapshot URL."""
    config = get_publish_cloud_config()
    now_utc = ensure_utc(config.clock())
    fallback_url = f"{config.base_url}/s/{snapshot_id}"

    expired = config.store.get_expired_record(snapshot_id)
    meta = config.store.get_metadata(snapshot_id)

    if expired is not None or _is_meta_expired(meta, now_utc):
        url = str((expired or meta or {}).get("url") or fallback_url)
        title = "Expired Snapshot — Spec Editor"
        description = (
            "This published snapshot link has expired after 7 days and is no longer available."
        )
        return {
            "og:title": title,
            "og:description": description,
            "og:type": "website",
            "og:locale": "en_US",
            "og:url": url,
            "og:site_name": "Spec Editor",
            "og:image": "https://spec-editor.com/og-default.png",
            "twitter:card": "summary",
            "twitter:title": title,
            "twitter:description": description,
            "twitter:image": "https://spec-editor.com/og-default.png",
        }

    snapshot = config.store.get_snapshot(snapshot_id, now_utc=now_utc)
    if snapshot is None:
        title = "Snapshot Not Found — Spec Editor"
        description = "The requested published snapshot could not be found."
        return {
            "og:title": title,
            "og:description": description,
            "og:type": "website",
            "og:locale": "en_US",
            "og:url": fallback_url,
            "og:site_name": "Spec Editor",
            "og:image": "https://spec-editor.com/og-default.png",
            "twitter:card": "summary",
            "twitter:title": title,
            "twitter:description": description,
            "twitter:image": "https://spec-editor.com/og-default.png",
        }

    repo_url = str((meta or {}).get("repo_url") or snapshot.get("repo_url") or "")
    url = str((meta or {}).get("url") or fallback_url)
    title, description = _snapshot_summary(snapshot, repo_url)
    return {
        "og:title": title,
        "og:description": description,
        "og:type": "website",
        "og:locale": "en_US",
        "og:url": url,
        "og:site_name": "Spec Editor",
        "og:image": "https://spec-editor.com/og-default.png",
        "twitter:card": "summary",
        "twitter:title": title,
        "twitter:description": description,
        "twitter:image": "https://spec-editor.com/og-default.png",
    }
