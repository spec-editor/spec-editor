"""Integration tests for the runnable aiohttp HTTP + WebSocket publish_cloud server."""

from __future__ import annotations

import asyncio
import gzip
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from plugins.publish_cloud.server import create_app
from plugins.publish_cloud.storage import (
    configure_publish_cloud,
    reset_publish_cloud_state,
)
from plugins.publish_cloud.team_rooms import reset_team_rooms_state


@pytest.fixture
def configured_cloud(tmp_path):
    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="http://127.0.0.1:8090",
        repo_verifier=lambda _url: True,
    )
    reset_team_rooms_state()
    yield
    reset_team_rooms_state()
    reset_publish_cloud_state()


def test_health_publish_render_and_ws_room_broadcast(configured_cloud):
    async def _run() -> None:
        async with TestClient(TestServer(create_app())) as client:
            # 1. Landing page, SEO endpoints & health check
            root_resp = await client.get("/")
            assert root_resp.status == 200
            root_html = await root_resp.text()
            assert "Spec Editor Publish Cloud" in root_html
            assert 'rel="canonical"' in root_html
            assert 'rel="icon"' in root_html
            assert 'meta name="description"' in root_html
            assert "og:image" in root_html

            for fav_path in ("/favicon.svg", "/favicon.ico"):
                fav_resp = await client.get(fav_path)
                assert fav_resp.status == 200
                assert "image/svg+xml" in fav_resp.headers.get("Content-Type", "")
                assert "#16213e" in await fav_resp.text()

            robots_resp = await client.get("/robots.txt")
            assert robots_resp.status == 200
            robots_text = await robots_resp.text()
            assert "Sitemap:" in robots_text
            assert "Disallow: /api/" in robots_text

            sitemap_resp = await client.get("/sitemap.xml")
            assert sitemap_resp.status == 200
            assert "application/xml" in sitemap_resp.headers.get("Content-Type", "")
            assert "<urlset" in await sitemap_resp.text()

            health_resp = await client.get("/health")
            assert health_resp.status == 200
            health = await health_resp.json()
            assert health["status"] == "ok"
            assert health["service"] == "publish_cloud"
            assert health["base_url"] == "http://127.0.0.1:8090"

            # 2. Publish sanitized snapshot
            snapshot = {
                "repo_url": "https://github.com/spec-editor/spec-editor",
                "requirements_model": {
                    "methodology": "waterfall",
                    "elements": [
                        {"id": "REQ-1", "title": "Sample requirement"},
                        {
                            "id": "FLD-1",
                            "title": "id",
                            "aspect": "data_entities",
                            "element_type": "field",
                            "data_type": "string",
                            "required": True,
                        },
                    ],
                },
            }
            pub_resp = await client.post("/api/v1/publish", json=snapshot)
            assert pub_resp.status == 201
            pub = await pub_resp.json()
            assert pub["ok"] is True
            snapshot_id = pub["snapshot_id"]
            assert pub["url"] == f"http://127.0.0.1:8090/s/{snapshot_id}"

            # 2b. Publish with Content-Encoding: gzip succeeds (no double-decompression)
            gz_bytes = gzip.compress(json.dumps(snapshot).encode("utf-8"))
            gz_resp = await client.post(
                "/api/v1/publish",
                data=gz_bytes,
                headers={
                    "Content-Type": "application/json",
                    "Content-Encoding": "gzip",
                    "X-Repo-Url": snapshot["repo_url"],
                },
            )
            assert gz_resp.status == 201
            gz_pub = await gz_resp.json()
            assert gz_pub["ok"] is True

            # 2c. Publish with Content-Encoding: zstd succeeds (when zstd lib is installed)
            raw_json = json.dumps(snapshot).encode("utf-8")
            zstd_bytes: bytes | None = None
            try:
                from compression import zstd as _zstd  # type: ignore[import-not-found]

                zstd_bytes = _zstd.compress(raw_json, level=3)
            except ImportError:
                try:
                    import zstandard as _zstandard  # type: ignore[import-not-found]

                    zstd_bytes = _zstandard.ZstdCompressor(level=3).compress(raw_json)
                except ImportError:
                    zstd_bytes = None
            if zstd_bytes is not None:
                zstd_resp = await client.post(
                    "/api/v1/publish",
                    data=zstd_bytes,
                    headers={
                        "Content-Type": "application/json",
                        "Content-Encoding": "zstd",
                        "X-Repo-Url": snapshot["repo_url"],
                    },
                )
                assert zstd_resp.status == 201
                zstd_pub = await zstd_resp.json()
                assert zstd_pub["ok"] is True

            # 3. Spec Editor frontend shell (when built) or fallback interactive viewer on /s/{id}
            from pathlib import Path as _Path

            repo_root = _Path(__file__).resolve().parents[3]
            has_frontend_out = (
                repo_root / "packages" / "frontend" / "out" / "index.html"
            ).is_file()
            has_atlas_dist = (
                repo_root / "plugins" / "atlas" / "dist-plugin" / "manifest.json"
            ).is_file()

            view_resp = await client.get(f"/s/{snapshot_id}")
            assert view_resp.status == 200
            csp = view_resp.headers.get("Content-Security-Policy", "")
            assert "script-src 'self'" in csp
            assert "connect-src 'self' wss: ws:" in csp
            html_body = await view_resp.text()
            assert 'rel="icon"' in html_body
            assert 'rel="canonical"' in html_body
            assert 'meta name="description"' in html_body
            assert "noindex, nofollow" in html_body
            if has_frontend_out:
                assert "'wasm-unsafe-eval'" in csp
                assert "worker-src 'self' blob:" in csp
                assert "__NEXT_DATA__" in html_body
                assert f"/s/{snapshot_id}/bootstrap.js" in html_body

            # 3a. Bootstrap, capabilities, atlas plugin manifest, and read-only host APIs
            bs_resp = await client.get(f"/s/{snapshot_id}/bootstrap.js")
            assert bs_resp.status == 200
            bs_text = await bs_resp.text()
            assert "__SPEC_EDITOR_MCP_BASE__" in bs_text
            assert "__SPEC_EDITOR_PUBLISHED_SNAPSHOT_ID__" in bs_text

            cap_resp = await client.get(
                f"/api/v1/snapshots/{snapshot_id}/host/capabilities"
            )
            assert cap_resp.status == 200
            cap_data = await cap_resp.json()
            assert "plugins" in cap_data

            if has_atlas_dist:
                assert any(p["name"] == "atlas" for p in cap_data["plugins"])
                atlas_resp = await client.get("/api/plugins/atlas/manifest.json")
                assert atlas_resp.status == 200
                atlas_manifest = await atlas_resp.json()
                assert atlas_manifest["name"] == "atlas"

            host_snap_resp = await client.get(
                f"/api/v1/snapshots/{snapshot_id}/host/api/model/snapshot"
            )
            assert host_snap_resp.status == 200
            host_snap = await host_snap_resp.json()
            assert host_snap["schemaVersion"] == 1
            assert len(host_snap["elements"]) == 2
            fld_entry = next(e for e in host_snap["elements"] if e["id"] == "FLD-1")
            assert fld_entry["projection"]["data_type"] == "string"
            assert fld_entry["projection"]["required"] is True
            assert len(host_snap["aspects"]) >= 1

            init_resp = await client.post(
                f"/api/v1/snapshots/{snapshot_id}/host/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert init_resp.status == 200
            assert (await init_resp.json())["result"]["protocolVersion"] == "2024-11-05"

            meth_resp = await client.post(
                f"/api/v1/snapshots/{snapshot_id}/host/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_methodology", "arguments": {}},
                },
            )
            assert meth_resp.status == 200
            meth_data = json.loads(
                (await meth_resp.json())["result"]["content"][0]["text"]
            )
            assert "aspects" in meth_data

            list_resp = await client.post(
                f"/api/v1/snapshots/{snapshot_id}/host/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "list_all_elements",
                        "arguments": {"fields": "tree"},
                    },
                },
            )
            assert list_resp.status == 200
            list_data = json.loads(
                (await list_resp.json())["result"]["content"][0]["text"]
            )
            assert len(list_data["elements"]) == 2
            assert any(e["id"] == "REQ-1" for e in list_data["elements"])

            jq_resp = await client.post(
                f"/api/v1/snapshots/{snapshot_id}/host/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 31,
                    "method": "tools/call",
                    "params": {"name": "journal_query", "arguments": {"limit": 10}},
                },
            )
            assert jq_resp.status == 200
            jq_body = await jq_resp.json()
            assert "result" in jq_body and not jq_body["result"].get("isError")
            jq_data = json.loads(jq_body["result"]["content"][0]["text"])
            assert jq_data["events"] == []
            assert jq_data["truncated"] is False

            read_resp = await client.post(
                f"/api/v1/snapshots/{snapshot_id}/host/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "read_element",
                        "arguments": {"element_id": "REQ-1"},
                    },
                },
            )
            assert read_resp.status == 200
            read_data = json.loads(
                (await read_resp.json())["result"]["content"][0]["text"]
            )
            assert read_data["id"] == "REQ-1"

            # 3b. Pure static HTML fallback via ?static=1 preserves script-src 'none'
            static_resp = await client.get(f"/s/{snapshot_id}?static=1")
            assert static_resp.status == 200
            assert "script-src 'none'" in static_resp.headers.get(
                "Content-Security-Policy", ""
            )

            # 3c. Graph and element API endpoints
            graph_resp = await client.get(f"/api/v1/snapshots/{snapshot_id}/graph")
            assert graph_resp.status == 200
            graph = await graph_resp.json()
            assert graph["ok"] is True
            assert len(graph["nodes"]) == 2
            assert any(n["id"] == "REQ-1" for n in graph["nodes"])

            el_resp = await client.get(f"/api/v1/snapshots/{snapshot_id}/element/REQ-1")
            assert el_resp.status == 200
            el_data = await el_resp.json()
            assert el_data["ok"] is True
            assert el_data["id"] == "REQ-1"

            js_resp = await client.get("/static/team-viewer.js")
            assert js_resp.status == 200
            js_text = await js_resp.text()
            assert "WebSocket" in js_text
            assert "diagramType" in js_text
            assert "flowchart" in js_text
            assert "mindmap" in js_text
            assert "sankey" in js_text
            assert "se-breadcrumbs" in js_text
            assert "se-node-aspect" in js_text
            assert "remoteViewports" in js_text
            assert "se-sidebar-collapse-btn" in js_text
            assert "se-sidebar-expand-btn" in js_text
            assert "scrollRatio" in js_text
            assert "applyInspectorScroll" in js_text
            assert "se-uml-pkg" in js_text
            assert "Explore package" in js_text
            css_resp = await client.get("/static/team-viewer.css")
            assert css_resp.status == 200
            assert ".se-team-bar" in await css_resp.text()

            # 4. Read-only JSON API
            json_resp = await client.get(f"/api/v1/snapshots/{snapshot_id}")
            assert json_resp.status == 200
            payload = await json_resp.json()
            assert payload["ok"] is True
            assert payload["snapshot_id"] == snapshot_id
            assert payload["snapshot"]["repo_url"] == snapshot["repo_url"]

            # 5. Two-client WebSocket room join + live cursor broadcast
            async with (
                client.ws_connect(f"/ws/rooms/{snapshot_id}?session_id=alice") as ws_a,
                client.ws_connect(f"/ws/rooms/{snapshot_id}?session_id=bob") as ws_b,
            ):
                joined_a = await asyncio.wait_for(ws_a.receive_json(), timeout=5)
                joined_b = await asyncio.wait_for(ws_b.receive_json(), timeout=5)
                assert joined_a["type"] == "joined"
                assert joined_b["type"] == "joined"

                # Bob's join presence event reaches Alice
                seen_join = False
                for _ in range(5):
                    ev = await asyncio.wait_for(ws_a.receive_json(), timeout=5)
                    if (
                        ev.get("event_type") == "presence"
                        and ev.get("session_id") == "bob"
                        and ev.get("payload", {}).get("action") == "join"
                    ):
                        seen_join = True
                        break
                assert seen_join

                # Alice publishes a cursor event; Bob receives it live
                await ws_a.send_str(
                    json.dumps(
                        {
                            "event_type": "cursor",
                            "payload": {"x": 142.5, "y": 88.0, "zoom": 1.25},
                        }
                    )
                )
                seen_cursor = False
                for _ in range(5):
                    ev = await asyncio.wait_for(ws_b.receive_json(), timeout=5)
                    if (
                        ev.get("event_type") == "cursor"
                        and ev.get("session_id") == "alice"
                    ):
                        assert ev["payload"]["x"] == 142.5
                        assert ev["payload"]["y"] == 88.0
                        seen_cursor = True
                        break
                assert seen_cursor

    asyncio.run(_run())


def test_sanitize_markdown_no_redos():
    """Unclosed nested parentheses in markdown links must render in linear time."""
    import time

    from plugins.publish_cloud.renderer import sanitize_markdown_to_html

    evil = "[label](http://example.com/" + "a(" * 40
    t0 = time.monotonic()
    out = sanitize_markdown_to_html(evil)
    assert time.monotonic() - t0 < 0.5
    assert "label" in out


def test_unpublish_requires_valid_delete_token_and_removes_snapshot(configured_cloud):
    async def _run() -> None:
        async with TestClient(TestServer(create_app())) as client:
            snapshot = {
                "repo_url": "https://github.com/spec-editor/spec-editor",
                "requirements_model": {
                    "methodology": "waterfall",
                    "elements": [{"id": "REQ-1", "title": "To be unpublished"}],
                },
            }
            pub_resp = await client.post("/api/v1/publish", json=snapshot)
            assert pub_resp.status == 201
            pub = await pub_resp.json()
            sid = pub["snapshot_id"]
            token = pub["delete_token"]
            assert isinstance(token, str) and len(token) >= 16

            # Missing or wrong delete token must be refused with 403
            missing = await client.delete(f"/api/v1/snapshots/{sid}")
            assert missing.status == 403
            wrong = await client.delete(
                f"/api/v1/snapshots/{sid}",
                headers={"X-Delete-Token": "wrong-token"},
            )
            assert wrong.status == 403

            # Snapshot is still readable after rejected unpublish attempts
            still_there = await client.get(f"/api/v1/snapshots/{sid}")
            assert still_there.status == 200

            # Valid token deletes snapshot and returns 200
            ok_resp = await client.delete(
                f"/api/v1/snapshots/{sid}",
                headers={"X-Delete-Token": token},
            )
            assert ok_resp.status == 200
            ok_body = await ok_resp.json()
            assert ok_body["ok"] is True
            assert ok_body["unpublished"] is True

            # Snapshot and viewer now return 404
            gone_json = await client.get(f"/api/v1/snapshots/{sid}")
            assert gone_json.status == 404
            gone_html = await client.get(f"/s/{sid}")
            assert gone_html.status == 404

    asyncio.run(_run())
