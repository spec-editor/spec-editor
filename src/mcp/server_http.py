"""HTTP transport handler for the MCP server."""

from __future__ import annotations

import asyncio as _asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.config import get_logger
from src.hooks import PluginRoute, RouteContext, RouteResponse
from src.mcp.server_constants import (
    _FILES_ROOTS,
    _FILES_VIDEO_CONTENT_TYPES,
    _PLUGIN_MANIFEST_RE,
    _PLUGIN_STATIC_CONTENT_TYPES,
    _PLUGIN_STATIC_RE,
    _session_header,
)
from src.mcp.server_helpers import (
    _build_capabilities_payload,
    _build_server_facade,
    _files_list_tree,
    _files_resolve_path,
    _files_root_dir,
    _find_plugin_by_manifest_name,
    _log_perf,
    _match_plugin_route,
    _maybe_gzip,
    _openai_api_config,
    _planka_token,
    _rewrite_manifest_urls,
    _servable_plugin_static_dir,
    _server_attr,
)
from src.tracing import implements, implements_module

if TYPE_CHECKING:
    from src.mcp.server import MCPHandler

implements_module(
    "COM-2932",
    note="HTTP transport (_MCPHTTPHandler) extracted from src/mcp/server.py.",
)

_PUBLISH_PROGRESS: dict[str, dict[str, Any]] = {}
_PUBLISH_PROGRESS_LOCK = threading.Lock()


def _set_publish_progress(
    project_dir: Path, *, active: bool, percent: int, stage: str
) -> None:
    with _PUBLISH_PROGRESS_LOCK:
        _PUBLISH_PROGRESS[str(project_dir)] = {
            "active": active,
            "percent": max(0, min(100, int(percent))),
            "stage": stage,
        }


def _get_publish_progress(project_dir: Path) -> dict[str, Any]:
    with _PUBLISH_PROGRESS_LOCK:
        cur = _PUBLISH_PROGRESS.get(str(project_dir))
        if cur is None:
            return {"active": False, "percent": 0, "stage": "idle"}
        return dict(cur)


logger = get_logger("src.mcp.server")

# ======================================================================
# HTTP transport
# ======================================================================
#
# Plugin-owned HTTP ingress routes that used to be hardcoded here (and
# their auth/validation helpers) are now registered by a plugin instead —
# see docs/PLUGINS.md and SpecEditorPlugin.register_http_routes().


@implements("AE-001")
class _MCPHTTPHandler(BaseHTTPRequestHandler):
    """HTTP request handler for MCP JSON-RPC over POST /mcp."""

    mcp_handler: MCPHandler = None  # type: ignore[assignment]
    ui_port: int | None = None  # the project's web UI port (registry record)

    def log_message(self, format, *args):
        pass  # Suppress HTTP server logs to stderr

    def _allowed_origins(self) -> set[str]:
        port = type(self).ui_port
        if port is None:
            return set()
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    @implements("COM-2251")
    def parse_request(self) -> bool:
        """Refuse a foreign Origin with 403 before any route or tool runs.

        Covers normal requests, preflight OPTIONS and the SSE route; requests
        without an Origin header are unaffected.


        """
        if not super().parse_request():
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self._allowed_origins():
            self.send_error(403, "Origin not allowed")
            return False
        return True

    @implements("COM-2251", note="never a wildcard: echo the allowed request origin.")
    def send_header(self, keyword, value):

        if keyword.lower() == "access-control-allow-origin":
            origin = self.headers.get("Origin") if self.headers else None
            if origin is None:
                return
            value = origin
        super().send_header(keyword, value)

    @implements("COM-2057", note="EventSource carries the project key as")
    def do_GET(self):
        """Serve SSE /events, MCP health check, /capabilities, plugin
        manifest/static assets, a plugin-registered route (several
        core-hardcoded routes now live on a plugin's own registered
        routes instead — see docs/PLUGINS.md), or (fallback) Planka."""
        path_only = self.path.split("?", 1)[0]

        # `?project=`, so /events is matched on the path, not the full URL.
        if path_only == "/events":
            self._handle_sse()
        elif path_only == "/api/model/events":
            self._handle_sse(channel="model")
        elif self.path == "/mcp":
            self._handle_mcp_get()
        elif path_only == "/capabilities":
            self._handle_capabilities()
        elif path_only == "/v1/models":
            self._handle_models()
        elif path_only == "/files/tree":
            self._handle_files_tree()
        elif path_only == "/files/content":
            self._handle_files_content()
        elif path_only == "/files/stream":
            self._handle_files_stream()
        elif path_only == "/api/publish/status":
            self._handle_publish_status()
        elif path_only == "/api/publish/progress":
            self._handle_publish_progress()
        elif path_only == "/api/model/snapshot":
            self._handle_model_snapshot()
        elif path_only == "/api/model/archivable-sources":
            self._handle_model_archivable_sources()
        elif path_only == "/api/atlas/speech/status":
            self._send_json(200, self.server.atlas_speech.status())
        elif path_only.startswith("/api/model/element/"):
            self._handle_model_element(path_only[len("/api/model/element/") :])
        elif path_only.startswith("/api/v1/elements/"):
            self._handle_public_api_element(path_only[len("/api/v1/elements/") :])
        elif _PLUGIN_MANIFEST_RE.match(path_only):
            self._handle_plugin_manifest(_PLUGIN_MANIFEST_RE.match(path_only).group(1))
        elif _PLUGIN_STATIC_RE.match(path_only):
            match = _PLUGIN_STATIC_RE.match(path_only)
            self._handle_plugin_static(match.group(1), match.group(2))
        else:
            match_route = _server_attr("_match_plugin_route", _match_plugin_route)
            plugin_route = match_route("GET", self.path)
            if plugin_route is not None:
                self._dispatch_plugin_route(plugin_route)
            else:
                self._handle_planka_proxy()

    def _handle_mcp_get(self):
        """Health check / SSE negotiation for MCP Streamable HTTP."""
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(b"ok")

    @implements("COM-1510")
    def _handle_sse(self, channel: str = "events"):
        """Set up SSE stream for real-time push notifications.

        ``channel="model"`` serves GET /api/model/events, the revisioned
        patch/reload stream (stream_model_events).


        """
        handler = self.mcp_handler
        if handler is None:
            self.send_error(500, "MCP handler not initialized")
            return

        from urllib.parse import parse_qs, urlparse

        hub_key = handler.sse_hub.project_key
        wanted = parse_qs(urlparse(self.path).query).get("project", [""])[0]
        if not handler.check_project_key(wanted or None):
            self.send_error(403, "foreign project key")
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("X-Accel-Buffering", "no")
        if hub_key:
            self.send_header("X-Project-Key", hub_key)
        self.end_headers()

        import threading

        stop_event = threading.Event()

        def write_fn(data: bytes) -> None:
            try:
                self.wfile.write(data)
                self.wfile.flush()
            except (BrokenPipeError, OSError, ConnectionResetError):
                stop_event.set()

        from src.mcp.sse import stream_sse_events

        stream_sse_events(
            handler.sse_hub,
            write_fn,
            stop_event,
            hub_key,
            channel,
            self.headers.get("Last-Event-ID"),
        )

    def _write_json_error(self, status: int, message: str, err_type: str) -> None:
        """OpenAI-format error body: ``{"error": {"message", "type"}}``."""
        body = json.dumps({"error": {"message": message, "type": err_type}}).encode(
            "utf-8"
        )
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    @implements("COM-124")
    def _handle_models(self):
        """GET /v1/models — OpenAI-compatible model listing.



        Lists the same ``openai_api.agents`` this project's
        ``/v1/chat/completions`` accepts as ``model``. Off (404) under the
        same ``openai_api: {enabled: true}`` gate as the chat endpoint —
        see ``_openai_api_config``.
        """
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            handler._state.get("project_path")
            if handler is not None and getattr(handler, "_state", None)
            else None
        )
        config = _server_attr("_openai_api_config", _openai_api_config)(project_path)

        if not config["enabled"]:
            self._write_json_error(404, "This endpoint is disabled.", "not_found_error")
            return

        from src.mcp.openai_adapter import agents_to_openai_models_list

        self._send_json(200, agents_to_openai_models_list(config["agents"]))

    @implements("COM-1521", note="access follows COM-563 and COM-1361: a public API")
    def _model_route_state(self) -> dict | None:
        """Project state for the /api/model/* routes, or None once answered.


        key names its project; a request without one (the web UI's atlas host
        bridge, REQ-164) addresses the engine's own project under
        check_project_key; a foreign X-Project-Key gets 403 project_mismatch.
        """
        from src.mcp.public_api import (
            PublicApiAccessDeniedError,
            authorize_public_api_request,
        )

        auth_header = self.headers.get("Authorization", "")
        key = auth_header[len("Bearer ") :] if auth_header.startswith("Bearer ") else ""
        key = key or self.headers.get("X-Api-Key", "")
        handler = getattr(self, "mcp_handler", None)
        if handler is None:
            self._send_json(500, {"error": "server_not_initialized"})
            return None
        if key:
            try:
                return handler._get_state(authorize_public_api_request(key))
            except PublicApiAccessDeniedError:
                self._send_json(401, {"error": "access_denied"})
                return None
        if handler._project_path is None:
            self._send_json(401, {"error": "access_denied"})
            return None
        if not handler.check_project_key(self.headers.get("X-Project-Key") or None):
            self._send_json(403, {"error": "project_mismatch"})
            return None
        return handler._get_state(str(handler._project_path))

    @implements("COM-1521")
    def _handle_model_snapshot(self):
        """GET /api/model/snapshot — HostSnapshot v2, gzip, ETag = storage revision.


        Serve_model_snapshot: the engine's one project (COM-1361) or a public API
        key's project (COM-563), see _model_route_state; If-None-Match == revision gets 304.
        """
        from src.mcp.atlas_snapshot import snapshot_bytes

        state = self._model_route_state()
        if state is None:
            return
        revision, body = snapshot_bytes(
            state["storage"],
            state["methodology"].methodology,
            Path(state["project_path"]),
        )
        etag = f'"{revision}"'
        if self.headers.get("If-None-Match", "").strip() in (etag, revision):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Encoding", "gzip")
        self.send_header("ETag", etag)
        # The UI's atlas host bridge (REQ-164) fetches this cross-origin on the stand.
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "ETag")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @implements("COM-120")
    def _handle_model_archivable_sources(self):
        """GET /api/model/archivable-sources — read-only count of archivable sources."""
        from src.storage.archive import DEFAULT_ARCHIVE_DAYS, count_archivable_sources

        state = self._model_route_state()
        if state is None:
            return
        count = count_archivable_sources(
            Path(state["project_path"]),
            DEFAULT_ARCHIVE_DAYS,
            storage=state.get("storage"),
        )
        self._send_json(200, {"count": count, "days": DEFAULT_ARCHIVE_DAYS})

    @implements("COM-1523")
    def _handle_model_element(self, element_id: str):
        """GET /api/model/element/<id> — attributes, front matter, provenance, text.


        Same project-key rules as the snapshot route (COM-563, COM-1361).
        """
        from urllib.parse import unquote

        from src.mcp.atlas_snapshot import build_element_detail

        state = self._model_route_state()
        if state is None:
            return
        try:
            detail = build_element_detail(state["storage"], unquote(element_id))
        except KeyError:
            self._send_json(404, {"error": "not_found"})
            return
        self._send_json(200, detail)

    @implements("COM-563")
    def _handle_public_api_element(self, element_id: str):
        """GET /api/v1/elements/<id> — public REST API, key-gated.



        The key comes from ``Authorization: Bearer <key>`` or
        ``X-Api-Key``; a missing or unknown key gets 401 without the
        handler ever touching storage.
        """
        auth_header = self.headers.get("Authorization", "")
        key = auth_header[len("Bearer ") :] if auth_header.startswith("Bearer ") else ""
        if not key:
            key = self.headers.get("X-Api-Key", "")

        handler = getattr(self, "mcp_handler", None)
        if handler is None:
            self._send_json(500, {"error": "server_not_initialized"})
            return

        result = handler.handle_public_api_read_element(key or None, element_id)
        status = result.pop("status", 200)
        self._send_json(status, result)

    @implements("COM-124", "COM-2206")
    def _handle_chat_completions(self):
        """POST /v1/chat/completions — OpenAI-compatible chat completions.




        Routes both non-streaming and streaming (``stream: true``) requests
        through ``src.mcp.openai_adapter`` (pure format conversion — see
        that module's docstring). This method owns everything the adapter
        docstring calls out as the caller's job: HTTP routing, JSON
        (de)serialization, and SSE framing (``data: ...\\n\\n`` +
        ``data: [DONE]\\n\\n``), plus disconnect and agent-error handling
        for the streaming path.

        Off (404) when the project's ``local.yaml`` has no
        ``openai_api: {enabled: true}`` section (config read directly from
        local.yaml, the same pattern as ``_planka_token`` — there is no
        env/local.yaml-merging loader for ``Settings.openai_api`` today).
        """
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            handler._state.get("project_path")
            if handler is not None and getattr(handler, "_state", None)
            else None
        )
        config = _server_attr("_openai_api_config", _openai_api_config)(project_path)

        if not config["enabled"]:
            self._write_json_error(404, "This endpoint is disabled.", "not_found_error")
            return

        content_length = int(self.headers.get("Content-Length", 0))
        try:
            raw_body = self.rfile.read(content_length)
        except (ConnectionResetError, ConnectionAbortedError, OSError):
            return  # client disconnected before sending the full body

        try:
            body = json.loads(raw_body)
        except json.JSONDecodeError:
            self._write_json_error(400, "Invalid JSON body.", "invalid_request_error")
            return

        model = body.get("model", "")
        if model not in config["agents"]:
            self._write_json_error(
                404, f"The model '{model}' does not exist.", "invalid_request_error"
            )
            return

        from src.mcp.openai_adapter import (
            OpenAIAdapterError,
            agent_response_to_openai,
            agent_stream_to_openai_chunks,
            openai_messages_to_agent_messages,
        )

        try:
            agent_messages = openai_messages_to_agent_messages(body.get("messages", []))
        except OpenAIAdapterError as exc:
            self._write_json_error(400, str(exc), "invalid_request_error")
            return

        from src.llm.gateway import gateway_complete

        async def _complete(messages):
            from src.agents.registry import AgentRegistry

            registered = AgentRegistry.load(project_path).get_agent(model)
            role = registered.role if registered is not None else model
            return await gateway_complete(
                role, messages, project_path=project_path, agent=model, agent_key=model
            )

        if not bool(body.get("stream", False)):
            try:
                response = _asyncio.run(_complete(agent_messages))
            except Exception as exc:
                self._write_json_error(500, str(exc), "server_error")
                return
            result = agent_response_to_openai(response, model=model)
            body_bytes = json.dumps(result, ensure_ascii=False).encode("utf-8")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body_bytes)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body_bytes)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            return

        # ── stream=true: SSE ──
        # Unlike the persistent /events feed (_handle_sse), this response
        # is finite: no Content-Length/chunked framing is sent, so the
        # client (e.g. Open WebUI) relies on the connection closing to
        # know the stream ended. Never send "Connection: keep-alive" here
        # — BaseHTTPRequestHandler.send_header special-cases that value
        # and forces close_connection = False, which would hang every
        # client that reads until EOF.
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, OSError):
            return  # client disconnected before headers went out

        async def _agent_tokens():
            # No provider in this codebase streams tokens incrementally
            # (see src.providers.base.LLMProvider) — split the completed
            # reply into word-sized pieces so the client still sees
            # multiple content deltas, matching the chunk shape a real
            # streaming provider would produce.
            response = await _complete(agent_messages)
            content = response.content or ""
            words = content.split(" ")
            for i, word in enumerate(words):
                piece = word if i == len(words) - 1 else word + " "
                if piece:
                    yield piece

        async def _run_stream() -> None:
            try:
                async for chunk in agent_stream_to_openai_chunks(
                    _agent_tokens(), model=model
                ):
                    data = f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode()
                    self.wfile.write(data)
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return  # client disconnected mid-stream
            except Exception as exc:
                error_chunk = {"error": {"message": str(exc), "type": "server_error"}}
                try:
                    self.wfile.write(
                        f"data: {json.dumps(error_chunk, ensure_ascii=False)}\n\n".encode()
                    )
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        _asyncio.run(_run_stream())

    def _handle_planka_proxy(self):
        """Proxy all non-MCP requests to Planka at localhost:3001 with auth token.

        If the path starts with /planka/, the prefix is stripped.
        Otherwise the path is forwarded as-is (for Planka's own API/Socket.IO calls).
        """
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            handler._state.get("project_path")
            if handler is not None and getattr(handler, "_state", None)
            else None
        )
        planka_token = _server_attr("_planka_token", _planka_token)(project_path)
        if not planka_token:
            # The proxy is the catch-all for unknown paths (Planka assets are
            # requested at the root when iframed): without a token an explicit
            # /planka/ request is a 503 (misconfiguration), anything else 404.
            explicit = str(getattr(self, "path", "")).startswith("/planka/")
            body = (
                b'{"error": "Planka token not configured"}'
                if explicit
                else b'{"error": "Not found"}'
            )
            self.send_response(503 if explicit else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        import urllib.error
        import urllib.request

        path = self.path
        if path.startswith("/planka/"):
            path = path[7:]  # strip /planka prefix
            if not path:
                path = "/"

        # Preserve query string
        target = f"http://localhost:3001{path}"
        if "?" in self.path:
            target += "?" + self.path.split("?", 1)[1]

        try:
            req = urllib.request.Request(target)
            req.add_header("Authorization", f"Bearer {planka_token}")
            # Forward ALL client headers to Planka (needed for Socket.IO handshake)
            for hdr_name, hdr_val in self.headers.items():
                low = hdr_name.lower()
                if low in ("host",):  # let urllib set the correct Host
                    continue
                if low.startswith("x-") or low in (
                    "origin",
                    "referer",
                    "user-agent",
                    "accept",
                    "accept-language",
                    "accept-encoding",
                    "connection",
                    "cookie",
                ):
                    req.add_header(hdr_name, hdr_val)

            try:
                resp = urllib.request.urlopen(req, timeout=30)
            except urllib.error.HTTPError as err:
                resp = err  # Forward non-2xx responses too (e.g. Socket.IO 400)

            body = resp.read()
            content_type = resp.getheader("Content-Type", "")

            # Inject access token cookie into Planka's HTML so the React
            # app finds it and considers the user logged in.
            if "text/html" in content_type and body:
                import base64 as _b64
                from email.utils import formatdate as _fmtdate

                try:
                    payload_b64 = planka_token.split(".")[1]
                    payload_b64 += "=" * (4 - len(payload_b64) % 4)
                    decoded = json.loads(_b64.urlsafe_b64decode(payload_b64))
                    exp_ts = decoded.get("exp", 9999999999)
                    exp_date = _fmtdate(exp_ts, usegmt=True)
                except Exception:
                    exp_date = _fmtdate(9999999999, usegmt=True)

                cookie_js = (
                    b"<script>"
                    b"document.cookie='accessToken="
                    + planka_token.encode()
                    + b";path=/;expires="
                    + exp_date.encode()
                    + b";SameSite=Strict';"
                    b"document.cookie='accessTokenVersion=1;path=/;expires="
                    + exp_date.encode()
                    + b";SameSite=Strict';"
                    b"window.__SOCKET_IO_OPTS__={transports:['polling']};"
                    b"</script>"
                )
                body = body.replace(b"</head>", cookie_js + b"</head>")

            self.send_response(resp.status)
            for key, val in resp.getheaders():
                low = key.lower()
                if low not in ("transfer-encoding", "content-length"):
                    self.send_header(key, val)
            # Content-Length may have changed due to token injection
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except Exception as exc:
            self.send_error(502, f"Planka proxy error: {exc}")

    def _handle_planka_proxy_post(self):
        """Proxy POST/PUT/PATCH/DELETE requests to Planka."""
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            handler._state.get("project_path")
            if handler is not None and getattr(handler, "_state", None)
            else None
        )
        planka_token = _server_attr("_planka_token", _planka_token)(project_path)
        if not planka_token:
            # The proxy is the catch-all for unknown paths (Planka assets are
            # requested at the root when iframed): without a token an explicit
            # /planka/ request is a 503 (misconfiguration), anything else 404.
            explicit = str(getattr(self, "path", "")).startswith("/planka/")
            body = (
                b'{"error": "Planka token not configured"}'
                if explicit
                else b'{"error": "Not found"}'
            )
            self.send_response(503 if explicit else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        import urllib.error
        import urllib.request

        path = self.path
        if path.startswith("/planka/"):
            path = path[7:]
            if not path:
                path = "/"

        target = f"http://localhost:3001{path}"
        if "?" in self.path:
            target += "?" + self.path.split("?", 1)[1]

        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length) if content_length > 0 else b""

        try:
            req = urllib.request.Request(target, data=body, method=self.command)
            req.add_header("Authorization", f"Bearer {planka_token}")
            # Forward relevant headers
            for hdr in ("content-type", "accept", "accept-language", "origin"):
                if hdr in self.headers:
                    req.add_header(hdr.title(), self.headers[hdr])
            if "cookie" in self.headers:
                req.add_header("Cookie", self.headers["cookie"])

            try:
                resp = urllib.request.urlopen(req, timeout=30)
            except urllib.error.HTTPError as err:
                resp = err

            resp_body = resp.read()
            self.send_response(resp.status)
            for key, val in resp.getheaders():
                low = key.lower()
                if low not in ("transfer-encoding",):
                    self.send_header(key, val)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(resp_body)
        except Exception as exc:
            self.send_error(502, f"Planka proxy {self.command} error: {exc}")

    @implements("COM-3076")
    def _handle_funnel_ui_view(self) -> None:
        """POST /api/funnel/ui-view — record a local web UI view switch in the journal."""
        from src.journal.first_run import record_first_run_step, sanitize_view_id

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length <= 0 or length > 4096:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, OSError):
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(data, dict):
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        view_id = sanitize_view_id(
            data.get("view_id") or data.get("view") or data.get("mode")
        )
        if view_id is None:
            self._send_json(400, {"ok": False, "error": "invalid_view_id"})
            return
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(400, {"ok": False, "error": "project_unavailable"})
            return
        recorded = record_first_run_step(
            project_path, "ui_view_opened", view_id=view_id
        )
        self._send_json(
            200,
            {"ok": True, "view_id": view_id, "recorded": recorded is not None},
        )

    @implements("COM-3230")
    def _handle_publish_snapshot(self) -> None:
        from src.export.publish_snapshot import export_publish_snapshot

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length <= 0 or length > 65_536:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        try:
            data = json.loads(self.rfile.read(length))
        except (ValueError, OSError):
            self._send_json(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(data, dict):
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        repo_url = data.get("repo_url")
        if not isinstance(repo_url, str) or not repo_url.strip():
            self._send_json(400, {"ok": False, "error": "invalid_repo_url"})
            return
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(400, {"ok": False, "error": "project_unavailable"})
            return
        try:
            snapshot = export_publish_snapshot(Path(project_path), repo_url.strip())
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
            return
        self._send_json(200, {"ok": True, "snapshot": snapshot})

    @implements("COM-3232")
    def _handle_publish(self) -> None:
        import subprocess
        import urllib.error
        import urllib.parse
        import urllib.request

        from src.config.layered_settings import load_settings
        from src.export.publish_snapshot import export_publish_snapshot

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length < 0 or length > 65_536:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length == 0:
            data: dict = {}
        else:
            try:
                parsed_body = json.loads(self.rfile.read(length))
            except (ValueError, OSError):
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            if not isinstance(parsed_body, dict):
                self._send_json(400, {"ok": False, "error": "invalid_payload"})
                return
            data = parsed_body

        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(400, {"ok": False, "error": "project_unavailable"})
            return
        project_dir = Path(project_path)

        raw_endpoint = data.get("endpoint")
        endpoint = raw_endpoint.strip() if isinstance(raw_endpoint, str) else ""
        if not endpoint:
            endpoint = load_settings(project_dir).get_str("publish_endpoint").strip()
        if not endpoint:
            self._send_json(400, {"ok": False, "error": "missing_publish_endpoint"})
            return
        parsed_url = urllib.parse.urlparse(endpoint)
        if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
            self._send_json(400, {"ok": False, "error": "invalid_publish_endpoint"})
            return

        raw_repo_url = data.get("repo_url")
        repo_url = raw_repo_url.strip() if isinstance(raw_repo_url, str) else ""
        if not repo_url:
            try:
                proc = subprocess.run(
                    ["git", "-C", str(project_dir), "remote", "get-url", "origin"],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
            except (OSError, subprocess.SubprocessError):
                proc = None
            if proc is not None and proc.returncode == 0 and proc.stdout.strip():
                from src.cli.commands_publish import _normalize_git_remote_to_https

                repo_url = _normalize_git_remote_to_https(proc.stdout.strip())
        if not repo_url:
            self._send_json(400, {"ok": False, "error": "missing_repo_url"})
            return

        _set_publish_progress(project_dir, active=True, percent=2, stage="starting")
        publish_ok = False
        try:
            try:
                from src.export.publish_snapshot import (
                    compress_publish_payload,
                    export_publish_snapshot_bytes,
                )

                _, body = export_publish_snapshot_bytes(
                    project_dir,
                    repo_url,
                    on_progress=lambda pct, stg: _set_publish_progress(
                        project_dir, active=True, percent=pct, stage=stg
                    ),
                )
            except ValueError as exc:
                self._send_json(400, {"ok": False, "error": str(exc)})
                return

            _set_publish_progress(
                project_dir, active=True, percent=74, stage="compressing"
            )
            body, encoding = compress_publish_payload(body)
            upload_headers = {
                "Content-Type": "application/json",
                "X-Repo-Url": repo_url,
            }
            if encoding:
                upload_headers["Content-Encoding"] = encoding
            _set_publish_progress(
                project_dir, active=True, percent=82, stage="uploading"
            )
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers=upload_headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw_resp = resp.read()
            except urllib.error.HTTPError as exc:
                err_msg = f"upload_failed_http_{exc.code}"
                try:
                    raw_err = exc.read()
                    if raw_err:
                        err_data = json.loads(raw_err.decode("utf-8", errors="replace"))
                        if isinstance(err_data, dict) and isinstance(
                            err_data.get("error"), str
                        ):
                            err_msg = f"{err_msg}: {err_data['error']}"
                except (OSError, ValueError, TypeError):
                    pass
                self._send_json(502, {"ok": False, "error": err_msg})
                return
            except urllib.error.URLError as exc:
                self._send_json(
                    502, {"ok": False, "error": f"upload_failed: {exc.reason}"}
                )
                return

            try:
                resp_data = json.loads(raw_resp.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(
                    502, {"ok": False, "error": "invalid_endpoint_response"}
                )
                return
            live_url = resp_data.get("url") if isinstance(resp_data, dict) else None
            if not isinstance(live_url, str) or not live_url.strip():
                self._send_json(502, {"ok": False, "error": "missing_live_url"})
                return
            raw_snapshot_id = (
                resp_data.get("snapshot_id") if isinstance(resp_data, dict) else None
            )
            snapshot_id = (
                raw_snapshot_id.strip() if isinstance(raw_snapshot_id, str) else ""
            )
            raw_delete_token = (
                resp_data.get("delete_token") if isinstance(resp_data, dict) else None
            )
            delete_token = (
                raw_delete_token.strip() if isinstance(raw_delete_token, str) else ""
            )
            expires_at = (
                str(resp_data.get("expires_at") or "")
                if isinstance(resp_data, dict)
                else ""
            )
            if snapshot_id and delete_token:
                from src.export.publish_snapshot import save_published_record

                save_published_record(
                    project_dir,
                    snapshot_id=snapshot_id,
                    url=live_url.strip(),
                    endpoint=endpoint,
                    delete_token=delete_token,
                    expires_at=expires_at,
                )
            publish_ok = True
            self._send_json(
                200,
                {
                    "ok": True,
                    "url": live_url.strip(),
                    "snapshot_id": snapshot_id or None,
                    "expires_at": expires_at or None,
                    "can_unpublish": bool(snapshot_id and delete_token),
                },
            )
        finally:
            _set_publish_progress(
                project_dir,
                active=False,
                percent=100 if publish_ok else 0,
                stage="done" if publish_ok else "idle",
            )

    @implements("COM-3232")
    def _handle_publish_progress(self) -> None:
        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(
                200, {"ok": True, "active": False, "percent": 0, "stage": "idle"}
            )
            return
        state = _get_publish_progress(Path(project_path))
        self._send_json(200, {"ok": True, **state})

    @implements("COM-3232")
    def _handle_publish_status(self) -> None:
        from src.export.publish_snapshot import load_published_record

        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(400, {"ok": False, "error": "project_unavailable"})
            return
        rec = load_published_record(Path(project_path))
        if rec is None:
            self._send_json(200, {"ok": True, "published": None})
            return
        self._send_json(
            200,
            {
                "ok": True,
                "published": {
                    "snapshot_id": rec.get("snapshot_id"),
                    "url": rec.get("url"),
                    "expires_at": rec.get("expires_at") or None,
                    "can_unpublish": bool(rec.get("delete_token")),
                },
            },
        )

    @implements("COM-3232")
    def _handle_unpublish(self) -> None:
        import urllib.error
        import urllib.request

        from src.export.publish_snapshot import (
            derive_unpublish_url,
            load_published_record,
            remove_published_record,
        )

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length < 0 or length > 65_536:
            self._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        if length == 0:
            data: dict = {}
        else:
            try:
                parsed_body = json.loads(self.rfile.read(length))
            except (ValueError, OSError):
                self._send_json(400, {"ok": False, "error": "invalid_json"})
                return
            if not isinstance(parsed_body, dict):
                self._send_json(400, {"ok": False, "error": "invalid_payload"})
                return
            data = parsed_body

        handler = getattr(self, "mcp_handler", None)
        project_path = (
            getattr(handler, "_project_path", None) if handler is not None else None
        )
        if project_path is None:
            self._send_json(400, {"ok": False, "error": "project_unavailable"})
            return
        project_dir = Path(project_path)
        raw_sid = data.get("snapshot_id")
        requested_sid = (
            raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
        )
        rec = load_published_record(project_dir, requested_sid)
        if rec is None:
            self._send_json(404, {"ok": False, "error": "no_published_snapshot"})
            return
        sid = str(rec.get("snapshot_id") or "")
        endpoint = str(rec.get("endpoint") or "")
        delete_token = str(rec.get("delete_token") or "")
        if not sid or not endpoint or not delete_token:
            self._send_json(400, {"ok": False, "error": "missing_delete_token"})
            return

        req = urllib.request.Request(
            derive_unpublish_url(endpoint, sid),
            headers={"X-Delete-Token": delete_token},
            method="DELETE",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                remove_published_record(project_dir, sid)
                self._send_json(
                    200, {"ok": True, "snapshot_id": sid, "unpublished": True}
                )
                return
            err_msg = f"unpublish_failed_http_{exc.code}"
            try:
                raw_err = exc.read()
                if raw_err:
                    err_data = json.loads(raw_err.decode("utf-8", errors="replace"))
                    if isinstance(err_data, dict) and isinstance(
                        err_data.get("error"), str
                    ):
                        err_msg = f"{err_msg}: {err_data['error']}"
            except (OSError, ValueError, TypeError):
                pass
            self._send_json(502, {"ok": False, "error": err_msg})
            return
        except urllib.error.URLError as exc:
            self._send_json(
                502, {"ok": False, "error": f"unpublish_failed: {exc.reason}"}
            )
            return

        remove_published_record(project_dir, sid)
        self._send_json(200, {"ok": True, "snapshot_id": sid, "unpublished": True})

    def _send_json(self, status: int, obj: dict) -> None:
        """Write a small JSON response with the given status code."""
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    # ── Plugin extension points (phase 11.1) ──

    def _handle_capabilities(self):
        """GET /capabilities — read-only capability discovery for the frontend.

        Core version plus every installed plugin's declared
        ``capabilities()``, its frontend manifest URL (if any), its
        started services' ``status()``, and its VS Code contribution path
        (if any). See ``_build_capabilities_payload``.
        """
        build_payload = _server_attr(
            "_build_capabilities_payload", _build_capabilities_payload
        )
        self._send_json(200, build_payload(self.mcp_handler))

    # ── File browser (WID-066): GET /files/tree|content|stream ──

    def _files_query(self) -> dict[str, str]:
        from urllib.parse import parse_qs, urlparse

        query = parse_qs(urlparse(self.path).query)
        return {k: v[0] for k, v in query.items() if v}

    @implements("WID-066")
    def _handle_files_tree(self):
        """GET /files/tree?root=logs|e2e — recursive listing of a project's
        ``logs/`` or ``e2e/`` directory as ``{name, path, type, size}`` nodes.

        404 for an unknown ``root``; a missing directory yields an empty
        ``entries`` list (the frontend shows its "no files" state).
        """
        handler = self.mcp_handler
        project_path = (
            handler._state.get("project_path") if handler is not None else None
        )
        root_name = self._files_query().get("root", "")
        if root_name not in _FILES_ROOTS:
            self._send_json(404, {"error": "unknown root"})
            return
        base = _files_root_dir(project_path, root_name)
        entries = _files_list_tree(base) if base is not None else []
        self._send_json(200, {"root": root_name, "entries": entries})

    @implements("WID-066")
    def _handle_files_content(self):
        """GET /files/content?root=logs|e2e&path=<rel> — a text file's
        contents (decoded as UTF-8, invalid bytes replaced) as ``text/plain``.
        404 for an unknown root, a path that escapes the root, or a missing/
        non-regular file.
        """
        handler = self.mcp_handler
        project_path = (
            handler._state.get("project_path") if handler is not None else None
        )
        query = self._files_query()
        base = _files_root_dir(project_path, query.get("root", ""))
        target = (
            _files_resolve_path(base, query.get("path", ""))
            if base is not None
            else None
        )
        if target is None or not target.is_file():
            self.send_error(404)
            return
        try:
            data = target.read_bytes()
        except OSError:
            self.send_error(404)
            return
        body = data.decode("utf-8", errors="replace").encode("utf-8")
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    @implements("WID-066")
    def _handle_files_stream(self):
        """GET /files/stream?root=logs|e2e&path=<rel> — stream a ``.webm``/
        ``.mp4`` file with HTTP Range support, for the embedded video player.

        404 for an unknown root, an escaping/missing path, or a non-video
        extension. Honors a single ``Range: bytes=start-end`` (including
        open-ended and suffix forms) with a 206 response; otherwise 200
        with the full body. A malformed Range yields 416.
        """
        handler = self.mcp_handler
        project_path = (
            handler._state.get("project_path") if handler is not None else None
        )
        query = self._files_query()
        base = _files_root_dir(project_path, query.get("root", ""))
        target = (
            _files_resolve_path(base, query.get("path", ""))
            if base is not None
            else None
        )
        if target is None or not target.is_file():
            self.send_error(404)
            return
        content_type = _FILES_VIDEO_CONTENT_TYPES.get(target.suffix.lower())
        if content_type is None:
            self.send_error(404)
            return
        try:
            file_size = target.stat().st_size
        except OSError:
            self.send_error(404)
            return

        start, end, status = 0, file_size - 1, 200
        range_header = self.headers.get("Range", "")
        if range_header.startswith("bytes="):
            spec = range_header[len("bytes=") :].split(",", 1)[0].strip()
            range_start, _, range_end = spec.partition("-")
            try:
                if range_start == "":
                    suffix_len = int(range_end)
                    start, end = max(file_size - suffix_len, 0), file_size - 1
                else:
                    start = int(range_start)
                    end = int(range_end) if range_end else file_size - 1
                end = min(end, file_size - 1)
                if start < 0 or start > end:
                    raise ValueError
                status = 206
            except ValueError:
                try:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{file_size}")
                    self.end_headers()
                except (
                    ConnectionResetError,
                    ConnectionAbortedError,
                    BrokenPipeError,
                    OSError,
                ):
                    pass
                return

        length = end - start + 1
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            with target.open("rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    def _handle_plugin_manifest(self, plugin_name: str):
        """GET /plugins/<name>/manifest.json — a plugin's frontend manifest,
        with ``entry``/``styles`` rewritten to the URLs this server actually
        serves them at. 404 if no installed plugin has that manifest name.
        """
        find_plugin = _server_attr(
            "_find_plugin_by_manifest_name", _find_plugin_by_manifest_name
        )
        plugin = find_plugin(plugin_name)
        if plugin is None:
            self.send_error(404)
            return
        try:
            manifest = plugin.frontend_manifest()
        except Exception:
            _server_attr("logger", logger).warning(
                "plugin_frontend_manifest_failed",
                plugin=type(plugin).__name__,
                exc_info=True,
            )
            self.send_error(404)
            return
        if not manifest or _servable_plugin_static_dir(plugin) is None:
            self.send_error(404)
            return
        self._send_json(200, _rewrite_manifest_urls(manifest, plugin_name))

    def _handle_plugin_static(self, plugin_name: str, rel_path: str):
        """GET /plugins/<name>/ui/<path> — a built frontend static asset.

        404 for: no installed plugin with that manifest name, no static
        dir (``frontend_static_dir()`` returned ``None`` or a missing
        directory), a path-traversal attempt, or a missing file.
        """
        find_plugin = _server_attr(
            "_find_plugin_by_manifest_name", _find_plugin_by_manifest_name
        )
        plugin = find_plugin(plugin_name)
        if plugin is None:
            self.send_error(404)
            return

        if not rel_path or rel_path.startswith("/") or ".." in Path(rel_path).parts:
            self.send_error(404)
            return

        static_dir = _servable_plugin_static_dir(plugin)
        if static_dir is None:
            self.send_error(404)
            return

        candidate = (static_dir / rel_path).resolve()
        try:
            candidate.relative_to(static_dir)
        except ValueError:
            self.send_error(404)
            return
        if not candidate.is_file():
            self.send_error(404)
            return

        content_type = _PLUGIN_STATIC_CONTENT_TYPES.get(
            candidate.suffix.lower(), "application/octet-stream"
        )
        try:
            data = candidate.read_bytes()
        except OSError:
            self.send_error(404)
            return

        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Access-Control-Allow-Origin", "*")
            # Workers and wasm load from the host origin, never a foreign one.
            self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    def _dispatch_plugin_route(self, route: PluginRoute) -> None:
        """Build a ``RouteContext``, call a plugin's route handler, and
        write its ``RouteResponse``.

        Any exception the handler raises becomes a 500
        ``{"error": ...}`` (logged with a traceback) — a broken plugin
        route must never crash the server.
        """
        from urllib.parse import parse_qs, urlparse

        handler = self.mcp_handler
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        body = b""
        content_length = int(self.headers.get("Content-Length", 0) or 0)
        if content_length > 0:
            try:
                body = self.rfile.read(content_length)
            except (ConnectionResetError, ConnectionAbortedError, OSError):
                body = b""

        project_path = (
            handler._state.get("project_path") if handler is not None else None
        )
        storage = handler._state.get("storage") if handler is not None else None

        build_facade = _server_attr("_build_server_facade", _build_server_facade)
        ctx = RouteContext(
            path=parsed.path,
            query=query,
            headers=dict(self.headers.items()),
            body=body,
            client_address=self.client_address,
            project_path=project_path or None,
            storage=storage,
            server=build_facade(handler, project_path or None),
        )

        try:
            response = route.handler(ctx)
        except Exception as exc:
            _server_attr("logger", logger).warning(
                "plugin_route_handler_failed",
                method=route.method,
                path=route.path,
                exc_info=True,
            )
            self._send_json(500, {"error": str(exc)})
            return

        self._send_route_response(response)

    def _send_route_response(self, response: RouteResponse) -> None:
        """Write a plugin route handler's ``RouteResponse`` to the wire,
        with the same CORS header the core routes always send."""
        body = response.body
        if isinstance(body, dict):
            body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        else:
            body_bytes = body
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Access-Control-Allow-Origin", "*")
            for key, val in (response.headers or {}).items():
                self.send_header(key, val)
            self.end_headers()
            self.wfile.write(body_bytes)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            pass

    @implements("AE-009", "COM-1047", note="transport refusals are tool outcomes too.")
    def do_POST(self):
        """Handle MCP JSON-RPC, the OpenAI-compatible chat endpoint, or
        proxy to Planka.

        Former core-hardcoded, plugin-owned ingress routes now live on
        a plugin's own registered routes instead — they reach
        ``_match_plugin_route`` below like any other plugin route.


        """
        if self.path.split("?", 1)[0] == "/v1/chat/completions":
            self._handle_chat_completions()
            return

        if self.path.split("?", 1)[0] == "/api/atlas/speech":
            from urllib.parse import parse_qs, urlsplit

            length = int(self.headers.get("Content-Length", 0))
            if length > 1_000_000:
                self._send_json(413, {"reason": "Speech audio exceeds 1,000,000 bytes"})
                return
            audio = self.rfile.read(length)
            language = parse_qs(urlsplit(self.path).query).get("language", ["en"])[0]
            status, body = self.server.atlas_speech.transcribe(audio, language)
            self._send_json(status, body)
            return

        if self.path.split("?", 1)[0] == "/api/funnel/ui-view":
            self._handle_funnel_ui_view()
            return

        if self.path.split("?", 1)[0] == "/api/publish/snapshot":
            self._handle_publish_snapshot()
            return

        if self.path.split("?", 1)[0] == "/api/publish":
            self._handle_publish()
            return

        if self.path.split("?", 1)[0] == "/api/unpublish":
            self._handle_unpublish()
            return

        if self.path != "/mcp":
            match_route = _server_attr("_match_plugin_route", _match_plugin_route)
            plugin_route = match_route("POST", self.path)
            if plugin_route is not None:
                self._dispatch_plugin_route(plugin_route)
            else:
                self._handle_planka_proxy_post()
            return

        # REQ-001: measure from transport layer entry to response emission
        start = time.perf_counter()
        content_length = int(self.headers.get("Content-Length", 0))

        try:
            body = self.rfile.read(content_length)
        except (ConnectionResetError, ConnectionAbortedError, OSError) as exc:
            # Client disconnected before sending full body — ignore silently
            _server_attr("logger", logger).debug(
                "mcp_client_disconnected", error=str(exc)
            )
            return

        try:
            request = json.loads(body)
        except json.JSONDecodeError:
            self.send_error(400, "Invalid JSON")
            return

        method = request.get("method", "")
        req_id = request.get("id", 0)
        params = request.get("params", {})

        if method == "shutdown":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"jsonrpc":"2.0","id":0,"result":"ok"}')
            return

        call_key = self.headers.get("X-Project-Key") or (
            ((params or {}).get("arguments") or {}).get("project_key")
            if method == "tools/call"
            else None
        )
        if method == "tools/call" and not self.mcp_handler.check_project_key(call_key):
            self.mcp_handler._record_tool_call(
                params,
                self.mcp_handler._error("project_mismatch"),
                start,
                session=self._tool_call_session(call_key),
            )
            body403 = b'{"error":"project_mismatch"}'
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", str(len(body403)))
            self.end_headers()
            self.wfile.write(body403)
            return

        if method == "tools/call":
            args = params.get("arguments") or {}
            refusal = self.mcp_handler.guard_write_project(
                params.get("name", ""),
                call_key,
                self.headers.get("X-Project-Path")
                or (
                    str(self.mcp_handler._project_path)
                    if self.headers.get("X-Agent-Role")
                    and call_key == self.mcp_handler._project_key
                    else args.get("project_path")
                ),
            )
            if refusal is not None:
                refused = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(refusal)}],
                        "isError": True,
                    },
                }
                self.mcp_handler._record_tool_call(
                    params,
                    refused["result"],
                    start,
                    session=self._tool_call_session(call_key),
                )
                payload = json.dumps(refused, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                # A browser caller must read the refusal, not a CORS "Failed to fetch".
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return

        header_token = _session_header.set(self._tool_call_session(call_key))
        try:
            result = self.mcp_handler.handle_request(method, params)
        finally:
            _session_header.reset(header_token)
        response = {"jsonrpc": "2.0", "id": req_id, "result": result}
        # The browser asks for gzip on every request; a page load's element
        # list and inbox are JSON that shrinks ~5x, so the transfer — not
        # the 40-60 ms the server spends building them — was the cost.
        maybe_gzip = _server_attr("_maybe_gzip", _maybe_gzip)
        payload, gzipped = maybe_gzip(
            json.dumps(response, ensure_ascii=False).encode("utf-8"),
            self.headers.get("Accept-Encoding"),
        )

        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Vary", "Accept-Encoding")
            if gzipped:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, OSError):
            # Client disconnected during response — response is already computed
            pass

        if method == "tools/call":
            _server_attr("_log_perf", _log_perf)(
                params.get("name", ""), (time.perf_counter() - start) * 1000
            )

    @implements("COM-1047")
    def _tool_call_session(self, call_key: str | None) -> dict:
        """Identify HTTP callers, including rejected calls."""
        origin = self.headers.get("Origin", "")
        screen = self.headers.get("X-Client-Screen") or self.headers.get("Referer", "")
        client_kind = self.headers.get("X-Client-Kind") or (
            "vscode"
            if origin.startswith("vscode-webview:")
            else "web_ui"
            if origin or screen
            else "unknown"
        )
        return {
            "project_key": call_key,
            "role": self.headers.get("X-Agent-Role", ""),
            "run_id": self.headers.get("X-Run-Id", ""),
            "task_id": self.headers.get("X-Task-Id", ""),
            "code_dir": self.headers.get("X-Code-Dir", ""),
            "client_kind": client_kind,
            "screen": screen,
            "connection": self.headers.get("X-Connection-Id")
            or (f"{self.client_address[0]}:{self.client_address[1]}"),
        }

    @implements(
        "REQ-213",
        "COM-1047",
        note="fixture browser calls carry their project identity.; browser clients may supply caller metadata.",
    )
    def do_OPTIONS(self):
        """CORS preflight for MCP, Planka proxy, and any plugin-registered
        route — this handler doesn't branch on ``self.path`` at all, so
        every route (core or plugin) already gets the same permissive
        CORS preflight response."""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header(
            "Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS"
        )
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, Accept, X-Project-Key, X-Project-Path, "
            "X-Agent-Role, X-Run-Id, X-Task-Id, X-Code-Dir, "
            "X-Client-Kind, X-Client-Screen, X-Connection-Id",
        )
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.end_headers()

    def do_PUT(self):
        self._handle_planka_proxy_post()

    def do_PATCH(self):
        self._handle_planka_proxy_post()

    def do_DELETE(self):
        self._handle_planka_proxy_post()
