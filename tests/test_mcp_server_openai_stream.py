"""Tests for POST /v1/chat/completions stream=true (SSE) transport.



Exercises the HTTP/SSE wiring in ``src.mcp.server`` (route dispatch,
``openai_api`` gating, SSE framing, client-disconnect and agent-error
handling) on top of the already-tested pure format adapter in
``src.mcp.openai_adapter`` (see ``tests/test_mcp_openai_adapter.py``).
"""

from __future__ import annotations

import json
from http.client import HTTPConnection
from pathlib import Path

import pytest
import yaml

from src.tracing import implements_module

implements_module("COM-124")


pytestmark = pytest.mark.usefixtures("loopback_listener")

from src.mcp.server import MCPHandler
from tests.test_mcp_server import (
    _make_waterfall_project,
    _start_http_server,
    _wait_until_ready,
)


def _make_project(
    tmp_path: Path,
    *,
    enabled: bool = True,
    agents: list[str] | None = None,
    provider: str = "fake",
) -> Path:
    project = _make_waterfall_project(tmp_path)
    local_yaml: dict = {"llm": {"provider": provider, "model": "echo"}}
    if enabled:
        openai_api: dict = {"enabled": True}
        if agents is not None:
            openai_api["agents"] = agents
        local_yaml["openai_api"] = openai_api
    (project / "local.yaml").write_text(yaml.safe_dump(local_yaml), encoding="utf-8")
    return project


def _parse_sse_events(raw: bytes) -> list[dict | str]:
    """Split a raw SSE byte stream into its ``data: ...`` payloads.

    Returns the literal string ``"[DONE]"`` for the terminal line, and the
    parsed JSON dict for every other ``data:`` line.
    """
    events: list[dict | str] = []
    for line in raw.decode("utf-8").split("\n\n"):
        line = line.strip()
        if not line:
            continue
        assert line.startswith("data: "), line
        payload = line[len("data: ") :]
        events.append("[DONE]" if payload == "[DONE]" else json.loads(payload))
    return events


def _post_stream(port: int, payload: dict) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload),
            headers={"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class TestChatCompletionsStreaming:
    """Integration: real HTTP server, POST /v1/chat/completions, stream=true."""

    def test_stream_emits_sse_headers_role_content_deltas_finish_reason_and_done(
        self, tmp_path: Path
    ) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            conn = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(
                    "POST",
                    "/v1/chat/completions",
                    body=json.dumps(
                        {
                            "model": "spec-editor",
                            "messages": [{"role": "user", "content": "hello there"}],
                            "stream": True,
                        }
                    ),
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                assert resp.status == 200
                assert resp.getheader("Content-Type") == "text/event-stream"
                assert resp.getheader("Cache-Control") == "no-cache"
                raw = resp.read()
            finally:
                conn.close()

            events = _parse_sse_events(raw)
            assert events[-1] == "[DONE]"
            chunks = events[:-1]
            assert len(chunks) >= 2
            for chunk in chunks:
                assert chunk["object"] == "chat.completion.chunk"
                assert chunk["model"] == "spec-editor"
            assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
            assert "content" in chunks[0]["choices"][0]["delta"]
            assert chunks[0]["choices"][0]["finish_reason"] is None

            full_content = "".join(
                c["choices"][0]["delta"].get("content", "") for c in chunks
            )
            assert full_content == "echo: hello there (system_prompt: 0 chars)"

            last = chunks[-1]
            assert last["choices"][0]["delta"] == {}
            assert last["choices"][0]["finish_reason"] == "stop"
            # Same completion id across the whole stream.
            assert len({c["id"] for c in chunks}) == 1
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_stream_agent_error_emits_error_chunk_not_done(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Force provider.complete() to raise mid-stream (no real network
        # call — deterministic, offline) — the stream must surface an
        # OpenAI-style error chunk instead of crashing or claiming success
        # with a trailing [DONE].
        class _RaisingProvider:
            def supports_tools(self) -> bool:
                return False

            async def complete(
                self, messages, tools=None, temperature=0.7, max_tokens=4096
            ):
                raise RuntimeError("boom: provider unavailable")

        monkeypatch.setattr(
            "src.providers.create_provider_for_agent",
            lambda project_path, model, registry=None: _RaisingProvider(),
        )

        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _post_stream(
                port,
                {
                    "model": "spec-editor",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                },
            )
            assert status == 200  # headers already sent before the agent call runs
            events = _parse_sse_events(raw)
            assert events != []
            assert events[-1] != "[DONE]"
            assert "boom: provider unavailable" in events[-1]["error"]["message"]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_disabled_by_default_returns_404(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, enabled=False)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _post_stream(
                port,
                {
                    "model": "spec-editor",
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
            assert status == 404
            assert json.loads(raw)["error"]["message"]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_unknown_model_returns_404_before_streaming(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, agents=["spec-editor"])
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _post_stream(
                port,
                {
                    "model": "not-a-real-agent",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                },
            )
            assert status == 404
            body = json.loads(raw)
            assert body["error"]["type"] == "invalid_request_error"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_client_disconnect_mid_stream_does_not_crash_server(
        self, tmp_path: Path
    ) -> None:
        import socket

        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)

            payload = json.dumps(
                {
                    "model": "spec-editor",
                    "messages": [{"role": "user", "content": "hello there"}],
                    "stream": True,
                }
            ).encode()
            request = (
                b"POST /v1/chat/completions HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\n"
                b"Content-Length: " + str(len(payload)).encode() + b"\r\n"
                b"\r\n" + payload
            )
            sock = socket.create_connection(("127.0.0.1", port), timeout=5)
            sock.sendall(request)
            sock.settimeout(5)
            # Read only the headers + first SSE chunk, then hang up —
            # simulates a client navigating away mid-stream.
            first = sock.recv(200)
            assert b"text/event-stream" in first
            sock.close()

            # The server must keep serving other requests afterward — a
            # BrokenPipeError from the dropped connection must not crash
            # the handling thread or the process.
            status, _ = _post_stream(
                port,
                {
                    "model": "spec-editor",
                    "messages": [{"role": "user", "content": "still alive"}],
                    "stream": False,
                },
            )
            assert status == 200
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_non_streaming_still_works(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _post_stream(
                port,
                {
                    "model": "spec-editor",
                    "messages": [{"role": "user", "content": "hello there"}],
                    "stream": False,
                },
            )
            assert status == 200
            body = json.loads(raw)
            assert body["object"] == "chat.completion"
            assert body["choices"][0]["message"]["role"] == "assistant"
            assert (
                body["choices"][0]["message"]["content"]
                == "echo: hello there (system_prompt: 0 chars)"
            )
            assert body["choices"][0]["finish_reason"] == "stop"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
