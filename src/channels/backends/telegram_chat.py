"""TelegramChatChannel — the one Telegram integration, via Telethon.

Implements ChatChannel ABC for Telegram and owns the Telethon client that
the source hook (``spec-editor source listen``) uses: no other module talks
to the Telegram API.  The credential (``api_hash``) comes from one source,
a key file (``config.api_hash_file``) or the ``TELEGRAM_API_HASH``
environment variable — never plain text in local.yaml, never logged.



Configuration (local.yaml → channels: section):

    channels:
      - type: telegram
        kind: chat
        config:
          api_id: 12345
          api_hash_file: ~/.config/spec-editor/telegram_api_hash  # or TELEGRAM_API_HASH
          phone: "+1234567890"
          chat_ids: ["-1001234567890"]
        analysis:
          intent_model: "deepseek/deepseek-chat"
          min_confidence: 0.7
        response:
          mode: summary
          include_severities: ["error", "warning"]
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Any

import yaml

from src.channels.chat_channel import ChatChannel
from src.channels.event_bridge import ChannelBridge, ChannelEvent
from src.channels.models import ChannelConfig, ChatItem, LifecycleEvent
from src.tracing import implements, implements_module

implements_module("COM-2438")


#: Environment variable that carries the Telegram API hash.
API_HASH_ENV = "TELEGRAM_API_HASH"


@implements("COM-2438.audit_single_telegram_integration")
def resolve_api_hash(config: dict[str, Any]) -> str:
    """The Telegram API hash from its one source: a key file or the environment.

    A plain ``api_hash`` value in the channel config is ignored.


    """
    key_file = config.get("api_hash_file")
    if key_file:
        try:
            return Path(os.path.expanduser(str(key_file))).read_text().strip()
        except OSError:
            return ""
    return os.environ.get(API_HASH_ENV, "").strip()


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


class TelegramChatChannel(ChatChannel):
    """Real Telegram chat channel — listens for messages, can reply."""

    def __init__(self, config: ChannelConfig) -> None:
        super().__init__(config)
        self._bridge: ChannelBridge | None = None

    # ── ChatChannel ABC ────────────────────────────────────────────

    async def pull(self) -> list[ChatItem]:
        """Fetch recent messages from Telegram.

        Uses the existing TelegramWatcher to fetch history.
        If telethon is not installed, returns empty list gracefully.
        """
        cfg = self._config.config
        api_id = cfg.get("api_id", 0)
        api_hash = resolve_api_hash(cfg)
        phone = cfg.get("phone", "")

        if not api_id or not api_hash:
            import sys

            print(
                f"[telegram] Missing api_id in channel config or {API_HASH_ENV}"
                " / api_hash_file",
                file=sys.stderr,
            )
            return []

        hook_config = HookConfig(
            api_id=int(api_id),
            api_hash=str(api_hash),
            phone=str(phone),
            projects=[],
        )

        watcher = TelegramWatcher(hook_config)

        from datetime import datetime, timedelta

        # Fetch messages from the last hour by default
        since = datetime.now(UTC) - timedelta(hours=1)
        messages = await watcher.fetch_history(since=since, limit=100)

        # Convert to ChatItem format
        items: list[ChatItem] = []
        for msg in messages:
            # msg is a dict from MessageProcessor
            items.append(
                ChatItem(
                    text=msg.get("text", ""),
                    sender=msg.get("sender", ""),
                    chat_id=str(msg.get("chat_id", "")),
                    message_id=str(msg.get("message_id", "")),
                    timestamp=str(msg.get("timestamp", "")),
                    raw=msg,
                )
            )

        # Publish to event bridge for async processing
        await self._publish_to_bridge(items)

        return items

    async def push(self, event: LifecycleEvent) -> bool:
        """Send a notification to the configured Telegram chat.

        The ChannelRouter has already applied the response config (mode,
        severities, event types); every event reaching here is sent.
        """
        chat_ids = self._config.config.get("chat_ids", [])
        if not chat_ids:
            import sys

            print("[telegram] No chat_ids configured for push", file=sys.stderr)
            return False

        api_hash = resolve_api_hash(self._config.config)
        # Format the message
        prefix = {"info": "ℹ️", "warning": "⚠️", "error": "❌"}.get(event.severity, "")
        text = f"{prefix} [{event.element_id}] {event.message}"

        try:
            from telethon import TelegramClient

            api_id = int(self._config.config.get("api_id", 0))
            phone = str(self._config.config.get("phone", ""))

            client = TelegramClient(
                str(Path.cwd() / "spec-editor-session"),
                api_id,
                api_hash,
            )
            await client.start(phone=phone)

            for chat_id in chat_ids:
                await client.send_message(int(chat_id), text)

            await client.disconnect()
            return True
        except Exception as exc:
            import sys

            print(
                f"[telegram] push failed: {_redact(str(exc), api_hash)}",
                file=sys.stderr,
            )
            return False

    @implements("COM-2783", note="the suggested command parses as written.")
    async def validate_connection(self) -> dict[str, Any]:
        """Verify Telegram API credentials and connectivity."""
        api_id = self._config.config.get("api_id", 0)
        api_hash = resolve_api_hash(self._config.config)

        if not api_id or not api_hash:
            return {
                "ok": False,
                "error": f"Missing api_id in config or {API_HASH_ENV} / api_hash_file",
            }

        try:
            from telethon import TelegramClient

            client = TelegramClient(
                str(Path.cwd() / "spec-editor-session-validate"),
                int(api_id),
                str(api_hash),
            )
            await client.connect()
            is_authorized = await client.is_user_authorized()
            await client.disconnect()

            if is_authorized:
                return {"ok": True, "message": "Telegram connection OK"}
            else:
                return {
                    "ok": False,
                    "error": "Not authorized — run spec-editor source listen first",
                }
        except Exception as exc:
            return {"ok": False, "error": _redact(str(exc), api_hash)}

    # ── Internal ───────────────────────────────────────────────────

    async def _publish_to_bridge(self, items: list[ChatItem]) -> None:
        """Publish pulled items to the Redis event bridge."""
        if self._bridge is None:
            self._bridge = ChannelBridge()

        for item in items:
            evt = ChannelEvent.from_item(self._type, item)
            await self._bridge.publish(evt)


# ======================================================================
# Configuration
# ======================================================================


@dataclass
class HookConfig:
    """Telegram hook configuration from hooks.yaml."""

    @dataclass
    class Chat:
        id: int
        title: str = ""

    @dataclass
    class Project:
        name: str
        spec_path: str
        chats: list[HookConfig.Chat] = field(default_factory=list)

    api_id: int = 0
    api_hash: str = ""
    phone: str = ""
    projects: list[Project] = field(default_factory=list)

    def find_project(self, chat_id: int) -> Project | None:
        """Find project by chat ID."""
        for project in self.projects:
            for chat in project.chats:
                if chat.id == chat_id:
                    return project
        return None

    @classmethod
    def from_file(cls, path: Path) -> HookConfig:
        """Load configuration from hooks.yaml."""
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

        projects = []
        for pdata in data.get("projects", []):
            chats = [
                cls.Chat(id=c["id"], title=c.get("title", ""))
                for c in pdata.get("chats", [])
            ]
            projects.append(
                cls.Project(
                    name=pdata["name"],
                    spec_path=pdata["spec_path"],
                    chats=chats,
                )
            )

        return cls(
            api_id=data.get("api_id", 0),
            api_hash=data.get("api_hash", "") or resolve_api_hash(data),
            phone=data.get("phone", ""),
            projects=projects,
        )

    @classmethod
    def default(cls) -> HookConfig:
        """Create an empty configuration."""
        return cls(api_id=0, api_hash="", phone="")


# ======================================================================
# Message Processor
# ======================================================================


class MessageProcessor:
    """Saves text messages and attachments to the project's source/."""

    def __init__(self, source_dir: Path):
        self._source_dir = Path(source_dir) / "sources_raw"
        self._source_dir.mkdir(parents=True, exist_ok=True)

    def save_text_message(
        self,
        chat_title: str,
        sender: str,
        text: str,
        message_id: int,
    ) -> Path:
        """Save a text message as msg_<ts>.txt."""
        ts = int(time.time())
        filename = f"msg_{ts}_{message_id}.md"
        filepath = self._source_dir / filename

        content = (
            f"# Processing Telegram\n\n"
            f"**chat:** {chat_title}\n"
            f"**Saved:** {sender}\n"
            f"**message_id:** {message_id}\n"
            f"**timestamp:** {ts}\n\n"
            f"{text}\n"
        )
        filepath.write_text(content, encoding="utf-8")
        return filepath

    def save_attachment(
        self,
        original_name: str,
        file_path: Path,
        message_id: int,
    ) -> Path:
        """Save an attached file to source/."""
        ts = int(time.time())
        ext = Path(original_name).suffix
        filename = f"attachment_{ts}_{message_id}{ext}"
        dest = self._source_dir / filename
        shutil.copy2(file_path, dest)
        return dest


# ======================================================================
# Telegram Watcher
# ======================================================================


class TelegramWatcher:
    """Listens for messages in Telegram chats, saves to projects' source/.

    Uses Telethon for read-only connection to the user's account.
    Multi-project: one watcher → many projects by chat_id.
    """

    def __init__(self, config: HookConfig):
        self._config = config
        self._processors: dict[int, MessageProcessor] = {}

    async def start(self):
        """Start listening for chats."""
        from telethon import TelegramClient, events

        session_file = str(Path.cwd() / "spec-editor-session")
        client = TelegramClient(
            session_file, self._config.api_id, self._config.api_hash
        )

        @client.on(events.NewMessage)
        async def handler(event):
            await self._handle_message(event, client)

        print("Connecting to Telegram...", flush=True)
        try:
            await client.start(phone=self._config.phone)
        except Exception as e:
            if "password" in str(e).lower() or "2fa" in str(e).lower():
                print("[Hook] Enter the verification code from Telegram (2FA)")
            raise
        print(f"[Hook] Connected to Telegram (user: {self._config.phone})")

        # Print the list of tracked chats
        for project in self._config.projects:
            for chat in project.chats:
                print(f"[Hook]  Saved: {chat.title} (id={chat.id}) → {project.name}")

        await client.run_until_disconnected()

    async def fetch_history(self, since, limit: int = 200):
        """Fetch message history from a given date.

        Args:
            since: datetime — date to fetch from
            limit: int — max messages (per chat)
        """

        from telethon import TelegramClient

        session_file = str(Path.cwd() / "spec-editor-session")
        client = TelegramClient(
            session_file, self._config.api_id, self._config.api_hash
        )
        await client.start(phone=self._config.phone)

        since_utc = since.replace(tzinfo=UTC)
        total = 0

        for project in self._config.projects:
            processor = MessageProcessor(Path(project.spec_path))

            for chat in project.chats:
                print(f"  Saved: {chat.title} (id={chat.id})")
                count = 0

                async for message in client.iter_messages(
                    chat.id, limit=limit, offset_date=since_utc, reverse=True
                ):
                    if message.text:
                        sender = await self._get_sender_for_message(client, message)
                        path = processor.save_text_message(
                            chat_title=chat.title,
                            sender=sender,
                            text=message.text,
                            message_id=message.id,
                        )
                        count += 1

                    if message.media:
                        try:
                            # Determine file name
                            file_name = None
                            if hasattr(message, "file") and message.file:
                                file_name = getattr(message.file, "name", None)
                            if not file_name and hasattr(message, "document"):
                                for attr in getattr(message.document, "attributes", []):
                                    if hasattr(attr, "file_name"):
                                        file_name = attr.file_name
                                        break
                            if not file_name:
                                ext = ".jpg" if hasattr(message, "photo") else ".file"
                                file_name = f"file_{message.id}{ext}"

                            dest_dir = Path(tempfile.gettempdir())
                            downloaded = await client.download_media(
                                message, file=str(dest_dir)
                            )
                            if downloaded:
                                processor.save_attachment(
                                    original_name=file_name,
                                    file_path=Path(downloaded),
                                    message_id=message.id,
                                )
                                count += 1
                        except Exception as exc:
                            print(f"    Error saving: {exc}")

                print(f"    Saved: {count}  messages")
                total += count

        print(f"\nCompleted Saved: {total}  messages")
        await client.disconnect()

    @staticmethod
    async def _get_sender_for_message(client, message) -> str:
        """Get the sender name for a specific message."""
        try:
            sender = await client.get_entity(message.sender_id)
            if hasattr(sender, "first_name"):
                name = sender.first_name or ""
                if hasattr(sender, "last_name") and sender.last_name:
                    name += f" {sender.last_name}"
                return name or str(message.sender_id)
            return str(message.sender_id)
        except Exception:
            return str(message.sender_id)

    async def _handle_message(self, event, client):
        """Handle a new message."""
        chat_id = event.chat_id
        project = self._config.find_project(chat_id)
        if project is None:
            return  # chat is not linked to a project

        # Get or create processor for the project
        if chat_id not in self._processors:
            self._processors[chat_id] = MessageProcessor(Path(project.spec_path))

        processor = self._processors[chat_id]
        message = event.message
        sender = await self._get_sender_name(event)

        # Text message
        if message.text:
            path = processor.save_text_message(
                chat_title=chat_id,  # TODO: get chat title
                sender=sender,
                text=message.text,
                message_id=message.id,
            )
            print(
                f"[Hook] {project.name}: message received from {sender} → {path.name}"
            )

        # Attachments (photos, documents)
        if message.media:
            try:
                file_name = None
                if hasattr(message, "file") and message.file:
                    file_name = getattr(message.file, "name", None)
                if not file_name and hasattr(message, "document"):
                    for attr in getattr(message.document, "attributes", []):
                        if hasattr(attr, "file_name"):
                            file_name = attr.file_name
                            break
                if not file_name:
                    ext = ".jpg" if hasattr(message, "photo") else ".file"
                    file_name = f"file_{message.id}{ext}"

                dest_dir = Path(tempfile.gettempdir())
                downloaded = await client.download_media(message, file=str(dest_dir))
                if downloaded:
                    path = processor.save_attachment(
                        original_name=file_name,
                        file_path=Path(downloaded),
                        message_id=message.id,
                    )
                    print(
                        f"[Hook] {project.name}: message received from {sender} → {path.name}"
                    )
            except Exception as exc:
                print(f"[Hook] Error saving: {exc}")

    @staticmethod
    async def _get_sender_name(event) -> str:
        """Get the sender's name."""
        sender = await event.get_sender()
        if hasattr(sender, "first_name"):
            name = sender.first_name or ""
            if hasattr(sender, "last_name") and sender.last_name:
                name += f" {sender.last_name}"
            return name or str(sender.id)
        return str(sender.id)
