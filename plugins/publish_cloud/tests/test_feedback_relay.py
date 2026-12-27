"""Unit and HTTP integration tests for the hosted Feedback Relay on publish_cloud."""

from __future__ import annotations

import asyncio
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from plugins.publish_cloud.feedback_relay import FeedbackRelayConfig
from plugins.publish_cloud.server import create_app
from plugins.publish_cloud.storage import configure_publish_cloud


def _run(coro):
    return asyncio.run(coro)


def _make_app(tmp_path: Path, **relay_kwargs):
    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="https://publish.spec-editor.com",
    )
    fcfg = FeedbackRelayConfig(
        db_path=tmp_path / "feedback" / "feedback.sqlite",
        base_url="https://publish.spec-editor.com",
        **relay_kwargs,
    )
    return create_app(feedback_config=fcfg)


def test_feedback_relay_full_lifecycle_and_sdk_compat(
    tmp_path: Path, monkeypatch
) -> None:
    import plugins.publish_cloud.server as publish_server

    if not publish_server._SDK_WEB_BUNDLE.is_file():
        stub_bundle = tmp_path / "spec-editor-sdk.js"
        stub_bundle.write_text(
            "window.SpecEditorSDK = { init: function() {} };\n", encoding="utf-8"
        )
        monkeypatch.setattr(publish_server, "_SDK_WEB_BUNDLE", stub_bundle)

    app = _make_app(tmp_path)

    async def _scenario() -> None:
        async with TestClient(TestServer(app)) as client:
            # 1. Serve SDK bundle with CORS
            r_sdk = await client.get("/sdk/spec-editor-sdk.js")
            assert r_sdk.status == 200
            assert r_sdk.headers.get("Access-Control-Allow-Origin") == "*"
            assert "SpecEditorSDK" in await r_sdk.text()

            # 2. Provision per-project inbox
            r_box = await client.post(
                "/api/v1/feedback/inboxes",
                json={
                    "project_slug": "agentspodium.com",
                    "allowed_origins": ["https://agentspodium.com"],
                    "vote_enabled": True,
                    "boost_enabled": True,
                },
            )
            assert r_box.status == 201
            box = await r_box.json()
            assert box["ok"] is True
            assert box["widget_key"].startswith("sew_")
            assert box["pull_token"].startswith("sep_")
            assert (
                box["sdk_url"]
                == "https://publish.spec-editor.com/sdk/spec-editor-sdk.js"
            )
            widget_key = box["widget_key"]
            pull_token = box["pull_token"]

            # 3. Owner syncs public requests for offline visitors
            r_sync = await client.post(
                "/api/v1/feedback/requests/sync",
                headers={"Authorization": f"Bearer {pull_token}"},
                json={
                    "requests": [
                        {
                            "id": "SRC-101",
                            "title": "Dark mode toggle",
                            "state": "asked",
                            "likes": 3,
                        },
                        {
                            "id": "SRC-102",
                            "title": "CSV export",
                            "state": "in work",
                            "likes": 7,
                        },
                    ],
                },
            )
            assert r_sync.status == 200
            assert (await r_sync.json())["synced"] == 2

            # 4. Origin restriction enforced on public routes
            r_bad_origin = await client.get(
                "/api/v1/feedback/requests",
                headers={
                    "Authorization": f"Bearer {widget_key}",
                    "Origin": "https://evil.example",
                },
            )
            assert r_bad_origin.status == 403

            # 5. Public visitor lists requests via SDK-compatible path
            r_list = await client.get(
                "/api/v1/feedback/hooks/breakpoint/requests",
                headers={
                    "Authorization": f"Bearer {widget_key}",
                    "Origin": "https://agentspodium.com",
                },
            )
            assert r_list.status == 200
            assert (
                r_list.headers.get("Access-Control-Allow-Origin")
                == "https://agentspodium.com"
            )
            listed = await r_list.json()
            assert listed["vote_enabled"] is True
            assert len(listed["requests"]) == 2
            assert listed["requests"][0]["id"] == "SRC-102"

            # 6. Visitor submits feedback (with screenshot + submitted_by) via SDK hook
            r_sub = await client.post(
                "/api/v1/feedback/hooks/breakpoint",
                headers={
                    "Authorization": f"Bearer {widget_key}",
                    "Origin": "https://agentspodium.com",
                },
                json={
                    "schema": "spec-editor/breakpoint-capture/v1",
                    "app": "agentspodium.com",
                    "reporter": "alice@agentspodium.com",
                    "session_id": "sess-1",
                    "captured_at": "2026-12-27T02:00:00Z",
                    "screen": {"route": "/pricing", "title": "Pricing"},
                    "element": {"path": "button.upgrade-cta", "text": "Upgrade"},
                    "note": "Upgrade button overlaps footer on narrow screens",
                    "screenshot": "data:image/png;base64,iVBORw0KGgo=",
                },
            )
            assert r_sub.status == 201
            sub = await r_sub.json()
            assert sub["ok"] is True
            assert sub["submitted_by"] == "alice@agentspodium.com"
            fb_id = sub["id"]

            # 7. Anonymous visitor votes on SRC-101 (idempotent) and boosts SRC-101
            r_vote1 = await client.post(
                "/api/v1/feedback/hooks/breakpoint/requests/SRC-101/vote",
                headers={"Authorization": f"Bearer {widget_key}"},
                json={"user_id": "visitor:anon-42"},
            )
            assert r_vote1.status == 200
            v1 = await r_vote1.json()
            assert v1["voted"] is True
            assert v1["likes"] == 4

            r_vote2 = await client.post(
                "/api/v1/feedback/hooks/breakpoint/requests/SRC-101/vote",
                headers={"Authorization": f"Bearer {widget_key}"},
                json={"user_id": "visitor:anon-42"},
            )
            assert r_vote2.status == 200
            v2 = await r_vote2.json()
            assert v2["already_voted"] is True
            assert v2["likes"] == 4

            r_boost = await client.post(
                "/api/v1/feedback/hooks/breakpoint/boost/submit",
                headers={"Authorization": f"Bearer {widget_key}"},
                json={
                    "request_id": "SRC-101",
                    "user_id": "bob@agentspodium.com",
                    "amount_usd": 50,
                    "currency": "USD",
                    "mode": "estimate",
                },
            )
            assert r_boost.status == 201
            b = await r_boost.json()
            assert b["submitted_by"] == "bob@agentspodium.com"
            assert b["amount"] == 50.0

            # 8. Private pull rejects widget_key (must require pull_token)
            r_unauth = await client.get(
                "/api/v1/feedback/pull",
                headers={"Authorization": f"Bearer {widget_key}"},
            )
            assert r_unauth.status == 401

            # 9. Owner pulls all 3 queued items (feedback, vote, boost)
            r_pull = await client.get(
                "/api/v1/feedback/pull",
                headers={"Authorization": f"Bearer {pull_token}"},
            )
            assert r_pull.status == 200
            pulled = await r_pull.json()
            assert len(pulled["items"]) == 3
            kinds = [it["kind"] for it in pulled["items"]]
            assert kinds == ["feedback", "vote", "boost"]
            assert pulled["items"][0]["submitted_by"] == "alice@agentspodium.com"
            assert (
                pulled["items"][0]["payload"]["screenshot"]
                == "data:image/png;base64,iVBORw0KGgo="
            )
            assert pulled["items"][1]["submitted_by"] == "visitor:anon-42"
            assert pulled["items"][2]["submitted_by"] == "bob@agentspodium.com"

            # Status before ack is queued
            r_st1 = await client.get(
                f"/api/v1/feedback/hooks/breakpoint/{fb_id}/status",
                headers={"Authorization": f"Bearer {widget_key}"},
            )
            assert (await r_st1.json())["dialogue_status"] == "queued"

            # 10. Owner acknowledges pulled items
            item_ids = [it["item_id"] for it in pulled["items"]]
            r_ack = await client.post(
                "/api/v1/feedback/ack",
                headers={"Authorization": f"Bearer {pull_token}"},
                json={"item_ids": item_ids},
            )
            assert r_ack.status == 200
            ack_data = await r_ack.json()
            assert ack_data["acked"] == 3
            assert ack_data["remaining"] == 0

            # Status after ack is synced; subsequent pull is empty
            r_st2 = await client.get(
                f"/api/v1/feedback/hooks/breakpoint/{fb_id}/status",
                headers={"Authorization": f"Bearer {widget_key}"},
            )
            assert (await r_st2.json())["dialogue_status"] == "synced"

            r_pull2 = await client.get(
                "/api/v1/feedback/pull",
                headers={"Authorization": f"Bearer {pull_token}"},
            )
            assert (await r_pull2.json())["items"] == []

            # 11. Health reports feedback_relay summary
            r_health = await client.get("/health")
            h = await r_health.json()
            assert h["feedback_relay"]["inboxes"] == 1
            assert h["feedback_relay"]["pending_items"] == 0
            assert h["feedback_relay"]["total_items"] == 3

    _run(_scenario())


def test_feedback_relay_rate_limit_and_screenshot_cap(tmp_path: Path) -> None:
    app = _make_app(
        tmp_path,
        max_screenshot_bytes=64,
        public_rpm_per_ip=2,
    )

    async def _scenario() -> None:
        async with TestClient(TestServer(app)) as client:
            box = await (
                await client.post(
                    "/api/v1/feedback/inboxes", json={"project_slug": "demo"}
                )
            ).json()
            wk = box["widget_key"]

            # Oversized screenshot -> 413
            r_big = await client.post(
                "/api/v1/feedback/submit",
                headers={"Authorization": f"Bearer {wk}"},
                json={"note": "huge img", "screenshot": "A" * 200},
            )
            assert r_big.status == 413

            # Second request allowed (total 2/min), third rate-limited (429)
            r_ok = await client.post(
                "/api/v1/feedback/submit",
                headers={"Authorization": f"Bearer {wk}"},
                json={"note": "ok feedback"},
            )
            assert r_ok.status == 201

            r_lim = await client.post(
                "/api/v1/feedback/submit",
                headers={"Authorization": f"Bearer {wk}"},
                json={"note": "too fast"},
            )
            assert r_lim.status == 429

    _run(_scenario())
