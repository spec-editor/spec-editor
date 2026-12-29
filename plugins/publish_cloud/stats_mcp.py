"""Centralized stats & priors MCP endpoint for Hosted Publish Cloud.

Implements the ``docs/DELIVERY.md`` v1 wire contract over MCP Streamable HTTP
(JSON-RPC 2.0 ``tools/call``) at ``POST /api/v1/stats/mcp``:

- ``stats_push``: validates closed-schema ``StatsAggregate`` (ENT-011) and
  ``TesterSummary`` records (``extra="forbid"``) and persists them idempotently
  by ``record_id``.
- ``priors_pull``: computes decayed, ``verification_strength``-weighted, and
  per-``source_id``-capped global priors with strict closed response schema.
- ``tester_funnel_status``: admin-token-gated funnel summary across tiers.

Storage is strictly separated into two SQLite WAL databases so noise from
unauthenticated clients never mixes with authenticated client telemetry:

- ``<storage_dir>/authed.sqlite``    — valid Bearer client token
- ``<storage_dir>/anonymous.sqlite`` — no Authorization header
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from aiohttp import web
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from src.tracing import implements, implements_module

implements_module("COM-803", "COM-118", "REQ-021", "ENT-011")

_logger = logging.getLogger("publish_cloud.stats_mcp")

PROTOCOL_VERSION = 1
STATS_SCHEMA_VERSION = 3
TESTER_SUMMARY_RECORD_TYPE = "tester_summary"
TESTER_SUMMARY_SCHEMA_VERSION = 1

MAX_REQUEST_BYTES = 256 * 1024  # 256 KB
MAX_RECORDS_ANONYMOUS = 500
MAX_RECORDS_AUTHED = 2000

DEFAULT_HALF_LIFE_DAYS = 30.0
AUTHED_MAX_SOURCE_WEIGHT = 20.0
ANON_MAX_SOURCE_WEIGHT = 5.0

RATE_LIMIT_PUSH_ANON_PER_DAY = 20
RATE_LIMIT_PUSH_AUTHED_PER_DAY = 200
RATE_LIMIT_PULL_PER_HOUR = 60

_DAY_SECONDS = 86400
_HOUR_SECONDS = 3600

FIRST_RUN_STEP_ORDER: tuple[str, ...] = (
    "init_completed",
    "mcp_connected",
    "pool_refused",
    "pool_checked",
    "pool_accepted",
    "ui_view_opened",
    "first_confirmed_element",
)
_STEP_RANK = {step: idx for idx, step in enumerate(FIRST_RUN_STEP_ORDER)}

_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}$")
_CLASS_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/|=-]{0,255}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _token(value: Any) -> str:
    text = str(value)
    if not _TOKEN_RE.match(text):
        raise ValueError(f"{text!r} is not a valid code-like token")
    return text


def _class_key_token(value: Any) -> str:
    text = str(value)
    if not _CLASS_KEY_RE.match(text):
        raise ValueError(f"{text!r} is not a valid class_key token")
    return text


def _parse_utc(raw: str | datetime) -> datetime:
    dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(str(raw))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _iso_timestamp(value: Any) -> str:
    if isinstance(value, datetime):
        return _parse_utc(value).isoformat()
    if not isinstance(value, str) or not value or any(ch.isspace() for ch in value):
        raise ValueError(f"{value!r} is not a valid ISO-8601 timestamp token")
    datetime.fromisoformat(value)
    return value


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()[:12]


def _last_first_run_step(steps: Mapping[str, datetime]) -> str | None:
    if not steps:
        return None
    ranked = [step for step in steps if step in _STEP_RANK]
    if ranked:
        return max(ranked, key=lambda s: (_STEP_RANK[s], steps[s]))
    return max(steps, key=lambda s: (steps[s], s))


# ── Closed-schema wire models (mirror ENT-011 & TesterSummary) ──────


class ContextTokensBucket(StrEnum):
    """Closed-enum prompt token volume bucket (ENT-011, schema v3)."""

    LT_16K = "lt_16k"
    B16K_64K = "16k_64k"
    B64K_128K = "64k_128k"
    GE_128K = "ge_128k"
    UNKNOWN = "unknown"


class CodingMode(StrEnum):
    """Closed-enum session coding mode (ENT-011, schema v3)."""

    SHARED_SESSION = "shared_session"
    FRESH_SESSION = "fresh_session"
    UNKNOWN = "unknown"


class RsiCohort(StrEnum):
    """Closed-enum RSI experiment cohort (ENT-011, schema v3)."""

    TREATMENT = "treatment"
    HOLDOUT = "holdout"
    NONE = "none"
    UNKNOWN = "unknown"


class SkillSource(StrEnum):
    """Closed-enum skill source (ENT-011, schema v3)."""

    CATALOG = "catalog"
    EXTERNAL_SEARCH = "external_search"
    GENERATED = "generated"
    NONE = "none"
    UNKNOWN = "unknown"


class Arm(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str
    provider: str
    model_version: str
    harness: str
    effort: str | None = None

    @field_validator("model", "provider", "model_version", "harness")
    @classmethod
    def _validate_token(cls, value: str) -> str:
        return _token(value)

    @field_validator("effort")
    @classmethod
    def _validate_effort(cls, value: str | None) -> str | None:
        return None if value is None else _token(value)


@implements("ENT-011")
class StatsAggregate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_id: str
    schema_version: int = STATS_SCHEMA_VERSION
    timestamp: datetime
    class_key: str
    arm: Arm
    outcome: Literal["success", "fail", "abandoned"]
    cost: float
    moves: int
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cache_tokens: int = 0
    context_tokens_bucket: ContextTokensBucket = ContextTokensBucket.UNKNOWN
    coding_mode: CodingMode = CodingMode.UNKNOWN
    rsi_cohort: RsiCohort = RsiCohort.UNKNOWN
    skill_source: SkillSource = SkillSource.UNKNOWN
    attribution: str
    verification_strength: float
    source_id: str

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if isinstance(value, bool) or int(value) < 1:
            raise ValueError("schema_version must be >= 1")
        return int(value)

    @field_validator("record_id", "attribution", "source_id")
    @classmethod
    def _validate_token(cls, value: str) -> str:
        return _token(value)

    @field_validator("class_key")
    @classmethod
    def _validate_class_key(cls, value: str) -> str:
        return _class_key_token(value)

    @field_validator("timestamp", mode="before")
    @classmethod
    def _truncate_to_hour(cls, value: Any) -> datetime:
        dt = _parse_utc(value)
        return dt.replace(minute=0, second=0, microsecond=0)

    @field_validator("cost")
    @classmethod
    def _validate_cost(cls, value: float) -> float:
        if isinstance(value, bool) or value < 0:
            raise ValueError("cost must not be negative")
        return float(value)

    @field_validator("moves", "prompt_tokens", "completion_tokens", "cache_tokens")
    @classmethod
    def _validate_non_negative_int(cls, value: int) -> int:
        if isinstance(value, bool) or int(value) < 0:
            raise ValueError("count must not be negative")
        return int(value)

    @field_validator("verification_strength")
    @classmethod
    def _validate_verification_strength(cls, value: float) -> float:
        if isinstance(value, bool) or not 0.0 <= float(value) <= 1.0:
            raise ValueError("verification_strength must be within [0.0, 1.0]")
        return float(value)


class ErrorSignature(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    exception_type: str
    module: str
    line: int
    product_version: str

    @field_validator("exception_type", "module", "product_version")
    @classmethod
    def _validate_token(cls, value: str) -> str:
        return _token(value)

    @field_validator("line")
    @classmethod
    def _validate_line(cls, value: int) -> int:
        if isinstance(value, bool) or value < 0:
            raise ValueError("line must not be negative")
        return int(value)


class TesterSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    record_id: str
    record_type: Literal["tester_summary"] = TESTER_SUMMARY_RECORD_TYPE
    schema_version: int = TESTER_SUMMARY_SCHEMA_VERSION
    timestamp: datetime
    installation_id: str
    tester_code: str
    first_run_steps: dict[str, str] = Field(default_factory=dict)
    pipeline_hours: float = 0.0
    stall_counts: dict[str, int] = Field(default_factory=dict)
    failure_counts: dict[str, int] = Field(default_factory=dict)
    views_opened: dict[str, int] = Field(default_factory=dict)
    error_signatures: tuple[ErrorSignature, ...] = ()
    product_version: str
    platform: str

    @field_validator(
        "record_id", "installation_id", "tester_code", "product_version", "platform"
    )
    @classmethod
    def _validate_token(cls, value: str) -> str:
        return _token(value)

    @field_validator("schema_version")
    @classmethod
    def _validate_schema_version(cls, value: int) -> int:
        if isinstance(value, bool) or value < 1:
            raise ValueError("schema_version must be >= 1")
        return int(value)

    @field_validator("timestamp", mode="before")
    @classmethod
    def _validate_timestamp(cls, value: Any) -> datetime:
        return _parse_utc(value)

    @field_validator("first_run_steps", mode="before")
    @classmethod
    def _validate_first_run_steps(cls, value: Any) -> dict[str, str]:
        if not isinstance(value, Mapping):
            raise ValueError("first_run_steps must be a mapping")
        return {_token(k): _iso_timestamp(v) for k, v in value.items()}

    @field_validator("pipeline_hours")
    @classmethod
    def _validate_pipeline_hours(cls, value: float) -> float:
        if isinstance(value, bool) or value < 0:
            raise ValueError("pipeline_hours must not be negative")
        return float(value)

    @field_validator("stall_counts", "failure_counts", "views_opened")
    @classmethod
    def _validate_count_map(cls, value: dict[str, int]) -> dict[str, int]:
        cleaned: dict[str, int] = {}
        for key, count in value.items():
            tok = _token(key)
            if isinstance(count, bool) or int(count) < 0:
                raise ValueError(f"count for {tok!r} must be a non-negative integer")
            cleaned[tok] = int(count)
        return cleaned


# ── Configuration & auth classification ──────────────────────────────


def _parse_bool_env(raw: str | None, *, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int_env(raw: str | None, *, default: int, minimum: int = 1) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        parsed = int(raw.strip())
    except ValueError:
        return default
    return max(minimum, parsed)


def _parse_token_set(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class StatsMcpConfig:
    storage_dir: Path
    client_tokens: frozenset[str] = frozenset()
    admin_token: str = ""
    include_anonymous: bool = True
    min_anon_sources: int = 1
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS
    authed_max_source_weight: float = AUTHED_MAX_SOURCE_WEIGHT
    anon_max_source_weight: float = ANON_MAX_SOURCE_WEIGHT
    max_request_bytes: int = MAX_REQUEST_BYTES
    max_records_anonymous: int = MAX_RECORDS_ANONYMOUS
    max_records_authed: int = MAX_RECORDS_AUTHED
    push_anon_per_day: int = RATE_LIMIT_PUSH_ANON_PER_DAY
    push_authed_per_day: int = RATE_LIMIT_PUSH_AUTHED_PER_DAY
    pull_per_hour: int = RATE_LIMIT_PULL_PER_HOUR

    @classmethod
    def from_env(
        cls,
        *,
        storage_dir: str | Path | None = None,
        fallback_publish_dir: str | Path | None = None,
    ) -> StatsMcpConfig:
        env_dir = (
            str(storage_dir).strip()
            if storage_dir is not None
            else os.environ.get("SPEC_EDITOR_PRIORS_STORAGE_DIR", "").strip()
        )
        if env_dir:
            resolved_dir = Path(env_dir)
        elif fallback_publish_dir:
            resolved_dir = Path(fallback_publish_dir).resolve().parent / "priors"
        else:
            resolved_dir = Path("/data/priors")
        return cls(
            storage_dir=resolved_dir,
            client_tokens=_parse_token_set(
                os.environ.get("SPEC_EDITOR_STATS_CLIENT_TOKENS")
            ),
            admin_token=os.environ.get("SPEC_EDITOR_STATS_ADMIN_TOKEN", "").strip(),
            include_anonymous=_parse_bool_env(
                os.environ.get("SPEC_EDITOR_PRIORS_INCLUDE_ANONYMOUS"), default=True
            ),
            min_anon_sources=_parse_int_env(
                os.environ.get("SPEC_EDITOR_PRIORS_MIN_ANON_SOURCES"),
                default=1,
                minimum=1,
            ),
        )


def _extract_bearer(header_value: str | None) -> tuple[bool, str | None]:
    """Return ``(header_present, bearer_token_or_none)``."""
    if header_value is None or not header_value.strip():
        return False, None
    parts = header_value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
        return True, None
    return True, parts[1].strip()


def _matches_any_token(candidate: str, valid_tokens: Iterable[str]) -> bool:
    matched = False
    for expected in valid_tokens:
        if hmac.compare_digest(candidate, expected):
            matched = True
    return matched


def _matches_admin_token(candidate: str, admin_token: str) -> bool:
    if not admin_token:
        return False
    return hmac.compare_digest(candidate, admin_token)


# ── Sliding-window rate limiter (Redis or in-memory fallback) ────────


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter with optional Redis backing."""

    def __init__(self, redis_url: str = "") -> None:
        self._redis_url = redis_url.strip()
        self._redis: Any = None
        self._redis_init_attempted = False
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def _get_redis(self) -> Any:
        if not self._redis_url:
            return None
        if self._redis_init_attempted:
            return self._redis
        with self._lock:
            if self._redis_init_attempted:
                return self._redis
            self._redis_init_attempted = True
            try:
                import redis as redis_lib

                self._redis = redis_lib.from_url(
                    self._redis_url,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.0,
                )
            except Exception:
                _logger.warning(
                    "stats_mcp_redis_rate_limiter_unavailable", exc_info=True
                )
                self._redis = None
            return self._redis

    def allow(self, key: str, *, limit: int, window_seconds: int) -> bool:
        if limit <= 0:
            return False
        now = time.time()
        client = self._get_redis()
        if client is not None:
            redis_key = f"spec_editor:stats_rl:{key}"
            cutoff = now - window_seconds
            member = f"{now:.6f}-{threading.get_ident()}"
            try:
                pipe = client.pipeline()
                pipe.zremrangebyscore(redis_key, "-inf", cutoff)
                pipe.zcard(redis_key)
                _, current = pipe.execute()
                if int(current) >= limit:
                    return False
                pipe = client.pipeline()
                pipe.zadd(redis_key, {member: now})
                pipe.expire(redis_key, window_seconds + 60)
                pipe.execute()
                return True
            except Exception:
                _logger.warning("stats_mcp_redis_rl_fallback", exc_info=True)

        with self._lock:
            bucket = self._buckets[key]
            cutoff = now - window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True


# ── Isolated SQLite tier store ───────────────────────────────────────


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS task_records (
    record_id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL,
    source_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    class_key TEXT NOT NULL,
    arm_json TEXT NOT NULL,
    outcome TEXT NOT NULL,
    cost REAL NOT NULL,
    verification_strength REAL NOT NULL,
    timestamp TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_task_records_class_key ON task_records(class_key);

CREATE TABLE IF NOT EXISTS tester_summaries (
    record_id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL,
    installation_id TEXT NOT NULL,
    tester_code TEXT NOT NULL,
    client_id TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    record_id TEXT NOT NULL,
    record_type TEXT NOT NULL,
    source_id TEXT NOT NULL,
    client_id TEXT NOT NULL
);
"""


class _TierSqliteStore:
    """Single isolated SQLite WAL database for one auth tier."""

    def __init__(self, path: Path, *, tier: Literal["authed", "anonymous"]) -> None:
        self.path = path
        self.tier = tier
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_SCHEMA_SQL)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def insert_batch(
        self,
        *,
        task_rows: list[tuple[StatsAggregate, str]],
        summary_rows: list[tuple[TesterSummary, str]],
        now_iso: str,
    ) -> tuple[int, list[str]]:
        """Insert validated rows idempotently by ``record_id``.

        Returns ``(fresh_task_count, accepted_record_ids)``.
        """
        accepted: list[str] = []
        fresh_tasks = 0
        with self._lock, self._connect() as conn:
            for record, client_id in task_rows:
                payload_json = record.model_dump_json()
                arm_json = json.dumps(
                    record.arm.model_dump(mode="json"), sort_keys=True
                )
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO task_records (
                        record_id, received_at, source_id, client_id,
                        class_key, arm_json, outcome, cost,
                        verification_strength, timestamp, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.record_id,
                        now_iso,
                        record.source_id,
                        client_id,
                        record.class_key,
                        arm_json,
                        record.outcome,
                        record.cost,
                        record.verification_strength,
                        _iso_utc(record.timestamp),
                        payload_json,
                    ),
                )
                if cur.rowcount == 1:
                    fresh_tasks += 1
                    conn.execute(
                        """
                        INSERT INTO audit_journal (
                            ts, kind, record_id, record_type, source_id, client_id
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now_iso,
                            "stats/record_received",
                            record.record_id,
                            "task_aggregate",
                            record.source_id,
                            client_id,
                        ),
                    )
                accepted.append(record.record_id)

            for summary, client_id in summary_rows:
                payload_json = summary.model_dump_json()
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO tester_summaries (
                        record_id, received_at, installation_id,
                        tester_code, client_id, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        summary.record_id,
                        now_iso,
                        summary.installation_id,
                        summary.tester_code,
                        client_id,
                        payload_json,
                    ),
                )
                if cur.rowcount == 1:
                    conn.execute(
                        """
                        INSERT INTO audit_journal (
                            ts, kind, record_id, record_type, source_id, client_id
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            now_iso,
                            "stats/record_received",
                            summary.record_id,
                            TESTER_SUMMARY_RECORD_TYPE,
                            summary.installation_id,
                            client_id,
                        ),
                    )
                accepted.append(summary.record_id)

            conn.commit()
        return fresh_tasks, accepted

    def task_count(self) -> int:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM task_records").fetchone()
            return int(row[0]) if row else 0

    def load_task_records(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT source_id, class_key, arm_json, outcome, cost,
                       verification_strength, timestamp
                FROM task_records
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def load_tester_summaries(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT payload_json FROM tester_summaries").fetchall()
        return [json.loads(row["payload_json"]) for row in rows]


# ── Decayed & capped priors aggregation ──────────────────────────────


def _decayed_weight(
    timestamp_iso: str,
    verification_strength: float,
    *,
    now: datetime,
    half_life_days: float,
) -> float:
    ts = _parse_utc(timestamp_iso)
    age_days = max(0.0, (now - ts).total_seconds() / 86400.0)
    decay = 1.0 if half_life_days <= 0 else 0.5 ** (age_days / half_life_days)
    return float(verification_strength) * decay


def _capped_group_weights(
    rows: list[dict[str, Any]],
    *,
    now: datetime,
    half_life_days: float,
    max_source_weight: float,
) -> tuple[list[float], set[str]]:
    raw = [
        _decayed_weight(
            row["timestamp"],
            row["verification_strength"],
            now=now,
            half_life_days=half_life_days,
        )
        for row in rows
    ]
    sources = {str(row["source_id"]) for row in rows}
    if max_source_weight <= 0:
        return raw, sources
    totals: dict[str, float] = {}
    for row, w in zip(rows, raw, strict=True):
        sid = str(row["source_id"])
        totals[sid] = totals.get(sid, 0.0) + w
    scale = {
        sid: (max_source_weight / total if total > max_source_weight else 1.0)
        for sid, total in totals.items()
    }
    capped = [
        w * scale[str(row["source_id"])] for row, w in zip(rows, raw, strict=True)
    ]
    return capped, sources


# ── Main service ─────────────────────────────────────────────────────


class StatsMcpService:
    """Thread-safe stats & priors MCP handler with isolated auth/anonymous DBs."""

    def __init__(self, config: StatsMcpConfig, *, redis_url: str = "") -> None:
        self._config = config
        self._authed_store = _TierSqliteStore(
            config.storage_dir / "authed.sqlite", tier="authed"
        )
        self._anon_store = _TierSqliteStore(
            config.storage_dir / "anonymous.sqlite", tier="anonymous"
        )
        self._rate_limiter = SlidingWindowRateLimiter(redis_url=redis_url)
        self._cache_lock = threading.Lock()
        self._dirty = True
        self._cached_date = ""
        self._cached_seq = 0
        self._cached_version = "empty"
        self._cached_priors: list[dict[str, Any]] = []

    @property
    def config(self) -> StatsMcpConfig:
        return self._config

    @property
    def authed_db_path(self) -> Path:
        return self._authed_store.path

    @property
    def anonymous_db_path(self) -> Path:
        return self._anon_store.path

    def _compute_priors_locked(self, now: datetime) -> tuple[str, list[dict[str, Any]]]:
        authed_rows = self._authed_store.load_task_records()
        anon_rows = (
            self._anon_store.load_task_records()
            if self._config.include_anonymous
            else []
        )

        authed_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        anon_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in authed_rows:
            authed_groups[(row["class_key"], row["arm_json"])].append(row)
        for row in anon_rows:
            anon_groups[(row["class_key"], row["arm_json"])].append(row)

        all_keys = sorted(set(authed_groups) | set(anon_groups))
        priors: list[dict[str, Any]] = []
        for key in all_keys:
            class_key, arm_json = key
            a_rows = authed_groups.get(key, [])
            u_rows = anon_groups.get(key, [])

            if not a_rows and self._config.min_anon_sources > 1:
                distinct_anon = {str(r["source_id"]) for r in u_rows}
                if len(distinct_anon) < self._config.min_anon_sources:
                    continue

            total_weight = 0.0
            total_success = 0.0
            total_cost = 0.0
            if a_rows:
                a_weights, _ = _capped_group_weights(
                    a_rows,
                    now=now,
                    half_life_days=self._config.half_life_days,
                    max_source_weight=self._config.authed_max_source_weight,
                )
                for row, w in zip(a_rows, a_weights, strict=True):
                    total_weight += w
                    total_success += w * (1.0 if row["outcome"] == "success" else 0.0)
                    total_cost += w * float(row["cost"])
            if u_rows:
                u_weights, _ = _capped_group_weights(
                    u_rows,
                    now=now,
                    half_life_days=self._config.half_life_days,
                    max_source_weight=self._config.anon_max_source_weight,
                )
                for row, w in zip(u_rows, u_weights, strict=True):
                    total_weight += w
                    total_success += w * (1.0 if row["outcome"] == "success" else 0.0)
                    total_cost += w * float(row["cost"])

            if total_weight <= 0.0:
                continue

            arm_obj = json.loads(arm_json)
            priors.append(
                {
                    "class_key": class_key,
                    "arm": arm_obj,
                    "success_rate": min(1.0, max(0.0, total_success / total_weight)),
                    "cost": max(0.0, total_cost / total_weight),
                    "observation_weight": total_weight,
                }
            )

        if not priors:
            return "empty", []

        date_str = now.astimezone(UTC).strftime("%Y-%m-%d")
        if date_str == self._cached_date:
            seq = self._cached_seq + 1
        else:
            self._cached_date = date_str
            seq = 1
        self._cached_seq = seq
        version = f"{date_str}.{seq}"
        if not _VERSION_RE.match(version):
            version = f"v{seq}"
        return version, priors

    def _get_priors(
        self, *, now: datetime | None = None
    ) -> tuple[str, list[dict[str, Any]]]:
        resolved_now = now or datetime.now(UTC)
        with self._cache_lock:
            if not self._dirty:
                return self._cached_version, self._cached_priors
            version, priors = self._compute_priors_locked(resolved_now)
            self._cached_version = version
            self._cached_priors = priors
            self._dirty = False
            return version, priors

    def stats_summary(self) -> dict[str, Any]:
        """Lightweight non-sensitive counts for ``GET /health``."""
        version, priors = self._get_priors()
        return {
            "authed_task_records": self._authed_store.task_count(),
            "anonymous_task_records": self._anon_store.task_count(),
            "priors_version": version,
            "priors_pairs": len(priors),
            "include_anonymous": self._config.include_anonymous,
        }

    def stats_push(
        self,
        payload: Mapping[str, Any],
        *,
        tier: Literal["authed", "anonymous"],
        client_id: str,
        client_ip: str,
    ) -> tuple[int, dict[str, Any]]:
        if payload.get("protocol_version") != PROTOCOL_VERSION:
            return 200, {"error": "unsupported protocol_version"}
        records = payload.get("records")
        if not isinstance(records, list):
            return 200, {"error": "records must be a list"}

        max_records = (
            self._config.max_records_authed
            if tier == "authed"
            else self._config.max_records_anonymous
        )
        if len(records) > max_records:
            return 413, {"error": f"too many records (max {max_records})"}

        if tier == "authed":
            if not self._rate_limiter.allow(
                f"push:authed:{client_id}",
                limit=self._config.push_authed_per_day,
                window_seconds=_DAY_SECONDS,
            ):
                return 429, {"error": "rate_limit_exceeded"}
        else:
            if not self._rate_limiter.allow(
                f"push:anon:ip:{client_ip}",
                limit=self._config.push_anon_per_day,
                window_seconds=_DAY_SECONDS,
            ):
                return 429, {"error": "rate_limit_exceeded"}
            envelope_source = payload.get("source_id")
            source_ids: set[str] = set()
            if isinstance(envelope_source, str) and _TOKEN_RE.match(envelope_source):
                source_ids.add(envelope_source)
            for raw in records:
                if isinstance(raw, Mapping):
                    sid = raw.get("source_id")
                    if isinstance(sid, str) and _TOKEN_RE.match(sid):
                        source_ids.add(sid)
            for sid in sorted(source_ids):
                if not self._rate_limiter.allow(
                    f"push:anon:src:{sid}",
                    limit=self._config.push_anon_per_day,
                    window_seconds=_DAY_SECONDS,
                ):
                    return 429, {"error": "rate_limit_exceeded"}

        task_rows: list[tuple[StatsAggregate, str]] = []
        summary_rows: list[tuple[TesterSummary, str]] = []
        for raw in records:
            if not isinstance(raw, Mapping):
                continue
            if "record_type" in raw:
                if raw.get("record_type") != TESTER_SUMMARY_RECORD_TYPE:
                    continue
                try:
                    summary = TesterSummary.model_validate(raw)
                except ValidationError:
                    continue
                summary_rows.append((summary, client_id))
            else:
                try:
                    record = StatsAggregate.model_validate(raw)
                except ValidationError:
                    continue
                task_rows.append((record, client_id))

        store = self._authed_store if tier == "authed" else self._anon_store
        now_iso = _iso_utc(datetime.now(UTC))
        fresh_tasks, accepted = store.insert_batch(
            task_rows=task_rows,
            summary_rows=summary_rows,
            now_iso=now_iso,
        )
        if fresh_tasks > 0 and (tier == "authed" or self._config.include_anonymous):
            with self._cache_lock:
                self._dirty = True
        return 200, {"accepted_record_ids": accepted}

    def priors_pull(
        self,
        payload: Mapping[str, Any],
        *,
        client_ip: str,
    ) -> tuple[int, dict[str, Any]]:
        if payload.get("protocol_version") != PROTOCOL_VERSION:
            return 200, {"error": "unsupported protocol_version"}
        if not self._rate_limiter.allow(
            f"pull:ip:{client_ip}",
            limit=self._config.pull_per_hour,
            window_seconds=_HOUR_SECONDS,
        ):
            return 429, {"error": "rate_limit_exceeded"}

        version, priors = self._get_priors()
        # Closed schema per docs/DELIVERY.md §4.2: NO extra keys allowed.
        # Returning the same version signals nothing_to_do to the client.
        return 200, {
            "protocol_version": PROTOCOL_VERSION,
            "version": version,
            "priors": priors,
        }

    def tester_funnel_status(
        self,
        payload: Mapping[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if (
            "protocol_version" in payload
            and payload.get("protocol_version") != PROTOCOL_VERSION
        ):
            return 200, {"error": "unsupported protocol_version"}
        tier_filter = str(payload.get("tier") or "all").strip().lower()
        if tier_filter not in {"all", "authed", "anonymous"}:
            return 200, {"error": "tier must be one of: all, authed, anonymous"}
        filter_install = payload.get("installation_id")
        filter_code = payload.get("tester_code")

        stores: list[tuple[Literal["authed", "anonymous"], _TierSqliteStore]] = []
        if tier_filter in {"all", "authed"}:
            stores.append(("authed", self._authed_store))
        if tier_filter in {"all", "anonymous"}:
            stores.append(("anonymous", self._anon_store))

        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for auth_tier, store in stores:
            for row in store.load_tester_summaries():
                key = (auth_tier, row["installation_id"], row["tester_code"])
                if filter_install is not None and key[1] != filter_install:
                    continue
                if filter_code is not None and key[2] != filter_code:
                    continue
                groups[key].append(row)

        testers: list[dict[str, Any]] = []
        for (auth_tier, installation_id, tester_code), group in sorted(groups.items()):
            merged_steps: dict[str, datetime] = {}
            activity_times: list[datetime] = []
            stall_counts: dict[str, int] = {}
            for row in group:
                activity_times.append(_parse_utc(row["timestamp"]))
                for step, step_ts_raw in row.get("first_run_steps", {}).items():
                    step_ts = _parse_utc(step_ts_raw)
                    activity_times.append(step_ts)
                    if step not in merged_steps or step_ts < merged_steps[step]:
                        merged_steps[step] = step_ts
                for kind, count in row.get("stall_counts", {}).items():
                    stall_counts[kind] = max(stall_counts.get(kind, 0), int(count))
            testers.append(
                {
                    "auth_tier": auth_tier,
                    "installation_id": installation_id,
                    "tester_code": tester_code,
                    "last_first_run_step": _last_first_run_step(merged_steps),
                    "last_activity_at": _iso_utc(max(activity_times)),
                    "stall_counts": dict(sorted(stall_counts.items())),
                    "summary_count": len(group),
                }
            )

        return 200, {
            "protocol_version": PROTOCOL_VERSION,
            "testers": testers,
        }


def _jsonrpc_error(
    rpc_id: Any, code: int, message: str, *, status: int
) -> web.Response:
    return web.json_response(
        {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": code, "message": message},
        },
        status=status,
    )


def _jsonrpc_tool_result(rpc_id: Any, result: dict[str, Any]) -> web.Response:
    is_error = "error" in result
    return web.json_response(
        {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "structuredContent": result,
                "content": [{"type": "text", "text": json.dumps(result)}],
                "isError": is_error,
            },
        },
        status=200,
    )


def dispatch_stats_mcp(
    service: StatsMcpService,
    *,
    raw_body: bytes,
    auth_header: str | None,
    client_ip: str,
) -> web.Response:
    """Synchronous dispatcher executed in a worker thread by aiohttp."""
    if len(raw_body) > service.config.max_request_bytes:
        return _jsonrpc_error(None, -32600, "payload too large", status=413)

    try:
        message = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _jsonrpc_error(None, -32700, "invalid JSON", status=400)

    if not isinstance(message, Mapping):
        return _jsonrpc_error(None, -32600, "invalid request", status=400)

    rpc_id = message.get("id")
    if message.get("method") != "tools/call":
        return _jsonrpc_error(rpc_id, -32601, "method not found", status=400)

    params = message.get("params")
    if not isinstance(params, Mapping):
        return _jsonrpc_error(rpc_id, -32602, "invalid params", status=400)

    tool_name = params.get("name")
    arguments = params.get("arguments")
    if not isinstance(arguments, Mapping):
        arguments = {}

    header_present, bearer = _extract_bearer(auth_header)

    if tool_name == "stats_push":
        if header_present:
            if not bearer or not _matches_any_token(
                bearer, service.config.client_tokens
            ):
                return _jsonrpc_error(rpc_id, -32001, "unauthorized", status=401)
            tier: Literal["authed", "anonymous"] = "authed"
            client_id = _hash_token(bearer)
        else:
            tier = "anonymous"
            client_id = "anonymous"
        status, result = service.stats_push(
            arguments,
            tier=tier,
            client_id=client_id,
            client_ip=client_ip,
        )
        if status != 200:
            return _jsonrpc_error(
                rpc_id, -32000, result.get("error", "rejected"), status=status
            )
        return _jsonrpc_tool_result(rpc_id, result)

    if tool_name == "priors_pull":
        status, result = service.priors_pull(arguments, client_ip=client_ip)
        if status != 200:
            return _jsonrpc_error(
                rpc_id, -32000, result.get("error", "rejected"), status=status
            )
        return _jsonrpc_tool_result(rpc_id, result)

    if tool_name == "tester_funnel_status":
        if not bearer or not _matches_admin_token(bearer, service.config.admin_token):
            return _jsonrpc_error(rpc_id, -32003, "forbidden", status=403)
        status, result = service.tester_funnel_status(arguments)
        if status != 200:
            return _jsonrpc_error(
                rpc_id, -32000, result.get("error", "rejected"), status=status
            )
        return _jsonrpc_tool_result(rpc_id, result)

    return _jsonrpc_error(rpc_id, -32601, f"unknown tool: {tool_name}", status=404)
