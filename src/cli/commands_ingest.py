"""CLI subcommand."""

import asyncio
import datetime
from pathlib import Path
from typing import Any

import click
from rich.console import Console

from src.cli.commands import _BUILTIN_METHODOLOGIES, cli, console
from src.config.settings import AgentConfig, create_provider
from src.ingestion.analyzer import AnalysisReport, Analyzer
from src.ingestion.preprocessor import SourcePreprocessor
from src.ingestion.telegram_hook import TelegramWatcher
from src.storage.filesystem import FilesystemStorage
from src.tracing import implements


@click.option(
    "--config",
    "-c",
    default="hooks.yaml",
    type=click.Path(exists=True),
    help="Path to hooks.yaml",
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
@cli.command(name="hooks")
def hooks_start(config: str, fetch_since: str | None, fetch_limit: int) -> None:
    """Start a Telegram hook for receiving requirements.

    \b
    Live mode:        spec-editor hooks
    Fetch history:    spec-editor hooks --fetch-since 2026-01-01
    History + limit:  spec-editor hooks --fetch-since 2026-01-01 --fetch-limit 500
    """
    import asyncio
    from datetime import datetime
    from pathlib import Path

    from src.ingestion.telegram_hook import HookConfig, TelegramWatcher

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
        console.print(f"  : live-")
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


def _analyze_content(
    storage: FilesystemStorage,
    extractor: Any,
    diff_engine: Any,
    source_name: str,
    content: str,
    dry_run: bool,
) -> None:
    """Analyze one piece of content (file, inline text, or a single pulled
    channel item) and create/deprecate SRC elements exactly as the
    original single-source ``analyze`` command did — factored out so
    ``--channel`` can run it once per pulled item without duplicating the
    dedup/diff/write logic a third time.
    """
    from src.storage.models import Element, ElementStatus, Provenance

    fact = extractor.extract(content)

    console.print(f"\n[bold]═══ {source_name} ═══[/bold]\n")
    console.print(f"[dim]{fact.title}[/dim]\n")

    diff = diff_engine.analyze(fact.title, fact.description)

    def _next_src_id() -> str:
        next_id = 1
        for s in storage.list_all():
            if s.id.startswith("SRC-"):
                try:
                    n = int(s.id.split("-")[1])
                    if n >= next_id:
                        next_id = n + 1
                except ValueError:
                    pass
        return f"SRC-{next_id:03d}"

    if not diff.is_duplicate:
        console.print("[bold green]🆕  [/bold green]")
        console.print(f"  {fact.title}")
        console.print(f"  {fact.description[:200]}")

        if not dry_run:
            src_id = _next_src_id()
            el = Element(
                aspect="sources",
                element_type="source",
                id=src_id,
                title=fact.title,
                content=fact.description,
                status=ElementStatus.DRAFT,
                provenance=Provenance(source=source_name),
            )
            storage.write_element(el)
            console.print(f"[green]  ✓  {src_id}[/green]")
        else:
            console.print(f"[dim]  Dry run — use without --dry-run to generate SRC[/dim]")

    elif diff.conflicts:
        console.print("[bold yellow]🔄 agent limit reached[/bold yellow]")
        console.print(f"  : {fact.title}")
        console.print(f"  : {diff.matched_id} — {diff.matched_title}")
        for c in diff.conflicts:
            console.print(f"  [yellow]⚠ {c}[/yellow]")

        if not dry_run:
            storage.write_element(
                storage.read_element(diff.matched_id).model_copy(
                    update={"status": ElementStatus("deprecated")}
                )
            )
            console.print(f"[yellow]  ✓ {diff.matched_id} → deprecated[/yellow]")

            src_id = _next_src_id()
            el = Element(
                aspect="sources",
                element_type="source",
                id=src_id,
                title=fact.title,
                content=fact.description,
                status=ElementStatus.DRAFT,
                provenance=Provenance(source=source_name),
            )
            storage.write_element(el)
            console.print(f"[green]  ✓  {src_id}[/green]")
        else:
            console.print(
                f"[dim]  Dry run — use without --dry-run to deprecate + generate SRC[/dim]"
            )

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


@cli.command(name="analyze")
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
    help="Requirements file to analyze",
)
@click.option(
    "--text",
    "-t",
    default=None,
    help="Inline requirement text to analyze",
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
    help="Analyze only — do not write any SRC elements",
)
def analyze_cmd(
    path: str,
    file: str | None,
    text: str | None,
    dry_run: bool,
    channel: str | None = None,
) -> None:
    """Analyze requirements from a file, inline text, or a channel, and
    create SRC elements.

    \b
    By file:        spec-editor analyze -p . -f new_features.txt
    Inline text:    spec-editor analyze -p . -t "Users must login via SSO"
    By channel:     spec-editor analyze -p . --channel jira:SPEC
    Dry-run only:   spec-editor analyze -p . -f new_features.txt --dry-run
    """
    from pathlib import Path

    from src.config.settings import AgentConfig, AgentsConfig, create_provider
    from src.ingestion.analyzer import DiffEngine
    from src.ingestion.preprocessor import FactExtractor, SourcePreprocessor

    sources_given = [s for s in (file, text, channel) if s]
    if not sources_given:
        console.print("[red]Specify --file, --text, or --channel[/red]")
        raise SystemExit(1)
    if len(sources_given) > 1:
        console.print("[red]Specify only one of: --file, --text, --channel[/red]")
        raise SystemExit(1)

    project_path = Path(path).resolve()
    storage = FilesystemStorage(project_path)

    # Load agent config from project's agents.yaml, fall back to defaults
    agents_path = project_path / "agents.yaml"
    if agents_path.exists():
        agents_config = AgentsConfig.from_yaml(agents_path)
        agent = agents_config.agent_1
    else:
        agent = AgentConfig()
    provider = create_provider(agent)

    extractor = FactExtractor(provider)
    diff_engine = DiffEngine(storage)

    if channel:
        channel_type, channel_name = _parse_channel_id(channel)
        cfg, items = _pull_channel_items(project_path, channel_type, channel_name)

        if not items:
            console.print(f"[dim]No items pulled from channel '{channel}'[/dim]")
            return

        # Publish + mirror each item exactly as sync_external_channels()'s
        # inbound half does, so a pulled item is visible on the event
        # bridge and (for chat/tracker kinds) in sources_raw/ regardless of
        # whether it turns into a new SRC here.
        import asyncio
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
            _analyze_content(
                storage, extractor, diff_engine, source_name, content, dry_run
            )
        return

    # Determine source name and content (--file / --text)
    if text:
        source_name = "inline"
        content = text
    else:
        file_path = Path(file)
        source_name = file_path.name
        content = SourcePreprocessor.read_file(file_path)

    _analyze_content(storage, extractor, diff_engine, source_name, content, dry_run)


@cli.command()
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
    default=8001,
    type=int,
    help="HTTP port (default: 8001)",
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
@implements("SRC-007")
@implements("MOD-003")
@implements("REQ-002")
def mcp(
    path: str | None,
    transport: str,
    port: int,
    read_only: bool,
    host: str,
    socket_path: str = "",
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
    import sys

    from src.mcp.server import mcp_server as _server

    proj = path or "."

    if transport == "stdio":
        print(
            "[spec-editor] MCP server starting...",
            "[spec-editor] This is not a command you run directly.",
            "[spec-editor] MCP is configured in your AI agent — connect it with:",
            f'  {{"mcpServers": {{"spec-editor": {{"command": "spec-editor", "args": ["mcp", "-p", "{proj}"]}}}}}}',
            "[spec-editor] See README: https://github.com/spec-editor/spec-editor#using-spec-editor-with-ai-coding-assistants",
            "[spec-editor] Waiting for agent connection... (Ctrl+C to stop)",
            sep="\n",
            file=sys.stderr,
        )
    # HTTP transport prints its own banner (host:port, read-only status)

    _server(
        path=proj if proj != "." else None,
        transport=transport,
        port=port,
        read_only=read_only,
        host=host,
    )


# ---------------------------------------------------------------------------
# Export helper functions
# ---------------------------------------------------------------------------
