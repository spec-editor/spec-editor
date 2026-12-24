"""Hosted Cloud Service Upload API with quotas, secret/PII rejection, and public-repo verification."""

from __future__ import annotations

import json
import re
import secrets
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from plugins.publish_cloud.storage import (
    FREE_TIER_TTL,
    FREE_TIER_TTL_DAYS,
    FREE_TIER_TTL_SECONDS,
    ensure_utc,
    get_publish_cloud_config,
)
from src.export.publish_snapshot import scrub_text, scrub_value
from src.tracing import implements, implements_module

implements_module("COM-3233")

PUBLIC_GIT_HOSTS = frozenset(
    {
        "github.com",
        "gitlab.com",
        "bitbucket.org",
        "codeberg.org",
    }
)

_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SERVER_EXTRA_SECRET_RE = re.compile(
    r"("
    r"glpat-[A-Za-z0-9_\-]{20,}"
    r"|xox[baprs]-[A-Za-z0-9\-]{10,}"
    r"|AIza[0-9A-Za-z\-_]{35}"
    r"|[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"
    r")",
    re.IGNORECASE,
)
_REPO_PROBE_TIMEOUT_S = 5


def _error(status: int, code: str, detail: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "error": code,
        "detail": detail,
    }


@implements("COM-3233")
def normalize_public_repo_url(repo_url: str) -> str | None:
    """Validate and canonicalize an HTTPS URL on a supported public Git host."""
    if not isinstance(repo_url, str):
        return None
    raw = repo_url.strip()
    if not raw:
        return None
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme != "https":
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.params or parsed.query or parsed.fragment:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None:
        return None
    host = (parsed.hostname or "").lower()
    if host not in PUBLIC_GIT_HOSTS:
        return None

    trimmed_path = parsed.path.strip("/")
    if trimmed_path.endswith(".git"):
        trimmed_path = trimmed_path[:-4]
    if not trimmed_path:
        return None
    segments = [seg for seg in trimmed_path.split("/") if seg]
    if host == "gitlab.com":
        if len(segments) < 2:
            return None
    elif len(segments) != 2:
        return None

    for seg in segments:
        if seg in (".", "..") or not _REPO_SEGMENT_RE.match(seg):
            return None

    return f"https://{host}/{'/'.join(segments)}"


@implements("COM-3233")
def verify_public_repo(
    canonical_repo_url: str,
    verifier: Callable[[str], bool] | None = None,
) -> bool:
    """Verify that ``canonical_repo_url`` resolves as an unauthenticated public repository."""
    if verifier is not None:
        return bool(verifier(canonical_repo_url))

    req = urllib.request.Request(
        canonical_repo_url,
        headers={"User-Agent": "spec-editor-publish-verifier/1.0"},
        method="HEAD",
    )
    try:
        with urllib.request.urlopen(req, timeout=_REPO_PROBE_TIMEOUT_S) as resp:
            code = getattr(resp, "status", None)
            if code is None and hasattr(resp, "getcode"):
                code = resp.getcode()
            if code is None or not (200 <= int(code) < 300):
                return False
            final_url = resp.geturl() if hasattr(resp, "geturl") else canonical_repo_url
            if isinstance(final_url, str):
                lower_final = final_url.lower()
                if any(
                    marker in lower_final
                    for marker in ("/login", "/users/sign_in", "/account/signin")
                ):
                    return False
            return True
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, ValueError):
        return False


@implements("COM-3233")
def verify_bundle_no_secrets_or_pii(
    bundle: dict[str, Any], raw_text: str
) -> str | None:
    """Scan all bundle content and reject if any unredacted secret or PII is present."""
    if raw_text:
        _, counts = scrub_text(raw_text)
    else:
        _, counts = scrub_value(bundle)
    if counts["secrets"] > 0 or _SERVER_EXTRA_SECRET_RE.search(raw_text):
        return "secret_detected"
    if counts["pii"] > 0:
        return "pii_detected"
    return None


@implements("COM-3233")
def handle_publish_upload(
    payload: bytes, client_ip: str, repo_url: str
) -> dict[str, Any]:
    """Validate quotas, secrets/PII, and public-repo visibility, then persist with a 7-day TTL."""
    if not isinstance(payload, (bytes, bytearray)) or len(payload) == 0:
        return _error(400, "invalid_payload", "Upload payload must be non-empty bytes.")
    raw_bytes = bytes(payload)

    ip = client_ip.strip() if isinstance(client_ip, str) else ""
    if not ip:
        return _error(400, "invalid_client_ip", "A non-empty client_ip is required.")

    config = get_publish_cloud_config()
    now_utc = ensure_utc(config.clock())

    if len(raw_bytes) > config.quota_policy.max_payload_bytes:
        return _error(
            413,
            "payload_too_large",
            f"Payload size {len(raw_bytes)} exceeds limit {config.quota_policy.max_payload_bytes} bytes.",
        )

    canonical_repo = normalize_public_repo_url(repo_url)
    if canonical_repo is None:
        return _error(
            403,
            "private_or_unverified_repo",
            "Repository URL must be a public HTTPS repository on a verified Git host.",
        )
    repo_quota_key = canonical_repo.lower()

    quota_violation = config.quota_tracker.check_quotas(
        ip,
        repo_quota_key,
        len(raw_bytes),
        now_utc,
        config.quota_policy,
    )
    if quota_violation is not None:
        status, code, detail = quota_violation
        return _error(status, code, detail)

    try:
        raw_text = raw_bytes.decode("utf-8")
        bundle = json.loads(raw_text)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "Payload must be valid UTF-8 JSON.")
    if not isinstance(bundle, dict):
        return _error(400, "invalid_payload", "Snapshot bundle must be a JSON object.")

    if "repo_url" in bundle:
        bundle_repo_raw = bundle.get("repo_url")
        bundle_repo = (
            normalize_public_repo_url(bundle_repo_raw)
            if isinstance(bundle_repo_raw, str)
            else None
        )
        if bundle_repo is None:
            return _error(
                403,
                "private_or_unverified_repo",
                "Snapshot bundle repo_url is not a valid public HTTPS repository.",
            )
        if bundle_repo.lower() != repo_quota_key:
            return _error(
                400,
                "repo_url_mismatch",
                "Snapshot bundle repo_url does not match upload repo_url.",
            )

    finding = verify_bundle_no_secrets_or_pii(bundle, raw_text)
    if finding is not None:
        return _error(
            422,
            finding,
            f"Upload rejected by server-side verification: {finding}.",
        )

    if not verify_public_repo(canonical_repo, config.repo_verifier):
        return _error(
            403,
            "private_or_unverified_repo",
            f"Repository could not be verified as public: {canonical_repo}",
        )

    snapshot_id = secrets.token_urlsafe(12)
    expires_at = now_utc + FREE_TIER_TTL
    live_url = f"{config.base_url}/s/{snapshot_id}"
    stored = config.store.put_snapshot(
        snapshot_id,
        raw_bytes,
        {
            "url": live_url,
            "repo_url": canonical_repo,
            "created_at": now_utc.isoformat(),
            "expires_at": expires_at.isoformat(),
            "ttl_days": FREE_TIER_TTL_DAYS,
            "ttl_seconds": FREE_TIER_TTL_SECONDS,
        },
    )
    config.quota_tracker.record_upload(ip, repo_quota_key, len(raw_bytes), now_utc)

    return {
        "ok": True,
        "status": 201,
        "snapshot_id": snapshot_id,
        "url": live_url,
        "repo_url": canonical_repo,
        "created_at": stored["created_at"],
        "expires_at": stored["expires_at"],
        "ttl_days": FREE_TIER_TTL_DAYS,
        "ttl_seconds": FREE_TIER_TTL_SECONDS,
        "size_bytes": stored["size_bytes"],
    }
