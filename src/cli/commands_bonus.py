"""CLI commands for the bonus programme (``spec-editor bonus``).

Installation-level membership and credit records live under ``~/.spec-editor/``
(or ``$SPEC_EDITOR_HOME`` when set). Membership and statistics sending are off
by default until the user reads the join notice and confirms consent.
"""

from __future__ import annotations

import json
import platform
import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import click
from rich.console import Console
from rich.table import Table

from src.cli.options import (
    dry_run_option,
    installation_path_option,
    json_output_option,
    yes_option,
)
from src.config.project_registry import registry_home
from src.tracing import implements, implements_module

implements_module("COM-3011", "REQ-021")

console = Console()

MAX_FREE_MONTHS = 12

BONUS_ACTIONS: tuple[tuple[str, str], ...] = (
    ("stats_month", "Real-project stats month"),
    ("confirmed_defect", "Confirmed fixed defect"),
    ("published_case", "Published case"),
    ("contributed_work", "Contributed agent work"),
)


_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,63}$")
_SAFE_STEP_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
_SAFE_VIEW_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_SAFE_MODULE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.]{0,63}$")

_STEP_EVENT_KIND_MAP: dict[str, str] = {
    "funnel/init_completed": "init_completed",
    "funnel/init-completed": "init_completed",
    "first_run/init": "init_completed",
    "first_run/init_completed": "init_completed",
    "first_run/init-completed": "init_completed",
    "funnel/mcp_connected": "mcp_connected",
    "funnel/mcp-connected": "mcp_connected",
    "first_run/mcp_connected": "mcp_connected",
    "first_run/mcp-connected": "mcp_connected",
    "mcp/client-connected": "mcp_connected",
    "mcp/client_connected": "mcp_connected",
    "funnel/pool_check": "pool_checked",
    "funnel/pool_checked": "pool_checked",
    "funnel/pool-checked": "pool_checked",
    "first_run/pool_check": "pool_checked",
    "first_run/pool_checked": "pool_checked",
    "first_run/pool-checked": "pool_checked",
    "funnel/pool_accepted": "pool_accepted",
    "funnel/pool-accepted": "pool_accepted",
    "first_run/pool_accepted": "pool_accepted",
    "first_run/pool-accepted": "pool_accepted",
    "funnel/pool_refused": "pool_refused",
    "funnel/pool-refused": "pool_refused",
    "first_run/pool_refused": "pool_refused",
    "first_run/pool-refused": "pool_refused",
    "funnel/ui_view": "ui_view_opened",
    "funnel/ui-view": "ui_view_opened",
    "funnel/ui_view_opened": "ui_view_opened",
    "funnel/ui-view-opened": "ui_view_opened",
    "first_run/ui_view": "ui_view_opened",
    "first_run/ui-view": "ui_view_opened",
    "first_run/ui_view_opened": "ui_view_opened",
    "first_run/ui-view-opened": "ui_view_opened",
    "ui/view_opened": "ui_view_opened",
    "ui/view-opened": "ui_view_opened",
}

_ERROR_SIGNATURE_KINDS: frozenset[str] = frozenset(
    {
        "funnel/error_signature",
        "funnel/error-signature",
        "runtime/error-signature",
        "error/signature",
        "error/unhandled",
    }
)

_STALL_KIND_TOKENS: tuple[str, ...] = (
    "stall",
    "idle-pipeline",
    "plan-parked",
    "blocked-element",
    "rate_limited",
    "surge_trip",
    "loop_stopped",
    "stale-runs",
    "plan-waiting",
    "wave-blocked",
)

_FAILURE_KIND_TOKENS: tuple[str, ...] = (
    "failed",
    "aborted",
    "incident",
    "exhausted",
    "refused",
    "down",
    "error",
)


@implements("COM-3011", "REQ-021")
def bonus_home() -> Path:
    """The installation directory from ``registry_home()``."""
    return registry_home()


@implements("COM-3011", "REQ-021")
def bonus_membership_path() -> Path:
    """Path to the installation's bonus membership JSON file."""
    return bonus_home() / "bonus.json"


def bonus_credits_path() -> Path:
    """Path to the installation's bonus credits JSON file."""
    return bonus_home() / "bonus_credits.json"


def default_bonus_membership() -> dict[str, Any]:
    """Return the default bonus membership state (not joined, sending off)."""
    return {
        "joined": False,
        "code": "",
        "installation_id": "",
        "sending_enabled": False,
        "notice_accepted": False,
    }


def default_bonus_credits() -> dict[str, Any]:
    """Return the default empty per-action pending/confirmed credits record."""
    return {
        "actions": {
            key: {"pending": 0.0, "confirmed": 0.0} for key, _ in BONUS_ACTIONS
        },
        "months_used": 0.0,
        "max_free_months": MAX_FREE_MONTHS,
    }


def _fmt_months(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.2f}".rstrip("0").rstrip(".")


@implements("COM-3011")
def load_bonus_membership() -> dict[str, Any]:
    """Load persisted bonus membership state, defaulting to not joined."""
    state = default_bonus_membership()
    path = bonus_membership_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return state
    if not isinstance(raw, dict):
        return state
    state["joined"] = bool(raw.get("joined", False))
    state["code"] = str(raw.get("code", "") or "")
    state["installation_id"] = str(raw.get("installation_id", "") or "")
    state["sending_enabled"] = bool(raw.get("sending_enabled", False))
    state["notice_accepted"] = bool(raw.get("notice_accepted", False))
    return state


@implements("COM-3011")
def save_bonus_membership(membership: dict[str, Any]) -> Path:
    """Persist bonus membership state to the installation directory."""
    path = bonus_membership_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(membership, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return path


@implements("COM-3011")
def load_bonus_credits() -> dict[str, Any]:
    """Load persisted per-action pending and confirmed bonus credits."""
    credits_data = default_bonus_credits()
    path = bonus_credits_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return credits_data
    if not isinstance(raw, dict):
        return credits_data

    raw_actions = raw.get("actions")
    if isinstance(raw_actions, dict):
        for key, entry in raw_actions.items():
            if not isinstance(entry, dict):
                continue
            pending = max(0.0, float(entry.get("pending", 0.0) or 0.0))
            confirmed = max(0.0, float(entry.get("confirmed", 0.0) or 0.0))
            credits_data["actions"][key] = {
                "pending": pending,
                "confirmed": confirmed,
            }

    credits_data["months_used"] = max(0.0, float(raw.get("months_used", 0.0) or 0.0))
    raw_cap = raw.get("max_free_months", MAX_FREE_MONTHS)
    credits_data["max_free_months"] = min(
        MAX_FREE_MONTHS,
        max(0, int(raw_cap if raw_cap is not None else MAX_FREE_MONTHS)),
    )
    return credits_data


@implements("COM-3011")
def summarize_bonus_credits(
    credits_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute per-action pending/confirmed totals and confirmed free months left.

    Pending credits are kept separate from confirmed credits and never count
    toward free months left.
    """
    data = credits_data if credits_data is not None else load_bonus_credits()
    label_map = dict(BONUS_ACTIONS)
    raw_actions = data.get("actions", {})
    ordered_keys = [key for key, _ in BONUS_ACTIONS]
    for key in raw_actions:
        if key not in label_map:
            ordered_keys.append(key)

    per_action: dict[str, dict[str, Any]] = {}
    pending_total = 0.0
    confirmed_total = 0.0
    for key in ordered_keys:
        entry = raw_actions.get(key, {})
        pending = max(0.0, float(entry.get("pending", 0.0) or 0.0))
        confirmed = max(0.0, float(entry.get("confirmed", 0.0) or 0.0))
        per_action[key] = {
            "label": label_map.get(key, key),
            "pending": pending,
            "confirmed": confirmed,
        }
        pending_total += pending
        confirmed_total += confirmed

    max_free_months = min(
        MAX_FREE_MONTHS, max(0, int(data.get("max_free_months", MAX_FREE_MONTHS)))
    )
    months_used = max(0.0, float(data.get("months_used", 0.0) or 0.0))
    capped_confirmed = min(float(max_free_months), confirmed_total)
    free_months_left = max(0.0, capped_confirmed - months_used)

    return {
        "credits": per_action,
        "pending_total": pending_total,
        "confirmed_total": confirmed_total,
        "months_used": months_used,
        "max_free_months": max_free_months,
        "free_months_left": free_months_left,
    }


@implements("COM-3011", "REQ-021")
def bonus_sending_enabled() -> bool:
    """Whether installation-level bonus tester summary sending is opted in."""
    membership = load_bonus_membership()
    return bool(
        membership.get("joined")
        and membership.get("sending_enabled")
        and membership.get("notice_accepted")
    )


def _product_version() -> str:
    try:
        from importlib.metadata import version

        candidate = version("spec-editor").strip()
        if candidate and _SAFE_TOKEN_RE.match(candidate):
            return candidate
    except Exception:
        pass
    version_file = Path(__file__).resolve().parents[2] / "VERSION"
    try:
        candidate = version_file.read_text(encoding="utf-8").strip()
        if candidate and _SAFE_TOKEN_RE.match(candidate):
            return candidate
    except OSError:
        pass
    return "unknown"


def _anonymized_platform() -> str:
    system = re.sub(r"[^a-z0-9_.-]+", "", platform.system().lower()) or "unknown"
    machine = re.sub(r"[^a-z0-9_.-]+", "", platform.machine().lower()) or "unknown"
    candidate = f"{system}-{machine}"
    return candidate if _SAFE_TOKEN_RE.match(candidate) else "unknown"


def _parse_iso(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.fromisoformat(ts.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _remember_bonus_path(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    source = ctx.get_parameter_source(param.name or "path")
    if value and source == click.core.ParameterSource.COMMANDLINE:
        ctx.meta["bonus_project_path"] = str(Path(value).resolve())
    return value


def _bonus_project_path_option(func: Any) -> Any:
    return click.option(
        "--path",
        "-p",
        default=".",
        type=click.Path(exists=True),
        expose_value=False,
        callback=_remember_bonus_path,
        help="Project path",
    )(func)


def _current_project_path() -> Path | None:
    ctx = click.get_current_context(silent=True)
    if ctx is not None:
        if ctx.meta.get("bonus_project_path"):
            return Path(ctx.meta["bonus_project_path"])
        obj = ctx.find_object(dict)
        if isinstance(obj, dict) and obj.get("project_path"):
            return Path(obj["project_path"])
        explicit = ctx.meta.get("explicit_project")
        if explicit:
            return Path(explicit)
        if ctx.parent is not None and ctx.parent.meta.get("explicit_project"):
            return Path(ctx.parent.meta["explicit_project"])
    return None


@implements("REQ-021")
def compute_tester_summary(project_path: str | Path | None = None) -> dict[str, Any]:
    """Compute the anonymized E2 tester summary from a project's journal.

    Contains only step timestamps, pipeline hours, stall and failure counts by
    event kind, view counts, anonymized error signatures, product version, and
    platform — never project titles, element content, file paths, prompts,
    logins, or host names.
    """
    first_run_steps: dict[str, str] = {}
    stall_counts: dict[str, int] = {}
    failure_counts: dict[str, int] = {}
    views_opened: dict[str, int] = {}
    error_signatures: list[dict[str, Any]] = []
    seen_sigs: set[tuple[str, str, int, str]] = set()
    run_starts: dict[str, datetime] = {}
    pipeline_seconds = 0.0
    version_str = _product_version()

    if project_path is not None:
        resolved = Path(project_path).resolve()
        from src.journal import store as journal_store
        from src.journal.reader import JournalReader

        live_db = journal_store.db_path(resolved)
        archive_db = live_db.parent / "journal_archive.db"
        if live_db.exists() or archive_db.exists():
            for event in JournalReader(resolved).iter_events():
                kind = event.kind
                payload = event.payload if isinstance(event.payload, dict) else {}
                event_dt = _parse_iso(event.ts)
                ts_token = (
                    event.ts.strip().replace(" ", "T")
                    if isinstance(event.ts, str)
                    else ""
                )

                step_name = _STEP_EVENT_KIND_MAP.get(kind)
                if step_name is None and kind == "funnel/step":
                    raw_step = payload.get("step")
                    if isinstance(raw_step, str) and _SAFE_STEP_RE.match(raw_step):
                        step_name = raw_step
                if step_name and event_dt is not None and ts_token:
                    first_run_steps.setdefault(step_name, ts_token)

                if step_name == "ui_view_opened":
                    raw_view = (
                        payload.get("view_id")
                        or payload.get("view")
                        or payload.get("mode")
                    )
                    if isinstance(raw_view, str) and _SAFE_VIEW_RE.match(raw_view):
                        views_opened[raw_view] = views_opened.get(raw_view, 0) + 1

                if kind == "status/transition":
                    target_status = (
                        str(payload.get("to") or payload.get("new_status") or "")
                        .strip()
                        .lower()
                    )
                    if (
                        target_status == "confirmed"
                        and event_dt is not None
                        and ts_token
                    ):
                        first_run_steps.setdefault("first_confirmed_element", ts_token)
                elif kind == "element/changed":
                    elem_status = str(payload.get("status") or "").strip().lower()
                    if elem_status == "confirmed" and event_dt is not None and ts_token:
                        first_run_steps.setdefault("first_confirmed_element", ts_token)

                if kind == "run/start" and event.run_id and event_dt is not None:
                    run_starts[event.run_id] = event_dt
                elif kind in ("run/end", "run/aborted"):
                    duration: Any = payload.get("duration_seconds")
                    if duration is None:
                        duration = payload.get("elapsed_seconds")
                    if duration is None:
                        duration = payload.get("duration_s")
                    if duration is None:
                        raw_ms = payload.get("duration_ms")
                        if (
                            isinstance(raw_ms, (int, float))
                            and not isinstance(raw_ms, bool)
                            and raw_ms >= 0
                        ):
                            duration = float(raw_ms) / 1000.0
                    if (
                        isinstance(duration, (int, float))
                        and not isinstance(duration, bool)
                        and duration >= 0
                    ):
                        pipeline_seconds += float(duration)
                        if event.run_id:
                            run_starts.pop(event.run_id, None)
                    elif (
                        event.run_id
                        and event.run_id in run_starts
                        and event_dt is not None
                    ):
                        delta = (
                            event_dt - run_starts.pop(event.run_id)
                        ).total_seconds()
                        if delta > 0:
                            pipeline_seconds += delta

                if kind in _ERROR_SIGNATURE_KINDS:
                    exc_type = (
                        payload.get("exception_type")
                        or payload.get("exc_type")
                        or payload.get("type")
                    )
                    module = payload.get("module") or payload.get("product_module")
                    line = (
                        payload.get("line")
                        if "line" in payload
                        else payload.get("lineno")
                    )
                    sig_version = (
                        payload.get("product_version")
                        or payload.get("version")
                        or version_str
                    )
                    if (
                        isinstance(exc_type, str)
                        and _SAFE_TOKEN_RE.match(exc_type)
                        and isinstance(module, str)
                        and _SAFE_MODULE_RE.match(module)
                        and isinstance(line, int)
                        and not isinstance(line, bool)
                        and line >= 0
                        and isinstance(sig_version, str)
                        and _SAFE_TOKEN_RE.match(sig_version)
                    ):
                        sig_key = (exc_type, module, line, sig_version)
                        if sig_key not in seen_sigs:
                            seen_sigs.add(sig_key)
                            error_signatures.append(
                                {
                                    "exception_type": exc_type,
                                    "module": module,
                                    "line": line,
                                    "product_version": sig_version,
                                }
                            )
                    continue

                if _SAFE_TOKEN_RE.match(kind):
                    if any(token in kind for token in _STALL_KIND_TOKENS):
                        stall_counts[kind] = stall_counts.get(kind, 0) + 1
                    elif any(token in kind for token in _FAILURE_KIND_TOKENS):
                        failure_counts[kind] = failure_counts.get(kind, 0) + 1

    return {
        "first_run_steps": dict(sorted(first_run_steps.items())),
        "pipeline_hours": round(max(0.0, pipeline_seconds / 3600.0), 4),
        "stall_counts": dict(sorted(stall_counts.items())),
        "failure_counts": dict(sorted(failure_counts.items())),
        "views_opened": dict(sorted(views_opened.items())),
        "error_signatures": error_signatures,
        "product_version": version_str,
        "platform": _anonymized_platform(),
    }


@implements("COM-3011", "REQ-021")
def bonus_join_notice(
    code: str = "",
    *,
    summary: dict[str, Any] | None = None,
) -> str:
    """Build the single pre-join notice stating what is shared, what is earned, and the exact summary preview."""
    lines = [
        "Bonus programme notice",
        "What is shared:",
        "  - Installation-level first-run funnel and pipeline health summary only "
        "(step timestamps, pipeline hours, stall/failure counts by event kind, "
        "view counts, anonymized error signatures, product version, and platform).",
        "  - No project text is shared (no titles, element content, file paths, "
        "prompts, logins, or host names).",
        "  - Sending is off by default and starts only after you confirm joining.",
        "What is earned:",
        "  - Vendor-confirmed free months of the commercial plugin (up to 12 free "
        "months per member; no lifetime licence):",
        "    * Real-project stats month: 1 month (up to 3 months max)",
        "    * Confirmed fixed defect report: 1 month",
        "    * Published case with written consent: 3 months",
        "    * Contributed agent work (Support spec-editor): 1 month per configured "
        "weekly usage-window share (extends paid period for paying customers)",
        "  - Credits count only after vendor confirmation; leave any time with "
        "`spec-editor bonus leave`.",
    ]
    if summary is not None:
        lines.append("Exact summary preview that will be sent:")
        lines.append(json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False))
    cleaned = code.strip()
    if cleaned:
        lines.append(f"Tester code to record upon consent: {cleaned}")
    return "\n".join(lines)


@click.group(name="bonus")
def bonus_group() -> None:
    """Manage bonus programme membership and view pending/confirmed credits."""


@bonus_group.command(name="status")
@json_output_option
@installation_path_option
@implements("COM-3011")
def bonus_status() -> dict[str, Any]:
    """Show bonus membership, per-action pending/confirmed credits, and free months left."""
    membership = load_bonus_membership()
    summary = summarize_bonus_credits()

    if membership["joined"]:
        code_part = f" (code: {membership['code']})" if membership["code"] else ""
        click.echo(f"Bonus programme: joined{code_part}")
        if membership["installation_id"]:
            click.echo(f"Installation ID: {membership['installation_id']}")
    else:
        click.echo("Bonus programme: not joined")

    sending_label = "on" if membership["sending_enabled"] else "off"
    click.echo(f"Statistics sending: {sending_label}")

    table = Table(title="Bonus Credits")
    table.add_column("Action", style="cyan")
    table.add_column("Pending", justify="right", style="yellow")
    table.add_column("Confirmed", justify="right", style="green")
    for entry in summary["credits"].values():
        table.add_row(
            entry["label"],
            _fmt_months(entry["pending"]),
            _fmt_months(entry["confirmed"]),
        )
    table.add_row(
        "Total",
        _fmt_months(summary["pending_total"]),
        _fmt_months(summary["confirmed_total"]),
    )
    console.print(table)
    click.echo(f"Free months left: {_fmt_months(summary['free_months_left'])}")

    return {
        **membership,
        **summary,
    }


@bonus_group.command(name="join")
@click.argument("code", required=False, default="")
@yes_option
@dry_run_option
@json_output_option
@_bonus_project_path_option
@implements("COM-3011", "REQ-021")
def bonus_join(
    code: str = "",
    yes: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Present the bonus programme notice with the exact summary preview and record membership after consent."""
    cleaned_code = code.strip()
    if cleaned_code and not _SAFE_TOKEN_RE.match(cleaned_code):
        raise click.BadParameter(
            "Tester code must be an alphanumeric token without spaces.",
            param_hint="CODE",
        )
    summary_preview = compute_tester_summary(_current_project_path())
    notice = bonus_join_notice(code=cleaned_code, summary=summary_preview)
    click.echo(notice)

    accepted = yes or click.confirm(
        "Do you want to join the bonus programme?", default=False
    )
    if not accepted:
        click.echo("Bonus programme join cancelled; membership was not recorded.")
        current = load_bonus_membership()
        return {
            **current,
            "consent_given": False,
            "notice": notice,
            "summary_preview": summary_preview,
        }

    existing = load_bonus_membership()
    installation_id = existing["installation_id"] or str(uuid.uuid4())
    updated = {
        "joined": True,
        "code": code.strip() or existing["code"],
        "installation_id": installation_id,
        "sending_enabled": True,
        "notice_accepted": True,
    }

    if dry_run:
        click.echo("Dry run: would record bonus programme membership.")
        return {
            "dry_run": True,
            **updated,
            "consent_given": True,
            "notice": notice,
            "summary_preview": summary_preview,
        }

    save_bonus_membership(updated)
    code_suffix = f" with code {updated['code']}" if updated["code"] else ""
    click.echo(
        f"Joined the bonus programme{code_suffix} "
        f"(installation id: {updated['installation_id']})."
    )
    return {
        **updated,
        "consent_given": True,
        "notice": notice,
        "summary_preview": summary_preview,
    }


@bonus_group.command(name="leave")
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-3011", "REQ-021")
def bonus_leave(dry_run: bool = False) -> dict[str, Any]:
    """Leave the bonus programme and turn statistics sending off."""
    membership = load_bonus_membership()
    updated = {
        **membership,
        "joined": False,
        "sending_enabled": False,
    }
    if dry_run:
        click.echo("Dry run: would leave the bonus programme and turn sending off.")
        return {"dry_run": True, **updated}

    save_bonus_membership(updated)
    click.echo("Left the bonus programme. Statistics sending is off.")
    return updated


@implements("COM-3011")
def configure_bonus_cli(cli_group: click.Group) -> click.Group:
    """Register the bonus CLI command group on ``cli_group``.

    Compatible with ``SpecEditorPlugin.register_cli_commands(self, cli_group)``.
    """
    cli_group.add_command(bonus_group)
    return bonus_group
