from __future__ import annotations

import gzip
import hashlib
import json
import re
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

    if _SECRET_FAST_RE.search(cleaned):

        def _replace_secret(_match: re.Match[str]) -> str:
            nonlocal secret_count
            secret_count += 1
            return REDACTED_SECRET

        cleaned = _SECRET_PATTERN.sub(_replace_secret, cleaned)

    if _PII_FAST_RE.search(cleaned):

        def _replace_pii(_match: re.Match[str]) -> str:
            nonlocal pii_count
            pii_count += 1
            return REDACTED_PII

        cleaned = _PII_PATTERN.sub(_replace_pii, cleaned)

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
def export_publish_snapshot(project_path: Path, repo_url: str) -> dict[str, Any]:
    root = Path(project_path)
    if not isinstance(repo_url, str) or not repo_url.strip():
        raise ValueError("repo_url must be a non-empty string")
    if not root.is_dir():
        raise ValueError(f"project_path does not exist or is not a directory: {root}")

    raw_payload: dict[str, Any] = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "repo_url": repo_url.strip(),
        "requirements_model": _collect_requirements_model(root),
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

    sanitized, redactions = scrub_value(raw_payload)
    sanitized["redactions"] = redactions
    digest = hashlib.sha256(_canonical_json_bytes(sanitized)).hexdigest()
    sanitized["bundle_sha256"] = digest
    return sanitized
