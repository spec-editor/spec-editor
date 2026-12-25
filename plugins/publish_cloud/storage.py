"""Object storage, quota tracking, and runtime configuration for publish_cloud."""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3233")

FREE_TIER_TTL_DAYS = 7
FREE_TIER_TTL = timedelta(days=FREE_TIER_TTL_DAYS)
FREE_TIER_TTL_SECONDS = int(FREE_TIER_TTL.total_seconds())
DEFAULT_BASE_URL = "https://publish.spec-editor.com"

_SNAPSHOT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@implements("COM-3233")
def ensure_utc(value: datetime) -> datetime:
    """Normalize a datetime value to timezone-aware UTC."""
    if not isinstance(value, datetime):
        raise TypeError("Expected a datetime instance")
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


@implements("COM-3233")
@dataclass(frozen=True)
class PublishQuotaPolicy:
    """Per-IP, per-repository, and single-payload upload quotas."""

    max_payload_bytes: int = 5 * 1024 * 1024
    window_seconds: int = 3600
    max_uploads_per_ip: int = 10
    max_bytes_per_ip: int = 20 * 1024 * 1024
    max_uploads_per_repo: int = 5
    max_bytes_per_repo: int = 10 * 1024 * 1024


@implements("COM-3233")
class QuotaTracker:
    """Sliding-window rate and cumulative byte quota enforcement per IP and repo."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ip_events: dict[str, list[tuple[datetime, int]]] = defaultdict(list)
        self._repo_events: dict[str, list[tuple[datetime, int]]] = defaultdict(list)

    def _prune_unlocked(self, cutoff: datetime) -> None:
        for table in (self._ip_events, self._repo_events):
            empty_keys: list[str] = []
            for key, events in table.items():
                kept = [entry for entry in events if entry[0] > cutoff]
                if kept:
                    table[key] = kept
                else:
                    empty_keys.append(key)
            for key in empty_keys:
                del table[key]

    @implements("COM-3233")
    def prune(self, now_utc: datetime, window_seconds: int) -> None:
        ts = ensure_utc(now_utc)
        cutoff = ts - timedelta(seconds=max(1, window_seconds))
        with self._lock:
            self._prune_unlocked(cutoff)

    @implements("COM-3233")
    def check_quotas(
        self,
        client_ip: str,
        repo_key: str,
        size_bytes: int,
        now_utc: datetime,
        policy: PublishQuotaPolicy,
    ) -> tuple[int, str, str] | None:
        """Return ``(status, error_code, detail)`` when any quota is exceeded."""
        if size_bytes > policy.max_payload_bytes:
            return (
                413,
                "payload_too_large",
                f"Payload size {size_bytes} exceeds limit {policy.max_payload_bytes} bytes.",
            )
        ts = ensure_utc(now_utc)
        cutoff = ts - timedelta(seconds=max(1, policy.window_seconds))
        with self._lock:
            self._prune_unlocked(cutoff)
            ip_entries = self._ip_events.get(client_ip, [])
            if len(ip_entries) >= policy.max_uploads_per_ip:
                return (
                    429,
                    "ip_rate_limit_exceeded",
                    f"Per-IP upload rate limit ({policy.max_uploads_per_ip}) exceeded.",
                )
            ip_bytes = sum(size for _, size in ip_entries)
            if ip_bytes + size_bytes > policy.max_bytes_per_ip:
                return (
                    413,
                    "ip_size_quota_exceeded",
                    f"Per-IP byte quota ({policy.max_bytes_per_ip} bytes) exceeded.",
                )
            repo_entries = self._repo_events.get(repo_key, [])
            if len(repo_entries) >= policy.max_uploads_per_repo:
                return (
                    429,
                    "repo_rate_limit_exceeded",
                    f"Per-repository upload rate limit ({policy.max_uploads_per_repo}) exceeded.",
                )
            repo_bytes = sum(size for _, size in repo_entries)
            if repo_bytes + size_bytes > policy.max_bytes_per_repo:
                return (
                    413,
                    "repo_size_quota_exceeded",
                    f"Per-repository byte quota ({policy.max_bytes_per_repo} bytes) exceeded.",
                )
        return None

    @implements("COM-3233")
    def record_upload(
        self,
        client_ip: str,
        repo_key: str,
        size_bytes: int,
        now_utc: datetime,
    ) -> None:
        ts = ensure_utc(now_utc)
        with self._lock:
            self._ip_events[client_ip].append((ts, size_bytes))
            self._repo_events[repo_key].append((ts, size_bytes))


@implements("COM-3233")
class SnapshotObjectStore:
    """Filesystem-backed object storage for hosted free-tier snapshots."""

    def __init__(self, root_dir: Path) -> None:
        self._root = Path(root_dir)
        self._objects_dir = self._root / "objects"
        self._meta_dir = self._root / "meta"
        self._expired_dir = self._root / "expired"
        self._lock = threading.Lock()

    @property
    def root_dir(self) -> Path:
        return self._root

    def _validate_id(self, snapshot_id: str) -> str:
        if not isinstance(snapshot_id, str) or not _SNAPSHOT_ID_RE.match(snapshot_id):
            raise ValueError(f"Invalid snapshot_id: {snapshot_id!r}")
        return snapshot_id

    def object_path(self, snapshot_id: str) -> Path:
        sid = self._validate_id(snapshot_id)
        return self._objects_dir / f"{sid}.json"

    def object_zst_path(self, snapshot_id: str) -> Path:
        sid = self._validate_id(snapshot_id)
        return self._objects_dir / f"{sid}.json.zst"

    @staticmethod
    def _compress_zstd(data: bytes) -> bytes | None:
        if len(data) < 4096:
            return None
        try:
            from compression import zstd  # type: ignore[import-not-found]

            return zstd.compress(data, level=3)
        except Exception:
            pass
        try:
            import zstandard  # type: ignore[import-not-found]

            return zstandard.ZstdCompressor(level=3).compress(data)
        except Exception:
            return None

    @staticmethod
    def _decompress_zstd(data: bytes) -> bytes:
        try:
            from compression import zstd  # type: ignore[import-not-found]

            return zstd.decompress(data)
        except Exception:
            import zstandard  # type: ignore[import-not-found]

            return zstandard.ZstdDecompressor().decompress(data)

    def metadata_path(self, snapshot_id: str) -> Path:
        sid = self._validate_id(snapshot_id)
        return self._meta_dir / f"{sid}.json"

    def expired_path(self, snapshot_id: str) -> Path:
        sid = self._validate_id(snapshot_id)
        return self._expired_dir / f"{sid}.json"

    @staticmethod
    def _atomic_write_bytes(target: Path, data: bytes) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(target.parent), prefix=f".{target.name}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @implements("COM-3233")
    def put_snapshot(
        self,
        snapshot_id: str,
        payload: bytes,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        sid = self._validate_id(snapshot_id)
        record = {
            **metadata,
            "snapshot_id": sid,
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "status": "active",
        }
        meta_bytes = json.dumps(record, sort_keys=True, ensure_ascii=False).encode(
            "utf-8"
        )
        with self._lock:
            compressed = self._compress_zstd(payload)
            if compressed is not None:
                self._atomic_write_bytes(self.object_zst_path(sid), compressed)
                self.object_path(sid).unlink(missing_ok=True)
            else:
                self._atomic_write_bytes(self.object_path(sid), payload)
                self.object_zst_path(sid).unlink(missing_ok=True)
            self._atomic_write_bytes(self.metadata_path(sid), meta_bytes)
        return record

    @implements("COM-3233")
    def get_metadata(self, snapshot_id: str) -> dict[str, Any] | None:
        try:
            meta_file = self.metadata_path(snapshot_id)
        except ValueError:
            return None
        with self._lock:
            if not meta_file.is_file():
                return None
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        return data if isinstance(data, dict) else None

    @implements("COM-3233")
    def get_snapshot_bytes(
        self,
        snapshot_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> bytes | None:
        meta = self.get_metadata(snapshot_id)
        if meta is None:
            return None
        if now_utc is not None:
            expires_raw = meta.get("expires_at")
            if isinstance(expires_raw, str):
                expires_dt = ensure_utc(datetime.fromisoformat(expires_raw))
                if ensure_utc(now_utc) >= expires_dt:
                    return None
        zst_file = self.object_zst_path(snapshot_id)
        obj_file = self.object_path(snapshot_id)
        with self._lock:
            if zst_file.is_file():
                try:
                    return self._decompress_zstd(zst_file.read_bytes())
                except Exception:
                    return None
            if not obj_file.is_file():
                return None
            try:
                return obj_file.read_bytes()
            except OSError:
                return None

    @implements("COM-3233")
    def get_snapshot(
        self,
        snapshot_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> dict[str, Any] | None:
        raw = self.get_snapshot_bytes(snapshot_id, now_utc=now_utc)
        if raw is None:
            return None
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        return parsed if isinstance(parsed, dict) else None

    @implements("COM-3233")
    def get_expired_record(self, snapshot_id: str) -> dict[str, Any] | None:
        try:
            exp_file = self.expired_path(snapshot_id)
        except ValueError:
            return None
        with self._lock:
            if not exp_file.is_file():
                return None
            try:
                data = json.loads(exp_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
        return data if isinstance(data, dict) else None

    @implements("COM-3233")
    def is_link_active(
        self,
        snapshot_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> bool:
        return self.get_snapshot_bytes(snapshot_id, now_utc=now_utc) is not None

    @implements("COM-3233")
    def list_active_ids(self) -> list[str]:
        with self._lock:
            if not self._meta_dir.is_dir():
                return []
            return sorted(p.stem for p in self._meta_dir.glob("*.json") if p.is_file())

    @implements("COM-3233")
    def delete_snapshot(self, snapshot_id: str) -> bool:
        try:
            sid = self._validate_id(snapshot_id)
        except ValueError:
            return False
        zst_file = self.object_zst_path(sid)
        obj_file = self.object_path(sid)
        meta_file = self.metadata_path(sid)
        removed = False
        with self._lock:
            if zst_file.exists():
                zst_file.unlink(missing_ok=True)
                removed = True
            if obj_file.exists():
                obj_file.unlink(missing_ok=True)
                removed = True
            if meta_file.exists():
                meta_file.unlink(missing_ok=True)
                removed = True
        return removed

    @implements("COM-3233")
    def remove_expired(self, now_utc: datetime) -> int:
        ts = ensure_utc(now_utc)
        removed = 0
        with self._lock:
            if not self._meta_dir.is_dir():
                return 0
            for meta_file in sorted(self._meta_dir.glob("*.json")):
                if not meta_file.is_file():
                    continue
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, dict):
                    continue
                expires_raw = meta.get("expires_at")
                if not isinstance(expires_raw, str):
                    continue
                try:
                    expires_dt = ensure_utc(datetime.fromisoformat(expires_raw))
                except ValueError:
                    continue
                if ts < expires_dt:
                    continue
                sid = str(meta.get("snapshot_id") or meta_file.stem)
                for candidate in (
                    self._objects_dir / f"{sid}.json.zst",
                    self._objects_dir / f"{sid}.json",
                ):
                    try:
                        candidate.unlink(missing_ok=True)
                    except OSError:
                        pass
                tombstone = {
                    "snapshot_id": sid,
                    "url": meta.get("url"),
                    "repo_url": meta.get("repo_url"),
                    "created_at": meta.get("created_at"),
                    "expires_at": expires_raw,
                    "cleaned_at": ts.isoformat(),
                    "status": "expired",
                }
                tombstone_bytes = json.dumps(
                    tombstone, sort_keys=True, ensure_ascii=False
                ).encode("utf-8")
                self._atomic_write_bytes(
                    self._expired_dir / f"{sid}.json", tombstone_bytes
                )
                try:
                    meta_file.unlink(missing_ok=True)
                except OSError:
                    pass
                removed += 1
        return removed


@implements("COM-3233")
@dataclass
class PublishCloudConfig:
    """Active configuration and backing stores for publish_cloud operations."""

    store: SnapshotObjectStore
    quota_tracker: QuotaTracker
    quota_policy: PublishQuotaPolicy
    base_url: str
    clock: Callable[[], datetime]
    repo_verifier: Callable[[str], bool] | None = None


_config_lock = threading.Lock()
_active_config: PublishCloudConfig | None = None
_owned_temp_dirs: list[Path] = []


def _cleanup_owned_temp_dirs() -> None:
    while _owned_temp_dirs:
        path = _owned_temp_dirs.pop()
        shutil.rmtree(path, ignore_errors=True)


atexit.register(_cleanup_owned_temp_dirs)


def _default_storage_dir() -> Path:
    env_dir = os.environ.get("SPEC_EDITOR_PUBLISH_CLOUD_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    created = Path(tempfile.mkdtemp(prefix="spec-editor-publish-cloud-"))
    _owned_temp_dirs.append(created)
    return created


@implements("COM-3233")
def get_publish_cloud_config() -> PublishCloudConfig:
    global _active_config
    with _config_lock:
        if _active_config is None:
            base_url = (
                os.environ.get("SPEC_EDITOR_PUBLISH_BASE_URL", "").strip()
                or DEFAULT_BASE_URL
            )
            _active_config = PublishCloudConfig(
                store=SnapshotObjectStore(_default_storage_dir()),
                quota_tracker=QuotaTracker(),
                quota_policy=PublishQuotaPolicy(),
                base_url=base_url,
                clock=lambda: datetime.now(UTC),
                repo_verifier=None,
            )
        return _active_config


@implements("COM-3233")
def get_active_store() -> SnapshotObjectStore:
    return get_publish_cloud_config().store


@implements("COM-3233")
def configure_publish_cloud(
    *,
    storage_dir: Path | None = None,
    base_url: str = DEFAULT_BASE_URL,
    quota_policy: PublishQuotaPolicy | None = None,
    clock: Callable[[], datetime] | None = None,
    repo_verifier: Callable[[str], bool] | None = None,
) -> PublishCloudConfig:
    """Configure the active Hosted Cloud Service storage, quotas, clock, and verifier."""
    global _active_config
    root = Path(storage_dir) if storage_dir is not None else _default_storage_dir()
    cfg = PublishCloudConfig(
        store=SnapshotObjectStore(root),
        quota_tracker=QuotaTracker(),
        quota_policy=quota_policy or PublishQuotaPolicy(),
        base_url=base_url.rstrip("/") or DEFAULT_BASE_URL,
        clock=clock or (lambda: datetime.now(UTC)),
        repo_verifier=repo_verifier,
    )
    with _config_lock:
        _active_config = cfg
    return cfg


@implements("COM-3233")
def reset_publish_cloud_state() -> None:
    """Reset active publish_cloud configuration to a clean default state."""
    global _active_config
    with _config_lock:
        _active_config = None
    _cleanup_owned_temp_dirs()
