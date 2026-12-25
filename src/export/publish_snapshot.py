from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3230")

SNAPSHOT_SCHEMA_VERSION = "1.0"
REDACTED_SECRET = "[REDACTED_SECRET]"
REDACTED_PII = "[REDACTED_PII]"

_SECRET_PATTERN = re.compile(
    r"("
    r"-----BEGIN (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----"
    r".*?"
    r"-----END (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----"
    r"|BEGIN (?:RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY"
    r"|sk-[A-Za-z0-9]{20,}"
    r"|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|Bearer\s+[A-Za-z0-9\-._~+/]+=*"
    r"|api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]?"
    r"|token\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}['\"]?"
    r"|password\s*[:=]\s*['\"][^'\"\s]{8,}['\"]"
    r")",
    re.IGNORECASE | re.DOTALL,
)

_PII_PATTERN = re.compile(
    r"("
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    r"|\b\d{3}-\d{2}-\d{4}\b"
    r"|(?<!\w)(?:\+?\d{1,3}[-.\s])?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
    r")"
)


_SECRET_FAST_RE = re.compile(
    r"private key|sk-|ghp_|github_pat_|akia|bearer\s|(?:api[_-]?key|token|password)\s*[:=]",
    re.IGNORECASE,
)
_PII_FAST_RE = re.compile(r"@|\d{3}\)?[-.\s]\d{2,3}[-.\s]\d{4}")
_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "private key",
        re.compile(
            r"-----BEGIN (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----"
            r".*?"
            r"-----END (?:RSA |OPENSSH |EC |DSA |PGP )?PRIVATE KEY-----",
            re.IGNORECASE | re.DOTALL,
        ),
    ),
    (
        "private key",
        re.compile(r"BEGIN (?:RSA|OPENSSH|EC|DSA|PGP) PRIVATE KEY", re.IGNORECASE),
    ),
    ("sk-", re.compile(r"sk-[A-Za-z0-9]{20,}", re.IGNORECASE)),
    ("ghp_", re.compile(r"ghp_[A-Za-z0-9]{20,}", re.IGNORECASE)),
    ("github_pat_", re.compile(r"github_pat_[A-Za-z0-9_]{20,}", re.IGNORECASE)),
    ("akia", re.compile(r"AKIA[0-9A-Z]{16}", re.IGNORECASE)),
    ("bearer", re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)),
    (
        "key",
        re.compile(
            r"api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]?", re.IGNORECASE
        ),
    ),
    (
        "token",
        re.compile(r"token\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}['\"]?", re.IGNORECASE),
    ),
    (
        "password",
        re.compile(r"password\s*[:=]\s*['\"][^'\"\s]{8,}['\"]", re.IGNORECASE),
    ),
)
_PII_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PII_SSN_PHONE_RE = re.compile(
    r"\b\d{3}-\d{2}-\d{4}\b"
    r"|(?<!\w)(?:\+?\d{1,3}[-.\s])?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?!\w)"
)
_PII_DIGIT_HINT_RE = re.compile(r"\d{3}\)?[-.\s]\d{2,3}[-.\s]\d{4}")
_LINE_SCAN_THRESHOLD = 16_384
_DEPRECATED_FM_RE = re.compile(
    r"(?m)^\s*status:\s*['\"]?deprecated['\"]?\s*$", re.IGNORECASE
)


def _is_deprecated_markdown(content: str) -> bool:
    if not content.startswith("---"):
        return False
    end = content.find("\n---", 3)
    if end == -1 or end > 2000:
        return False
    return _DEPRECATED_FM_RE.search(content[3:end]) is not None


def compress_publish_payload(
    raw_bytes: bytes, *, min_bytes: int = 65_536
) -> tuple[bytes, str | None]:
    """Compress publish upload bytes with zstd (preferred) or gzip fallback."""
    if len(raw_bytes) <= min_bytes:
        return raw_bytes, None
    try:
        from compression import zstd  # type: ignore[import-not-found]

        return zstd.compress(raw_bytes, level=3), "zstd"
    except Exception:
        pass
    try:
        import zstandard  # type: ignore[import-not-found]

        return zstandard.ZstdCompressor(level=3).compress(raw_bytes), "zstd"
    except Exception:
        pass
    return gzip.compress(raw_bytes, compresslevel=3), "gzip"


@implements("COM-3230")
def scrub_text(text: str) -> tuple[str, dict[str, int]]:
    secret_count = 0
    pii_count = 0
    cleaned = text
    lower = cleaned.lower()

    def _replace_secret(_match: re.Match[str]) -> str:
        nonlocal secret_count
        secret_count += 1
        return REDACTED_SECRET

    def _replace_pii(_match: re.Match[str]) -> str:
        nonlocal pii_count
        pii_count += 1
        return REDACTED_PII

    for needle, pattern in _SECRET_RULES:
        if needle in lower:
            cleaned, n = pattern.subn(REDACTED_SECRET, cleaned)
            if n:
                secret_count += n
                lower = cleaned.lower()

    if "@" in cleaned:
        if len(cleaned) > _LINE_SCAN_THRESHOLD:
            parts = []
            changed = False
            for line in cleaned.splitlines(keepends=True):
                if "@" in line:
                    new_line = _PII_EMAIL_RE.sub(_replace_pii, line)
                    if new_line != line:
                        changed = True
                    parts.append(new_line)
                else:
                    parts.append(line)
            if changed:
                cleaned = "".join(parts)
        else:
            cleaned = _PII_EMAIL_RE.sub(_replace_pii, cleaned)

    if len(cleaned) > _LINE_SCAN_THRESHOLD:
        if _PII_DIGIT_HINT_RE.search(cleaned):
            parts = []
            changed = False
            for line in cleaned.splitlines(keepends=True):
                if _PII_DIGIT_HINT_RE.search(line):
                    new_line = _PII_SSN_PHONE_RE.sub(_replace_pii, line)
                    if new_line != line:
                        changed = True
                    parts.append(new_line)
                else:
                    parts.append(line)
            if changed:
                cleaned = "".join(parts)
    elif _PII_DIGIT_HINT_RE.search(cleaned):
        cleaned = _PII_SSN_PHONE_RE.sub(_replace_pii, cleaned)

    return cleaned, {"secrets": secret_count, "pii": pii_count}


@implements("COM-3230")
def scrub_value(value: Any) -> tuple[Any, dict[str, int]]:
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, list):
        total = {"secrets": 0, "pii": 0}
        items = []
        for item in value:
            cleaned, counts = scrub_value(item)
            items.append(cleaned)
            total["secrets"] += counts["secrets"]
            total["pii"] += counts["pii"]
        return items, total
    if isinstance(value, dict):
        total = {"secrets": 0, "pii": 0}
        result: dict[str, Any] = {}
        for key in sorted(value.keys(), key=str):
            cleaned_key, key_counts = scrub_text(str(key))
            cleaned_val, val_counts = scrub_value(value[key])
            result[cleaned_key] = cleaned_val
            total["secrets"] += key_counts["secrets"] + val_counts["secrets"]
            total["pii"] += key_counts["pii"] + val_counts["pii"]
        return result, total
    return value, {"secrets": 0, "pii": 0}


def _collect_text_files(
    root: Path,
    subdirs: tuple[str, ...],
    *,
    suffixes: tuple[str, ...] | None = None,
    skip_deleted_and_deprecated: bool = False,
) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for sub in subdirs:
        base = root / sub
        if not base.is_dir():
            continue
        for file_path in sorted(p for p in base.rglob("*") if p.is_file()):
            if skip_deleted_and_deprecated and "_deleted" in file_path.parts:
                continue
            if suffixes is not None and file_path.suffix.lower() not in suffixes:
                continue
            rel = file_path.relative_to(root).as_posix()
            try:
                content = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            if (
                skip_deleted_and_deprecated
                and file_path.suffix.lower() == ".md"
                and _is_deprecated_markdown(content)
            ):
                continue
            entries.append({"path": rel, "content": content})
    entries.sort(key=lambda item: item["path"])
    return entries


def _collect_requirements_model(project_path: Path) -> dict[str, Any]:
    methodology: str | None = None
    methodology_path = project_path / "methodology.yaml"
    if methodology_path.is_file():
        try:
            methodology = methodology_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            methodology = None

    elements = _collect_text_files(
        project_path,
        ("aspects",),
        suffixes=(".md", ".yaml", ".yml", ".json"),
        skip_deleted_and_deprecated=True,
    )
    return {
        "methodology": methodology,
        "elements": elements,
    }


def _canonical_json_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


@implements("COM-3230")
def serialize_publish_snapshot(snapshot: dict[str, Any]) -> bytes:
    return _canonical_json_bytes(snapshot)


@implements("COM-3230")
def export_publish_snapshot_bytes(
    project_path: Path,
    repo_url: str,
    *,
    on_progress: Callable[[int, str], None] | None = None,
) -> tuple[dict[str, Any], bytes]:
    """Build a sanitized snapshot and its canonical UTF-8 JSON bytes in a single pass."""
    root = Path(project_path)
    if not isinstance(repo_url, str) or not repo_url.strip():
        raise ValueError("repo_url must be a non-empty string")
    if not root.is_dir():
        raise ValueError(f"project_path does not exist or is not a directory: {root}")

    def _emit(pct: int, stage: str) -> None:
        if on_progress is not None:
            try:
                on_progress(max(0, min(100, int(pct))), stage)
            except Exception:
                pass

    _emit(5, "collecting")
    req_model = _collect_requirements_model(root)
    raw_payload: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "repo_url": repo_url.strip(),
        "requirements_model": req_model,
        "atlas_diagrams": _collect_text_files(
            root,
            ("atlas", "diagrams"),
            suffixes=(".mmd", ".mermaid", ".svg", ".json", ".md"),
        ),
        "traces": _collect_text_files(
            root,
            ("traces",),
            suffixes=(".json", ".jsonl", ".yaml", ".yml", ".md", ".txt"),
        ),
        "coverage": _collect_text_files(
            root,
            ("coverage",),
            suffixes=(".json", ".yaml", ".yml", ".xml", ".md", ".txt"),
        ),
        "artifacts": _collect_text_files(
            root,
            ("artifacts",),
            suffixes=(".md", ".json", ".yaml", ".yml", ".txt", ".svg", ".mmd"),
        ),
    }

    _emit(15, "scrubbing")
    elements = req_model.get("elements")
    if isinstance(elements, list) and elements and on_progress is not None:
        total_el = len(elements)
        scrubbed_elements = []
        el_redactions = {"secrets": 0, "pii": 0}
        step = max(1, min(200, total_el // 20))
        for idx, item in enumerate(elements, 1):
            cleaned_item, counts = scrub_value(item)
            scrubbed_elements.append(cleaned_item)
            el_redactions["secrets"] += counts["secrets"]
            el_redactions["pii"] += counts["pii"]
            if idx % step == 0 or idx == total_el:
                _emit(15 + int(45 * idx / total_el), "scrubbing")
        methodology_clean, m_counts = scrub_value(req_model.get("methodology"))
        redactions = {
            "secrets": el_redactions["secrets"] + m_counts["secrets"],
            "pii": el_redactions["pii"] + m_counts["pii"],
        }
        sanitized: dict[str, Any] = {}
        for key in sorted(raw_payload.keys(), key=str):
            if key == "requirements_model":
                sanitized[key] = {
                    "elements": scrubbed_elements,
                    "methodology": methodology_clean,
                }
            else:
                cleaned_val, val_counts = scrub_value(raw_payload[key])
                sanitized[key] = cleaned_val
                redactions["secrets"] += val_counts["secrets"]
                redactions["pii"] += val_counts["pii"]
    else:
        sanitized, redactions = scrub_value(raw_payload)
    sanitized["redactions"] = redactions
    _emit(65, "serializing")
    encoded_parts: dict[str, bytes] = {
        str(k): _canonical_json_bytes(v) for k, v in sanitized.items()
    }
    canon_without_digest = (
        b"{"
        + b",".join(
            json.dumps(k, ensure_ascii=False).encode("utf-8") + b":" + encoded_parts[k]
            for k in sorted(encoded_parts)
        )
        + b"}"
    )
    digest = hashlib.sha256(canon_without_digest).hexdigest()
    sanitized["bundle_sha256"] = digest
    encoded_parts["bundle_sha256"] = json.dumps(digest).encode("utf-8")
    final_bytes = (
        b"{"
        + b",".join(
            json.dumps(k, ensure_ascii=False).encode("utf-8") + b":" + encoded_parts[k]
            for k in sorted(encoded_parts)
        )
        + b"}"
    )
    _emit(72, "compressing")
    return sanitized, final_bytes


@implements("COM-3230")
def export_publish_snapshot(project_path: Path, repo_url: str) -> dict[str, Any]:
    snapshot, _ = export_publish_snapshot_bytes(project_path, repo_url)
    return snapshot


_PUBLISHED_RECORD_REL = Path(".spec-editor") / "published.json"


def _published_record_path(project_dir: Path) -> Path:
    return Path(project_dir) / _PUBLISHED_RECORD_REL


def _load_published_records_raw(project_dir: Path) -> list[dict[str, Any]]:
    path = _published_record_path(project_dir)
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]
    if isinstance(data, dict) and data.get("snapshot_id"):
        return [data]
    return []


def _write_published_records_raw(
    project_dir: Path, records: list[dict[str, Any]]
) -> None:
    import os

    path = _published_record_path(project_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(records, indent=2, sort_keys=True, ensure_ascii=False)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
    finally:
        try:
            os.chmod(str(path), 0o600)
        except OSError:
            pass


@implements("COM-3231")
def derive_unpublish_url(endpoint: str, snapshot_id: str) -> str:
    """Derive ``DELETE /api/v1/snapshots/{snapshot_id}`` URL from a publish endpoint URL."""
    import urllib.parse

    parsed = urllib.parse.urlparse(endpoint.strip())
    base = f"{parsed.scheme}://{parsed.netloc}"
    return f"{base}/api/v1/snapshots/{urllib.parse.quote(snapshot_id, safe='')}"


@implements("COM-3231")
def save_published_record(
    project_dir: Path,
    *,
    snapshot_id: str,
    url: str,
    endpoint: str,
    delete_token: str,
    expires_at: str = "",
) -> dict[str, Any]:
    """Persist host-only delete token and metadata for a published snapshot (mode 0600)."""
    from datetime import UTC, datetime

    record: dict[str, Any] = {
        "snapshot_id": snapshot_id,
        "url": url,
        "endpoint": endpoint,
        "delete_token": delete_token,
        "expires_at": expires_at,
        "published_at": datetime.now(UTC).isoformat(),
    }
    records = [
        r
        for r in _load_published_records_raw(project_dir)
        if r.get("snapshot_id") != snapshot_id
    ]
    records.append(record)
    _write_published_records_raw(project_dir, records)
    return record


@implements("COM-3231")
def load_published_record(
    project_dir: Path, snapshot_id: str | None = None
) -> dict[str, Any] | None:
    """Load the latest (or specified) published snapshot record for the host."""
    records = _load_published_records_raw(project_dir)
    if not records:
        return None
    if snapshot_id:
        for rec in reversed(records):
            if rec.get("snapshot_id") == snapshot_id:
                return rec
        return None
    return records[-1]


@implements("COM-3231")
def remove_published_record(project_dir: Path, snapshot_id: str) -> bool:
    """Remove a published snapshot record by ID."""
    records = _load_published_records_raw(project_dir)
    kept = [r for r in records if r.get("snapshot_id") != snapshot_id]
    if len(kept) == len(records):
        return False
    _write_published_records_raw(project_dir, kept)
    return True
