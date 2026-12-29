"""Integration tests for centralized stats & priors MCP endpoint."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiohttp.test_utils import TestClient, TestServer

from plugins.publish_cloud.server import create_app
from plugins.publish_cloud.stats_mcp import STATS_SCHEMA_VERSION, StatsMcpConfig
from plugins.publish_cloud.storage import (
    configure_publish_cloud,
    reset_publish_cloud_state,
)
from src.tracing import verifies


def _rpc(tool: str, arguments: dict[str, Any], rpc_id: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }


def _task_record(
    record_id: str,
    *,
    outcome: str = "success",
    cost: float = 1.0,
    source_id: str = "src1",
    verification_strength: float = 0.8,
) -> dict[str, Any]:
    return {
        "record_id": record_id,
        "schema_version": 2,
        "timestamp": datetime.now(UTC)
        .replace(minute=0, second=0, microsecond=0)
        .isoformat(),
        "class_key": "coding-small-domain-backend",
        "arm": {
            "model": "alpha",
            "provider": "anthropic",
            "model_version": "v1",
            "harness": "55aa01bc",
        },
        "outcome": outcome,
        "cost": cost,
        "moves": 2,
        "attribution": "coder/code_defect",
        "verification_strength": verification_strength,
        "source_id": source_id,
    }


def _tester_summary(record_id: str, *, install_id: str = "inst-1") -> dict[str, Any]:
    now_iso = datetime.now(UTC).isoformat()
    return {
        "record_id": record_id,
        "record_type": "tester_summary",
        "schema_version": 1,
        "timestamp": now_iso,
        "installation_id": install_id,
        "tester_code": "T-100",
        "first_run_steps": {"init_completed": now_iso},
        "pipeline_hours": 1.5,
        "stall_counts": {"idle": 1},
        "failure_counts": {},
        "views_opened": {"inbox": 3},
        "error_signatures": [],
        "product_version": "2.3.0",
        "platform": "darwin",
    }


def _count_rows(db_path: Path, table: str) -> int:
    with sqlite3.connect(str(db_path)) as conn:
        row = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        return int(row[0]) if row else 0


def test_stats_mcp_separates_authed_and_anonymous_storage(tmp_path: Path) -> None:
    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="http://127.0.0.1:8090",
        repo_verifier=lambda _url: True,
    )
    priors_dir = tmp_path / "priors"
    client_token = "tok-alpha-secret"
    admin_token = "tok-admin-secret"
    stats_cfg = StatsMcpConfig(
        storage_dir=priors_dir,
        client_tokens=frozenset({client_token}),
        admin_token=admin_token,
        include_anonymous=True,
    )

    async def _run() -> None:
        app = create_app(stats_config=stats_cfg)
        async with TestClient(TestServer(app)) as client:
            # 1. Anonymous push -> ONLY anonymous.sqlite
            anon_resp = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "schema_version": 2,
                        "source_id": "anon-src",
                        "records": [
                            _task_record(
                                "anon-1", outcome="fail", cost=3.0, source_id="anon-src"
                            )
                        ],
                    },
                ),
            )
            assert anon_resp.status == 200
            anon_data = await anon_resp.json()
            assert anon_data["result"]["structuredContent"]["accepted_record_ids"] == [
                "anon-1"
            ]
            assert _count_rows(priors_dir / "anonymous.sqlite", "task_records") == 1
            assert _count_rows(priors_dir / "authed.sqlite", "task_records") == 0

            # 2. Invalid Bearer token -> 401 (never falls back to anonymous!)
            bad_resp = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": "Bearer wrong-token"},
                json=_rpc(
                    "stats_push",
                    {"protocol_version": 1, "records": [_task_record("bad-1")]},
                ),
            )
            assert bad_resp.status == 401
            assert _count_rows(priors_dir / "anonymous.sqlite", "task_records") == 1
            assert _count_rows(priors_dir / "authed.sqlite", "task_records") == 0

            # 3. Valid Bearer token -> ONLY authed.sqlite with hashed client_id
            auth_resp = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {client_token}"},
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "schema_version": 2,
                        "source_id": "auth-src",
                        "records": [
                            _task_record(
                                "auth-1",
                                outcome="success",
                                cost=1.0,
                                source_id="auth-src",
                            ),
                            _task_record(
                                "auth-1",
                                outcome="fail",
                                cost=99.0,
                                source_id="auth-src",
                            ),  # dup
                            {
                                **_task_record("extra-1"),
                                "sneaky_field": "nope",
                            },  # rejected
                        ],
                    },
                ),
            )
            assert auth_resp.status == 200
            auth_data = await auth_resp.json()
            assert auth_data["result"]["structuredContent"]["accepted_record_ids"] == [
                "auth-1",
                "auth-1",
            ]
            assert _count_rows(priors_dir / "authed.sqlite", "task_records") == 1
            assert _count_rows(priors_dir / "anonymous.sqlite", "task_records") == 1

            expected_client_id = hashlib.sha256(
                client_token.encode("utf-8")
            ).hexdigest()[:12]
            with sqlite3.connect(str(priors_dir / "authed.sqlite")) as conn:
                row = conn.execute(
                    "SELECT client_id, outcome, cost FROM task_records WHERE record_id = 'auth-1'"
                ).fetchone()
                assert row == (expected_client_id, "success", 1.0)
                assert client_token not in json.dumps(row)

            # 4. Health reports counts without sensitive info
            health_resp = await client.get("/health")
            assert health_resp.status == 200
            health = await health_resp.json()
            assert health["stats"]["authed_task_records"] == 1
            assert health["stats"]["anonymous_task_records"] == 1
            assert health["stats"]["priors_pairs"] == 1

            # 5. priors_pull returns closed schema matching docs/DELIVERY.md
            pull_resp = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc(
                    "priors_pull", {"protocol_version": 1, "current_version": None}
                ),
            )
            assert pull_resp.status == 200
            pull_body = (await pull_resp.json())["result"]["structuredContent"]
            assert set(pull_body.keys()) == {"protocol_version", "version", "priors"}
            assert pull_body["protocol_version"] == 1
            assert len(pull_body["priors"]) == 1
            prior = pull_body["priors"][0]
            assert set(prior.keys()) == {
                "class_key",
                "arm",
                "success_rate",
                "cost",
                "observation_weight",
            }
            assert abs(prior["success_rate"] - 0.5) < 1e-6

            # 6. tester_funnel_status gated by admin token
            anon_summary = _tester_summary("ts-anon-1", install_id="inst-anon")
            auth_summary = _tester_summary("ts-auth-1", install_id="inst-auth")
            await client.post(
                "/api/v1/stats/mcp",
                json=_rpc(
                    "stats_push", {"protocol_version": 1, "records": [anon_summary]}
                ),
            )
            await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {client_token}"},
                json=_rpc(
                    "stats_push", {"protocol_version": 1, "records": [auth_summary]}
                ),
            )

            denied = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc("tester_funnel_status", {"protocol_version": 1}),
            )
            assert denied.status == 403

            wrong_admin = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {client_token}"},
                json=_rpc("tester_funnel_status", {"protocol_version": 1}),
            )
            assert wrong_admin.status == 403

            allowed = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {admin_token}"},
                json=_rpc("tester_funnel_status", {"protocol_version": 1}),
            )
            assert allowed.status == 200
            testers = (await allowed.json())["result"]["structuredContent"]["testers"]
            assert {t["auth_tier"] for t in testers} == {"authed", "anonymous"}

            only_authed = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {admin_token}"},
                json=_rpc(
                    "tester_funnel_status", {"protocol_version": 1, "tier": "authed"}
                ),
            )
            assert only_authed.status == 200
            authed_testers = (await only_authed.json())["result"]["structuredContent"][
                "testers"
            ]
            assert [t["installation_id"] for t in authed_testers] == ["inst-auth"]

    import asyncio

    try:
        asyncio.run(_run())
    finally:
        reset_publish_cloud_state()


def test_stats_mcp_exclude_anonymous_and_rate_limit(tmp_path: Path) -> None:
    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="http://127.0.0.1:8090",
        repo_verifier=lambda _url: True,
    )
    stats_cfg = StatsMcpConfig(
        storage_dir=tmp_path / "priors",
        client_tokens=frozenset({"tok-1"}),
        include_anonymous=False,
        push_anon_per_day=1,
    )

    async def _run() -> None:
        app = create_app(stats_config=stats_cfg)
        async with TestClient(TestServer(app)) as client:
            r1 = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "records": [_task_record("a1", source_id="s1")],
                    },
                ),
            )
            assert r1.status == 200

            # Second anonymous push exceeds limit -> 429
            r2 = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "records": [_task_record("a2", source_id="s1")],
                    },
                ),
            )
            assert r2.status == 429

            # include_anonymous=False -> empty priors
            pull_empty = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc("priors_pull", {"protocol_version": 1}),
            )
            assert (await pull_empty.json())["result"]["structuredContent"][
                "priors"
            ] == []

            # Authed push is still included in priors
            r_auth = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": "Bearer tok-1"},
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "records": [
                            _task_record("u1", outcome="success", source_id="s2")
                        ],
                    },
                ),
            )
            assert r_auth.status == 200

            pull_after = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc("priors_pull", {"protocol_version": 1}),
            )
            priors = (await pull_after.json())["result"]["structuredContent"]["priors"]
            assert len(priors) == 1
            assert priors[0]["success_rate"] == 1.0

    import asyncio

    try:
        asyncio.run(_run())
    finally:
        reset_publish_cloud_state()


def test_stats_mcp_roundtrip_with_cycle_client(tmp_path: Path) -> None:
    """End-to-end roundtrip using real StatsExchangeClient + StreamableHttpTransport."""
    import asyncio
    import threading

    import pytest
    from aiohttp import web

    pytest.importorskip("spec_editor_cycle")
    from spec_editor_cycle.stats_priors.client import (
        ExchangeStatus,
        StatsExchangeClient,
    )
    from spec_editor_cycle.stats_priors.models import Arm, Outcome, StatsAggregate
    from spec_editor_cycle.stats_priors.store import StatsStore
    from spec_editor_cycle.stats_priors.transport import StreamableHttpTransport

    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="http://127.0.0.1:0",
        repo_verifier=lambda _url: True,
    )
    client_token = "tok-cycle-e2e"
    stats_cfg = StatsMcpConfig(
        storage_dir=tmp_path / "priors",
        client_tokens=frozenset({client_token}),
    )

    ready = threading.Event()
    stop_box: dict[str, Any] = {}
    url_box: dict[str, str] = {}

    def _serve() -> None:
        async def _main() -> None:
            app = create_app(stats_config=stats_cfg)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
            url_box["url"] = f"http://127.0.0.1:{port}/api/v1/stats/mcp"
            stop_evt = asyncio.Event()
            stop_box["loop"] = asyncio.get_running_loop()
            stop_box["event"] = stop_evt
            ready.set()
            await stop_evt.wait()
            await runner.cleanup()

        asyncio.run(_main())

    thread = threading.Thread(target=_serve, daemon=True)
    thread.start()
    assert ready.wait(timeout=5.0)
    try:
        proj = tmp_path / "project"
        proj.mkdir()
        (proj / "local.yaml").write_text(
            f"stats:\n  outbound: true\n  server_url: {url_box['url']}\n  token: {client_token}\n",
            encoding="utf-8",
        )
        store = StatsStore(proj / "delivery" / "stats")
        store.append(
            StatsAggregate(
                record_id="e2e-rec-1",
                timestamp=datetime.now(UTC),
                class_key="coding-small-domain-backend",
                arm=Arm(
                    model="alpha",
                    provider="anthropic",
                    model_version="v1",
                    harness="55aa01bc",
                ),
                outcome=Outcome.SUCCESS,
                cost=1.5,
                moves=2,
                attribution="coder/code_defect",
                verification_strength=0.9,
                source_id="proj-e2e",
            )
        )
        client = StatsExchangeClient(proj, store=store)
        run = client.run(StreamableHttpTransport(), manual=True)
        assert run.push is not None and run.push.status is ExchangeStatus.OK
        assert "e2e-rec-1" in run.push.acknowledged_record_ids
        assert run.pull is not None and run.pull.status is ExchangeStatus.OK
        assert run.pull.version is not None
        assert _count_rows(tmp_path / "priors" / "authed.sqlite", "task_records") == 1
        assert (
            _count_rows(tmp_path / "priors" / "anonymous.sqlite", "task_records") == 0
        )
    finally:
        stop_box["loop"].call_soon_threadsafe(stop_box["event"].set)
        thread.join(timeout=5.0)
        reset_publish_cloud_state()


@verifies("ENT-011", "COM-803")
def test_stats_mcp_schema_v3_context_buckets_rsi_cohort_and_v2_compat(
    tmp_path: Path,
) -> None:
    """Hosted stats_mcp validates schema v3 closed enums, rejects invalid values, and accepts v1/v2."""
    import asyncio

    assert STATS_SCHEMA_VERSION == 3
    configure_publish_cloud(
        storage_dir=tmp_path / "snapshots",
        base_url="http://127.0.0.1:8090",
        repo_verifier=lambda _url: True,
    )
    priors_dir = tmp_path / "priors"
    client_token = "tok-v3-secret"
    stats_cfg = StatsMcpConfig(
        storage_dir=priors_dir,
        client_tokens=frozenset({client_token}),
        include_anonymous=True,
    )

    async def _run() -> None:
        app = create_app(stats_config=stats_cfg)
        async with TestClient(TestServer(app)) as client:
            v3_valid = {
                **_task_record("v3-valid-1", outcome="success", cost=2.0),
                "schema_version": 3,
                "prompt_tokens": 32000,
                "completion_tokens": 1500,
                "cache_tokens": 12000,
                "context_tokens_bucket": "16k_64k",
                "coding_mode": "fresh_session",
                "rsi_cohort": "holdout",
                "skill_source": "generated",
            }
            v2_compat = _task_record("v2-compat-1", outcome="fail", cost=4.0)
            v1_compat = {
                k: v
                for k, v in _task_record("v1-compat-1", outcome="success", cost=1.0).items()
                if k not in {"prompt_tokens", "completion_tokens", "cache_tokens"}
            }
            v1_compat["schema_version"] = 1

            bad_bucket = {**v3_valid, "record_id": "bad-bucket", "context_tokens_bucket": "bad bucket"}
            bad_mode = {**v3_valid, "record_id": "bad-mode", "coding_mode": "manual"}
            bad_cohort = {**v3_valid, "record_id": "bad-cohort", "rsi_cohort": "invalid"}
            bad_source = {**v3_valid, "record_id": "bad-source", "skill_source": "local_file"}
            bad_extra = {**v3_valid, "record_id": "bad-extra", "free_text": "leaked"}

            resp = await client.post(
                "/api/v1/stats/mcp",
                headers={"Authorization": f"Bearer {client_token}"},
                json=_rpc(
                    "stats_push",
                    {
                        "protocol_version": 1,
                        "schema_version": 3,
                        "source_id": "src1",
                        "records": [
                            v3_valid,
                            v2_compat,
                            v1_compat,
                            bad_bucket,
                            bad_mode,
                            bad_cohort,
                            bad_source,
                            bad_extra,
                        ],
                    },
                ),
            )
            assert resp.status == 200
            accepted = (await resp.json())["result"]["structuredContent"]["accepted_record_ids"]
            assert accepted == ["v3-valid-1", "v2-compat-1", "v1-compat-1"]

            with sqlite3.connect(str(priors_dir / "authed.sqlite")) as conn:
                rows = dict(
                    conn.execute(
                        "SELECT record_id, payload_json FROM task_records"
                    ).fetchall()
                )
            assert set(rows) == {"v3-valid-1", "v2-compat-1", "v1-compat-1"}
            stored_v3 = json.loads(rows["v3-valid-1"])
            assert stored_v3["schema_version"] == 3
            assert stored_v3["context_tokens_bucket"] == "16k_64k"
            assert stored_v3["coding_mode"] == "fresh_session"
            assert stored_v3["rsi_cohort"] == "holdout"
            assert stored_v3["skill_source"] == "generated"

            stored_v2 = json.loads(rows["v2-compat-1"])
            assert stored_v2["schema_version"] == 2
            assert stored_v2["context_tokens_bucket"] == "unknown"
            assert stored_v2["coding_mode"] == "unknown"
            assert stored_v2["rsi_cohort"] == "unknown"
            assert stored_v2["skill_source"] == "unknown"

            pull_resp = await client.post(
                "/api/v1/stats/mcp",
                json=_rpc("priors_pull", {"protocol_version": 1, "current_version": None}),
            )
            assert pull_resp.status == 200
            priors = (await pull_resp.json())["result"]["structuredContent"]["priors"]
            assert len(priors) == 1
            assert abs(priors[0]["success_rate"] - (2.0 / 3.0)) < 1e-6

    try:
        asyncio.run(_run())
    finally:
        reset_publish_cloud_state()
