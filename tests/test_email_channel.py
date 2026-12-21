"""Tests for src/channels/backends/email_chat.py (COM-3096)."""

from __future__ import annotations

import asyncio
import email
import email.policy
from email.message import EmailMessage
from unittest.mock import MagicMock, patch

from src.channels import create_channel
from src.channels.backends.email_chat import (
    EmailChatChannel,
    pull_email_signals,
    push_email_reply,
)
from src.channels.models import ChannelConfig, ChannelKind, LifecycleEvent
from src.tracing import verifies


def _make_eml(
    *,
    sender: str = "alice@example.com",
    to: str = "inbox@project.example.com",
    subject: str = "Bug report",
    body: str = "Something broke in checkout.",
    message_id: str = "<msg-1@example.com>",
    date: str = "Wed, 16 Dec 2026 12:00:00 +0000",
    in_reply_to: str = "",
    references: str = "",
    extra_headers: dict[str, str] | None = None,
    attachments: list[tuple[str, bytes]] | None = None,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = date
    msg["Message-ID"] = message_id
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    for key, val in (extra_headers or {}).items():
        msg[key] = val
    msg.set_content(body)
    for fname, content in attachments or []:
        msg.add_attachment(
            content,
            maintype="application",
            subtype="octet-stream",
            filename=fname,
        )
    return msg.as_bytes()


@verifies("COM-3096")
def test_factory_registers_email_backend(tmp_path):
    cfg = ChannelConfig(
        type="email",
        kind=ChannelKind.CHAT,
        config={"project_address": "inbox@project.example.com"},
    )
    ch = create_channel(cfg, project_path=str(tmp_path))
    assert isinstance(ch, EmailChatChannel)
    assert ch.channel_type == "email"
    assert ch.kind == "chat"


@verifies("COM-3096")
def test_pull_filters_unrelated_recipients_and_accepts_forwarded(tmp_path):
    maildir = tmp_path / "maildir"
    maildir.mkdir()

    # Unrelated recipient — should be ignored
    (maildir / "01_unrelated.eml").write_bytes(
        _make_eml(
            sender="stranger@example.com",
            to="other@example.com",
            subject="Newsletter",
            message_id="<unrel-1@example.com>",
        )
    )
    # Direct project address
    (maildir / "02_direct.eml").write_bytes(
        _make_eml(
            sender="Alice <alice@example.com>",
            to="inbox@project.example.com",
            subject="Crash on upload",
            body="Upload fails for files > 10MB.",
            message_id="<dir-2@example.com>",
            attachments=[("trace.log", b"traceback...")],
        )
    )
    # Forwarded from trusted forwarding address
    (maildir / "03_forwarded.eml").write_bytes(
        _make_eml(
            sender="support@example.com",
            to="inbox@project.example.com",
            subject="Fwd: Billing invoice mismatch",
            body="See attached invoice PDF.",
            message_id="<fwd-3@example.com>",
            extra_headers={"Reply-To": "client@example.org"},
            attachments=[("invoice.pdf", b"%PDF-1.4")],
        )
    )

    cfg = ChannelConfig(
        type="email",
        kind=ChannelKind.CHAT,
        config={
            "project_address": "inbox@project.example.com",
            "forwarding_addresses": ["support@example.com"],
            "maildir": str(maildir),
        },
    )
    ch = EmailChatChannel(cfg, project_path=str(tmp_path))
    items = asyncio.run(pull_email_signals(ch))

    assert len(items) == 2
    assert [i.message_id for i in items] == [
        "<dir-2@example.com>",
        "<fwd-3@example.com>",
    ]
    assert items[0].attachments == ["trace.log"]
    assert items[0].raw["forwarded"] is False
    assert items[1].sender == "client@example.org"
    assert items[1].attachments == ["invoice.pdf"]
    assert items[1].raw["forwarded"] is True


@verifies("COM-3096")
def test_push_reply_and_correlate_across_restarts(tmp_path):
    maildir = tmp_path / "maildir"
    outbox = tmp_path / "outbox"
    maildir.mkdir()

    (maildir / "01_orig.eml").write_bytes(
        _make_eml(
            sender="bob@example.com",
            to="inbox@project.example.com",
            subject="Dark mode flicker",
            body="Header flickers when toggling theme.",
            message_id="<bob-1@example.com>",
        )
    )

    cfg = ChannelConfig(
        type="email",
        kind=ChannelKind.CHAT,
        config={
            "project_address": "inbox@project.example.com",
            "maildir": str(maildir),
            "outbox_dir": str(outbox),
        },
    )
    ch1 = EmailChatChannel(cfg, project_path=str(tmp_path))
    pulled = asyncio.run(ch1.pull())
    assert len(pulled) == 1
    ch1.correlate_signal("SRC-777", pulled[0])

    evt = LifecycleEvent(
        event_type="owner_question",
        element_id="SRC-777",
        element_title="Dark mode flicker",
        message="Does this happen on Chrome as well?",
    )
    assert asyncio.run(push_email_reply(ch1, evt)) is True

    out_files = list(outbox.glob("*.eml"))
    assert len(out_files) == 1
    sent = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        out_files[0].read_bytes()
    )
    assert sent["To"] == "bob@example.com"
    assert sent["In-Reply-To"] == "<bob-1@example.com>"
    assert "[SRC-777]" in sent["Subject"]

    # Sender replies — tested on a fresh channel instance reading persisted state
    (maildir / "02_reply.eml").write_bytes(
        _make_eml(
            sender="bob@example.com",
            to="inbox@project.example.com",
            subject=f"Re: {sent['Subject']}",
            body="Yes, happens on Chrome 130 too.",
            message_id="<bob-2@example.com>",
            in_reply_to=sent["Message-ID"],
        )
    )

    ch2 = EmailChatChannel(cfg, project_path=str(tmp_path))
    replies = asyncio.run(ch2.pull())
    assert len(replies) == 1
    assert replies[0].thread_id == "SRC-777"
    assert replies[0].raw["correlated_signal_id"] == "SRC-777"
    assert replies[0].raw["is_reply"] is True


@verifies("COM-3096")
def test_imap_pull_and_smtp_push_via_mocks(tmp_path):
    raw_msg = _make_eml(
        sender="carol@example.com",
        to="inbox@project.example.com",
        subject="API rate limit",
        body="Seeing 429 responses on batch import.",
        message_id="<carol-1@example.com>",
    )

    mock_imap = MagicMock()
    mock_imap.__enter__.return_value = mock_imap
    mock_imap.search.return_value = ("OK", [b"1"])
    mock_imap.fetch.return_value = ("OK", [(b"1 (RFC822)", raw_msg)])

    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp

    cfg = ChannelConfig(
        type="email",
        kind=ChannelKind.CHAT,
        config={
            "project_address": "inbox@project.example.com",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
            "username": "inbox@project.example.com",
            "password": "secret",
        },
    )
    ch = EmailChatChannel(cfg, project_path=str(tmp_path))

    with patch(
        "src.channels.backends.email_chat.imaplib.IMAP4_SSL", return_value=mock_imap
    ):
        items = asyncio.run(pull_email_signals(ch))

    assert len(items) == 1
    assert items[0].sender == "carol@example.com"
    ch.correlate_signal("SRC-888", items[0])

    evt = LifecycleEvent(
        event_type="owner_question",
        element_id="SRC-888",
        element_title="API rate limit",
        message="What batch size were you sending?",
    )
    with patch("src.channels.backends.email_chat.smtplib.SMTP", return_value=mock_smtp):
        ok = asyncio.run(push_email_reply(ch, evt))

    assert ok is True
    mock_smtp.starttls.assert_called_once()
    mock_smtp.login.assert_called_once_with("inbox@project.example.com", "secret")
    mock_smtp.send_message.assert_called_once()
    sent_msg = mock_smtp.send_message.call_args[0][0]
    assert sent_msg["To"] == "carol@example.com"
    assert sent_msg["In-Reply-To"] == "<carol-1@example.com>"


@verifies("COM-3096")
def test_validate_connection_maildir_and_missing_config(tmp_path):
    maildir = tmp_path / "inbox"
    maildir.mkdir()

    ok_ch = EmailChatChannel(
        ChannelConfig(
            type="email",
            kind=ChannelKind.CHAT,
            config={"maildir": str(maildir)},
        )
    )
    res_ok = asyncio.run(ok_ch.validate_connection())
    assert res_ok["ok"] is True

    bad_ch = EmailChatChannel(
        ChannelConfig(
            type="email",
            kind=ChannelKind.CHAT,
            config={},
        )
    )
    res_bad = asyncio.run(bad_ch.validate_connection())
    assert res_bad["ok"] is False
    assert "imap_host" in res_bad["error"]
