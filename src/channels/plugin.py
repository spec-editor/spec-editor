"""Channel Plugin — wires external channels into the spec-editor plugin system.

This plugin is License-gated: it only loads when a valid paid license is present.
When loaded, it discovers channel configurations from local.yaml and registers
all channel backends as MCP tools and event subscribers.

Channels are data-driven — no backend names, types, or config schemas are
hardcoded.  Everything reads from methodology.yaml (type declarations) and
local.yaml (per-project instances).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.hooks import SpecEditorPlugin


class ChannelPlugin(SpecEditorPlugin):
    """License-gated plugin that manages external channel integrations.

    Channels include:
    - Chat: Telegram, Slack, Discord, VSCode chat
    - Tracker: Jira, Plankanban, Trello, Linear, GitHub Issues
    - Log: Grafana Loki, Elasticsearch, Datadog, Sentry
    """

    pro_required = True

    # ── Plugin hooks ────────────────────────────────────────────────

    def register_mcp_tools(self, storage, project_path: str) -> dict[str, Any]:
        """Register channel management MCP tools.

        Tools exposed:
        - list_channels — show configured channels and their status
        - sync_channel — trigger pull/push for a specific channel
        - validate_channel — test connectivity for a channel
        """
        return {
            "list_channels": lambda: self._list_channels_tool(project_path),
            "sync_channel": lambda channel_type="", direction="both": (
                self._sync_channel_tool(storage, project_path, channel_type, direction)
            ),
            "validate_channel": lambda channel_type="": self._validate_channel_tool(
                project_path, channel_type
            ),
            "pull_log_items": lambda channel_name="": self._pull_log_items_tool(
                project_path, channel_name
            ),
        }

    def register_mcp_tool_schemas(self) -> list[dict[str, Any]]:
        """Return MCP tool schemas for channel management."""
        return [
            {
                "name": "list_channels",
                "description": "List all configured external channels and their connection status.",
                "inputSchema": {"type": "object", "properties": {}},
            },
            {
                "name": "sync_channel",
                "description": (
                    "Trigger a manual sync (pull + push) for a specific channel, "
                    "or for every enabled channel when channel_type is empty."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "channel_type": {
                            "type": "string",
                            "description": (
                                "Channel identifier — e.g. 'telegram', 'jira'; "
                                "empty syncs every enabled channel"
                            ),
                        },
                        "direction": {
                            "type": "string",
                            "enum": ["both", "in", "out"],
                            "description": (
                                "Only for every-channel sync: 'both' (default), "
                                "'in' pulls only, 'out' pushes buffered events only"
                            ),
                        },
                    },
                },
            },
            {
                "name": "validate_channel",
                "description": "Test connectivity and authentication for a channel.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "channel_type": {
                            "type": "string",
                            "description": "Channel identifier — e.g. 'telegram', 'jira'",
                        }
                    },
                },
            },
            {
                "name": "pull_log_items",
                "description": (
                    "Pull stamped LogItem events (host + dedup signature) "
                    "from one or all configured log channels. Read-only — capped "
                    "at 500 items."
                ),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "channel_name": {
                            "type": "string",
                            "description": (
                                "Optional channel type, instance name, or "
                                "'type:name' to restrict to a single log channel. "
                                "Omit to pull from every enabled log channel."
                            ),
                        }
                    },
                },
            },
        ]

    # ── Tool implementations ─────────────────────────────────────────

    @staticmethod
    def _load_channel_configs(project_path: str) -> list[dict[str, Any]]:
        """Load channel configurations from local.yaml → channels: section."""

        pp = Path(project_path)
        local_yaml = pp / "local.yaml"
        if not local_yaml.exists():
            return []

        try:
            from src.config.layered_settings import read_project_settings

            return read_project_settings(pp).get("channels", [])
        except Exception:
            return []

    def _list_channels_tool(self, project_path: str) -> dict[str, Any]:
        """Return all configured channels with live connection status.

        Checks each enabled channel's connectivity and reports:
        - status: "connected" | "disconnected" | "disabled" | "configured"
        - last_sync: ISO timestamp of last successful pull/push
        - error: last error message if disconnected
        """
        import asyncio

        from src.channels import create_channel
        from src.channels.models import ChannelConfig

        configs = self._load_channel_configs(project_path)
        channels = []

        for raw in configs:
            channel_type = raw.get("type", "unknown")
            channel_name = raw.get("name", "")
            channel_id = (
                f"{channel_type}:{channel_name}" if channel_name else channel_type
            )
            enabled = raw.get("enabled", True)

            entry: dict[str, Any] = {
                "channel_id": channel_id,
                "type": channel_type,
                "name": channel_name,
                "kind": raw.get("kind", "unknown"),
                "enabled": enabled,
                "status": "disabled" if not enabled else "configured",
                "error": None,
                "last_sync": None,
            }

            if not enabled:
                channels.append(entry)
                continue

            # Try to create the channel and validate connection
            try:
                cfg = ChannelConfig(**raw)
                channel = create_channel(cfg, project_path=project_path)
                if channel is None:
                    entry["status"] = "error"
                    entry["error"] = "Channel factory returned None"
                else:
                    result = asyncio.run(channel.validate_connection())
                    if result.get("ok"):
                        entry["status"] = "connected"
                    else:
                        entry["status"] = "disconnected"
                        entry["error"] = result.get("error", "Unknown error")
            except Exception as exc:
                entry["status"] = "error"
                entry["error"] = str(exc)

            channels.append(entry)

        return {
            "channels": channels,
            "count": len(channels),
            "connected": sum(1 for c in channels if c["status"] == "connected"),
            "disconnected": sum(1 for c in channels if c["status"] == "disconnected"),
        }

    def _sync_channel_tool(
        self,
        storage,
        project_path: str,
        channel_type: str,
        direction: str = "both",
    ) -> dict[str, Any]:
        """Sync a specific channel: pull new items, push pending events.

        Without ``channel_type`` every enabled channel is synced by the first
        plugin that implements ``sync_all_channels``.
        """
        if not channel_type:
            import asyncio

            from src.hooks import get_plugins

            for plugin in get_plugins():
                synced = asyncio.run(
                    plugin.sync_all_channels(storage, project_path, direction)
                )
                if synced is not None:
                    return synced
            return {"error": "channel_type is required"}

        from src.channels import create_channel
        from src.channels.models import ChannelConfig, ChannelKind

        configs = self._load_channel_configs(project_path)
        for raw in configs:
            if raw.get("type") != channel_type:
                continue

            cfg = ChannelConfig(**raw)
            channel = create_channel(cfg, project_path=project_path)
            if channel is None:
                return {"error": f"Channel '{channel_type}' is disabled"}

            # Pull
            try:
                import asyncio

                items = asyncio.run(channel.pull())
            except Exception as exc:
                return {"error": f"Pull failed: {exc}", "channel": channel_type}

            result: dict[str, Any] = {
                "channel": channel_type,
                "kind": cfg.kind.value,
                "pulled": len(items),
                "status": "ok",
            }

            if cfg.kind == ChannelKind.LOG:
                signatures = {
                    getattr(item, "signature", "")
                    for item in items
                    if getattr(item, "signature", "")
                }
                result["host"] = getattr(channel, "host", None)
                result["signatures"] = len(signatures)

            return result

        return {"error": f"Channel '{channel_type}' not found in configuration"}

    def _pull_log_items_tool(
        self, project_path: str, channel_name: str = ""
    ) -> dict[str, Any]:
        """Pull stamped LogItems from one or every configured log channel.

        Read-only (never pushes, never mutates channel state beyond the
        per-channel byte-offset bookkeeping that `pull()` itself does) and
        capped at 500 items so a runaway log source can't blow up the
        response.
        """
        import asyncio

        from src.channels import create_channel
        from src.channels.models import ChannelConfig

        MAX_ITEMS = 500

        configs = self._load_channel_configs(project_path)
        items: list[dict[str, Any]] = []

        for raw in configs:
            if raw.get("kind") != "log":
                continue

            ctype = raw.get("type", "")
            cname = raw.get("name", "")
            channel_id = f"{ctype}:{cname}" if cname else ctype
            if channel_name and channel_name not in (ctype, cname, channel_id):
                continue

            try:
                cfg = ChannelConfig(**raw)
            except Exception:
                continue

            channel = create_channel(cfg, project_path=project_path)
            if channel is None:
                continue

            try:
                pulled = asyncio.run(channel.pull())
            except Exception:
                continue

            for item in pulled:
                items.append(item.model_dump())
                if len(items) >= MAX_ITEMS:
                    return {"items": items, "count": len(items)}

        return {"items": items, "count": len(items)}

    def _validate_channel_tool(
        self, project_path: str, channel_type: str
    ) -> dict[str, Any]:
        """Test connectivity for a channel."""
        if not channel_type:
            return {"error": "channel_type is required"}

        from src.channels import create_channel
        from src.channels.models import ChannelConfig

        configs = self._load_channel_configs(project_path)
        for raw in configs:
            if raw.get("type") != channel_type:
                continue

            cfg = ChannelConfig(**raw)
            channel = create_channel(cfg, project_path=project_path)
            if channel is None:
                return {"error": f"Channel '{channel_type}' is disabled"}

            try:
                import asyncio

                result = asyncio.run(channel.validate_connection())
                result["channel"] = channel_type
                return result
            except Exception as exc:
                return {"channel": channel_type, "ok": False, "error": str(exc)}

        return {"error": f"Channel '{channel_type}' not found in configuration"}
