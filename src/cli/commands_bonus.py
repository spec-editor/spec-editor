"""CLI commands for the bonus programme (``spec-editor bonus``).

Installation-level membership and credit records live under ``~/.spec-editor/``
(or ``$SPEC_EDITOR_HOME`` when set). Membership and statistics sending are off
by default until the user reads the join notice and confirms consent.
"""

from __future__ import annotations

import json
import os
import uuid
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
from src.tracing import implements, implements_module

implements_module("COM-3011")

console = Console()

MAX_FREE_MONTHS = 12

BONUS_ACTIONS: tuple[tuple[str, str], ...] = (
    ("stats_month", "Real-project stats month"),
    ("confirmed_defect", "Confirmed fixed defect"),
    ("published_case", "Published case"),
    ("contributed_work", "Contributed agent work"),
)


def bonus_home() -> Path:
    """The installation directory ``~/.spec-editor`` (``SPEC_EDITOR_HOME`` overrides)."""
    return Path(os.environ.get("SPEC_EDITOR_HOME") or Path.home() / ".spec-editor")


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


@implements("COM-3011")
def bonus_join_notice(code: str = "") -> str:
    """Build the single pre-join notice stating what is shared and what is earned."""
    lines = [
        "Bonus programme notice",
        "What is shared:",
        "  - Installation-level first-run funnel and pipeline health summary only "
        "(step timestamps, pipeline hours, stall/failure counts by event kind, "
        "view counts, product version, and platform).",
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
@installation_path_option
@implements("COM-3011")
def bonus_join(
    code: str = "",
    yes: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Present the bonus programme notice and record membership after consent."""
    notice = bonus_join_notice(code=code)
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
    }


@bonus_group.command(name="leave")
@dry_run_option
@json_output_option
@installation_path_option
@implements("COM-3011")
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
