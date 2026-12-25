"""Read-only hosted snapshot viewer with strict CSP, sanitized markdown, and expiry page."""

from __future__ import annotations

import html
import re
import urllib.parse
from datetime import datetime
from typing import Any

from plugins.publish_cloud.opengraph import render_opengraph_preview
from plugins.publish_cloud.storage import (
    FREE_TIER_TTL_DAYS,
    ensure_utc,
    get_publish_cloud_config,
)
from src.tracing import implements, implements_module

implements_module("COM-3234")

STRICT_CSP_HEADER = (
    "default-src 'none'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'; "
    "object-src 'none'; "
    "script-src 'none'"
)

_CODE_SPAN_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*([^*]+)\*(?!\*)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_ITEM_RE = re.compile(r"^[-*]\s+(.*)$")


def _security_headers() -> dict[str, str]:
    return {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Security-Policy": STRICT_CSP_HEADER,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "X-Frame-Options": "DENY",
    }


def _safe_http_url(raw_url: str) -> str | None:
    unescaped = html.unescape(raw_url).strip()
    parsed = urllib.parse.urlparse(unescaped)
    if parsed.scheme.lower() not in ("https", "http"):
        return None
    if not parsed.netloc:
        return None
    return html.escape(unescaped, quote=True)


def _replace_markdown_links(text: str) -> str:
    """Replace ``[label](url)`` with sanitized anchors in strict O(n) time (no ReDoS)."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "[":
            close_br = text.find("]", i + 1)
            if close_br != -1 and close_br + 1 < n and text[close_br + 1] == "(":
                label = text[i + 1 : close_br]
                j = close_br + 2
                depth = 1
                while j < n and depth > 0:
                    ch = text[j]
                    if ch.isspace():
                        depth = -1
                        break
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                if depth == 0:
                    raw_url = text[close_br + 2 : j]
                    safe_url = _safe_http_url(raw_url)
                    if safe_url is None:
                        out.append(label)
                    else:
                        out.append(
                            f'<a href="{safe_url}" rel="noopener noreferrer nofollow">{label}</a>'
                        )
                    i = j + 1
                    continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _render_inline_markdown(escaped_line: str) -> str:
    out = _CODE_SPAN_RE.sub(lambda m: f"<code>{m.group(1)}</code>", escaped_line)
    out = _replace_markdown_links(out)
    out = _BOLD_RE.sub(lambda m: f"<strong>{m.group(1)}</strong>", out)
    out = _ITALIC_RE.sub(lambda m: f"<em>{m.group(1)}</em>", out)
    return out


@implements("COM-3234")
def sanitize_markdown_to_html(text: str) -> str:
    """Convert markdown text to safe HTML by escaping all raw HTML and blocking unsafe schemes."""
    escaped_all = html.escape(str(text), quote=True)
    lines = escaped_all.splitlines()
    blocks: list[str] = []
    in_code_block = False
    code_lines: list[str] = []
    list_items: list[str] = []

    def _flush_list() -> None:
        if list_items:
            items_html = "".join(f"<li>{item}</li>" for item in list_items)
            blocks.append(f"<ul>{items_html}</ul>")
            list_items.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            _flush_list()
            if in_code_block:
                blocks.append(f"<pre><code>{chr(10).join(code_lines)}</code></pre>")
                code_lines.clear()
                in_code_block = False
            else:
                in_code_block = True
            continue

        if in_code_block:
            code_lines.append(line)
            continue

        if not stripped:
            _flush_list()
            continue

        heading_match = _HEADING_RE.match(stripped)
        if heading_match:
            _flush_list()
            level = len(heading_match.group(1))
            content = _render_inline_markdown(heading_match.group(2))
            blocks.append(f"<h{level}>{content}</h{level}>")
            continue

        list_match = _LIST_ITEM_RE.match(stripped)
        if list_match:
            list_items.append(_render_inline_markdown(list_match.group(1)))
            continue

        _flush_list()
        blocks.append(f"<p>{_render_inline_markdown(stripped)}</p>")

    _flush_list()
    if in_code_block and code_lines:
        blocks.append(f"<pre><code>{chr(10).join(code_lines)}</code></pre>")

    return "\n".join(blocks)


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


def _render_og_meta_tags(og: dict[str, str]) -> str:
    tags: list[str] = []
    for key, value in og.items():
        attr = "property" if key.startswith("og:") else "name"
        tags.append(
            f'<meta {attr}="{html.escape(key, quote=True)}" '
            f'content="{html.escape(value, quote=True)}" />'
        )
    return "\n    ".join(tags)


def _render_document(title: str, og: dict[str, str], body_html: str) -> str:
    safe_title = html.escape(title, quote=True)
    og_html = _render_og_meta_tags(og)
    extra_head: list[str] = [
        '<meta name="viewport" content="width=device-width, initial-scale=1" />',
        '<meta name="robots" content="noindex, nofollow" />',
    ]
    desc = og.get("og:description")
    if desc:
        extra_head.append(
            f'<meta name="description" content="{html.escape(desc, quote=True)}" />'
        )
    canonical = og.get("og:url")
    if canonical:
        extra_head.append(
            f'<link rel="canonical" href="{html.escape(canonical, quote=True)}" />'
        )
    extra_head.extend(
        [
            '<meta name="theme-color" content="#f1f5f9" media="(prefers-color-scheme: light)" />',
            '<meta name="theme-color" content="#0b1120" media="(prefers-color-scheme: dark)" />',
            '<link rel="icon" type="image/svg+xml" href="/favicon.svg" />',
        ]
    )
    extra_html = "\n    ".join(extra_head)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8" />\n'
        f"    <title>{safe_title}</title>\n"
        f"    {extra_html}\n"
        f"    {og_html}\n"
        "  </head>\n"
        "  <body>\n"
        f"{body_html}\n"
        "  </body>\n"
        "</html>\n"
    )


def _render_entries_section(
    section_id: str,
    heading: str,
    entries: Any,
    *,
    max_items: int = 200,
    snapshot_id: str = "",
) -> str:
    items = entries if isinstance(entries, list) else []
    safe_heading = html.escape(heading, quote=True)
    if not items:
        return (
            f'    <section id="{html.escape(section_id, quote=True)}">\n'
            f"      <h2>{safe_heading}</h2>\n"
            "      <p>None published.</p>\n"
            "    </section>"
        )

    truncated = len(items) > max_items
    shown = items[:max_items]
    parts = [
        f'    <section id="{html.escape(section_id, quote=True)}">',
        f"      <h2>{safe_heading}</h2>",
    ]
    if truncated:
        json_note = (
            f' Full snapshot JSON: <a href="/api/v1/snapshots/{html.escape(snapshot_id, quote=True)}">'
            f"/api/v1/snapshots/{html.escape(snapshot_id, quote=True)}</a>."
            if snapshot_id
            else ""
        )
        parts.append(
            f"      <p>Showing first {len(shown)} of {len(items)} items.{json_note}</p>"
        )
    for entry in shown:
        if not isinstance(entry, dict):
            continue
        rel_path = str(entry.get("path") or "entry")
        content = str(entry.get("content") or "")
        safe_path = html.escape(rel_path, quote=True)
        if rel_path.lower().endswith(".md"):
            rendered = sanitize_markdown_to_html(content)
        else:
            rendered = f"<pre><code>{html.escape(content, quote=True)}</code></pre>"
        parts.append(
            f"      <article>\n        <h3>{safe_path}</h3>\n        {rendered}\n      </article>"
        )
    parts.append("    </section>")
    return "\n".join(parts)


@implements("COM-3234")
def render_published_snapshot(snapshot_id: str) -> tuple[int, dict[str, str], str]:
    """Render a published snapshot read-only with strict CSP, sanitized markdown, and expiry page."""
    config = get_publish_cloud_config()
    now_utc = ensure_utc(config.clock())
    headers = _security_headers()
    og = render_opengraph_preview(snapshot_id)

    expired = config.store.get_expired_record(snapshot_id)
    meta = config.store.get_metadata(snapshot_id)
    if expired is not None or _is_meta_expired(meta, now_utc):
        expired_info = expired or meta or {}
        expires_at = html.escape(str(expired_info.get("expires_at") or ""), quote=True)
        safe_id = html.escape(str(snapshot_id), quote=True)
        expiry_detail = f" This link expired at {expires_at}." if expires_at else ""
        body = (
            '    <main data-status="expired">\n'
            "      <h1>Snapshot Link Expired</h1>\n"
            f"      <p>Published snapshot <code>{safe_id}</code> has expired after "
            f"{FREE_TIER_TTL_DAYS} days and has been cleaned up.{expiry_detail}</p>\n"
            "    </main>"
        )
        return (410, headers, _render_document("Snapshot Link Expired", og, body))

    snapshot = config.store.get_snapshot(snapshot_id, now_utc=now_utc)
    if snapshot is None:
        safe_id = html.escape(str(snapshot_id), quote=True)
        body = (
            '    <main data-status="not-found">\n'
            "      <h1>Snapshot Not Found</h1>\n"
            f"      <p>Published snapshot <code>{safe_id}</code> could not be found.</p>\n"
            "    </main>"
        )
        return (404, headers, _render_document("Snapshot Not Found", og, body))

    repo_url = str((meta or {}).get("repo_url") or snapshot.get("repo_url") or "")
    safe_repo = html.escape(repo_url, quote=True)
    safe_id = html.escape(str(snapshot_id), quote=True)
    expires_at = html.escape(str((meta or {}).get("expires_at") or ""), quote=True)

    req_model = snapshot.get("requirements_model")
    model_elements = req_model.get("elements") if isinstance(req_model, dict) else []
    methodology_text = (
        req_model.get("methodology") if isinstance(req_model, dict) else None
    )

    methodology_html = ""
    if isinstance(methodology_text, str) and methodology_text:
        methodology_html = (
            '    <section id="methodology">\n'
            "      <h2>Methodology</h2>\n"
            f"      <pre><code>{html.escape(methodology_text, quote=True)}</code></pre>\n"
            "    </section>\n"
        )

    artifacts_html = ""
    if snapshot.get("artifacts"):
        artifacts_html = "\n" + _render_entries_section(
            "artifacts", "Artifacts", snapshot.get("artifacts")
        )

    body = (
        '    <main data-mode="read-only">\n'
        "      <header>\n"
        f"        <h1>Published Snapshot: {safe_repo or safe_id}</h1>\n"
        "        <p>Read-only hosted view — no local install required.</p>\n"
        f"        <p>Snapshot ID: <code>{safe_id}</code>"
        + (f" | Expires: <code>{expires_at}</code>" if expires_at else "")
        + "</p>\n"
        "      </header>\n"
        + _render_entries_section(
            "atlas-diagrams",
            "Atlas Diagrams",
            snapshot.get("atlas_diagrams"),
            snapshot_id=snapshot_id,
        )
        + "\n"
        + methodology_html
        + _render_entries_section(
            "model-tree", "Model Tree", model_elements, snapshot_id=snapshot_id
        )
        + "\n"
        + _render_entries_section(
            "traces", "Traces", snapshot.get("traces"), snapshot_id=snapshot_id
        )
        + "\n"
        + _render_entries_section(
            "coverage", "Coverage", snapshot.get("coverage"), snapshot_id=snapshot_id
        )
        + artifacts_html
        + "\n    </main>"
    )

    title = og.get("og:title", "Published Snapshot — Spec Editor")
    return (200, headers, _render_document(title, og, body))
