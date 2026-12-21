"""CLI subcommand."""

import asyncio
import uuid
from pathlib import Path
from typing import Any, cast

import click

from src.cli.commands import cli, console
from src.cli.options import dry_run_option, json_output_option
from src.cli.source_group import source_group
from src.ingestion.preprocessor import SourcePreprocessor
from src.ingestion.telegram_hook import TelegramWatcher
from src.storage.filesystem import FilesystemStorage, shared_storage
from src.tracing import implements, implements_module

implements_module("COM-1321", note="the help lists exactly the registry's clients.")


cli.add_command(source_group)


@source_group.command(name="listen", hidden=True)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option(
    "--config",
    "-c",
    default=None,
    type=click.Path(exists=True),
    help="Path to hooks.yaml (default: <path>/hooks.yaml)",
)
@click.option(
    "--fetch-since",
    default=None,
    help="Load history from date (YYYY-MM-DD). No flag — live mode",
)
@click.option(
    "--fetch-limit",
    default=200,
    type=int,
    help="Max messages when loading history (default: 200)",
)
@dry_run_option
@json_output_option
@implements("COM-600", note="dry-run names the hook and mode, receives nothing.")
def source_listen(
    path: str,
    config: str | None,
    fetch_since: str | None,
    fetch_limit: int,
    dry_run: bool = False,
) -> None:
    """Start a Telegram hook for receiving requirements.


    \b
    Live mode:        spec-editor source listen
    Fetch history:    spec-editor source listen --fetch-since 2026-01-01
    History + limit:  spec-editor source listen --fetch-since 2026-01-01 --fetch-limit 500
    """
    import asyncio
    from datetime import datetime
    from pathlib import Path

    from src.ingestion.telegram_hook import HookConfig

    config = config or str(Path(path).resolve() / "hooks.yaml")
    if dry_run:
        mode = (
            f"history since {fetch_since} (limit {fetch_limit})"
            if fetch_since
            else "live"
        )
        click.echo(f"Dry run: would listen with {config}, {mode}; nothing received")
        return
    try:
        hook_config = HookConfig.from_file(Path(config))
    except Exception as e:
        console.print(f"[red]Error loading {config}: {e}[/red]")
        return

    if not hook_config.api_id or not hook_config.api_hash:
        console.print(
            "[red]hooks.yaml: specify api_id and api_hash\n"
            "Get at https://my.telegram.org/apps[/red]"
        )
        return

    if hook_config.api_id > 2_147_483_647:
        console.print(
            "[red]api_id   (max 2147483647).\n https://my.telegram.org/apps[/red]"
        )
        return

    watcher = TelegramWatcher(hook_config)
    console.print("[bold] Telegram-[/bold]")
    total_chats = sum(len(p.chats) for p in hook_config.projects)
    console.print(f"  : {len(hook_config.projects)}, : {total_chats}")

    if fetch_since:
        since = datetime.fromisoformat(fetch_since)
        console.print(f"  :   from {fetch_since} (limit: {fetch_limit})")
        asyncio.run(watcher.fetch_history(since=since, limit=fetch_limit))
    else:
        console.print("  : live-")
        asyncio.run(watcher.start())


# ---------------------------------------------------------------------------
# --channel helpers
#
# ``_parse_channel_id`` and ``_find_channel_config`` back the ``analyze
# --channel <type[:name]>`` option below: pull one configured channel's
# items and feed them into the same analysis path as --file/--text.
# ---------------------------------------------------------------------------


def _parse_channel_id(channel_id: str) -> tuple[str, str]:
    """Parse 'type:name' or 'type' into (type, name).

    Delegates to :meth:`~src.channels.event_bridge.ChannelBridge.
    parse_channel_id` — same "split once on the first colon" contract, so
    this stays a single source of truth for the ``type[:name]`` grammar.
    """
    from src.channels.event_bridge import ChannelBridge

    return ChannelBridge.parse_channel_id(channel_id)


def _find_channel_config(
    channels: list[dict], channel_type: str, channel_name: str = ""
) -> dict | None:
    """Find one channel config dict by (type, name).

    - ``channel_name`` given: exact ``type``+``name`` match, else ``None``.
    - ``channel_name`` empty: first config of that ``type``, else ``None``.
    """
    matches = [c for c in channels if c.get("type") == channel_type]
    if channel_name:
        for c in matches:
            if c.get("name", "") == channel_name:
                return c
        return None
    return matches[0] if matches else None


@implements("REQ-198", "REQ-199", "COM-446")
def _analyze_content(
    storage: FilesystemStorage,
    extractor: Any,
    diff_engine: Any,
    source_name: str,
    content: str,
) -> None:
    """Analyze one pulled channel item and create/deprecate SRC elements."""
    from src.storage.models import Element, ElementStatus, Provenance

    fact = extractor.extract(content)
    run_id = f"cli-{uuid.uuid4().hex[:12]}"

    console.print(f"\n[bold]═══ {source_name} ═══[/bold]\n")
    console.print(f"[dim]{fact.title}[/dim]\n")

    diff = diff_engine.analyze(fact.title, fact.description)

    if not diff.is_duplicate:
        console.print("[bold green]🆕  [/bold green]")
        console.print(f"  {fact.title}")
        console.print(f"  {fact.description[:200]}")

        from src.utils.placeholders import (
            project_zone,
            substitute_time_placeholders,
        )

        title, description, subs, unknown = substitute_time_placeholders(
            fact.title,
            fact.description,
            project_zone(getattr(storage, "_project_path", None)),
        )
        for s in subs:
            console.print(f"[dim]  {s['placeholder']} -> {s['value']}[/dim]")
        for u in unknown:
            console.print(f"[yellow]  unknown placeholder {u}[/yellow]")
        el = Element(
            aspect="sources",
            element_type="source",
            id="",
            title=title,
            content=description,
            status=ElementStatus.DRAFT,
            provenance=Provenance(source=source_name),
            attributes={"author_kind": "human"},
        )

        storage.write_element(el, id_prefix="SRC", actor="human:cli", run_id=run_id)
        src_id = el.id
        console.print(f"[green]  ✓  {src_id}[/green]")

    elif diff.conflicts:
        console.print("[bold yellow]🔄 agent limit reached[/bold yellow]")
        console.print(f"  : {fact.title}")
        console.print(f"  : {diff.matched_id} — {diff.matched_title}")
        for c in diff.conflicts:
            console.print(f"  [yellow]⚠ {c}[/yellow]")

        storage.write_element(
            storage.read_element(diff.matched_id).model_copy(
                update={"status": ElementStatus("deprecated")}
            ),
            actor="human:cli",
            run_id=run_id,
        )
        console.print(f"[yellow]  ✓ {diff.matched_id} → deprecated[/yellow]")

        el = Element(
            aspect="sources",
            element_type="source",
            id="",
            title=fact.title,
            content=fact.description,
            status=ElementStatus.DRAFT,
            provenance=Provenance(source=source_name),
            attributes={"author_kind": "human"},
        )

        storage.write_element(el, id_prefix="SRC", actor="human:cli", run_id=run_id)
        src_id = el.id
        console.print(f"[green]  ✓  {src_id}[/green]")

    else:
        console.print("[bold cyan]📋 [/bold cyan]")
        console.print(f"  {fact.title}")
        console.print(f"  → {diff.matched_id}: {diff.matched_title}")


def _pull_channel_items(
    project_path: Path, channel_type: str, channel_name: str
) -> tuple[Any, list[Any]]:
    """Resolve + pull one configured channel's items (sync wrapper).

    Loads ``channels:`` from ``local.yaml``, finds the matching config via
    :func:`_find_channel_config`, and runs its ``pull()``. Raises
    ``SystemExit(1)`` (after printing a message) for every "can't proceed"
    case — no local.yaml, no matching config, disabled channel — matching
    the existing ``--file``/``--text`` validation style in this command.

    Returns ``(cfg, items)`` — the resolved :class:`ChannelConfig` is
    returned alongside the items so the caller can dispatch on
    ``cfg.kind`` instead of sniffing item attributes.
    """
    import asyncio

    from src.channels import create_channel
    from src.channels.models import ChannelConfig
    from src.channels.plugin import ChannelPlugin

    channels = ChannelPlugin._load_channel_configs(str(project_path))
    if not channels:
        console.print("[red]No channels configured in local.yaml[/red]")
        raise SystemExit(1)

    raw = _find_channel_config(channels, channel_type, channel_name)
    if raw is None:
        wanted = f"{channel_type}:{channel_name}" if channel_name else channel_type
        console.print(f"[red]Channel '{wanted}' not found in local.yaml[/red]")
        raise SystemExit(1)

    cfg = ChannelConfig(**raw)
    channel = create_channel(cfg, project_path=str(project_path))
    if channel is None:
        console.print(f"[red]Channel '{cfg.channel_id}' is disabled[/red]")
        raise SystemExit(1)

    return cfg, asyncio.run(channel.pull())


def _channel_item_to_content(cfg: Any, item: Any) -> tuple[str, str]:
    """(source_name, content) for one pulled channel item — ``ChatItem`` ->
    its text, ``TrackerItem``/anything else -> "title\\n\\ndescription".
    """
    from src.channels.models import ChannelKind

    if cfg.kind == ChannelKind.CHAT:
        message_id = getattr(item, "message_id", "") or ""
        source_name = f"chat:{message_id}" if message_id else "chat"
        return (source_name, getattr(item, "text", "") or "")

    title = getattr(item, "title", "") or ""
    description = getattr(item, "description", "") or ""
    item_id = getattr(item, "id", "") or title
    return (str(item_id), f"{title}\n\n{description}".strip())


def _draft_source_text(
    project_path: Path, name: str, body: str
) -> tuple[str, str, list[dict], list[str]]:
    """(title, content, substitutions, unknown) of the source ``body`` makes:
    the title is the first line of the content, time placeholders substituted.
    """
    from src.utils.placeholders import project_zone, substitute_time_placeholders

    first = body.strip().splitlines()[0] if body.strip() else name
    title, content, subs, unknown = substitute_time_placeholders(
        first, body, project_zone(project_path)
    )
    return title[:80], content, subs, unknown


def _input_source(file: str | None, text: str | None) -> tuple[str, str]:
    """(source_name, content) of the ``--file`` / ``--text`` input."""
    if text:
        return "inline", text
    assert file is not None
    file_path = Path(file)
    return file_path.name, SourcePreprocessor.read_file(file_path)


@implements("COM-2874", "COM-2874.preview_source_add")
def _preview_source_add(
    project_path: Path, file: str | None, text: str | None, channel: str | None
) -> None:
    """Show each source ``source add`` would create; no model, no writes."""
    if channel:
        cfg, items = _pull_channel_items(project_path, *_parse_channel_id(channel))
        inputs = [_channel_item_to_content(cfg, item) for item in items]
        inputs = [(name, body) for name, body in inputs if body.strip()]
        if not inputs:
            console.print(f"No items pulled from channel '{channel}'", markup=False)
            return
    else:
        inputs = [_input_source(file, text)]
    console.print("[dim]Dry run — nothing is written, no model is called.[/dim]")
    for name, body in inputs:
        title, content, _, _ = _draft_source_text(project_path, name, body)
        for line in (f"would create a source from {name}", f"title: {title}", content):
            console.print(line, markup=False, soft_wrap=True)


@implements(
    "COM-2873", note="analysis now: under the analysis role, never an empty one."
)
def _analyse_source_now(
    storage: FilesystemStorage, project_path: Path, source_id: str
) -> None:
    """Run the analysis of the written ``source_id`` in this command."""
    from src.agents import open_core_analysis as oca
    from src.agents.constants import ANALYST_MANAGER
    from src.agents.tools import system_caller
    from src.cli.commands_agents import require_usable_model_pool
    from src.config.methodology import load_methodology
    from src.llm.gateway import role_provider

    require_usable_model_pool(str(project_path), core_only=oca.oss_without_plugin())
    provider = role_provider(project_path, ANALYST_MANAGER)
    methodology = load_methodology(project_path / "methodology.yaml")
    with system_caller(project_path):
        result = asyncio.run(
            oca.start_open_core_analysis(
                storage, methodology, source_id, str(project_path), provider=provider
            )
        )
    if result.get("status") != "ok":
        reasons = [r for found in result.get("rejected", {}).values() for r in found]
        message = "; ".join(dict.fromkeys([str(result.get("message")), *reasons]))
        raise click.ClickException(
            f"{source_id} is added, but its analysis failed: {' '.join(message.split())}"
        )
    if oca.oss_without_plugin():
        oca.mark_analysed(storage, source_id)
    console.print(f"[green]  ✓  {source_id} analysed[/green]")


@implements("COM-2873", "COM-2873.add_source_without_model")
def _add_source_without_model(
    project_path: Path, file: str | None, text: str | None, analyse_now: bool
) -> None:
    """Write one draft source from ``--file`` / ``--text`` without a model."""
    from src.agents import open_core_analysis as oca
    from src.storage.models import Element, ElementStatus, Provenance

    name, body = _input_source(file, text)
    title, content, subs, unknown = _draft_source_text(project_path, name, body)
    for s in subs:
        console.print(f"[dim]  {s['placeholder']} -> {s['value']}[/dim]")
    for u in unknown:
        console.print(f"[yellow]  unknown placeholder {u}[/yellow]")
    storage = shared_storage(project_path)
    el = Element(
        aspect="sources",
        element_type="source",
        id="",
        title=title,
        content=content,
        status=ElementStatus.DRAFT,
        provenance=Provenance(source=name),
        attributes={"author_kind": "human"},
    )
    with oca.auto_start_suppressed():
        storage.write_element(
            el,
            id_prefix="SRC",
            actor="human:cli",
            run_id=f"cli-{uuid.uuid4().hex[:12]}",
        )
    console.print(f"[green]  ✓  {el.id}[/green]")

    oss = oca.oss_without_plugin()
    if analyse_now:
        _analyse_source_now(storage, project_path, el.id)
    elif oss and not oca.provider_configured(str(project_path)):
        message = oca.report_waiting_analysis(storage, str(project_path), [el.id])
        console.print(f"[yellow]{message}[/yellow]")
        return
    elif not oss:
        console.print(
            "The pipeline's analysis role analyses the source once it is "
            "owner-approved and agents start runs.",
            markup=False,
        )
    else:
        oca._set_analysis_state(storage, el.id, "waiting")


def _start_waiting(storage: FilesystemStorage, project_path: Path) -> None:
    """COM-2450: a provider is connected — analyse the waiting sources."""
    from src.agents import open_core_analysis as oca
    from src.config.methodology import load_methodology

    if not oca.waiting_sources(storage):
        return
    asyncio.run(
        oca.start_waiting_analyses(
            storage,
            load_methodology(project_path / "methodology.yaml"),
            str(project_path),
        )
    )


@source_group.command(name="add")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option(
    "--file",
    "-f",
    default=None,
    type=click.Path(exists=True),
    help="Requirements file to add",
)
@click.option(
    "--text",
    "-t",
    default=None,
    help="Inline requirement text to add",
)
@click.option(
    "--channel",
    default=None,
    help=(
        "Pull one configured channel's items and analyze them — "
        "'type' or 'type:name' (e.g. 'telegram' or 'jira:SPEC')"
    ),
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Show the sources it would create — writes nothing, calls no model",
)
@click.option(
    "--analyse-now",
    is_flag=True,
    help="Analyse the added text or file at once, under the analysis role",
)
@json_output_option
@implements(
    "DSC-010",
    "COM-2450",
    "COM-598",
    "COM-2730",
    note="only a channel or --analyse-now needs a model.",
)
def source_add(
    path: str,
    file: str | None,
    text: str | None,
    dry_run: bool,
    channel: str | None = None,
    analyse_now: bool = False,
) -> None:
    """Add a source from a file, inline text, or a channel.

    Text and a file are written as one draft source without a model; its
    analysis runs afterwards, or at once with --analyse-now. Channel items
    are analyzed by this command.

    \b
    By file:        spec-editor source add -p . -f new_features.txt
    Inline text:    spec-editor source add -p . -t "Users must login via SSO"
    Analyse now:    spec-editor source add -p . -f new_features.txt --analyse-now
    By channel:     spec-editor source add -p . --channel jira:SPEC
    Dry-run only:   spec-editor source add -p . -f new_features.txt --dry-run


    """
    sources_given = [s for s in (file, text, channel) if s]
    if not sources_given:
        console.print("[red]Specify --file, --text, or --channel[/red]")
        raise SystemExit(1)
    if len(sources_given) > 1:
        console.print("[red]Specify only one of: --file, --text, --channel[/red]")
        raise SystemExit(1)

    project_path = Path(path).resolve()
    if dry_run:
        _preview_source_add(project_path, file, text, channel)
        return
    if not channel:
        _add_source_without_model(project_path, file, text, analyse_now)
        return

    from src.agents import open_core_analysis as oca
    from src.cli.commands_agents import require_usable_model_pool
    from src.ingestion.analyzer import DiffEngine
    from src.ingestion.preprocessor import FactExtractor
    from src.llm.gateway import agent_provider

    require_usable_model_pool(str(project_path))
    storage = shared_storage(project_path)

    if oca.oss_without_plugin():
        if not oca.provider_configured(str(project_path)):
            console.print(f"[yellow]{oca.WAITING_MESSAGE}[/yellow]")
            return
        _start_waiting(storage, project_path)

    # agents.yaml is read by the agent registry alone (REQ-010: one loader)
    provider = agent_provider(project_path, "analytic-1")

    extractor = FactExtractor(provider)
    diff_engine = DiffEngine(storage)

    channel_type, channel_name = _parse_channel_id(channel)
    cfg, items = _pull_channel_items(project_path, channel_type, channel_name)

    if not items:
        console.print(f"[dim]No items pulled from channel '{channel}'[/dim]")
        return

    # Publish + mirror each item exactly as sync_external_channels()'s
    # inbound half does, so a pulled item is visible on the event
    # bridge and (for chat/tracker kinds) in sources_raw/ regardless of
    # whether it turns into a new SRC here.
    import contextlib

    from src.channels.event_bridge import ChannelBridge, ChannelEvent
    from src.channels.mirror import (
        mirror_chat_item_to_sources_raw,
        mirror_tracker_item_to_sources_raw,
    )
    from src.channels.models import ChannelKind

    async def _publish_and_mirror() -> None:
        bridge = ChannelBridge()
        try:
            for item in items:
                evt = ChannelEvent.from_item(
                    channel_type, item, channel_name=channel_name
                )
                # ChannelBridge.publish() already never raises (degrades
                # to False) — no try/except needed here.
                await bridge.publish(evt)
                with contextlib.suppress(Exception):
                    if cfg.kind == ChannelKind.CHAT:
                        mirror_chat_item_to_sources_raw(
                            project_path, evt.channel_id, item
                        )
                    elif cfg.kind == ChannelKind.TRACKER:
                        mirror_tracker_item_to_sources_raw(
                            project_path, evt.channel_id, item
                        )
        finally:
            with contextlib.suppress(Exception):
                await bridge.close()

    asyncio.run(_publish_and_mirror())

    for item in items:
        source_name, content = _channel_item_to_content(cfg, item)
        if not content.strip():
            continue
        _analyze_content(storage, extractor, diff_engine, source_name, content)


def _run_import_openspec(
    storage: FilesystemStorage, openspec_dir: Path, *, dry_run: bool = False
) -> Any:
    from src.ingestion.openspec_import import import_openspec

    return import_openspec(storage, openspec_dir, dry_run=dry_run)


def _report_attr(report: Any, names: tuple[str, ...], default: Any) -> Any:
    if isinstance(report, dict):
        for name in names:
            if name in report and report[name] is not None:
                return report[name]
        return default
    for name in names:
        value = getattr(report, name, None)
        if value is not None:
            return value
    return default


def _report_count(report: Any, names: tuple[str, ...]) -> int:
    value = _report_attr(report, names, 0)
    if isinstance(value, (list, tuple, set)):
        return len(value)
    return int(value)


def _report_list_and_count(
    report: Any, names: tuple[str, ...]
) -> tuple[list[str], int]:
    value = _report_attr(report, names, [])
    if isinstance(value, (list, tuple, set)):
        items = [str(item) for item in value]
        return items, len(items)
    if isinstance(value, int):
        return [], value
    return [], 0


def _normalize_skipped(raw: Any) -> list[dict[str, str]]:
    if not raw:
        return []
    result: list[dict[str, str]] = []
    for entry in raw:
        if isinstance(entry, dict):
            item = str(
                entry.get("item") or entry.get("path") or entry.get("name") or ""
            )
            reason = str(entry.get("reason") or "")
            result.append({"item": item, "reason": reason})
        elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
            result.append({"item": str(entry[0]), "reason": str(entry[1])})
        elif hasattr(entry, "reason"):
            item = str(
                getattr(entry, "item", None)
                or getattr(entry, "path", None)
                or getattr(entry, "name", None)
                or ""
            )
            result.append({"item": item, "reason": str(entry.reason)})
        else:
            result.append({"item": str(entry), "reason": ""})
    return result


def _normalize_openspec_report(report: Any, *, dry_run: bool) -> dict[str, Any]:
    capabilities_read = _report_count(report, ("capabilities_read", "capabilities"))
    requirements_read = _report_count(report, ("requirements_read", "requirements"))
    scenarios_read = _report_count(report, ("scenarios_read", "scenarios"))

    created_names = (
        ("would_create", "created") if dry_run else ("created", "would_create")
    )
    created_items, created_count = _report_list_and_count(report, created_names)
    if dry_run and created_count == 0:
        created_items, created_count = _report_list_and_count(report, ("created",))

    updated_items, updated_count = _report_list_and_count(
        report, ("updated", "would_update")
    )
    left_alone_items, left_alone_count = _report_list_and_count(
        report, ("left_alone", "unchanged")
    )
    disappeared_items, disappeared_count = _report_list_and_count(
        report, ("disappeared", "disappeared_requirements", "removed")
    )
    change_source_items, change_sources_count = _report_list_and_count(
        report, ("change_sources", "changes_imported", "pending_changes", "changes")
    )
    skipped_items = _normalize_skipped(
        _report_attr(report, ("skipped", "skipped_items"), [])
    )

    return {
        "format": "openspec",
        "dry_run": dry_run,
        "capabilities_read": capabilities_read,
        "requirements_read": requirements_read,
        "scenarios_read": scenarios_read,
        "created": created_items,
        "updated": updated_items,
        "left_alone": left_alone_items,
        "disappeared": disappeared_items,
        "change_sources": change_source_items,
        "skipped": skipped_items,
        "counts": {
            "capabilities_read": capabilities_read,
            "requirements_read": requirements_read,
            "scenarios_read": scenarios_read,
            "created": created_count,
            "updated": updated_count,
            "left_alone": left_alone_count,
            "disappeared": disappeared_count,
            "change_sources": change_sources_count,
            "skipped": len(skipped_items),
        },
    }


@implements("COM-3105", "COM-3105.import_openspec_cli")
def import_openspec_cli(
    storage: FilesystemStorage, openspec_dir: Path, *, dry_run: bool = False
) -> dict[str, Any]:
    """Import an OpenSpec folder, print a summary, and return a JSON-ready payload."""
    try:
        report = _run_import_openspec(storage, openspec_dir, dry_run=dry_run)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    payload = _normalize_openspec_report(report, dry_run=dry_run)
    counts = payload["counts"]

    if dry_run:
        console.print(
            f"[dim]Dry run — would import {openspec_dir} (OpenSpec).[/dim]",
            soft_wrap=True,
        )
    else:
        console.print(
            f"Imported {openspec_dir} (OpenSpec).", markup=False, soft_wrap=True
        )

    console.print(
        f"  read: {counts['capabilities_read']} capabilities, "
        f"{counts['requirements_read']} requirements, "
        f"{counts['scenarios_read']} scenarios",
        markup=False,
        soft_wrap=True,
    )
    console.print(
        f"  elements: {counts['created']} created, "
        f"{counts['updated']} updated, "
        f"{counts['left_alone']} left alone",
        markup=False,
        soft_wrap=True,
    )
    disappeared_detail = (
        f" ({', '.join(payload['disappeared'])})" if payload["disappeared"] else ""
    )
    console.print(
        f"  disappeared: {counts['disappeared']}{disappeared_detail}",
        markup=False,
        soft_wrap=True,
    )
    changes_detail = (
        f" ({', '.join(payload['change_sources'])})"
        if payload["change_sources"]
        else ""
    )
    console.print(
        f"  pending change sources: {counts['change_sources']}{changes_detail}",
        markup=False,
        soft_wrap=True,
    )
    console.print(f"  skipped: {counts['skipped']}", markup=False, soft_wrap=True)
    for entry in payload["skipped"]:
        item = entry["item"]
        reason = entry["reason"]
        line = (
            f"    - {item}: {reason}" if item and reason else f"    - {item or reason}"
        )
        console.print(line, markup=False, soft_wrap=True)

    return payload


@source_group.command(name="import")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["openslo", "openspec"]),
    help="Source format (default: detected from the input path)",
)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.argument("source_path", type=click.Path(exists=True))
@click.option(
    "--dry-run", is_flag=True, help="Show what would be imported without writing"
)
@implements("COM-562", "COM-598")
@implements("COM-3105")
@json_output_option
def source_import(
    path: str, fmt: str | None, source_path: str, dry_run: bool = False
) -> dict[str, Any] | None:
    """Import an OpenSLO file or an OpenSpec folder into the project model.

    Re-running updates elements previously created by the importer instead of
    duplicating them; manually-created elements are left untouched.

    \b
    spec-editor source import -p . slo.yaml
    spec-editor source import -p . slo.yaml --dry-run
    spec-editor source import -p . --format openspec ./openspec
    spec-editor source import -p . --format openspec ./openspec --dry-run --json
    """
    from src.ingestion.openslo_import import import_openslo

    project_path = Path(path).resolve()
    storage = shared_storage(project_path)
    resolved_source = Path(source_path).resolve()

    if fmt == "openspec" or (fmt is None and resolved_source.is_dir()):
        if not resolved_source.is_dir():
            raise click.ClickException(
                f"{source_path} is not a directory; openspec import requires a folder"
            )
        return import_openspec_cli(storage, resolved_source, dry_run=dry_run)

    if resolved_source.is_dir():
        raise click.ClickException(
            f"{source_path} is a directory; openslo import requires a file"
        )

    try:
        report = import_openslo(storage, resolved_source, dry_run=dry_run)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc

    if dry_run:
        console.print(
            f"[dim]Dry run — would import {source_path} into the metrics aspect.[/dim]"
        )
        for title in report.would_create:
            console.print(f"  would create {title}", markup=False, soft_wrap=True)
        for gid in report.updated:
            console.print(f"  would update {gid}")
        if not report.would_create and not report.updated:
            console.print("[dim]No SLOs found in file[/dim]")
        return None

    for gid in report.created:
        console.print(f"[green]  ✓ created {gid}[/green]")
    for gid in report.updated:
        console.print(f"[cyan]  ↻ updated {gid}[/cyan]")
    if not report.created and not report.updated:
        console.print("[dim]No SLOs found in file[/dim]")
    return None


@source_group.command(name="sync")
@click.option(
    "--path", "-p", default=".", type=click.Path(exists=True), help="Project path"
)
@click.option(
    "--dry-run", is_flag=True, help="Show what would be synced without syncing"
)
@json_output_option
def source_sync(path: str, dry_run: bool = False) -> None:
    """Bidirectional sync with all configured tracker channels.

    Pulls new cards → creates spec elements.
    Pushes element changes → updates Planka/Trello/Jira cards.
    Safe for polling — idempotent, respects timestamps.
    """
    from src.main import _sync_channels

    project_path = Path(path).resolve()
    if dry_run:
        console.print(
            "[dim]Dry run — would pull new cards and push element changes.[/dim]"
        )
        return
    asyncio.run(_sync_channels(project_path, direction="in"))
    asyncio.run(_sync_channels(project_path, direction="out"))
    console.print("Sync complete.")


@source_group.command(name="list")
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON")
@implements("COM-598")
@implements("COM-2813", "COM-2813.print_source_list")
def source_list(path: str, as_json: bool) -> None:
    """List sources: id, title, status, tags."""
    import json

    from rich.table import Table
    from rich.text import Text

    storage = shared_storage(Path(path).resolve())
    rows = [
        {
            "id": el.id,
            "title": el.title,
            "status": el.status.value,
            "tags": list(el.tags),
        }
        for el in storage.list_aspect("sources")
    ]
    if as_json:
        click.echo(json.dumps(rows, ensure_ascii=False))
        return
    if not rows:
        click.echo("no sources")
        return
    table = Table()
    for column in ("id", "title", "status", "tags"):
        table.add_column(column, overflow="fold")
    for r in rows:
        # Text: a title such as "[bold]" is data, not rich markup.
        cells = (r["id"], r["title"], r["status"], ",".join(r["tags"]))
        table.add_row(*(Text(cast(str, cell)) for cell in cells))
    console.print(table)


@source_group.command(name="cleanup", hidden=True)
@click.option(
    "--path",
    "-p",
    default=".",
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Project path (default: current directory)",
)
@click.option(
    "--approve",
    is_flag=True,
    help="Owner approval: delete the batch (default: dry-run)",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON")
@dry_run_option
@implements("COM-928", "COM-600", note="dry-run lists the batch even with --approve.")
def source_cleanup(path: str, approve: bool, as_json: bool, dry_run: bool) -> None:
    """Delete closed sources whose knowledge lives in confirmed elements."""
    approve = approve and not dry_run
    import json

    from src.services.source_cleanup import cleanup_deprecated_sources

    storage = shared_storage(Path(path).resolve())
    result = cleanup_deprecated_sources(
        storage, approved=approve, project_path=Path(path).resolve()
    )
    if as_json:
        click.echo(json.dumps(result, ensure_ascii=False))
        return
    verb = "Deleted" if approve else "Would delete (dry-run)"
    for sid in result["deleted"] if approve else result["deletable"]:
        console.print(f"{verb}: {sid}")
    for r in result["reported"]:
        console.print(f"Reported: {r['source']} ({r['reason']})")
    for b in result["blocked"]:
        console.print(
            f"Blocked: {b['source']} (see-only body in {b['blocking_element']})"
        )


@cli.group(invoke_without_command=True)
@click.option(
    "--path",
    "-p",
    default=None,
    envvar="SPEC_EDITOR_PROJECT",
    type=click.Path(exists=True),
    help="Path to project directory",
)
@click.option(
    "--transport",
    default="stdio",
    type=click.Choice(["stdio", "http", "socket"]),
    help="Transport: stdio (default) or http",
)
@click.option(
    "--port",
    default=None,
    type=int,
    help="HTTP port (default: the project record's MCP port)",
)
@click.option(
    "--read-only",
    is_flag=True,
    default=False,
    help="Register only read-only tools (HTTP only)",
)
@click.option(
    "--host",
    default="127.0.0.1",
    type=str,
    help="Ignored (always binds to 127.0.0.1 per REQ-002)",
)
@click.option(
    "--socket",
    "socket_path",
    default="",
    type=str,
    help="Unix socket path (for transport=socket)",
)
@click.option(
    "--supervised",
    is_flag=True,
    default=False,
    help=(
        "Run as an external process supervisor: keep restarting this same "
        "command whenever the server exits asking for it (COM-128)"
    ),
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="http/socket: print the start record as one JSON line "
    "(stdio already speaks JSON-RPC on stdout)",
)
@click.pass_context
@implements("COM-600", note="mcp takes -p/--path and --json like every command")
@implements("MOD-003", "COM-2543", note="forward to the project's one shared server;")
@implements("REQ-002")
@implements("COM-128")
@implements("COM-307")
@implements("COM-1022")
@implements("COM-2812", "COM-2812.keep_stdio_clean")
def mcp(
    ctx: click.Context,
    path: str | None,
    transport: str,
    port: int | None,
    read_only: bool,
    host: str,
    socket_path: str = "",
    supervised: bool = False,
    as_json: bool = False,
) -> None:
    """Start MCP server for external agents (stdio/json-rpc).

    MCP is configured in your AI agent, not in spec-editor.
    Once the server is running, connect your agent with the config below.
    See README: https://github.com/spec-editor/spec-editor#using-spec-editor-with-ai-coding-assistants

    \b
    Agent config (Zed, Cursor, Claude Desktop, etc.):
    {
      "mcpServers": {
        "spec-editor": {
          "command": "spec-editor",
          "args": ["mcp", "-p", "/path/to/project"]
        }
      }
    }
    """
    if ctx.invoked_subcommand:
        return

    import os
    import sys

    proj = path or "."
    if path:
        # The served project (-p) is where directory-plugin discovery looks
        # first, even when the process runs in another working directory
        # (COM-772). Set before anything triggers get_plugins().
        os.environ["SPEC_EDITOR_PROJECT"] = str(Path(path).resolve())

    if path and not supervised and os.environ.get("SPEC_EDITOR_COPY") != "green":
        # COM-307: with a blue copy, run from it by default — re-exec with
        # the blue copy's src/plugin on the path; no blue copy, one log
        # line and the working tree. The green stand's server (COM-308) is
        # started from the deployed tree and stays on its code.
        try:
            from src.extensions.registry import get_extension

            blue_env = get_extension("delivery").blue_launch_env(path)
        except Exception:
            blue_env = None
        if blue_env:
            argv = list(getattr(sys, "orig_argv", ())) or [sys.executable, *sys.argv]
            os.execve(sys.executable, [sys.executable, *argv[1:]], blue_env)

    from src.mcp.server import mcp_server as _server

    if supervised:
        # The supervisor never starts a server itself — it runs THIS same
        # command without ``--supervised`` as a child process, over and
        # over, per the exit-code protocol (COM-128). Exiting with the
        # loop's own result keeps the exit code meaningful for whatever
        # supervises the supervisor (launchd/systemd/a shell).
        import functools

        from src.config.project_registry import project_ports
        from src.mcp.supervisor import run_supervisor, spawn_live_ui

        # COM-1735: the blue server's supervisor also keeps the live UI on the project's UI port running
        # against blue MCP; a green stand's server has its own UI and never starts it.
        # COM-773: when launched by full-system start (SPEC_EDITOR_NO_LIVE_UI),
        # start_web_interface owns the single UI process instead.
        no_live_ui = os.environ.get("SPEC_EDITOR_NO_LIVE_UI", "").strip().lower() in (
            "1",
            "true",
            "yes",
        )
        blue = (
            transport == "http"
            and os.environ.get("SPEC_EDITOR_COPY") != "green"
            and not no_live_ui
        )
        result = run_supervisor(
            list(sys.argv),
            orig_argv=list(getattr(sys, "orig_argv", ())) or None,
            project_path=path,
            live_ui=(
                functools.partial(
                    spawn_live_ui, proj, port or project_ports(proj)["mcp"]
                )
                if blue and path
                else None
            ),
        )
        raise SystemExit(result.exit_code)

    if transport == "stdio":
        # this process never loads the project.
        from src.mcp.stdio_forward import run as forward_stdio_to_server

        forward_stdio_to_server(Path(proj).resolve())
        return

    # HTTP transport prints its own banner (host:port, read-only status)

    # COM-1022: a chosen implementation that is missing/unavailable stops the start.
    from src.modules import ModuleChoiceError, validate_module_choices

    try:
        validate_module_choices(proj)
    except ModuleChoiceError as exc:
        raise click.ClickException(str(exc)) from exc

    from src.config.project_identity import load_project_identity

    if as_json:
        import json

        click.echo(
            json.dumps(
                {
                    "transport": transport,
                    "port": port,
                    "socket": socket_path or None,
                    "read_only": read_only,
                    "project": str(Path(proj).resolve()),
                }
            )
        )
        sys.stdout.flush()

    _server(
        key=load_project_identity(proj).key,
        path=proj if proj != "." else None,
        transport=transport,
        port=port,
        read_only=read_only,
        host=host,
    )


from src.cli.mcp_install import mcp_install_cmd  # noqa: E402

mcp.add_command(mcp_install_cmd)


from src.cli.mcp_clients import CLIENTS as _MCP_CLIENTS  # noqa: E402

mcp.help = (
    (mcp.help or "")
    + "\n\b\nRegister in agent environments: spec-editor mcp install [--client NAME | --all]"
    + "\nClients: "
    + ", ".join(_MCP_CLIENTS)
)


# ---------------------------------------------------------------------------
# Export helper functions
# ---------------------------------------------------------------------------
