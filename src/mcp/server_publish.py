"""HTTP handlers for publish, unpublish, status, and progress endpoints."""

from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from src.tracing import implements, implements_module

implements_module(
    "COM-3232",
    note="Publish/unpublish HTTP handlers extracted from src/mcp/server_http.py.",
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


@implements("COM-3230")
def handle_publish_snapshot(http_handler: Any) -> None:
    from src.export.publish_snapshot import export_publish_snapshot

    try:
        length = int(http_handler.headers.get("Content-Length") or 0)
    except ValueError:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    if length <= 0 or length > 65_536:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    try:
        data = json.loads(http_handler.rfile.read(length))
    except (ValueError, OSError):
        http_handler._send_json(400, {"ok": False, "error": "invalid_json"})
        return
    if not isinstance(data, dict):
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    repo_url = data.get("repo_url")
    if not isinstance(repo_url, str) or not repo_url.strip():
        http_handler._send_json(400, {"ok": False, "error": "invalid_repo_url"})
        return
    handler = getattr(http_handler, "mcp_handler", None)
    project_path = (
        getattr(handler, "_project_path", None) if handler is not None else None
    )
    if project_path is None:
        http_handler._send_json(400, {"ok": False, "error": "project_unavailable"})
        return
    try:
        snapshot = export_publish_snapshot(Path(project_path), repo_url.strip())
    except ValueError as exc:
        http_handler._send_json(400, {"ok": False, "error": str(exc)})
        return
    http_handler._send_json(200, {"ok": True, "snapshot": snapshot})


@implements("COM-3232")
def handle_publish(http_handler: Any) -> None:
    from src.config.layered_settings import load_settings

    try:
        length = int(http_handler.headers.get("Content-Length") or 0)
    except ValueError:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    if length < 0 or length > 65_536:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    if length == 0:
        data: dict[str, Any] = {}
    else:
        try:
            parsed_body = json.loads(http_handler.rfile.read(length))
        except (ValueError, OSError):
            http_handler._send_json(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(parsed_body, dict):
            http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        data = parsed_body

    handler = getattr(http_handler, "mcp_handler", None)
    project_path = (
        getattr(handler, "_project_path", None) if handler is not None else None
    )
    if project_path is None:
        http_handler._send_json(400, {"ok": False, "error": "project_unavailable"})
        return
    project_dir = Path(project_path)

    raw_endpoint = data.get("endpoint")
    endpoint = raw_endpoint.strip() if isinstance(raw_endpoint, str) else ""
    if not endpoint:
        endpoint = load_settings(project_dir).get_str("publish_endpoint").strip()
    if not endpoint:
        http_handler._send_json(400, {"ok": False, "error": "missing_publish_endpoint"})
        return
    parsed_url = urllib.parse.urlparse(endpoint)
    if parsed_url.scheme not in ("http", "https") or not parsed_url.netloc:
        http_handler._send_json(400, {"ok": False, "error": "invalid_publish_endpoint"})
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
        http_handler._send_json(400, {"ok": False, "error": "missing_repo_url"})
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
            http_handler._send_json(400, {"ok": False, "error": str(exc)})
            return

        _set_publish_progress(project_dir, active=True, percent=74, stage="compressing")
        body, encoding = compress_publish_payload(body)
        upload_headers = {
            "Content-Type": "application/json",
            "X-Repo-Url": repo_url,
        }
        if encoding:
            upload_headers["Content-Encoding"] = encoding
        _set_publish_progress(project_dir, active=True, percent=82, stage="uploading")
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
            http_handler._send_json(502, {"ok": False, "error": err_msg})
            return
        except urllib.error.URLError as exc:
            http_handler._send_json(
                502, {"ok": False, "error": f"upload_failed: {exc.reason}"}
            )
            return

        try:
            resp_data = json.loads(raw_resp.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            http_handler._send_json(
                502, {"ok": False, "error": "invalid_endpoint_response"}
            )
            return
        live_url = resp_data.get("url") if isinstance(resp_data, dict) else None
        if not isinstance(live_url, str) or not live_url.strip():
            http_handler._send_json(502, {"ok": False, "error": "missing_live_url"})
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
        http_handler._send_json(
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
def handle_publish_progress(http_handler: Any) -> None:
    handler = getattr(http_handler, "mcp_handler", None)
    project_path = (
        getattr(handler, "_project_path", None) if handler is not None else None
    )
    if project_path is None:
        http_handler._send_json(
            200, {"ok": True, "active": False, "percent": 0, "stage": "idle"}
        )
        return
    state = _get_publish_progress(Path(project_path))
    http_handler._send_json(200, {"ok": True, **state})


@implements("COM-3232")
def handle_publish_status(http_handler: Any) -> None:
    from src.export.publish_snapshot import load_published_record

    handler = getattr(http_handler, "mcp_handler", None)
    project_path = (
        getattr(handler, "_project_path", None) if handler is not None else None
    )
    if project_path is None:
        http_handler._send_json(400, {"ok": False, "error": "project_unavailable"})
        return
    rec = load_published_record(Path(project_path))
    if rec is None:
        http_handler._send_json(200, {"ok": True, "published": None})
        return
    http_handler._send_json(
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
def handle_unpublish(http_handler: Any) -> None:
    from src.export.publish_snapshot import (
        derive_unpublish_url,
        load_published_record,
        remove_published_record,
    )

    try:
        length = int(http_handler.headers.get("Content-Length") or 0)
    except ValueError:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    if length < 0 or length > 65_536:
        http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
        return
    if length == 0:
        data: dict[str, Any] = {}
    else:
        try:
            parsed_body = json.loads(http_handler.rfile.read(length))
        except (ValueError, OSError):
            http_handler._send_json(400, {"ok": False, "error": "invalid_json"})
            return
        if not isinstance(parsed_body, dict):
            http_handler._send_json(400, {"ok": False, "error": "invalid_payload"})
            return
        data = parsed_body

    handler = getattr(http_handler, "mcp_handler", None)
    project_path = (
        getattr(handler, "_project_path", None) if handler is not None else None
    )
    if project_path is None:
        http_handler._send_json(400, {"ok": False, "error": "project_unavailable"})
        return
    project_dir = Path(project_path)
    raw_sid = data.get("snapshot_id")
    requested_sid = (
        raw_sid.strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
    )
    rec = load_published_record(project_dir, requested_sid)
    if rec is None:
        http_handler._send_json(404, {"ok": False, "error": "no_published_snapshot"})
        return
    sid = str(rec.get("snapshot_id") or "")
    endpoint = str(rec.get("endpoint") or "")
    delete_token = str(rec.get("delete_token") or "")
    if not sid or not endpoint or not delete_token:
        http_handler._send_json(400, {"ok": False, "error": "missing_delete_token"})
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
            http_handler._send_json(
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
        http_handler._send_json(502, {"ok": False, "error": err_msg})
        return
    except urllib.error.URLError as exc:
        http_handler._send_json(
            502, {"ok": False, "error": f"unpublish_failed: {exc.reason}"}
        )
        return

    remove_published_record(project_dir, sid)
    http_handler._send_json(200, {"ok": True, "snapshot_id": sid, "unpublished": True})
