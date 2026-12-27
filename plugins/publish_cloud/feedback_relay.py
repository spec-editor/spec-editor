"""Hosted store-and-forward Feedback Relay for Cycle/Pro product widgets.

Runs on ``publish.spec-editor.com`` alongside snapshot publishing and stats MCP.
Provides:
- Per-project inbox provisioning (``POST /api/v1/feedback/inboxes``) returning a
  public write-only ``widget_key`` and a private owner ``pull_token`` (stored as
  SHA-256 hash server-side; the raw token is returned only once at creation).
- Public widget routes authenticated by ``widget_key`` with per-IP and per-inbox
  rate limits and CORS support (allowing both logged-in users and anonymous
  visitors while always recording ``submitted_by``):
  - ``POST /api/v1/feedback/submit`` (and ``POST /api/v1/feedback/hooks/breakpoint``)
  - ``GET  /api/v1/feedback/requests`` (and ``GET /api/v1/feedback/hooks/breakpoint/requests``)
  - ``POST /api/v1/feedback/vote`` (and ``POST /api/v1/feedback/hooks/breakpoint/requests/{id}/vote``)
  - ``POST /api/v1/feedback/boost`` (and ``POST /api/v1/feedback/hooks/breakpoint/boost/submit``)
  - SDK-compatible status, boost config, boost estimate, and boost account routes
- Private owner-sync routes authenticated by ``Bearer <pull_token>``:
  - ``GET  /api/v1/feedback/pull``
  - ``POST /api/v1/feedback/ack``
  - ``POST /api/v1/feedback/requests/sync``
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timezone
from pathlib import Path
from typing import Any

from aiohttp import web

DEFAULT_MAX_SCREENSHOT_BYTES = 2 * 1024 * 1024  # 2 MiB base64/data-url cap
DEFAULT_MAX_NOTE_CHARS = 8000
DEFAULT_PUBLIC_RPM_PER_IP = 60
DEFAULT_PUBLIC_RPM_PER_INBOX = 240
DEFAULT_CREATE_INBOX_RPH_PER_IP = 30
DEFAULT_PULL_LIMIT = 100
MAX_PULL_LIMIT = 500


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _sha256_hex(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _normalize_slug(raw: str) -> str:
    cleaned = "".join(
        ch if (ch.isalnum() or ch in ("-", "_", ".")) else "-"
        for ch in str(raw or "").strip().lower()
    ).strip("-_.")
    return (cleaned or "project")[:80]


def _normalize_origins(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    origins: list[str] = []
    for item in raw:
        val = str(item or "").strip().rstrip("/")
        if val and val not in origins:
            origins.append(val)
    return origins[:32]


def _extract_submitted_by(data: dict[str, Any]) -> str:
    for key in ("submitted_by", "user_id", "reporter"):
        val = str(data.get(key) or "").strip()
        if val:
            return val[:160]
    sess = str(data.get("session_id") or "").strip()
    if sess:
        return f"visitor:{sess[:64]}"
    return "anonymous"


def _extract_bearer(request: web.Request) -> str:
    auth = (request.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _extract_widget_key(
    request: web.Request, body: dict[str, Any] | None = None
) -> str:
    header_key = (request.headers.get("X-Widget-Key") or "").strip()
    if header_key:
        return header_key
    bearer = _extract_bearer(request)
    if bearer:
        return bearer
    qkey = (request.query.get("widget_key") or "").strip()
    if qkey:
        return qkey
    if isinstance(body, dict):
        bkey = str(body.get("widget_key") or "").strip()
        if bkey:
            return bkey
    return ""


class _SlidingWindowLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, limit: int, window_s: float) -> bool:
        if limit <= 0:
            return True
        now = time.monotonic()
        cutoff = now - window_s
        with self._lock:
            q = self._buckets.get(key)
            if q is None:
                q = deque()
                self._buckets[key] = q
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            return True


@dataclass(frozen=True)
class FeedbackRelayConfig:
    db_path: Path
    base_url: str = "https://publish.spec-editor.com"
    max_screenshot_bytes: int = DEFAULT_MAX_SCREENSHOT_BYTES
    public_rpm_per_ip: int = DEFAULT_PUBLIC_RPM_PER_IP
    public_rpm_per_inbox: int = DEFAULT_PUBLIC_RPM_PER_INBOX
    create_inbox_rph_per_ip: int = DEFAULT_CREATE_INBOX_RPH_PER_IP

    @classmethod
    def from_env(
        cls,
        *,
        storage_dir: str | Path | None = None,
        fallback_dir: str | Path | None = None,
        base_url: str = "https://publish.spec-editor.com",
    ) -> FeedbackRelayConfig:
        raw_dir = (
            str(storage_dir).strip()
            if storage_dir is not None
            else os.environ.get("SPEC_EDITOR_FEEDBACK_STORAGE_DIR", "").strip()
        )
        if raw_dir:
            root = Path(raw_dir)
        elif fallback_dir is not None:
            root = Path(fallback_dir) / "feedback"
        else:
            root = Path("/tmp/spec-editor-feedback-relay")
        root.mkdir(parents=True, exist_ok=True)
        return cls(
            db_path=root / "feedback.sqlite",
            base_url=base_url.rstrip("/"),
        )


class FeedbackRelayService:
    """SQLite WAL-backed store-and-forward feedback relay."""

    def __init__(self, config: FeedbackRelayConfig) -> None:
        self.config = config
        self._lock = threading.Lock()
        self._limiter = _SlidingWindowLimiter()
        self.config.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.config.db_path), timeout=15.0)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA foreign_keys=ON")
        return con

    def _init_db(self) -> None:
        with self._lock, self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS inboxes (
                    inbox_id TEXT PRIMARY KEY,
                    project_slug TEXT NOT NULL,
                    widget_key TEXT UNIQUE NOT NULL,
                    pull_token_hash TEXT NOT NULL,
                    allowed_origins_json TEXT NOT NULL DEFAULT '[]',
                    vote_enabled INTEGER NOT NULL DEFAULT 1,
                    boost_enabled INTEGER NOT NULL DEFAULT 1,
                    boost_config_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_inboxes_widget_key ON inboxes(widget_key);
                CREATE INDEX IF NOT EXISTS idx_inboxes_pull_hash ON inboxes(pull_token_hash);

                CREATE TABLE IF NOT EXISTS items (
                    item_id TEXT PRIMARY KEY,
                    inbox_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    submitted_by TEXT NOT NULL DEFAULT 'anonymous',
                    title TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    page_url TEXT NOT NULL DEFAULT '',
                    element_selector TEXT NOT NULL DEFAULT '',
                    request_id TEXT NOT NULL DEFAULT '',
                    amount_usd REAL DEFAULT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    acked_at TEXT DEFAULT NULL,
                    FOREIGN KEY (inbox_id) REFERENCES inboxes(inbox_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_items_inbox_unacked
                    ON items(inbox_id, acked_at, created_at);

                CREATE TABLE IF NOT EXISTS public_requests (
                    inbox_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'asked',
                    likes INTEGER NOT NULL DEFAULT 0,
                    boost_total_usd REAL NOT NULL DEFAULT 0.0,
                    app TEXT NOT NULL DEFAULT '',
                    elapsed_seconds REAL DEFAULT NULL,
                    pipeline_cost_usd REAL DEFAULT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (inbox_id, request_id),
                    FOREIGN KEY (inbox_id) REFERENCES inboxes(inbox_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS votes (
                    inbox_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    submitted_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (inbox_id, request_id, submitted_by),
                    FOREIGN KEY (inbox_id) REFERENCES inboxes(inbox_id) ON DELETE CASCADE
                );
                """
            )

    def summary(self) -> dict[str, Any]:
        with self._lock, self._connect() as con:
            inboxes = int(con.execute("SELECT COUNT(*) FROM inboxes").fetchone()[0])
            pending = int(
                con.execute(
                    "SELECT COUNT(*) FROM items WHERE acked_at IS NULL"
                ).fetchone()[0]
            )
            total_items = int(con.execute("SELECT COUNT(*) FROM items").fetchone()[0])
        return {
            "inboxes": inboxes,
            "pending_items": pending,
            "total_items": total_items,
        }

    # --- Inbox provisioning & lookup ---

    def create_inbox(
        self,
        *,
        project_slug: str,
        allowed_origins: list[str] | None = None,
        vote_enabled: bool = True,
        boost_enabled: bool = True,
        boost_config: dict[str, Any] | None = None,
        client_ip: str = "127.0.0.1",
    ) -> tuple[int, dict[str, Any]]:
        if not self._limiter.allow(
            f"create:{client_ip}", self.config.create_inbox_rph_per_ip, 3600.0
        ):
            return 429, {"ok": False, "error": "rate_limited"}

        slug = _normalize_slug(project_slug)
        inbox_id = f"fbi_{uuid.uuid4().hex[:16]}"
        widget_key = f"sew_{secrets.token_urlsafe(24)}"
        pull_token = f"sep_{secrets.token_urlsafe(32)}"
        origins = _normalize_origins(allowed_origins or [])
        bcfg = dict(boost_config or {})
        now = _utc_now_iso()

        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO inboxes (
                    inbox_id, project_slug, widget_key, pull_token_hash,
                    allowed_origins_json, vote_enabled, boost_enabled,
                    boost_config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inbox_id,
                    slug,
                    widget_key,
                    _sha256_hex(pull_token),
                    json.dumps(origins),
                    1 if vote_enabled else 0,
                    1 if boost_enabled else 0,
                    json.dumps(bcfg),
                    now,
                    now,
                ),
            )

        base = self.config.base_url.rstrip("/")
        return 201, {
            "ok": True,
            "inbox_id": inbox_id,
            "project_slug": slug,
            "widget_key": widget_key,
            "pull_token": pull_token,
            "allowed_origins": origins,
            "vote_enabled": bool(vote_enabled),
            "boost_enabled": bool(boost_enabled),
            "endpoint": f"{base}/api/v1/feedback",
            "sdk_url": f"{base}/sdk/spec-editor-sdk.js",
            "created_at": now,
        }

    def lookup_by_widget_key(self, widget_key: str) -> dict[str, Any] | None:
        if not widget_key:
            return None
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT * FROM inboxes WHERE widget_key = ?", (widget_key,)
            ).fetchone()
            return dict(row) if row is not None else None

    def lookup_by_pull_token(self, pull_token: str) -> dict[str, Any] | None:
        if not pull_token:
            return None
        token_hash = _sha256_hex(pull_token)
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT * FROM inboxes WHERE pull_token_hash = ?", (token_hash,)
            ).fetchone()
            return dict(row) if row is not None else None

    def _check_origin(self, inbox: dict[str, Any], origin: str) -> bool:
        try:
            allowed = json.loads(inbox.get("allowed_origins_json") or "[]")
        except ValueError:
            allowed = []
        if not allowed or not origin:
            return True
        norm = origin.strip().rstrip("/")
        return norm in allowed or "*" in allowed

    def _check_public_rate(self, inbox_id: str, client_ip: str) -> bool:
        if not self._limiter.allow(
            f"pub_ip:{client_ip}", self.config.public_rpm_per_ip, 60.0
        ):
            return False
        if not self._limiter.allow(
            f"pub_inbox:{inbox_id}", self.config.public_rpm_per_inbox, 60.0
        ):
            return False
        return True

    # --- Public widget operations ---

    def submit_feedback(
        self,
        inbox: dict[str, Any],
        body: dict[str, Any],
        *,
        client_ip: str = "127.0.0.1",
        origin: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self._check_origin(inbox, origin):
            return 403, {"ok": False, "error": "origin_not_allowed"}
        if not self._check_public_rate(inbox["inbox_id"], client_ip):
            return 429, {"ok": False, "error": "rate_limited"}

        screenshot = body.get("screenshot")
        if (
            isinstance(screenshot, str)
            and len(screenshot.encode("utf-8")) > self.config.max_screenshot_bytes
        ):
            return 413, {"ok": False, "error": "screenshot_too_large"}

        note = str(body.get("note") or body.get("description") or "").strip()
        if len(note) > DEFAULT_MAX_NOTE_CHARS:
            note = note[:DEFAULT_MAX_NOTE_CHARS]

        screen = body.get("screen") if isinstance(body.get("screen"), dict) else {}
        element = body.get("element") if isinstance(body.get("element"), dict) else {}
        page_url = str(
            body.get("page_url") or screen.get("route") or body.get("url") or ""
        ).strip()[:1024]
        element_selector = str(
            body.get("element_selector") or element.get("path") or ""
        ).strip()[:1024]
        title = str(body.get("title") or "").strip()
        if not title:
            title = (note.splitlines()[0] if note else "") or str(
                element.get("text")
                or screen.get("title")
                or page_url
                or "User feedback"
            )
        title = title[:160]

        if not note and not title and not element_selector and not screenshot:
            return 400, {"ok": False, "error": "empty_feedback"}

        submitted_by = _extract_submitted_by(body)
        item_id = f"fb_{uuid.uuid4().hex[:16]}"
        now = _utc_now_iso()

        stored_payload = dict(body)
        stored_payload["submitted_by"] = submitted_by
        stored_payload["item_id"] = item_id
        stored_payload["kind"] = "feedback"
        stored_payload.setdefault("app", inbox["project_slug"])
        stored_payload.setdefault("captured_at", now)

        with self._lock, self._connect() as con:
            con.execute(
                """
                INSERT INTO items (
                    item_id, inbox_id, kind, submitted_by, title, note,
                    page_url, element_selector, request_id, amount_usd,
                    payload_json, created_at
                ) VALUES (?, ?, 'feedback', ?, ?, ?, ?, ?, '', NULL, ?, ?)
                """,
                (
                    item_id,
                    inbox["inbox_id"],
                    submitted_by,
                    title,
                    note,
                    page_url,
                    element_selector,
                    json.dumps(stored_payload, ensure_ascii=False),
                    now,
                ),
            )
            # Also surface freshly submitted feedback in public_requests so visitors
            # immediately see their request while owner is offline.
            con.execute(
                """
                INSERT OR IGNORE INTO public_requests (
                    inbox_id, request_id, title, state, likes, boost_total_usd,
                    app, updated_at
                ) VALUES (?, ?, ?, 'asked', 1, 0.0, ?, ?)
                """,
                (
                    inbox["inbox_id"],
                    item_id,
                    title,
                    str(stored_payload.get("app") or inbox["project_slug"]),
                    now,
                ),
            )

        return 201, {
            "ok": True,
            "id": item_id,
            "item_id": item_id,
            "submitted_by": submitted_by,
            "occurrences": 1,
            "deep_links": {},
            "status_url": f"{self.config.base_url}/api/v1/feedback/hooks/breakpoint/{item_id}/status",
        }

    def get_item_status(
        self, inbox: dict[str, Any], item_id: str
    ) -> tuple[int, dict[str, Any]]:
        with self._lock, self._connect() as con:
            row = con.execute(
                "SELECT item_id, acked_at FROM items WHERE inbox_id = ? AND item_id = ?",
                (inbox["inbox_id"], item_id),
            ).fetchone()
        if row is None:
            return 404, {"ok": False, "error": "not_found"}
        synced = row["acked_at"] is not None
        return 200, {
            "id": row["item_id"],
            "dialogue_status": "synced" if synced else "queued",
            "occurrences": 1,
            "closed": False,
            "deep_links": {},
        }

    def list_public_requests(
        self,
        inbox: dict[str, Any],
        *,
        app: str = "",
        origin: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self._check_origin(inbox, origin):
            return 403, {"ok": False, "error": "origin_not_allowed"}
        with self._lock, self._connect() as con:
            if app.strip():
                rows = con.execute(
                    """
                    SELECT * FROM public_requests
                    WHERE inbox_id = ? AND (app = '' OR app = ?)
                    ORDER BY likes DESC, boost_total_usd DESC, updated_at DESC
                    """,
                    (inbox["inbox_id"], app.strip()),
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT * FROM public_requests
                    WHERE inbox_id = ?
                    ORDER BY likes DESC, boost_total_usd DESC, updated_at DESC
                    """,
                    (inbox["inbox_id"],),
                ).fetchall()
        items = [
            {
                "id": r["request_id"],
                "title": r["title"],
                "state": r["state"],
                "likes": int(r["likes"]),
                "boost_total_usd": float(r["boost_total_usd"]),
                "app": r["app"] or inbox["project_slug"],
                "elapsed_seconds": r["elapsed_seconds"],
                "pipeline_cost_usd": r["pipeline_cost_usd"],
            }
            for r in rows
        ]
        return 200, {
            "ok": True,
            "requests": items,
            "vote_enabled": bool(inbox["vote_enabled"]),
        }

    def record_vote(
        self,
        inbox: dict[str, Any],
        request_id: str,
        body: dict[str, Any],
        *,
        client_ip: str = "127.0.0.1",
        origin: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self._check_origin(inbox, origin):
            return 403, {"ok": False, "error": "origin_not_allowed"}
        if not self._check_public_rate(inbox["inbox_id"], client_ip):
            return 429, {"ok": False, "error": "rate_limited"}
        if not inbox["vote_enabled"]:
            return 403, {"ok": False, "error": "voting_disabled"}
        req_id = str(request_id or body.get("request_id") or "").strip()
        if not req_id:
            return 400, {"ok": False, "error": "missing_request_id"}

        submitted_by = _extract_submitted_by(body)
        now = _utc_now_iso()

        with self._lock, self._connect() as con:
            req_row = con.execute(
                "SELECT likes, title FROM public_requests WHERE inbox_id = ? AND request_id = ?",
                (inbox["inbox_id"], req_id),
            ).fetchone()
            if req_row is None:
                return 404, {"ok": False, "error": "request_not_found"}

            existing = con.execute(
                "SELECT 1 FROM votes WHERE inbox_id = ? AND request_id = ? AND submitted_by = ?",
                (inbox["inbox_id"], req_id, submitted_by),
            ).fetchone()
            if existing is not None:
                return 200, {
                    "ok": True,
                    "id": req_id,
                    "likes": int(req_row["likes"]),
                    "voted": False,
                    "already_voted": True,
                    "submitted_by": submitted_by,
                }

            new_likes = int(req_row["likes"]) + 1
            con.execute(
                "INSERT INTO votes (inbox_id, request_id, submitted_by, created_at) VALUES (?, ?, ?, ?)",
                (inbox["inbox_id"], req_id, submitted_by, now),
            )
            con.execute(
                "UPDATE public_requests SET likes = ?, updated_at = ? WHERE inbox_id = ? AND request_id = ?",
                (new_likes, now, inbox["inbox_id"], req_id),
            )
            item_id = f"fbv_{uuid.uuid4().hex[:14]}"
            vote_payload = {
                "item_id": item_id,
                "kind": "vote",
                "request_id": req_id,
                "request_title": req_row["title"],
                "submitted_by": submitted_by,
                "likes": new_likes,
                "created_at": now,
            }
            con.execute(
                """
                INSERT INTO items (
                    item_id, inbox_id, kind, submitted_by, title, note,
                    page_url, element_selector, request_id, amount_usd,
                    payload_json, created_at
                ) VALUES (?, ?, 'vote', ?, ?, ?, '', '', ?, NULL, ?, ?)
                """,
                (
                    item_id,
                    inbox["inbox_id"],
                    submitted_by,
                    f"Vote for {req_row['title']}"[:160],
                    f"{submitted_by} upvoted request {req_id} ({req_row['title']})",
                    req_id,
                    json.dumps(vote_payload, ensure_ascii=False),
                    now,
                ),
            )

        return 200, {
            "ok": True,
            "id": req_id,
            "likes": new_likes,
            "voted": True,
            "already_voted": False,
            "submitted_by": submitted_by,
        }

    def get_boost_config(self, inbox: dict[str, Any]) -> dict[str, Any]:
        try:
            raw = json.loads(inbox.get("boost_config_json") or "{}")
            if not isinstance(raw, dict):
                raw = {}
        except ValueError:
            raw = {}
        return {
            "enabled": bool(inbox["boost_enabled"]),
            "mode": raw.get("mode", "estimate"),
            "currency": raw.get("currency", "USD"),
            "min_amount": float(raw.get("min_amount", 5)),
            "max_amount": float(raw.get("max_amount", 500)),
            "step_amount": float(raw.get("step_amount", 5)),
            "default_amount": float(raw.get("default_amount", 25)),
            "payment_channel": raw.get("payment_channel")
            or {"provider": "owner_direct", "label": "Direct owner boost"},
        }

    def get_boost_estimate(
        self,
        inbox: dict[str, Any],
        *,
        request_id: str,
        amount_usd: float,
        mode: str = "estimate",
    ) -> tuple[int, dict[str, Any]]:
        cfg = self.get_boost_config(inbox)
        resolved_mode = "committed_date" if mode == "committed_date" else "estimate"
        # Simple deterministic offline estimate (faster with larger boost).
        est_seconds = max(3600, int(72 * 3600 / max(1.0, (amount_usd / 10.0) ** 0.5)))
        return 200, {
            "request_id": request_id,
            "amount": amount_usd,
            "currency": cfg["currency"],
            "mode": resolved_mode,
            "estimated_seconds": est_seconds,
            "committed_date": None,
            "date_confirmed": False,
            "requires_owner_confirmation": resolved_mode == "committed_date",
            "payment_kind": "payment"
            if resolved_mode == "committed_date"
            else "donation",
        }

    def record_boost(
        self,
        inbox: dict[str, Any],
        body: dict[str, Any],
        *,
        client_ip: str = "127.0.0.1",
        origin: str = "",
    ) -> tuple[int, dict[str, Any]]:
        if not self._check_origin(inbox, origin):
            return 403, {"ok": False, "error": "origin_not_allowed"}
        if not self._check_public_rate(inbox["inbox_id"], client_ip):
            return 429, {"ok": False, "error": "rate_limited"}
        if not inbox["boost_enabled"]:
            return 403, {"ok": False, "error": "boost_disabled"}

        req_id = str(body.get("request_id") or "").strip()
        if not req_id:
            return 400, {"ok": False, "error": "missing_request_id"}
        try:
            amount = float(body.get("amount_usd") or body.get("amount") or 0)
        except (TypeError, ValueError):
            amount = 0.0
        if amount <= 0:
            return 400, {"ok": False, "error": "invalid_amount"}

        submitted_by = _extract_submitted_by(body)
        currency = str(body.get("currency") or "USD").strip()[:12]
        mode = "committed_date" if body.get("mode") == "committed_date" else "estimate"
        committed_date = body.get("committed_date")
        now = _utc_now_iso()
        boost_id = f"fbb_{uuid.uuid4().hex[:14]}"

        with self._lock, self._connect() as con:
            req_row = con.execute(
                "SELECT boost_total_usd, title FROM public_requests WHERE inbox_id = ? AND request_id = ?",
                (inbox["inbox_id"], req_id),
            ).fetchone()
            req_title = req_row["title"] if req_row is not None else req_id
            if req_row is not None:
                con.execute(
                    "UPDATE public_requests SET boost_total_usd = boost_total_usd + ?, updated_at = ? "
                    "WHERE inbox_id = ? AND request_id = ?",
                    (amount, now, inbox["inbox_id"], req_id),
                )
            boost_payload = {
                **dict(body),
                "item_id": boost_id,
                "boost_id": boost_id,
                "kind": "boost",
                "request_id": req_id,
                "request_title": req_title,
                "submitted_by": submitted_by,
                "amount_usd": amount,
                "currency": currency,
                "mode": mode,
                "committed_date": committed_date,
                "created_at": now,
            }
            con.execute(
                """
                INSERT INTO items (
                    item_id, inbox_id, kind, submitted_by, title, note,
                    page_url, element_selector, request_id, amount_usd,
                    payload_json, created_at
                ) VALUES (?, ?, 'boost', ?, ?, ?, '', '', ?, ?, ?, ?)
                """,
                (
                    boost_id,
                    inbox["inbox_id"],
                    submitted_by,
                    f"Boost ${amount:g} for {req_title}"[:160],
                    f"{submitted_by} boosted request {req_id} ({req_title}) by {amount:g} {currency}",
                    req_id,
                    amount,
                    json.dumps(boost_payload, ensure_ascii=False),
                    now,
                ),
            )

        return 201, {
            "ok": True,
            "boost_id": boost_id,
            "request_id": req_id,
            "amount": amount,
            "amount_usd": amount,
            "currency": currency,
            "mode": mode,
            "committed_date": committed_date,
            "submitted_by": submitted_by,
        }

    def get_boost_account(self, inbox: dict[str, Any], user_id: str) -> dict[str, Any]:
        uid = str(user_id or "").strip()
        with self._lock, self._connect() as con:
            rows = con.execute(
                """
                SELECT item_id, request_id, amount_usd, title, created_at
                FROM items
                WHERE inbox_id = ? AND kind = 'boost' AND submitted_by = ?
                ORDER BY created_at ASC
                """,
                (inbox["inbox_id"], uid),
            ).fetchall()
        entries = [
            {
                "id": r["item_id"],
                "kind": "boost",
                "amount": float(r["amount_usd"] or 0.0),
                "currency": "USD",
                "request_id": r["request_id"],
                "request_title": r["title"],
                "created_at": r["created_at"],
                "status": "queued",
            }
            for r in rows
        ]
        total_boosted = sum(e["amount"] for e in entries)
        return {
            "user_id": uid,
            "currency": "USD",
            "available_balance": 0.0,
            "total_boosted": total_boosted,
            "total_returned": 0.0,
            "entries": entries,
        }

    # --- Private owner-sync operations ---

    def pull_items(
        self, inbox: dict[str, Any], *, limit: int = DEFAULT_PULL_LIMIT
    ) -> dict[str, Any]:
        capped = max(1, min(int(limit or DEFAULT_PULL_LIMIT), MAX_PULL_LIMIT))
        with self._lock, self._connect() as con:
            rows = con.execute(
                """
                SELECT item_id, kind, submitted_by, title, note, page_url,
                       element_selector, request_id, amount_usd, payload_json, created_at
                FROM items
                WHERE inbox_id = ? AND acked_at IS NULL
                ORDER BY created_at ASC, item_id ASC
                LIMIT ?
                """,
                (inbox["inbox_id"], capped),
            ).fetchall()
            total_unacked = int(
                con.execute(
                    "SELECT COUNT(*) FROM items WHERE inbox_id = ? AND acked_at IS NULL",
                    (inbox["inbox_id"],),
                ).fetchone()[0]
            )
        items = []
        for r in rows:
            try:
                payload = json.loads(r["payload_json"])
            except ValueError:
                payload = {}
            items.append(
                {
                    "item_id": r["item_id"],
                    "inbox_id": inbox["inbox_id"],
                    "kind": r["kind"],
                    "submitted_by": r["submitted_by"],
                    "title": r["title"],
                    "note": r["note"],
                    "page_url": r["page_url"],
                    "element_selector": r["element_selector"],
                    "request_id": r["request_id"],
                    "amount_usd": r["amount_usd"],
                    "payload": payload,
                    "created_at": r["created_at"],
                }
            )
        return {
            "ok": True,
            "inbox_id": inbox["inbox_id"],
            "project_slug": inbox["project_slug"],
            "items": items,
            "remaining": max(0, total_unacked - len(items)),
            "total_pending": total_unacked,
        }

    def ack_items(self, inbox: dict[str, Any], item_ids: list[str]) -> dict[str, Any]:
        cleaned = [str(i).strip() for i in item_ids if str(i).strip()]
        now = _utc_now_iso()
        acked = 0
        with self._lock, self._connect() as con:
            for iid in cleaned:
                cur = con.execute(
                    "UPDATE items SET acked_at = ? WHERE inbox_id = ? AND item_id = ? AND acked_at IS NULL",
                    (now, inbox["inbox_id"], iid),
                )
                acked += int(cur.rowcount or 0)
            remaining = int(
                con.execute(
                    "SELECT COUNT(*) FROM items WHERE inbox_id = ? AND acked_at IS NULL",
                    (inbox["inbox_id"],),
                ).fetchone()[0]
            )
        return {
            "ok": True,
            "inbox_id": inbox["inbox_id"],
            "acked": acked,
            "remaining": remaining,
        }

    def sync_public_requests(
        self,
        inbox: dict[str, Any],
        *,
        requests_list: list[dict[str, Any]],
        vote_enabled: bool | None = None,
        boost_enabled: bool | None = None,
        boost_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = _utc_now_iso()
        synced = 0
        with self._lock, self._connect() as con:
            if (
                vote_enabled is not None
                or boost_enabled is not None
                or boost_config is not None
            ):
                ve = (
                    int(bool(vote_enabled))
                    if vote_enabled is not None
                    else int(inbox["vote_enabled"])
                )
                be = (
                    int(bool(boost_enabled))
                    if boost_enabled is not None
                    else int(inbox["boost_enabled"])
                )
                bcfg = (
                    json.dumps(dict(boost_config))
                    if boost_config is not None
                    else inbox["boost_config_json"]
                )
                con.execute(
                    "UPDATE inboxes SET vote_enabled = ?, boost_enabled = ?, boost_config_json = ?, updated_at = ? "
                    "WHERE inbox_id = ?",
                    (ve, be, bcfg, now, inbox["inbox_id"]),
                )

            for raw in requests_list:
                if not isinstance(raw, dict):
                    continue
                req_id = str(raw.get("id") or raw.get("request_id") or "").strip()
                title = str(raw.get("title") or "").strip()
                if not req_id or not title:
                    continue
                state = str(raw.get("state") or "asked").strip().lower()
                if state not in ("asked", "in work", "done"):
                    state = "asked"
                likes = max(0, int(raw.get("likes") or 0))
                boost_total = max(0.0, float(raw.get("boost_total_usd") or 0.0))
                app = str(raw.get("app") or inbox["project_slug"]).strip()
                elapsed = raw.get("elapsed_seconds")
                cost = raw.get("pipeline_cost_usd")

                # Preserve higher live visitor votes/boosts so concurrent offline activity isn't overwritten.
                existing = con.execute(
                    "SELECT likes, boost_total_usd FROM public_requests WHERE inbox_id = ? AND request_id = ?",
                    (inbox["inbox_id"], req_id),
                ).fetchone()
                if existing is not None:
                    likes = max(likes, int(existing["likes"]))
                    boost_total = max(boost_total, float(existing["boost_total_usd"]))

                con.execute(
                    """
                    INSERT INTO public_requests (
                        inbox_id, request_id, title, state, likes, boost_total_usd,
                        app, elapsed_seconds, pipeline_cost_usd, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(inbox_id, request_id) DO UPDATE SET
                        title = excluded.title,
                        state = excluded.state,
                        likes = excluded.likes,
                        boost_total_usd = excluded.boost_total_usd,
                        app = excluded.app,
                        elapsed_seconds = excluded.elapsed_seconds,
                        pipeline_cost_usd = excluded.pipeline_cost_usd,
                        updated_at = excluded.updated_at
                    """,
                    (
                        inbox["inbox_id"],
                        req_id,
                        title[:200],
                        state,
                        likes,
                        boost_total,
                        app,
                        float(elapsed) if elapsed is not None else None,
                        float(cost) if cost is not None else None,
                        now,
                    ),
                )
                synced += 1

        return {
            "ok": True,
            "inbox_id": inbox["inbox_id"],
            "synced": synced,
            "updated_at": now,
        }


# --- aiohttp route helpers ---

FEEDBACK_RELAY_KEY: web.AppKey[FeedbackRelayService] = web.AppKey(
    "feedback_relay", FeedbackRelayService
)


def _cors_headers(
    request: web.Request, inbox: dict[str, Any] | None = None
) -> dict[str, str]:
    origin = (request.headers.get("Origin") or "").strip()
    allow_origin = "*"
    if origin and inbox is not None:
        try:
            allowed = json.loads(inbox.get("allowed_origins_json") or "[]")
        except ValueError:
            allowed = []
        if allowed and origin.rstrip("/") in allowed:
            allow_origin = origin
    return {
        "Access-Control-Allow-Origin": allow_origin,
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Authorization, Content-Type, X-Widget-Key, X-Signature",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
    }


def _json_cors(
    request: web.Request,
    data: dict[str, Any],
    *,
    status: int = 200,
    inbox: dict[str, Any] | None = None,
) -> web.Response:
    return web.json_response(data, status=status, headers=_cors_headers(request, inbox))


async def _read_json_dict(request: web.Request) -> dict[str, Any] | None:
    try:
        raw = await request.read()
        if not raw:
            return {}
        parsed = json.loads(raw.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


def _client_ip_from_request(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    return (request.remote or "127.0.0.1").strip() or "127.0.0.1"


def register_feedback_relay_routes(
    app: web.Application,
    *,
    sdk_bundle_path: Path,
) -> None:
    """Mount all hosted feedback relay & SDK bundle routes onto ``app``."""

    async def _handle_options(request: web.Request) -> web.Response:
        return web.Response(status=204, headers=_cors_headers(request))

    async def _handle_sdk_js(request: web.Request) -> web.Response:
        if not sdk_bundle_path.is_file():
            return web.Response(status=404, text="SDK bundle not built")
        return web.Response(
            body=sdk_bundle_path.read_bytes(),
            headers={
                "Content-Type": "application/javascript; charset=utf-8",
                "Cache-Control": "public, max-age=300",
                "X-Content-Type-Options": "nosniff",
                "Access-Control-Allow-Origin": "*",
            },
        )

    async def _handle_create_inbox(request: web.Request) -> web.Response:
        body = await _read_json_dict(request)
        if body is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_json"}, status=400
            )
        svc = request.app[FEEDBACK_RELAY_KEY]
        status, res = svc.create_inbox(
            project_slug=str(body.get("project_slug") or body.get("app") or "project"),
            allowed_origins=body.get("allowed_origins"),
            vote_enabled=bool(body.get("vote_enabled", True)),
            boost_enabled=bool(body.get("boost_enabled", True)),
            boost_config=body.get("boost_config")
            if isinstance(body.get("boost_config"), dict)
            else None,
            client_ip=_client_ip_from_request(request),
        )
        return _json_cors(request, res, status=status)

    async def _handle_submit(request: web.Request) -> web.Response:
        body = await _read_json_dict(request)
        if body is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_json"}, status=400
            )
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request, body))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        status, res = svc.submit_feedback(
            inbox,
            body,
            client_ip=_client_ip_from_request(request),
            origin=request.headers.get("Origin", ""),
        )
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_status(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        status, res = svc.get_item_status(inbox, request.match_info["item_id"])
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_list_requests(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        status, res = svc.list_public_requests(
            inbox,
            app=request.query.get("app", ""),
            origin=request.headers.get("Origin", ""),
        )
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_vote(request: web.Request) -> web.Response:
        body = await _read_json_dict(request)
        if body is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_json"}, status=400
            )
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request, body))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        req_id = request.match_info.get("request_id", "") or str(
            body.get("request_id") or ""
        )
        status, res = svc.record_vote(
            inbox,
            req_id,
            body,
            client_ip=_client_ip_from_request(request),
            origin=request.headers.get("Origin", ""),
        )
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_boost_config(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        return _json_cors(request, svc.get_boost_config(inbox), status=200, inbox=inbox)

    async def _handle_boost_estimate(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        req_id = request.query.get("request_id", "")
        try:
            amt = float(request.query.get("amount_usd", "25"))
        except ValueError:
            amt = 25.0
        mode = request.query.get("mode", "estimate")
        status, res = svc.get_boost_estimate(
            inbox, request_id=req_id, amount_usd=amt, mode=mode
        )
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_boost_submit(request: web.Request) -> web.Response:
        body = await _read_json_dict(request)
        if body is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_json"}, status=400
            )
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request, body))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        status, res = svc.record_boost(
            inbox,
            body,
            client_ip=_client_ip_from_request(request),
            origin=request.headers.get("Origin", ""),
        )
        return _json_cors(request, res, status=status, inbox=inbox)

    async def _handle_boost_account(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_widget_key(_extract_widget_key(request))
        if inbox is None:
            return _json_cors(
                request, {"ok": False, "error": "invalid_widget_key"}, status=401
            )
        user_id = request.query.get("user_id", "")
        return _json_cors(
            request, svc.get_boost_account(inbox, user_id), status=200, inbox=inbox
        )

    async def _handle_pull(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_pull_token(_extract_bearer(request))
        if inbox is None:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        try:
            limit = int(request.query.get("limit", str(DEFAULT_PULL_LIMIT)))
        except ValueError:
            limit = DEFAULT_PULL_LIMIT
        return web.json_response(svc.pull_items(inbox, limit=limit))

    async def _handle_ack(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_pull_token(_extract_bearer(request))
        if inbox is None:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        body = await _read_json_dict(request)
        if body is None:
            return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
        ids = body.get("item_ids") or body.get("inbox_ids") or []
        if not isinstance(ids, list):
            return web.json_response(
                {"ok": False, "error": "invalid_item_ids"}, status=400
            )
        return web.json_response(svc.ack_items(inbox, ids))

    async def _handle_sync_requests(request: web.Request) -> web.Response:
        svc = request.app[FEEDBACK_RELAY_KEY]
        inbox = svc.lookup_by_pull_token(_extract_bearer(request))
        if inbox is None:
            return web.json_response({"ok": False, "error": "unauthorized"}, status=401)
        body = await _read_json_dict(request)
        if body is None:
            return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
        reqs = body.get("requests")
        if not isinstance(reqs, list):
            return web.json_response(
                {"ok": False, "error": "invalid_requests"}, status=400
            )
        return web.json_response(
            svc.sync_public_requests(
                inbox,
                requests_list=reqs,
                vote_enabled=body.get("vote_enabled")
                if "vote_enabled" in body
                else None,
                boost_enabled=body.get("boost_enabled")
                if "boost_enabled" in body
                else None,
                boost_config=body.get("boost_config")
                if isinstance(body.get("boost_config"), dict)
                else None,
            )
        )

    # SDK bundle
    app.router.add_get("/sdk/spec-editor-sdk.js", _handle_sdk_js)

    # Provisioning & RESTful public widget API
    app.router.add_post("/api/v1/feedback/inboxes", _handle_create_inbox)
    app.router.add_post("/api/v1/feedback/submit", _handle_submit)
    app.router.add_get("/api/v1/feedback/requests", _handle_list_requests)
    app.router.add_post("/api/v1/feedback/vote", _handle_vote)
    app.router.add_post("/api/v1/feedback/boost", _handle_boost_submit)

    # Drop-in @spec-editor/sdk-web webhook paths
    app.router.add_post("/api/v1/feedback/hooks/breakpoint", _handle_submit)
    app.router.add_get(
        "/api/v1/feedback/hooks/breakpoint/{item_id}/status", _handle_status
    )
    app.router.add_get(
        "/api/v1/feedback/hooks/breakpoint/requests", _handle_list_requests
    )
    app.router.add_post(
        "/api/v1/feedback/hooks/breakpoint/requests/{request_id}/vote", _handle_vote
    )
    app.router.add_get(
        "/api/v1/feedback/hooks/breakpoint/boost/config", _handle_boost_config
    )
    app.router.add_get(
        "/api/v1/feedback/hooks/breakpoint/boost/estimate", _handle_boost_estimate
    )
    app.router.add_post(
        "/api/v1/feedback/hooks/breakpoint/boost/submit", _handle_boost_submit
    )
    app.router.add_get(
        "/api/v1/feedback/hooks/breakpoint/boost/account", _handle_boost_account
    )

    # Private owner-sync routes
    app.router.add_get("/api/v1/feedback/pull", _handle_pull)
    app.router.add_post("/api/v1/feedback/ack", _handle_ack)
    app.router.add_post("/api/v1/feedback/requests/sync", _handle_sync_requests)

    # CORS preflight across all /api/v1/feedback/* paths
    app.router.add_route("OPTIONS", "/api/v1/feedback/{tail:.*}", _handle_options)
