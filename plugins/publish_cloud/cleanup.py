"""Automatic 7-day TTL expiry and cleanup job for hosted published snapshots."""

from __future__ import annotations

from datetime import datetime

from plugins.publish_cloud.storage import ensure_utc, get_publish_cloud_config
from src.tracing import implements, implements_module

implements_module("COM-3233")


@implements("COM-3233")
def cleanup_expired_snapshots(now_utc: datetime) -> int:
    """Remove snapshots whose 7-day TTL has elapsed and invalidate their links."""
    ts = ensure_utc(now_utc)
    config = get_publish_cloud_config()
    removed = config.store.remove_expired(ts)
    config.quota_tracker.prune(ts, config.quota_policy.window_seconds)
    return removed
