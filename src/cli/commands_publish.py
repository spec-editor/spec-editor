"""CLI: ``spec-editor publish`` — build a sanitized snapshot and upload it."""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import click

from src.cli.commands import cli
from src.config.layered_settings import load_settings
from src.tracing import implements, implements_module

implements_module("COM-3231")

_UPLOAD_TIMEOUT_S = 30


def _resolve_endpoint(project_path: Path, endpoint: str | None) -> str:
    raw = (endpoint or "").strip()
    if not raw:
        settings = load_settings(project_path)
        raw = settings.get_str("publish_endpoint").strip()
    if not raw:
        raise click.ClickException(
            "No publish endpoint configured. Set publish_endpoint in local.yaml, "
            "SPEC_EDITOR__PUBLISH_ENDPOINT, or pass --endpoint."
        )
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise click.ClickException(f"Invalid publish endpoint URL: {raw}")
    return raw


def _normalize_git_remote_to_https(url: str) -> str:
    raw = url.strip()
    if raw.startswith("ssh://git@"):
        rest = raw[len("ssh://git@") :]
        host, sep, path = rest.partition("/")
        if host and sep and path:
            raw = f"https://{host}/{path}"
    elif raw.startswith("git@") and ":" in raw:
        left, right = raw[len("git@") :].split(":", 1)
        if left and right:
            raw = f"https://{left}/{right}"
    if raw.startswith(("http://", "https://")) and raw.endswith(".git"):
        raw = raw[:-4]
    return raw


def _resolve_repo_url(project_path: Path, repo_url: str | None) -> str:
    raw = (repo_url or "").strip()
    if raw:
        return _normalize_git_remote_to_https(raw)
    try:
        proc = subprocess.run(
            ["git", "-C", str(project_path), "remote", "get-url", "origin"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is not None and proc.returncode == 0 and proc.stdout.strip():
        return _normalize_git_remote_to_https(proc.stdout.strip())
    raise click.ClickException(
        "No repository URL provided. Pass --repo-url or configure git remote 'origin'."
    )


def _upload_snapshot(endpoint: str, payload: dict[str, Any]) -> str:
    try:
        from src.export.publish_snapshot import (
            compress_publish_payload,
            serialize_publish_snapshot,
        )

        body = serialize_publish_snapshot(payload)
        body, encoding = compress_publish_payload(body)
    except ImportError:
        body = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        encoding = None
    headers = {"Content-Type": "application/json"}
    repo_url = payload.get("repo_url")
    if isinstance(repo_url, str) and repo_url.strip():
        headers["X-Repo-Url"] = repo_url.strip()
    if encoding:
        headers["Content-Encoding"] = encoding
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_UPLOAD_TIMEOUT_S) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise click.ClickException(
            f"Publish upload failed (HTTP {exc.code}): {detail or exc.reason}"
        ) from exc
    except urllib.error.URLError as exc:
        raise click.ClickException(f"Publish upload failed: {exc.reason}") from exc

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise click.ClickException(
            "Publish endpoint returned invalid JSON response."
        ) from exc
    url = data.get("url") if isinstance(data, dict) else None
    if not isinstance(url, str) or not url.strip():
        raise click.ClickException(
            "Publish endpoint response did not include a live 'url'."
        )
    return url.strip()


@implements("COM-3231")
def publish_snapshot_cli(
    path: str, endpoint: str | None, repo_url: str | None
) -> str:
    """Build a sanitized snapshot and upload it to the configured endpoint."""
    project_path = Path(path).resolve()
    resolved_endpoint = _resolve_endpoint(project_path, endpoint)
    resolved_repo_url = _resolve_repo_url(project_path, repo_url)

    from src.export.publish_snapshot import export_publish_snapshot

    snapshot = export_publish_snapshot(project_path, resolved_repo_url)
    return _upload_snapshot(resolved_endpoint, snapshot)


@cli.command(name="publish")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option(
    "--endpoint",
    default=None,
    envvar="SPEC_EDITOR_PUBLISH_ENDPOINT",
    help="Publishing endpoint URL (overrides local.yaml publish_endpoint and SPEC_EDITOR__PUBLISH_ENDPOINT)",
)
@click.option(
    "--repo-url",
    default=None,
    help="Public repository URL for the published snapshot (defaults to git remote origin)",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Output result as JSON",
)
@implements("COM-3231")
def publish_cmd(
    path: str, endpoint: str | None, repo_url: str | None, as_json: bool
) -> None:
    """Build a sanitized snapshot and publish it to the configured endpoint."""
    url = publish_snapshot_cli(path=path, endpoint=endpoint, repo_url=repo_url)
    if as_json:
        click.echo(json.dumps({"ok": True, "url": url}))
    else:
        click.echo(url)
