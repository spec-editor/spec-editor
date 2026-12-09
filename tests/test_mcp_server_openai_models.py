"""Tests for GET /v1/models and real-client OpenAI compatibility.



``tests/test_mcp_openai_adapter.py`` covers the pure format adapter;
``tests/test_mcp_server_openai_stream.py`` covers the SSE transport for
``POST /v1/chat/completions``. This file covers:

- ``GET /v1/models`` (route dispatch, ``openai_api`` gating, response
  shape) via raw HTTP, and
- end-to-end compatibility with the real ``openai`` Python SDK against
  both endpoints (non-streaming, streaming, unknown model, disabled
  flag) — the acceptance criterion is "a real OpenAI client works
  against this server", not just "our own JSON parser accepts our own
  JSON".
"""

from __future__ import annotations

import json
from http.client import HTTPConnection
from pathlib import Path

import openai
import pytest

from src.tracing import implements_module

implements_module("COM-124")


pytestmark = pytest.mark.usefixtures("loopback_listener")

from src.mcp.server import MCPHandler
from tests.test_mcp_server import _start_http_server, _wait_until_ready
from tests.test_mcp_server_openai_stream import _make_project


def _get(port: int, path: str) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class TestModelsEndpoint:
    """Integration: real HTTP server, GET /v1/models."""

    def test_lists_default_agent_in_openai_format(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _get(port, "/v1/models")
            assert status == 200
            body = json.loads(raw)
            assert body["object"] == "list"
            ids = [m["id"] for m in body["data"]]
            assert ids == ["spec-editor"]
            for model in body["data"]:
                assert model["object"] == "model"
                assert isinstance(model["created"], int)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_lists_configured_agents(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, agents=["spec-editor", "analyst"])
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _get(port, "/v1/models")
            assert status == 200
            ids = [m["id"] for m in json.loads(raw)["data"]]
            assert ids == ["spec-editor", "analyst"]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_disabled_by_default_returns_404_openai_error_body(
        self, tmp_path: Path
    ) -> None:
        project = _make_project(tmp_path, enabled=False)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            status, raw = _get(port, "/v1/models")
            assert status == 404
            body = json.loads(raw)
            assert body["error"]["message"]
            assert body["error"]["type"]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class TestRealOpenAIClientCompatibility:
    """Integration: the real ``openai`` Python SDK talking to this server."""

    def _client(self, port: int) -> openai.OpenAI:
        return openai.OpenAI(
            api_key="unused", base_url=f"http://127.0.0.1:{port}/v1", timeout=5
        )

    def test_models_list_and_non_streaming_chat_completion(
        self, tmp_path: Path
    ) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            client = self._client(port)

            models = client.models.list()
            assert [m.id for m in models.data] == ["spec-editor"]

            completion = client.chat.completions.create(
                model="spec-editor",
                messages=[{"role": "user", "content": "hello there"}],
            )
            assert completion.object == "chat.completion"
            assert completion.model == "spec-editor"
            assert completion.choices[0].message.role == "assistant"
            assert (
                completion.choices[0].message.content
                == "echo: hello there (system_prompt: 0 chars)"
            )
            assert completion.choices[0].finish_reason == "stop"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_streaming_chat_completion(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            client = self._client(port)

            stream = client.chat.completions.create(
                model="spec-editor",
                messages=[{"role": "user", "content": "hello there"}],
                stream=True,
            )
            chunks = list(stream)
            assert len(chunks) >= 2
            for chunk in chunks:
                assert chunk.object == "chat.completion.chunk"
                assert chunk.model == "spec-editor"

            content = "".join(c.choices[0].delta.content or "" for c in chunks)
            assert content == "echo: hello there (system_prompt: 0 chars)"
            assert chunks[-1].choices[0].finish_reason == "stop"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_unknown_model_raises_not_found_with_openai_error_body(
        self, tmp_path: Path
    ) -> None:
        project = _make_project(tmp_path)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            client = self._client(port)

            with pytest.raises(openai.NotFoundError) as exc_info:
                client.chat.completions.create(
                    model="not-a-real-agent",
                    messages=[{"role": "user", "content": "hi"}],
                )
            assert exc_info.value.status_code == 404
            assert exc_info.value.body["type"] == "invalid_request_error"
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_disabled_flag_returns_404_for_both_endpoints(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, enabled=False)
        handler = MCPHandler(project_path=project, writable=True)
        server, thread, port = _start_http_server(handler)
        try:
            _wait_until_ready(port)
            client = self._client(port)

            with pytest.raises(openai.NotFoundError) as models_exc:
                client.models.list()
            assert models_exc.value.status_code == 404

            with pytest.raises(openai.NotFoundError) as chat_exc:
                client.chat.completions.create(
                    model="spec-editor",
                    messages=[{"role": "user", "content": "hi"}],
                )
            assert chat_exc.value.status_code == 404
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
