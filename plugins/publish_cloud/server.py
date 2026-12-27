"""Runnable HTTP + WebSocket server for the Hosted Publish Cloud Service.

Routes:
- ``GET  /health``                      — service liveness and active base URL
- ``POST /api/v1/publish``              — upload sanitized snapshot (also ``POST /publish``)
- ``GET  /s/{snapshot_id}``             — read-only snapshot viewer (strict CSP + OpenGraph)
- ``GET  /api/v1/snapshots/{id}``       — read-only snapshot JSON API
- ``GET  /ws/rooms/{snapshot_id}``      — ephemeral Figma-style presence/cursor WebSocket room
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import html
import json
import logging
import os
import threading
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

import frontmatter
import yaml
from aiohttp import WSMsgType, web

from plugins.publish_cloud.cleanup import cleanup_expired_snapshots
from plugins.publish_cloud.feedback_relay import (
    FEEDBACK_RELAY_KEY,
    FeedbackRelayConfig,
    FeedbackRelayService,
    register_feedback_relay_routes,
)
from plugins.publish_cloud.opengraph import render_opengraph_preview
from plugins.publish_cloud.renderer import (
    _render_og_meta_tags,
    render_published_snapshot,
    sanitize_markdown_to_html,
)
from plugins.publish_cloud.snapshot_host import (
    build_host_snapshot,
    handle_readonly_mcp_rpc,
)
from plugins.publish_cloud.stats_mcp import (
    StatsMcpConfig,
    StatsMcpService,
    dispatch_stats_mcp,
)
from plugins.publish_cloud.storage import (
    DEFAULT_BASE_URL,
    PublishQuotaPolicy,
    configure_publish_cloud,
    ensure_utc,
    get_publish_cloud_config,
)
from plugins.publish_cloud.team_rooms import (
    ROOM_CHANNEL_PREFIX,
    configure_room_event_bus,
    get_room_event_bus,
    join_published_room,
    leave_published_room,
    publish_room_event,
    room_channel,
)
from plugins.publish_cloud.upload_api import handle_publish_upload, handle_unpublish
from src.events import RedisEventBus
from src.tracing import implements, implements_module

implements_module("COM-3233", "COM-3234", "COM-3241")

import mimetypes
import re as _re

_logger = logging.getLogger("publish_cloud.server")
_STATIC_DIR = Path(__file__).resolve().parent / "static"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_FRONTEND_OUT_DIR = _REPO_ROOT / "packages" / "frontend" / "out"
_ATLAS_PLUGIN_DIR = _REPO_ROOT / "plugins" / "atlas" / "dist-plugin"
_SDK_WEB_BUNDLE = _REPO_ROOT / "packages" / "sdk-web" / "dist" / "spec-editor-sdk.js"
_HOST_CACHE_MAX = 24
_HOST_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_HOST_CACHE_LOCK = threading.Lock()
_HOST_BUILD_LOCKS: dict[str, threading.Lock] = {}
_HOST_BUILD_LOCKS_GUARD = threading.Lock()
_FRONTEND_CSP_HEADER = (
    "default-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://spec-editor.com; "
    "font-src 'self' data:; "
    "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
    "worker-src 'self' blob:; "
    "connect-src 'self' wss: ws:; "
    "base-uri 'self'; "
    "form-action 'none'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)
_INTERACTIVE_CSP_HEADER = (
    "default-src 'none'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "script-src 'self'; "
    "connect-src 'self' wss: ws:; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'; "
    "object-src 'none'"
)
_CLEANUP_INTERVAL_S = 3600.0
_GRAPH_CACHE_MAX = 32
_GRAPH_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_GRAPH_CACHE_LOCK = threading.Lock()
_EDGE_REL_TYPES = ("derived_from", "depends_on", "implements", "refines")
_CLEANUP_TASK_KEY: web.AppKey[asyncio.Task[None]] = web.AppKey(
    "cleanup_task", asyncio.Task
)
_REDIS_URL_KEY: web.AppKey[str] = web.AppKey("redis_url", str)
_STATS_MCP_KEY: web.AppKey[StatsMcpService] = web.AppKey("stats_mcp", StatsMcpService)


def _client_ip(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        first = forwarded.split(",", 1)[0].strip()
        if first:
            return first
    return (request.remote or "127.0.0.1").strip() or "127.0.0.1"


def _extract_repo_url(raw_bytes: bytes, request: web.Request) -> str:
    header_url = request.headers.get("X-Repo-Url", "").strip()
    if header_url:
        return header_url
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ""
    if isinstance(parsed, dict) and isinstance(parsed.get("repo_url"), str):
        return parsed["repo_url"].strip()
    return ""


async def _handle_landing(_request: web.Request) -> web.Response:
    cfg = get_publish_cloud_config()
    base = cfg.base_url.rstrip("/")
    safe_base = html.escape(base, quote=True)
    title = "Spec Editor Publish Cloud — Share Requirement Models Online"
    description = (
        "Publish and share read-only Spec Editor requirement models with live "
        "Figma-style team viewing, cursors, and interactive diagrams (free 7-day links)."
    )
    safe_desc = html.escape(description, quote=True)
    og_image = "https://spec-editor.com/og-default.png"
    body = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{title}</title>\n"
        f'  <meta name="description" content="{safe_desc}">\n'
        f'  <link rel="canonical" href="{safe_base}/">\n'
        '  <meta name="robots" content="index, follow">\n'
        '  <meta name="theme-color" content="#f1f5f9" media="(prefers-color-scheme: light)">\n'
        '  <meta name="theme-color" content="#0b1120" media="(prefers-color-scheme: dark)">\n'
        '  <link rel="icon" type="image/svg+xml" href="/favicon.svg">\n'
        '  <meta property="og:site_name" content="Spec Editor">\n'
        '  <meta property="og:type" content="website">\n'
        '  <meta property="og:locale" content="en_US">\n'
        f'  <meta property="og:title" content="{title}">\n'
        f'  <meta property="og:description" content="{safe_desc}">\n'
        f'  <meta property="og:url" content="{safe_base}/">\n'
        f'  <meta property="og:image" content="{og_image}">\n'
        '  <meta name="twitter:card" content="summary_large_image">\n'
        f'  <meta name="twitter:title" content="{title}">\n'
        f'  <meta name="twitter:description" content="{safe_desc}">\n'
        f'  <meta name="twitter:image" content="{og_image}">\n'
        '  <link rel="stylesheet" href="/static/team-viewer.css">\n'
        "</head>\n"
        "<body>\n"
        "  <main>\n"
        "    <header>\n"
        "      <h1>Spec Editor Publish Cloud</h1>\n"
        "      <p>Share sanitized read-only model snapshots with live Figma-style team viewing (7-day TTL).</p>\n"
        "    </header>\n"
        "    <section>\n"
        "      <h2>How to publish a model</h2>\n"
        "      <article>\n"
        "        <h3>Web UI</h3>\n"
        "        <p>Click <strong>Share</strong> in the top AppBar of your local Spec Editor UI to get a shareable link immediately.</p>\n"
        "      </article>\n"
        "      <article>\n"
        "        <h3>CLI</h3>\n"
        f"        <pre><code>spec-editor publish -p /path/to/project\n# Endpoint: {safe_base}/api/v1/publish</code></pre>\n"
        "      </article>\n"
        "    </section>\n"
        "    <footer>\n"
        '      <p><a href="https://spec-editor.com/">Spec Editor</a> · '
        '<a href="https://github.com/spec-editor/spec-editor">GitHub</a></p>\n'
        "    </footer>\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )
    return web.Response(
        text=body,
        headers={
            "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": (
                "default-src 'none'; style-src 'self'; img-src 'self' data:; "
                "font-src 'self'; base-uri 'none'; form-action 'none'; "
                "frame-ancestors 'none'; object-src 'none'"
            ),
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_favicon(_request: web.Request) -> web.Response:
    asset = _STATIC_DIR / "favicon.svg"
    if not asset.is_file():
        return web.Response(status=404, text="Not found")
    return web.Response(
        text=asset.read_text(encoding="utf-8"),
        headers={
            "Content-Type": "image/svg+xml; charset=utf-8",
            "Cache-Control": "public, max-age=86400",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_robots(_request: web.Request) -> web.Response:
    cfg = get_publish_cloud_config()
    base = cfg.base_url.rstrip("/")
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /ws/\n"
        "Disallow: /health\n"
        f"Sitemap: {base}/sitemap.xml\n"
    )
    return web.Response(
        text=body,
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_sitemap(_request: web.Request) -> web.Response:
    cfg = get_publish_cloud_config()
    base = html.escape(cfg.base_url.rstrip("/"), quote=True)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"  <url><loc>{base}/</loc></url>\n"
        "</urlset>\n"
    )
    return web.Response(
        text=body,
        headers={
            "Content-Type": "application/xml; charset=utf-8",
            "Cache-Control": "public, max-age=3600",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_health(request: web.Request) -> web.Response:
    cfg = get_publish_cloud_config()
    stats_service = request.app.get(_STATS_MCP_KEY)
    feedback_service = request.app.get(FEEDBACK_RELAY_KEY)
    payload: dict[str, Any] = {
        "status": "ok",
        "service": "publish_cloud",
        "base_url": cfg.base_url,
    }
    if stats_service is not None:
        payload["stats"] = await asyncio.to_thread(stats_service.stats_summary)
    if feedback_service is not None:
        payload["feedback_relay"] = await asyncio.to_thread(feedback_service.summary)
    return web.json_response(payload)


async def _handle_stats_mcp(request: web.Request) -> web.Response:
    stats_service = request.app[_STATS_MCP_KEY]
    raw_body = await request.read()
    auth_header = request.headers.get("Authorization")
    client_ip = _client_ip(request)
    return await asyncio.to_thread(
        dispatch_stats_mcp,
        stats_service,
        raw_body=raw_body,
        auth_header=auth_header,
        client_ip=client_ip,
    )


def _decompress_zstd(raw_bytes: bytes) -> bytes:
    try:
        from compression import zstd  # type: ignore[import-not-found]

        return zstd.decompress(raw_bytes)
    except ImportError:
        import zstandard  # type: ignore[import-not-found]

        return zstandard.ZstdDecompressor().decompress(raw_bytes)


@implements("COM-3233")
async def _handle_publish(request: web.Request) -> web.Response:
    raw_bytes = await request.read()
    # Newer aiohttp auto-decompresses Content-Encoding: gzip / zstd inside request.read().
    # Only decompress manually when the bytes still carry the magic header.
    if raw_bytes[:4] == b"\x28\xb5\x2f\xfd":
        try:
            raw_bytes = await asyncio.to_thread(_decompress_zstd, raw_bytes)
        except Exception:
            return web.json_response(
                {"ok": False, "status": 400, "error": "invalid_zstd"},
                status=400,
            )
    elif raw_bytes[:2] == b"\x1f\x8b":
        try:
            raw_bytes = gzip.decompress(raw_bytes)
        except OSError:
            return web.json_response(
                {"ok": False, "status": 400, "error": "invalid_gzip"},
                status=400,
            )
    repo_url = _extract_repo_url(raw_bytes, request)
    client_ip = _client_ip(request)
    result = await asyncio.to_thread(
        handle_publish_upload, raw_bytes, client_ip, repo_url
    )
    status = int(result.get("status", 200 if result.get("ok") else 400))
    if status in (200, 201) and isinstance(result.get("snapshot_id"), str):
        snap_id = result["snapshot_id"]
        asyncio.create_task(asyncio.to_thread(_get_cached_host_data, snap_id))
    return web.json_response(result, status=status)


@implements("COM-3233")
async def _handle_unpublish(request: web.Request) -> web.Response:
    snapshot_id = request.match_info.get("snapshot_id", "")
    token = (request.headers.get("X-Delete-Token") or "").strip()
    if not token:
        auth = (request.headers.get("Authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
    if not token:
        try:
            body = await request.read()
            if body:
                parsed = json.loads(body.decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(
                    parsed.get("delete_token"), str
                ):
                    token = parsed["delete_token"].strip()
        except (UnicodeDecodeError, ValueError, OSError):
            token = ""
    result = await asyncio.to_thread(handle_unpublish, snapshot_id, token)
    if result.get("ok"):
        with _HOST_CACHE_LOCK:
            _HOST_CACHE.pop(snapshot_id, None)
        with _HOST_BUILD_LOCKS_GUARD:
            _HOST_BUILD_LOCKS.pop(snapshot_id, None)
    status = int(result.get("status", 200 if result.get("ok") else 400))
    return web.json_response(result, status=status)


def _extract_rel_targets(value: Any) -> list[str]:
    targets: list[str] = []
    if isinstance(value, str) and value.strip():
        targets.append(value.strip())
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, str) and item.strip():
                targets.append(item.strip())
            elif isinstance(item, dict):
                tgt = item.get("target") or item.get("id")
                if isinstance(tgt, str) and tgt.strip():
                    targets.append(tgt.strip())
    return targets


def _parse_frontmatter_fast(content: str) -> tuple[dict[str, Any], str]:
    """Parse YAML frontmatter safely, returning ``(metadata, body)``."""
    if not content.startswith("---"):
        return {}, content
    try:
        post = frontmatter.loads(content)
        meta = dict(post.metadata) if isinstance(post.metadata, dict) else {}
        return meta, str(post.content or "")
    except Exception:
        return {}, content


def _parse_methodology_aspects(
    methodology_raw: Any,
) -> tuple[list[str], dict[str, str]]:
    """Return ``(declared_order, titles_by_name)`` from methodology YAML text."""
    if not isinstance(methodology_raw, str) or not methodology_raw.strip():
        return [], {}
    try:
        parsed = yaml.safe_load(methodology_raw)
    except Exception:
        return [], {}
    if not isinstance(parsed, dict):
        return [], {}
    raw_aspects = parsed.get("aspects")
    order: list[str] = []
    titles: dict[str, str] = {}
    if isinstance(raw_aspects, list):
        for item in raw_aspects:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or item.get("id") or "").strip().lower()
            if not name:
                continue
            if name not in order:
                order.append(name)
            title = str(item.get("title") or "").strip()
            if title:
                titles[name] = title
    elif isinstance(raw_aspects, dict):
        for k, v in raw_aspects.items():
            name = str(k).strip().lower()
            if not name:
                continue
            order.append(name)
            if isinstance(v, dict):
                title = str(v.get("title") or "").strip()
                if title:
                    titles[name] = title
    return order, titles


def _build_snapshot_graph(
    snapshot_id: str,
    snapshot: dict[str, Any],
    snap_meta: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build a compact graph payload + on-demand element body map for a snapshot."""
    req_model = snapshot.get("requirements_model")
    raw_elements = req_model.get("elements") if isinstance(req_model, dict) else []
    if not isinstance(raw_elements, list):
        raw_elements = []
    declared_order, aspect_titles = _parse_methodology_aspects(
        req_model.get("methodology") if isinstance(req_model, dict) else None
    )

    nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    elements_map: dict[str, dict[str, Any]] = {}
    aspect_counts: dict[str, int] = {}
    raw_edges: list[tuple[str, str, str]] = []
    deprecated_count = 0

    for entry in raw_elements:
        if not isinstance(entry, dict):
            continue
        rel_path = str(entry.get("path") or "entry")
        path_parts = rel_path.replace("\\", "/").split("/")
        if "_deleted" in path_parts:
            deprecated_count += 1
            continue
        content = str(entry.get("content") or "")
        meta, body = _parse_frontmatter_fast(content)

        status = str(meta.get("status") or "reviewed").strip().lower() or "reviewed"
        if status == "deprecated":
            deprecated_count += 1
            continue

        stem = Path(rel_path).stem
        eid = str(meta.get("id") or entry.get("id") or stem).strip()
        if not eid or eid in node_ids:
            continue

        title = str(meta.get("title") or entry.get("title") or eid).strip()
        default_aspect = (
            path_parts[1]
            if len(path_parts) >= 3 and path_parts[0] == "aspects"
            else (path_parts[0] if len(path_parts) >= 2 else "model")
        )
        aspect = str(meta.get("aspect") or default_aspect).strip().lower() or "model"
        if aspect in ("_deleted", "deleted"):
            deprecated_count += 1
            continue
        element_type = str(meta.get("element_type") or "").strip().lower()
        parent = str(meta.get("parent") or "").strip()

        node_ids.add(eid)
        aspect_counts[aspect] = aspect_counts.get(aspect, 0) + 1
        nodes.append(
            {
                "id": eid,
                "title": title,
                "aspect": aspect,
                "element_type": element_type,
                "status": status,
                "parent": parent,
                "path": rel_path,
            }
        )
        elements_map[eid] = {
            "id": eid,
            "path": rel_path,
            "title": title,
            "status": status,
            "aspect": aspect,
            "element_type": element_type,
            "parent": parent,
            "body": body,
        }

        if parent:
            raw_edges.append((eid, parent, "parent"))
        for rtype in _EDGE_REL_TYPES:
            for tgt in _extract_rel_targets(meta.get(rtype)):
                raw_edges.append((eid, tgt, rtype))
        rels = meta.get("relationships")
        if isinstance(rels, dict):
            for rtype in _EDGE_REL_TYPES:
                for tgt in _extract_rel_targets(rels.get(rtype)):
                    raw_edges.append((eid, tgt, rtype))

    edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()
    for src, tgt, rtype in raw_edges:
        if tgt in node_ids and tgt != src:
            key = (src, tgt, rtype)
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"source": src, "target": tgt, "type": rtype})

    def _aspect_sort_key(name: str) -> tuple[int, str]:
        if name == "sources":
            return (-1, name)
        if name == "implementation":
            return (1_000_000, name)
        if name in declared_order:
            return (declared_order.index(name), name)
        return (100_000, name)

    aspects = [
        {
            "name": name,
            "title": aspect_titles.get(name) or name.replace("_", " ").title(),
            "count": aspect_counts[name],
        }
        for name in sorted(aspect_counts.keys(), key=_aspect_sort_key)
    ]
    repo_url = str((snap_meta or {}).get("repo_url") or snapshot.get("repo_url") or "")
    expires_at = str((snap_meta or {}).get("expires_at") or "")
    return {
        "meta": {
            "snapshot_id": snapshot_id,
            "repo_url": repo_url,
            "expires_at": expires_at,
            "node_count": len(nodes),
            "edge_count": len(edges),
            "deprecated_count": deprecated_count,
        },
        "aspects": aspects,
        "nodes": nodes,
        "edges": edges,
        "elements_map": elements_map,
    }


def _get_cached_graph(snapshot_id: str) -> tuple[int, dict[str, Any]]:
    with _GRAPH_CACHE_LOCK:
        cached = _GRAPH_CACHE.get(snapshot_id)
        if cached is not None:
            _GRAPH_CACHE.move_to_end(snapshot_id)
            return 200, cached

    cfg = get_publish_cloud_config()
    now_utc = ensure_utc(cfg.clock())
    expired = cfg.store.get_expired_record(snapshot_id)
    meta = cfg.store.get_metadata(snapshot_id)
    if expired is not None:
        return 410, {"ok": False, "error": "link_expired", "snapshot_id": snapshot_id}
    snapshot = cfg.store.get_snapshot(snapshot_id, now_utc=now_utc)
    if snapshot is None:
        status = 410 if meta is not None else 404
        code = "link_expired" if meta is not None else "not_found"
        return status, {"ok": False, "error": code, "snapshot_id": snapshot_id}

    built = _build_snapshot_graph(snapshot_id, snapshot, meta)
    with _GRAPH_CACHE_LOCK:
        _GRAPH_CACHE[snapshot_id] = built
        _GRAPH_CACHE.move_to_end(snapshot_id)
        while len(_GRAPH_CACHE) > _GRAPH_CACHE_MAX:
            _GRAPH_CACHE.popitem(last=False)
    return 200, built


def _get_cached_host_data(snapshot_id: str) -> tuple[int, dict[str, Any]]:
    with _HOST_CACHE_LOCK:
        cached = _HOST_CACHE.get(snapshot_id)
        if cached is not None:
            _HOST_CACHE.move_to_end(snapshot_id)
            return 200, cached

    with _HOST_BUILD_LOCKS_GUARD:
        build_lock = _HOST_BUILD_LOCKS.get(snapshot_id)
        if build_lock is None:
            build_lock = threading.Lock()
            _HOST_BUILD_LOCKS[snapshot_id] = build_lock

    with build_lock:
        with _HOST_CACHE_LOCK:
            cached = _HOST_CACHE.get(snapshot_id)
            if cached is not None:
                _HOST_CACHE.move_to_end(snapshot_id)
                return 200, cached

        cfg = get_publish_cloud_config()
        now_utc = ensure_utc(cfg.clock())
        expired = cfg.store.get_expired_record(snapshot_id)
        meta = cfg.store.get_metadata(snapshot_id)
        if expired is not None:
            return 410, {
                "ok": False,
                "error": "link_expired",
                "snapshot_id": snapshot_id,
            }
        snapshot = cfg.store.get_snapshot(snapshot_id, now_utc=now_utc)
        if snapshot is None:
            status = 410 if meta is not None else 404
            code = "link_expired" if meta is not None else "not_found"
            return status, {"ok": False, "error": code, "snapshot_id": snapshot_id}

        built = build_host_snapshot(snapshot_id, snapshot, meta)
        with _HOST_CACHE_LOCK:
            _HOST_CACHE[snapshot_id] = built
            _HOST_CACHE.move_to_end(snapshot_id)
            while len(_HOST_CACHE) > _HOST_CACHE_MAX:
                _HOST_CACHE.popitem(last=False)
        return 200, built


def _content_type_for_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".wasm":
        return "application/wasm"
    if suffix in (".js", ".mjs"):
        return "application/javascript; charset=utf-8"
    if suffix == ".css":
        return "text/css; charset=utf-8"
    if suffix == ".json":
        return "application/json; charset=utf-8"
    if suffix == ".svg":
        return "image/svg+xml; charset=utf-8"
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _serve_safe_file(base_dir: Path, rel_path: str, cache_control: str) -> web.Response:
    base_resolved = base_dir.resolve()
    target = (base_resolved / rel_path).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError:
        return web.Response(status=403, text="Forbidden")
    if not target.is_file():
        return web.Response(status=404, text="Not found")
    return web.Response(
        body=target.read_bytes(),
        headers={
            "Content-Type": _content_type_for_path(target),
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_next_static(request: web.Request) -> web.Response:
    tail = request.match_info.get("tail", "")
    return _serve_safe_file(
        _FRONTEND_OUT_DIR / "_next", tail, "public, max-age=31536000, immutable"
    )


async def _handle_atlas_plugin_asset(request: web.Request) -> web.Response:
    name = request.match_info.get("name", "")
    if name == "manifest.json":
        manifest_path = _ATLAS_PLUGIN_DIR / "manifest.json"
        if not manifest_path.is_file():
            return web.Response(status=404, text="Not found")
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        if isinstance(data.get("entry"), str) and not data["entry"].startswith(
            ("/", "http")
        ):
            data["entry"] = f"/api/plugins/atlas/{data['entry']}"
        if isinstance(data.get("styles"), list):
            data["styles"] = [
                f"/api/plugins/atlas/{s}"
                if isinstance(s, str) and not s.startswith(("/", "http"))
                else s
                for s in data["styles"]
            ]
        return web.json_response(
            data,
            headers={
                "Cache-Control": "public, max-age=300",
                "X-Content-Type-Options": "nosniff",
            },
        )
    return _serve_safe_file(_ATLAS_PLUGIN_DIR, name, "public, max-age=3600")


async def _handle_snapshot_bootstrap_js(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    js_id = json.dumps(snapshot_id)
    base_js = json.dumps(f"/api/v1/snapshots/{snapshot_id}/host")
    script = (
        f"window.__SPEC_EDITOR_MCP_BASE__={base_js};\n"
        f"window.__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__={js_id};\n"
        "window.__SPEC_EDITOR_UNAUTHORIZED_VIEW__=true;\n"
        "(function(){"
        "var p=new URLSearchParams(window.location.search);"
        'p.set("time","design");'
        'p.set("media","image");'
        'p.set("view","atlas");'
        'if(!p.get("window"))p.set("window","24h");'
        'var next=window.location.pathname+"?"+p.toString();'
        "if(next!==window.location.pathname+window.location.search){"
        'window.history.replaceState(null,"",next);'
        "}"
        "})();\n"
    )
    return web.Response(
        text=script,
        headers={
            "Content-Type": "application/javascript; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


async def _handle_host_capabilities(_request: web.Request) -> web.Response:
    plugins: list[dict[str, Any]] = []
    if (_ATLAS_PLUGIN_DIR / "manifest.json").is_file():
        plugins.append(
            {
                "name": "atlas",
                "version": "0.2.0",
                "features": ["chrome"],
                "ui": {"manifest_url": "/api/plugins/atlas/manifest.json"},
            }
        )
    return web.json_response({"core": {"version": "2.3.1"}, "plugins": plugins})


async def _handle_host_update(_request: web.Request) -> web.Response:
    return web.json_response(
        {
            "installed": "2.3.1",
            "newer": None,
            "notes_url": None,
            "running_work": [],
            "state": "idle",
        }
    )


async def _handle_host_events(_request: web.Request) -> web.Response:
    return web.Response(status=204)


async def _handle_host_archivable_sources(_request: web.Request) -> web.Response:
    return web.json_response({"items": [], "count": 0})


async def _handle_host_funnel_ui_view(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "enabled": False, "read_only": True})


async def _handle_host_snapshot(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    status, host_data = await asyncio.to_thread(_get_cached_host_data, snapshot_id)
    if status != 200:
        return web.json_response(host_data, status=status)
    body = json.dumps(host_data["flat_snapshot"], ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "private, max-age=60",
    }
    if (
        "gzip" in request.headers.get("Accept-Encoding", "").lower()
        and len(body) > 1024
    ):
        body = gzip.compress(body, compresslevel=5)
        headers["Content-Encoding"] = "gzip"
    return web.Response(status=200, body=body, headers=headers)


async def _handle_host_element(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    element_id = request.match_info["element_id"]
    status, host_data = await asyncio.to_thread(_get_cached_host_data, snapshot_id)
    if status != 200:
        return web.json_response(host_data, status=status)
    detail = host_data["elements_by_id"].get(element_id)
    if detail is None:
        return web.json_response(
            {"ok": False, "error": "element_not_found", "element_id": element_id},
            status=404,
        )
    return web.json_response(
        {
            "id": detail["id"],
            "title": detail["title"],
            "aspect": detail["aspect"],
            "elementType": detail["elementType"],
            "status": detail["status"],
            "frontMatter": detail["frontMatter"],
            "text": detail["text"],
        }
    )


async def _handle_host_mcp(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    try:
        rpc_body = await request.json()
    except Exception:
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            },
            status=400,
        )
    if not isinstance(rpc_body, dict):
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            },
            status=400,
        )
    method = str(rpc_body.get("method") or "")
    if method in ("initialize", "notifications/initialized", "tools/list"):
        return web.json_response(handle_readonly_mcp_rpc({}, rpc_body))

    status, host_data = await asyncio.to_thread(_get_cached_host_data, snapshot_id)
    if status != 200:
        return web.json_response(host_data, status=status)
    resp = await asyncio.to_thread(handle_readonly_mcp_rpc, host_data, rpc_body)
    body = json.dumps(resp, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if (
        "gzip" in request.headers.get("Accept-Encoding", "").lower()
        and len(body) > 2048
    ):
        body = gzip.compress(body, compresslevel=5)
        headers["Content-Encoding"] = "gzip"
    return web.Response(status=200, body=body, headers=headers)


@implements("COM-3234")
async def _handle_render_snapshot(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    if request.query.get("static") == "1":
        status, headers, html_body = await asyncio.to_thread(
            render_published_snapshot, snapshot_id
        )
        return web.Response(status=status, text=html_body, headers=headers)

    cfg = get_publish_cloud_config()
    now_utc = ensure_utc(cfg.clock())
    if not cfg.store.is_link_active(snapshot_id, now_utc=now_utc):
        status, headers, html_body = await asyncio.to_thread(
            render_published_snapshot, snapshot_id
        )
        return web.Response(status=status, text=html_body, headers=headers)

    og = await asyncio.to_thread(render_opengraph_preview, snapshot_id)
    og_html = _render_og_meta_tags(og)
    title = html.escape(og.get("og:title", "Spec Editor Atlas Viewer"), quote=True)
    safe_desc = html.escape(og.get("og:description", ""), quote=True)
    safe_url = html.escape(og.get("og:url", ""), quote=True)
    safe_id = html.escape(snapshot_id, quote=True)
    extra_meta = []
    if safe_desc:
        extra_meta.append(f'<meta name="description" content="{safe_desc}">')
    extra_meta.append('<meta name="robots" content="noindex, nofollow">')
    if safe_url:
        extra_meta.append(f'<link rel="canonical" href="{safe_url}">')
    extra_meta.extend(
        [
            '<meta name="theme-color" content="#f1f5f9" media="(prefers-color-scheme: light)">',
            '<meta name="theme-color" content="#0b1120" media="(prefers-color-scheme: dark)">',
            '<link rel="icon" type="image/svg+xml" href="/favicon.svg">',
        ]
    )
    extra_meta_html = "\n    ".join(extra_meta)

    frontend_index = _FRONTEND_OUT_DIR / "index.html"
    if frontend_index.is_file():
        index_html = frontend_index.read_text(encoding="utf-8")
        index_html = _re.sub(
            r"<title[^>]*>.*?</title>",
            f"<title>{title}</title>",
            index_html,
            count=1,
            flags=_re.DOTALL | _re.IGNORECASE,
        )
        index_html = _re.sub(
            r'<link[^>]+rel="icon"[^>]*>',
            "",
            index_html,
            count=1,
            flags=_re.IGNORECASE,
        )
        inject = (
            f'<script src="/s/{safe_id}/bootstrap.js"></script>'
            f"{extra_meta_html}"
            f"{og_html}"
        )
        index_html = index_html.replace("<head>", f"<head>{inject}", 1)
        return web.Response(
            status=200,
            text=index_html,
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Content-Security-Policy": _FRONTEND_CSP_HEADER,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
            },
        )

    shell = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "  <head>\n"
        '    <meta charset="utf-8">\n'
        '    <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"    <title>{title}</title>\n"
        f"    {extra_meta_html}\n"
        f"    {og_html}\n"
        '    <link rel="stylesheet" href="/static/team-viewer.css">\n'
        "  </head>\n"
        '  <body class="se-atlas-body">\n'
        f'    <div id="se-atlas-root" data-snapshot-id="{safe_id}">'
        '<div class="se-boot">Loading model atlas…</div>'
        "</div>\n"
        f'    <noscript><p>JavaScript is disabled. <a href="/s/{safe_id}?static=1">View static HTML snapshot</a>.</p></noscript>\n'
        f'    <script defer src="/static/team-viewer.js" data-snapshot-id="{safe_id}"></script>\n'
        "  </body>\n"
        "</html>\n"
    )
    return web.Response(
        status=200,
        text=shell,
        headers={
            "Content-Type": "text/html; charset=utf-8",
            "Content-Security-Policy": _INTERACTIVE_CSP_HEADER,
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
        },
    )


@implements("COM-3234")
async def _handle_snapshot_graph(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    status, payload = await asyncio.to_thread(_get_cached_graph, snapshot_id)
    if status != 200:
        return web.json_response(payload, status=status)
    body = json.dumps(
        {
            "ok": True,
            "meta": payload["meta"],
            "aspects": payload["aspects"],
            "nodes": payload["nodes"],
            "edges": payload["edges"],
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "private, max-age=60",
    }
    if (
        "gzip" in request.headers.get("Accept-Encoding", "").lower()
        and len(body) > 1024
    ):
        body = gzip.compress(body, compresslevel=5)
        headers["Content-Encoding"] = "gzip"
    return web.Response(status=200, body=body, headers=headers)


@implements("COM-3234")
async def _handle_snapshot_element(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    element_id = request.match_info["element_id"]
    status, payload = await asyncio.to_thread(_get_cached_graph, snapshot_id)
    if status != 200:
        return web.json_response(payload, status=status)
    item = payload["elements_map"].get(element_id)
    if item is None:
        return web.json_response(
            {"ok": False, "error": "element_not_found", "element_id": element_id},
            status=404,
        )
    rendered_html = (
        sanitize_markdown_to_html(item["body"])
        if item["body"].strip()
        else "<p><em>No description body.</em></p>"
    )
    return web.json_response(
        {
            "ok": True,
            "id": item["id"],
            "path": item["path"],
            "title": item["title"],
            "status": item["status"],
            "aspect": item["aspect"],
            "element_type": item["element_type"],
            "parent": item["parent"],
            "html": rendered_html,
        }
    )


async def _handle_static_asset(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    if name not in ("team-viewer.js", "team-viewer.css", "favicon.svg"):
        return web.Response(status=404, text="Not found")
    asset = _STATIC_DIR / name
    if not asset.is_file():
        return web.Response(status=404, text="Not found")
    if name.endswith(".js"):
        content_type = "application/javascript; charset=utf-8"
        cache_control = "public, max-age=300"
    elif name.endswith(".css"):
        content_type = "text/css; charset=utf-8"
        cache_control = "public, max-age=300"
    else:
        content_type = "image/svg+xml; charset=utf-8"
        cache_control = "public, max-age=86400"
    return web.Response(
        text=asset.read_text(encoding="utf-8"),
        headers={
            "Content-Type": content_type,
            "Cache-Control": cache_control,
            "X-Content-Type-Options": "nosniff",
        },
    )


@implements("COM-3234")
async def _handle_snapshot_json(request: web.Request) -> web.Response:
    snapshot_id = request.match_info["snapshot_id"]
    cfg = get_publish_cloud_config()
    now_utc = ensure_utc(cfg.clock())

    expired = cfg.store.get_expired_record(snapshot_id)
    meta = cfg.store.get_metadata(snapshot_id)
    if expired is not None:
        return web.json_response(
            {"ok": False, "error": "link_expired", "snapshot_id": snapshot_id},
            status=410,
        )
    snapshot = cfg.store.get_snapshot(snapshot_id, now_utc=now_utc)
    if snapshot is None:
        status = 410 if meta is not None else 404
        code = "link_expired" if meta is not None else "not_found"
        return web.json_response(
            {"ok": False, "error": code, "snapshot_id": snapshot_id},
            status=status,
        )
    return web.json_response(
        {
            "ok": True,
            "snapshot_id": snapshot_id,
            "meta": meta or {},
            "snapshot": snapshot,
        }
    )


@implements("COM-3241")
async def _handle_ws_room(request: web.Request) -> web.WebSocketResponse:
    snapshot_id = request.match_info["snapshot_id"]
    session_id = request.query.get("session_id", "").strip() or uuid.uuid4().hex
    ws = web.WebSocketResponse(heartbeat=30.0)
    await ws.prepare(request)

    loop = asyncio.get_running_loop()
    outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def _enqueue(_channel: str, event: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(outbox.put_nowait, event)

    channel = room_channel(snapshot_id)
    bus = get_room_event_bus()
    stop_event = threading.Event()
    unsubscribe: Any = None
    sub_bus: RedisEventBus | None = None

    if hasattr(bus, "add_subscriber"):
        unsubscribe = bus.add_subscriber(channel, _enqueue)
    else:
        redis_url = request.app.get(_REDIS_URL_KEY, "")
        if redis_url:
            sub_bus = RedisEventBus(redis_url, prefix=ROOM_CHANNEL_PREFIX)
            target_bus = sub_bus
        else:
            target_bus = bus

        def _pump_redis() -> None:
            try:
                for ch, ev in target_bus.subscribe(channel):
                    if stop_event.is_set():
                        break
                    _enqueue(ch, ev)
            except Exception:
                if not stop_event.is_set():
                    _logger.debug("room_subscriber_stopped", exc_info=True)

        threading.Thread(
            target=_pump_redis, name=f"room-sub-{session_id[:8]}", daemon=True
        ).start()

    async def _sender() -> None:
        while True:
            event = await outbox.get()
            if ws.closed:
                break
            await ws.send_json(event)

    sender_task: asyncio.Task[None] | None = None
    try:
        join_result = join_published_room(snapshot_id, session_id)
        if not join_result.get("ok"):
            await ws.send_json({"type": "error", **join_result})
            await ws.close(
                code=1008,
                message=str(join_result.get("error", "denied")).encode("utf-8"),
            )
            return ws

        await ws.send_json({"type": "joined", **join_result})
        sender_task = asyncio.create_task(_sender())

        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                except json.JSONDecodeError:
                    await ws.send_json({"ok": False, "error": "invalid_json"})
                    continue
                if not isinstance(data, dict):
                    await ws.send_json({"ok": False, "error": "invalid_payload"})
                    continue
                event_type = str(
                    data.get("event_type") or data.get("type") or ""
                ).strip()
                payload = data.get("payload")
                if not isinstance(payload, dict):
                    payload = {}
                result = publish_room_event(
                    snapshot_id, session_id, event_type, payload
                )
                if not result.get("ok"):
                    await ws.send_json({"type": "error", **result})
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        stop_event.set()
        if sender_task is not None:
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass
        if callable(unsubscribe):
            unsubscribe()
        if sub_bus is not None:
            try:
                sub_bus.close()
            except Exception:
                pass
        leave_published_room(snapshot_id, session_id)

    return ws


async def _cleanup_loop() -> None:
    while True:
        try:
            now_utc = ensure_utc(get_publish_cloud_config().clock())
            await asyncio.to_thread(cleanup_expired_snapshots, now_utc)
        except Exception:
            _logger.warning("publish_cloud_cleanup_failed", exc_info=True)
        await asyncio.sleep(_CLEANUP_INTERVAL_S)


async def _on_startup(app: web.Application) -> None:
    app[_CLEANUP_TASK_KEY] = asyncio.create_task(_cleanup_loop())


async def _on_cleanup(app: web.Application) -> None:
    task = app.get(_CLEANUP_TASK_KEY)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@implements("COM-3233", "COM-3234", "COM-3241")
def create_app(
    *,
    redis_url: str = "",
    stats_config: StatsMcpConfig | None = None,
    feedback_config: FeedbackRelayConfig | None = None,
) -> web.Application:
    """Create the aiohttp application for the Hosted Publish Cloud Service."""
    app = web.Application(client_max_size=64 * 1024 * 1024)
    clean_redis_url = redis_url.strip()
    app[_REDIS_URL_KEY] = clean_redis_url
    cfg = get_publish_cloud_config()
    resolved_stats_config = stats_config or StatsMcpConfig.from_env(
        fallback_publish_dir=cfg.store.root_dir
    )
    app[_STATS_MCP_KEY] = StatsMcpService(
        resolved_stats_config,
        redis_url=clean_redis_url,
    )
    resolved_feedback_config = feedback_config or FeedbackRelayConfig.from_env(
        fallback_dir=cfg.store.root_dir,
        base_url=cfg.base_url,
    )
    app[FEEDBACK_RELAY_KEY] = FeedbackRelayService(resolved_feedback_config)
    register_feedback_relay_routes(app, sdk_bundle_path=_SDK_WEB_BUNDLE)
    app.router.add_get("/", _handle_landing)
    app.router.add_get("/favicon.svg", _handle_favicon)
    app.router.add_get("/favicon.ico", _handle_favicon)
    app.router.add_get("/robots.txt", _handle_robots)
    app.router.add_get("/sitemap.xml", _handle_sitemap)
    app.router.add_get("/health", _handle_health)
    app.router.add_post("/api/v1/stats/mcp", _handle_stats_mcp)
    app.router.add_post("/api/v1/publish", _handle_publish)
    app.router.add_post("/publish", _handle_publish)
    app.router.add_get("/s/{snapshot_id}", _handle_render_snapshot)
    app.router.add_get("/s/{snapshot_id}/bootstrap.js", _handle_snapshot_bootstrap_js)
    app.router.add_get("/_next/{tail:.*}", _handle_next_static)
    app.router.add_get("/api/plugins/atlas/{name}", _handle_atlas_plugin_asset)
    app.router.add_get("/api/events", _handle_host_events)
    app.router.add_get("/api/funnel/ui-view", _handle_host_funnel_ui_view)
    app.router.add_post("/api/funnel/ui-view", _handle_host_funnel_ui_view)
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/plugins/atlas/{name}",
        _handle_atlas_plugin_asset,
    )

    def _make_atlas_root_handler(filename: str):
        async def _handler(_req: web.Request) -> web.Response:
            return _serve_safe_file(_ATLAS_PLUGIN_DIR, filename, "public, max-age=3600")

        return _handler

    for _atlas_file in (
        "atlas.js",
        "atlas.css",
        "atlas.worker.js",
        "core.worker.js",
        "viz_core_bg.wasm",
        "pcm.worklet.js",
        "whisper.worker.js",
    ):
        app.router.add_get(f"/{_atlas_file}", _make_atlas_root_handler(_atlas_file))
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/capabilities", _handle_host_capabilities
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/update", _handle_host_update
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/events", _handle_host_events
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/model/archivable-sources",
        _handle_host_archivable_sources,
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/api/model/archivable-sources",
        _handle_host_archivable_sources,
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/funnel/ui-view",
        _handle_host_funnel_ui_view,
    )
    app.router.add_post(
        "/api/v1/snapshots/{snapshot_id}/host/funnel/ui-view",
        _handle_host_funnel_ui_view,
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/model/snapshot", _handle_host_snapshot
    )
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/host/api/model/element/{element_id}",
        _handle_host_element,
    )
    app.router.add_post("/api/v1/snapshots/{snapshot_id}/host/mcp", _handle_host_mcp)
    app.router.add_get("/static/{name}", _handle_static_asset)
    app.router.add_get("/api/v1/snapshots/{snapshot_id}", _handle_snapshot_json)
    app.router.add_delete("/api/v1/snapshots/{snapshot_id}", _handle_unpublish)
    app.router.add_post("/api/v1/snapshots/{snapshot_id}/unpublish", _handle_unpublish)
    app.router.add_get("/api/v1/snapshots/{snapshot_id}/graph", _handle_snapshot_graph)
    app.router.add_get(
        "/api/v1/snapshots/{snapshot_id}/element/{element_id}", _handle_snapshot_element
    )
    app.router.add_get("/ws/rooms/{snapshot_id}", _handle_ws_room)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


def main(argv: list[str] | None = None) -> None:
    """CLI entry point: ``python -m plugins.publish_cloud.server``."""
    parser = argparse.ArgumentParser(description="Hosted Publish Cloud Service")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8090")))
    parser.add_argument(
        "--base-url",
        default=os.environ.get("SPEC_EDITOR_PUBLISH_BASE_URL", DEFAULT_BASE_URL),
    )
    parser.add_argument(
        "--storage-dir",
        default=os.environ.get("SPEC_EDITOR_PUBLISH_STORAGE_DIR", ""),
    )
    parser.add_argument(
        "--priors-storage-dir",
        default=os.environ.get("SPEC_EDITOR_PRIORS_STORAGE_DIR", ""),
    )
    parser.add_argument(
        "--feedback-storage-dir",
        default=os.environ.get("SPEC_EDITOR_FEEDBACK_STORAGE_DIR", ""),
    )
    parser.add_argument(
        "--redis-url",
        default=os.environ.get("SPEC_EDITOR_PUBLISH_REDIS_URL", ""),
    )
    parser.add_argument(
        "--max-payload-mb",
        type=int,
        default=int(os.environ.get("SPEC_EDITOR_PUBLISH_MAX_PAYLOAD_MB", "0") or "0"),
    )
    args = parser.parse_args(argv)

    storage_dir = Path(args.storage_dir) if args.storage_dir.strip() else None
    quota_policy = None
    if args.max_payload_mb > 0:
        mb = args.max_payload_mb
        quota_policy = PublishQuotaPolicy(
            max_payload_bytes=mb * 1024 * 1024,
            max_bytes_per_ip=max(20, mb * 4) * 1024 * 1024,
            max_bytes_per_repo=max(10, mb * 2) * 1024 * 1024,
        )
    configure_publish_cloud(
        storage_dir=storage_dir,
        base_url=args.base_url,
        quota_policy=quota_policy,
    )

    redis_url = args.redis_url.strip()
    if redis_url:
        os.environ["SPEC_EDITOR_PUBLISH_REDIS_URL"] = redis_url
        configure_room_event_bus(RedisEventBus(redis_url, prefix=ROOM_CHANNEL_PREFIX))

    logging.basicConfig(level=logging.INFO)
    _logger.info(
        "starting publish_cloud on http://%s:%s (base_url=%s, redis=%s)",
        args.host,
        args.port,
        args.base_url,
        "enabled" if redis_url else "in-memory",
    )
    stats_config = StatsMcpConfig.from_env(
        storage_dir=args.priors_storage_dir.strip() or None,
        fallback_publish_dir=storage_dir,
    )
    feedback_config = FeedbackRelayConfig.from_env(
        storage_dir=args.feedback_storage_dir.strip() or None,
        fallback_dir=storage_dir,
        base_url=args.base_url,
    )
    web.run_app(
        create_app(
            redis_url=redis_url,
            stats_config=stats_config,
            feedback_config=feedback_config,
        ),
        host=args.host,
        port=args.port,
        print=None,
    )


if __name__ == "__main__":
    main()
