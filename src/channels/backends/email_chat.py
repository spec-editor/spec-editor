"""EmailChatChannel — e-mail channel backend for incoming project address or forwarding.

Accepts incoming mail addressed to a project address or forwarded from a
configured forwarding address, mapping each message into a :class:`ChatItem`
(with channel, sender, timestamp, short text, and attachments) suitable for the
one-door source queue.

When the owner asks the sender from Incoming, :func:`push_email_reply` sends
the question back via e-mail with RFC-5322 threading headers (``In-Reply-To``,
``References``) and a signal tag in the subject so the sender's reply is
correlated back to the same signal on the next pull.

Configuration (local.yaml → channels: section)::

    channels:
      - type: email
        name: project-inbox
        kind: chat
        config:
          project_address: "inbox@project.example.com"
          forwarding_addresses: ["team@example.com"]
          imap_host: "imap.example.com"
          imap_port: 993
          smtp_host: "smtp.example.com"
          smtp_port: 587
          username: "inbox@project.example.com"
          password_env: "EMAIL_CHANNEL_PASSWORD"
          # Local / forwarding pipe mode (no network required):
          # maildir: "/path/to/incoming_eml"
          # outbox_dir: "/path/to/outgoing_eml"
"""

from __future__ import annotations

import asyncio
import email
import email.parser
import email.policy
import hashlib
import imaplib
import json
import os
import re
import smtplib
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage, Message
from email.utils import (
    format_datetime,
    getaddresses,
    make_msgid,
    parseaddr,
    parsedate_to_datetime,
)
from pathlib import Path
from typing import Any

from src.channels.chat_channel import ChatChannel
from src.channels.models import ChannelConfig, ChatItem, LifecycleEvent
from src.tracing import implements, implements_module

implements_module("COM-3096")

_SIGNAL_TAG_RE = re.compile(r"\[([A-Z][A-Z0-9]*-[A-Z0-9-]+)\]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SHORT_TEXT_MAX = 200


def _normalize_addr(value: str) -> str:
    """Return a lower-cased bare e-mail address extracted from a header value."""
    _, addr = parseaddr(value or "")
    return addr.strip().lower()


def _extract_all_addrs(msg: Message, header_names: tuple[str, ...]) -> set[str]:
    """Collect all normalized e-mail addresses across the given headers."""
    raw_values: list[str] = []
    for header in header_names:
        raw_values.extend(msg.get_all(header, []))
    return {
        addr.strip().lower()
        for _, addr in getaddresses(raw_values)
        if addr and addr.strip()
    }


def _normalize_msgid(value: str | None) -> str:
    return (value or "").strip()


def _parse_references(value: str | None) -> list[str]:
    if not value:
        return []
    return [tok.strip() for tok in value.split() if tok.strip()]


def _parse_timestamp(date_header: str | None) -> str:
    if date_header:
        try:
            dt = parsedate_to_datetime(date_header)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC).isoformat().replace("+00:00", "Z")
        except (TypeError, ValueError, IndexError):
            pass
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _extract_body_and_attachments(msg: Message) -> tuple[str, list[str]]:
    """Return ``(plain_body, attachment_filenames)`` from an RFC-822 message."""
    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = (part.get_content_disposition() or "").lower()
            filename = part.get_filename()
            if filename or disposition == "attachment":
                if filename:
                    attachments.append(filename)
                continue
            ctype = (part.get_content_type() or "").lower()
            try:
                get_content = getattr(part, "get_content", None)
                if not callable(get_content):
                    raise AttributeError("get_content")
                payload = get_content()
            except Exception:
                raw_bytes = part.get_payload(decode=True)
                charset = part.get_content_charset() or "utf-8"
                payload = (
                    raw_bytes.decode(charset, errors="replace")
                    if isinstance(raw_bytes, bytes)
                    else str(raw_bytes or "")
                )
            text = payload if isinstance(payload, str) else str(payload)
            if ctype == "text/plain":
                plain_parts.append(text.strip())
            elif ctype == "text/html":
                html_parts.append(text.strip())
    else:
        ctype = (msg.get_content_type() or "").lower()
        try:
            get_content = getattr(msg, "get_content", None)
            if not callable(get_content):
                raise AttributeError("get_content")
            payload = get_content()
        except Exception:
            raw_bytes = msg.get_payload(decode=True)
            charset = msg.get_content_charset() or "utf-8"
            payload = (
                raw_bytes.decode(charset, errors="replace")
                if isinstance(raw_bytes, bytes)
                else str(raw_bytes or "")
            )
        text = (payload if isinstance(payload, str) else str(payload)).strip()
        if ctype == "text/html":
            html_parts.append(text)
        else:
            plain_parts.append(text)

    if plain_parts:
        body = "\n\n".join(p for p in plain_parts if p)
    elif html_parts:
        stripped = _HTML_TAG_RE.sub(" ", " ".join(html_parts))
        body = re.sub(r"\s+", " ", stripped).strip()
    else:
        body = ""

    return body, attachments


def _make_short_text(subject: str, body: str) -> str:
    """Build a concise single-line summary for the Incoming queue."""
    first_line = ""
    for line in body.splitlines():
        cleaned = line.strip()
        if cleaned and not cleaned.startswith(">"):
            first_line = cleaned
            break
    if subject and first_line and subject.lower() not in first_line.lower():
        combined = f"{subject}: {first_line}"
    else:
        combined = subject or first_line
    if len(combined) > _SHORT_TEXT_MAX:
        return combined[: _SHORT_TEXT_MAX - 1].rstrip() + "…"
    return combined


def _is_forwarded(msg: Message, subject: str, forwarding_addresses: set[str]) -> bool:
    subj_lower = subject.strip().lower()
    if subj_lower.startswith(("fwd:", "fw:")):
        return True
    if (
        msg.get("X-Forwarded-To")
        or msg.get("Resent-From")
        or msg.get("X-Forwarded-For")
    ):
        return True
    if forwarding_addresses:
        senders = _extract_all_addrs(msg, ("From", "Sender", "Resent-From"))
        if senders & forwarding_addresses:
            return True
    return False


def _resolve_password(cfg: dict[str, Any]) -> str:
    env_name = cfg.get("password_env")
    if env_name:
        return os.environ.get(str(env_name), "")
    return str(cfg.get("password", ""))


@implements("COM-3096")
class EmailChatChannel(ChatChannel):
    """E-mail chat channel — incoming project address / forwarding and reply correlation."""

    def __init__(
        self,
        config: ChannelConfig,
        project_path: str | None = None,
    ) -> None:
        super().__init__(config)
        cfg = config.config
        self._project_path = Path(project_path) if project_path else None
        self._project_address = _normalize_addr(
            str(cfg.get("project_address") or cfg.get("address") or "")
        )
        self._from_address = (
            _normalize_addr(str(cfg.get("from_address") or "")) or self._project_address
        )
        self._forwarding_addresses: set[str] = {
            _normalize_addr(str(a))
            for a in (cfg.get("forwarding_addresses") or [])
            if _normalize_addr(str(a))
        }
        self._accept_forwarded: bool = bool(cfg.get("accept_forwarded", True))
        self._maildir = (
            Path(os.path.expanduser(str(cfg["maildir"])))
            if cfg.get("maildir")
            else (
                Path(os.path.expanduser(str(cfg["inbox_dir"])))
                if cfg.get("inbox_dir")
                else None
            )
        )
        self._outbox_dir = (
            Path(os.path.expanduser(str(cfg["outbox_dir"])))
            if cfg.get("outbox_dir")
            else None
        )
        self._imap_host = str(cfg.get("imap_host", ""))
        self._imap_port = int(cfg.get("imap_port", 993))
        self._imap_ssl = bool(cfg.get("imap_ssl", True))
        self._imap_mailbox = str(cfg.get("mailbox", "INBOX"))
        self._smtp_host = str(cfg.get("smtp_host", ""))
        self._smtp_port = int(cfg.get("smtp_port", 587))
        self._smtp_tls = bool(cfg.get("smtp_tls", True))
        self._username = str(cfg.get("username") or self._project_address)
        self._default_recipient = _normalize_addr(
            str(cfg.get("default_recipient") or "")
        )

        state_file = cfg.get("state_file")
        if state_file:
            self._state_path: Path | None = Path(os.path.expanduser(str(state_file)))
        elif self._project_path is not None:
            self._state_path = self._project_path / ".spec-editor-email-state.json"
        else:
            self._state_path = None

        self._seen_ids: set[str] = set()
        # Maps normalized Message-ID -> signal_id (element_id or root message_id)
        self._msgid_to_signal: dict[str, str] = {}
        # Maps signal_id -> {sender, subject, message_id, references}
        self._signal_threads: dict[str, dict[str, Any]] = {}
        self._load_state()

    # ── State persistence ───────────────────────────────────────────

    def _load_state(self) -> None:
        if self._state_path is None or not self._state_path.exists():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self._seen_ids = set(data.get("seen_ids", []))
        self._msgid_to_signal = dict(data.get("msgid_to_signal", {}))
        self._signal_threads = dict(data.get("signal_threads", {}))

    def _save_state(self) -> None:
        if self._state_path is None:
            return
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps(
                    {
                        "seen_ids": sorted(self._seen_ids),
                        "msgid_to_signal": self._msgid_to_signal,
                        "signal_threads": self._signal_threads,
                    },
                    indent=2,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    # ── Correlation helpers ─────────────────────────────────────────

    def correlate_signal(self, signal_id: str, item: ChatItem) -> None:
        """Bind a pulled ``ChatItem`` to its one-door source queue ``signal_id``."""
        msg_id = _normalize_msgid(item.message_id)
        if msg_id:
            self._msgid_to_signal[msg_id] = signal_id
        if item.thread_id:
            self._msgid_to_signal[item.thread_id] = signal_id
        existing = self._signal_threads.get(signal_id, {})
        refs = list(existing.get("references", []))
        if msg_id and msg_id not in refs:
            refs.append(msg_id)
        self._signal_threads[signal_id] = {
            "sender": item.sender or existing.get("sender", ""),
            "subject": item.raw.get("subject") or existing.get("subject", ""),
            "message_id": msg_id or existing.get("message_id", ""),
            "references": refs,
        }
        self._save_state()

    def _resolve_correlated_signal(
        self,
        in_reply_to: str,
        references: list[str],
        subject: str,
    ) -> str | None:
        if in_reply_to and in_reply_to in self._msgid_to_signal:
            return self._msgid_to_signal[in_reply_to]
        for ref in reversed(references):
            if ref in self._msgid_to_signal:
                return self._msgid_to_signal[ref]
        match = _SIGNAL_TAG_RE.search(subject or "")
        if match:
            candidate = match.group(1)
            if candidate in self._signal_threads or in_reply_to or references:
                return candidate
            return candidate
        return None

    # ── Message filtering & parsing ─────────────────────────────────

    def _matches_project_address_or_forwarding(
        self, msg: Message, subject: str
    ) -> bool:
        if not self._project_address and not self._forwarding_addresses:
            return True
        recipients = _extract_all_addrs(
            msg,
            (
                "To",
                "Cc",
                "Delivered-To",
                "X-Forwarded-To",
                "X-Original-To",
                "Envelope-To",
            ),
        )
        if self._project_address and self._project_address in recipients:
            return True
        if self._accept_forwarded and _is_forwarded(
            msg, subject, self._forwarding_addresses
        ):
            if (
                not self._project_address
                or not recipients
                or self._project_address in recipients
            ):
                return True
            if self._forwarding_addresses:
                senders = _extract_all_addrs(msg, ("From", "Sender", "Resent-From"))
                if senders & self._forwarding_addresses:
                    return True
        return False

    def parse_raw_message(self, raw_bytes: bytes) -> ChatItem | None:
        """Parse raw RFC-822 bytes into a ``ChatItem``, or ``None`` if ignored/duplicate."""
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
            raw_bytes
        )
        subject = str(msg.get("Subject") or "").strip()

        if not self._matches_project_address_or_forwarding(msg, subject):
            return None

        msg_id = _normalize_msgid(msg.get("Message-ID"))
        if not msg_id:
            digest = hashlib.sha256(raw_bytes).hexdigest()[:16]
            msg_id = f"<sha256-{digest}@local>"

        if msg_id in self._seen_ids:
            return None

        reply_to = str(msg.get("Reply-To") or "")
        from_header = str(msg.get("From") or "")
        sender_name, sender_addr = parseaddr(reply_to or from_header)
        if not sender_addr:
            sender_name, sender_addr = parseaddr(from_header)
        sender = sender_addr.strip().lower()
        if not sender_name and from_header:
            sender_name, _ = parseaddr(from_header)

        timestamp = _parse_timestamp(msg.get("Date"))
        body, attachments = _extract_body_and_attachments(msg)
        short_text = _make_short_text(subject, body)
        forwarded = _is_forwarded(msg, subject, self._forwarding_addresses)

        in_reply_to = _normalize_msgid(msg.get("In-Reply-To"))
        references = _parse_references(msg.get("References"))
        correlated_signal_id = self._resolve_correlated_signal(
            in_reply_to, references, subject
        )

        if correlated_signal_id:
            thread_id: str | None = correlated_signal_id
        elif references:
            thread_id = references[0]
        elif in_reply_to:
            thread_id = in_reply_to
        else:
            thread_id = None

        text = f"{subject}\n\n{body}".strip() if subject and body else (subject or body)
        chat_id = (
            self._project_address
            or _normalize_addr(str(msg.get("To") or ""))
            or "email"
        )

        signal_payload = {
            "channel": self._config.channel_id,
            "sender": sender,
            "sender_name": sender_name.strip(),
            "timestamp": timestamp,
            "short_text": short_text,
            "text": text,
            "attachments": attachments,
            "message_id": msg_id,
            "thread_id": thread_id,
            "correlated_signal_id": correlated_signal_id,
            "forwarded": forwarded,
        }

        item = ChatItem(
            text=text,
            sender=sender,
            chat_id=chat_id,
            thread_id=thread_id,
            message_id=msg_id,
            timestamp=timestamp,
            attachments=attachments,
            raw={
                "channel": self._config.channel_id,
                "subject": subject,
                "short_text": short_text,
                "sender_name": sender_name.strip(),
                "to": str(msg.get("To") or ""),
                "in_reply_to": in_reply_to,
                "references": references,
                "forwarded": forwarded,
                "is_reply": bool(correlated_signal_id or in_reply_to),
                "correlated_signal_id": correlated_signal_id,
                "signal": signal_payload,
            },
        )

        self._seen_ids.add(msg_id)
        if correlated_signal_id:
            self._msgid_to_signal[msg_id] = correlated_signal_id
            thread_rec = self._signal_threads.setdefault(
                correlated_signal_id,
                {
                    "sender": sender,
                    "subject": subject,
                    "message_id": msg_id,
                    "references": [],
                },
            )
            refs_list = list(thread_rec.get("references", []))
            if msg_id not in refs_list:
                refs_list.append(msg_id)
            thread_rec["references"] = refs_list
            thread_rec["message_id"] = msg_id
            if sender and not thread_rec.get("sender"):
                thread_rec["sender"] = sender
        else:
            # Allow reply correlation by raw message_id even before an explicit signal_id is assigned
            self._msgid_to_signal[msg_id] = msg_id
            self._signal_threads[msg_id] = {
                "sender": sender,
                "subject": subject,
                "message_id": msg_id,
                "references": [msg_id],
            }

        self._save_state()
        return item

    # ── Transport helpers ───────────────────────────────────────────

    def _fetch_raw_messages_sync(self) -> list[bytes]:
        raw_messages: list[bytes] = []

        if self._maildir is not None and self._maildir.exists():
            for eml_path in sorted(self._maildir.glob("*.eml")):
                try:
                    raw_messages.append(eml_path.read_bytes())
                except OSError:
                    continue

        if self._imap_host:
            password = _resolve_password(self._config.config)
            imap_cls = imaplib.IMAP4_SSL if self._imap_ssl else imaplib.IMAP4
            with imap_cls(self._imap_host, self._imap_port) as conn:
                if self._username and password:
                    conn.login(self._username, password)
                conn.select(self._imap_mailbox)
                status, data = conn.search(None, "UNSEEN")
                if status == "OK" and data and data[0]:
                    for num in data[0].split():
                        f_status, msg_data = conn.fetch(num, "(RFC822)")
                        if f_status != "OK" or not msg_data:
                            continue
                        for part in msg_data:
                            if isinstance(part, tuple) and isinstance(part[1], bytes):
                                raw_messages.append(part[1])

        return raw_messages

    def _build_reply_message(
        self, event: LifecycleEvent
    ) -> tuple[EmailMessage, str, str] | None:
        meta = event.metadata or {}
        signal_id = str(meta.get("signal_id") or event.element_id or "").strip()
        thread_info = self._signal_threads.get(signal_id, {})

        recipient = _normalize_addr(
            str(
                meta.get("recipient")
                or meta.get("to")
                or meta.get("sender")
                or thread_info.get("sender")
                or self._default_recipient
                or ""
            )
        )
        if not recipient:
            return None

        from_addr = self._from_address or self._project_address or "noreply@localhost"
        orig_subject = str(
            meta.get("subject")
            or thread_info.get("subject")
            or event.element_title
            or "Follow-up"
        ).strip()
        if orig_subject and not orig_subject.lower().startswith("re:"):
            subject = f"Re: {orig_subject}"
        else:
            subject = orig_subject or "Re: Follow-up"
        if signal_id and f"[{signal_id}]" not in subject:
            subject = f"{subject} [{signal_id}]"

        in_reply_to = _normalize_msgid(
            str(meta.get("in_reply_to") or thread_info.get("message_id") or "")
        )
        refs: list[str] = list(thread_info.get("references", []))
        if in_reply_to and in_reply_to not in refs:
            refs.append(in_reply_to)

        domain = from_addr.split("@", 1)[1] if "@" in from_addr else "localhost"
        outbound_id = make_msgid(
            idstring=f"spec-{uuid.uuid4().hex[:12]}", domain=domain
        )

        msg = EmailMessage()
        msg["From"] = from_addr
        msg["To"] = recipient
        msg["Subject"] = subject
        msg["Date"] = format_datetime(datetime.now(UTC))
        msg["Message-ID"] = outbound_id
        if in_reply_to:
            msg["In-Reply-To"] = in_reply_to
        if refs:
            msg["References"] = " ".join(refs)
        if signal_id:
            msg["X-Spec-Editor-Signal"] = signal_id
        msg.set_content(event.message or "")

        return msg, outbound_id, signal_id

    def _send_message_sync(self, msg: EmailMessage) -> bool:
        if self._smtp_host:
            password = _resolve_password(self._config.config)
            with smtplib.SMTP(self._smtp_host, self._smtp_port, timeout=15) as server:
                if self._smtp_tls:
                    server.starttls()
                if self._username and password:
                    server.login(self._username, password)
                server.send_message(msg)
            return True

        if self._outbox_dir is not None:
            self._outbox_dir.mkdir(parents=True, exist_ok=True)
            safe_id = re.sub(
                r"[^a-zA-Z0-9._-]", "_", str(msg["Message-ID"] or uuid.uuid4().hex)
            )
            out_path = self._outbox_dir / f"{safe_id}.eml"
            out_path.write_bytes(msg.as_bytes())
            return True

        return False

    # ── ChatChannel ABC ────────────────────────────────────────────

    async def pull(self) -> list[ChatItem]:
        """Fetch incoming e-mail signals via :func:`pull_email_signals`."""
        return await pull_email_signals(self)

    async def push(self, event: LifecycleEvent) -> bool:
        """Send an e-mail reply via :func:`push_email_reply`."""
        return await push_email_reply(self, event)

    async def pull_email_signals(self) -> list[ChatItem]:
        """Convenience method delegating to :func:`pull_email_signals`."""
        return await pull_email_signals(self)

    async def push_email_reply(self, event: LifecycleEvent) -> bool:
        """Convenience method delegating to :func:`push_email_reply`."""
        return await push_email_reply(self, event)

    async def validate_connection(self) -> dict[str, Any]:
        """Verify maildir availability or IMAP connectivity."""
        if self._maildir is not None:
            if self._maildir.exists() and self._maildir.is_dir():
                return {
                    "ok": True,
                    "message": f"Email maildir OK — {self._maildir}",
                }
            return {
                "ok": False,
                "error": f"Email maildir does not exist: {self._maildir}",
            }

        if not self._imap_host:
            return {
                "ok": False,
                "error": "Missing imap_host or maildir in email channel config",
            }

        def _check_imap() -> dict[str, Any]:
            password = _resolve_password(self._config.config)
            imap_cls = imaplib.IMAP4_SSL if self._imap_ssl else imaplib.IMAP4
            try:
                with imap_cls(self._imap_host, self._imap_port) as conn:
                    if self._username and password:
                        conn.login(self._username, password)
                    conn.select(self._imap_mailbox, readonly=True)
                return {
                    "ok": True,
                    "message": f"IMAP OK — {self._imap_host}:{self._imap_port}",
                }
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        return await asyncio.to_thread(_check_imap)


@implements("COM-3096.pull_email_signals")
async def pull_email_signals(channel: EmailChatChannel) -> list[ChatItem]:
    """Pull incoming project-address or forwarded e-mails as ``ChatItem`` signals."""
    try:
        raw_messages = await asyncio.to_thread(channel._fetch_raw_messages_sync)
    except Exception:
        return []

    items: list[ChatItem] = []
    for raw_bytes in raw_messages:
        item = channel.parse_raw_message(raw_bytes)
        if item is not None:
            items.append(item)
    return items


@implements("COM-3096.push_email_reply")
async def push_email_reply(channel: EmailChatChannel, event: LifecycleEvent) -> bool:
    """Send an owner question back to the sender via e-mail and record correlation."""
    built = channel._build_reply_message(event)
    if built is None:
        return False
    msg, outbound_id, signal_id = built
    try:
        delivered = await asyncio.to_thread(channel._send_message_sync, msg)
    except Exception:
        return False
    if not delivered:
        return False

    if signal_id:
        channel._msgid_to_signal[outbound_id] = signal_id
        thread_rec = channel._signal_threads.setdefault(
            signal_id,
            {
                "sender": _normalize_addr(str(msg["To"] or "")),
                "subject": str(msg["Subject"] or ""),
                "message_id": outbound_id,
                "references": [],
            },
        )
        refs = list(thread_rec.get("references", []))
        if outbound_id not in refs:
            refs.append(outbound_id)
        thread_rec["references"] = refs
        thread_rec["message_id"] = outbound_id
        channel._save_state()

    return True
