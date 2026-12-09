"""Notifier — pluggable notification delivery.

Sends notifications (Slack, Telegram, Email) on key lifecycle events:
spec created, bug found, deploy done, review needed.

Configured via ``local.yaml`` → ``notifications:`` section.

Usage::

    from src.notifiers import create_notifier

    notifier = create_notifier(project_path)
    notifier.send("Bug SRC-042 fixed and deployed", channel="deploys")
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from src.tracing import implements


class Notifier(ABC):
    """Abstract notification delivery backend.

    Implementations send structured messages to external channels.
    All methods are fire-and-forget — they should never raise.
    """

    @abstractmethod
    def send(
        self,
        message: str,
        channel: str = "general",
        *,
        title: str = "",
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Send a notification.

        Args:
            message: Notification body (plain text or Markdown)
            channel: Target channel/room/chat ID
            title: Optional title (used by Slack/Email subject)
            severity: ``info`` | ``warning`` | ``error`` (maps to colors/icons)
            metadata: Extra structured data (element IDs, links, etc.)

        Returns:
            True if sent successfully.
        """
        ...

    def send_batch(
        self,
        messages: list[dict[str, Any]],
        channel: str = "general",
    ) -> int:
        """Send multiple notifications. Returns count of successful sends."""
        count = 0
        for msg in messages:
            if self.send(
                message=msg.get("message", ""),
                channel=msg.get("channel", channel),
                title=msg.get("title", ""),
                severity=msg.get("severity", "info"),
                metadata=msg.get("metadata"),
            ):
                count += 1
        return count


# ── Backend implementations ────────────────────────────────────────


class LogNotifier(Notifier):
    """Logs notifications to stderr — for development and debugging."""

    def send(
        self,
        message: str,
        channel: str = "general",
        *,
        title: str = "",
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        import sys

        prefix = {"info": "ℹ", "warning": "⚠", "error": "❌"}.get(severity, "ℹ")
        header = f"[{channel}]" if title == "" else f"[{channel}] {title}"
        print(f"{prefix} {header}: {message}", file=sys.stderr)
        if metadata:
            print(f"   metadata: {metadata}", file=sys.stderr)
        return True


class SlackNotifier(Notifier):
    """Slack webhook notification backend.

    Requires ``slack-webhook-url`` in config or ``SLACK_WEBHOOK_URL`` env var.
    """

    def __init__(self, webhook_url: str) -> None:
        self._webhook_url = webhook_url

    def send(
        self,
        message: str,
        channel: str = "general",
        *,
        title: str = "",
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        try:
            import json as _json
            import urllib.request

            color = {"info": "#36a64f", "warning": "#ffcc00", "error": "#ff0000"}.get(
                severity, "#36a64f"
            )

            payload: dict[str, Any] = {
                "attachments": [
                    {
                        "fallback": title or message[:80],
                        "color": color,
                        "title": title or "Spec Editor",
                        "text": message,
                        "fields": [],
                    }
                ]
            }
            if metadata:
                for k, v in metadata.items():
                    payload["attachments"][0]["fields"].append(
                        {"title": k, "value": str(v), "short": True}
                    )

            data = _json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(
                self._webhook_url,
                data=data,
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=10)
            return True
        except Exception:
            return False


@implements("COM-2438.audit_single_telegram_integration")
class TelegramNotifier(Notifier):
    """Telegram notifications, reduced to the chat channel.

    Sends nothing itself: each notification becomes one LifecycleEvent pushed
    through the ``channels:`` section of local.yaml (the Telegram channel
    backend among them), so only ``src/channels/backends/telegram_chat.py``
    talks to the Telegram API and holds its credential.


    """

    def __init__(self, project_path: str | Path) -> None:
        self._project_path = Path(project_path)

    def send(
        self,
        message: str,
        channel: str = "general",
        *,
        title: str = "",
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        from src.channels.owner_push import push_lifecycle_event

        meta = dict(metadata or {})
        return push_lifecycle_event(
            self._project_path,
            "notification",
            str(meta.get("element_id", "")),
            f"{title}: {message}" if title else message,
            severity=severity,
            metadata={**meta, "channel": channel},
        )


class EmailNotifier(Notifier):
    """SMTP email notification backend.

    Requires ``smtp-*`` config or standard SMTP env vars.
    """

    def __init__(
        self,
        smtp_host: str = "localhost",
        smtp_port: int = 587,
        smtp_user: str = "",
        smtp_password: str = "",
        from_addr: str = "spec-editor@localhost",
        to_addrs: list[str] | None = None,
    ) -> None:
        self._host = smtp_host
        self._port = smtp_port
        self._user = smtp_user
        self._password = smtp_password
        self._from = from_addr
        self._to = to_addrs or []

    def send(
        self,
        message: str,
        channel: str = "general",
        *,
        title: str = "",
        severity: str = "info",
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        try:
            import smtplib
            from email.mime.multipart import MIMEMultipart
            from email.mime.text import MIMEText

            msg = MIMEMultipart()
            msg["From"] = self._from
            msg["To"] = ", ".join(self._to)
            msg["Subject"] = (
                f"[{severity.upper()}] {title or 'Spec Editor Notification'}"
            )
            body = message
            if metadata:
                body += "\n\n---\n"
                body += "\n".join(f"{k}: {v}" for k, v in metadata.items())
            msg.attach(MIMEText(body, "plain"))

            with smtplib.SMTP(self._host, self._port, timeout=10) as server:
                server.starttls()
                if self._user:
                    server.login(self._user, self._password)
                server.sendmail(self._from, self._to, msg.as_string())
            return True
        except Exception:
            return False


# ── Factory ─────────────────────────────────────────────────────────


def create_notifier(project_path: str | Path) -> Notifier:
    """Create a Notifier from project configuration.

    Reads ``local.yaml`` → ``notifications:`` section:

    .. code-block:: yaml

        notifications:
          backend: slack            # log | slack | telegram | email
          slack:
            webhook_url: ${SLACK_WEBHOOK_URL}
          # telegram: no settings here -- pushes through the channels: section
          email:
            smtp_host: smtp.example.com
            smtp_port: 587
            smtp_user: ${SMTP_USER}
            smtp_password: ${SMTP_PASSWORD}
            from: spec-editor@example.com
            to:
              - team@example.com

    Uses the Secrets Provider for ``${VAR}`` resolution.
    """
    import os

    proj = Path(project_path)
    backend_name = "log"
    backend_config: dict[str, Any] = {}

    local_yaml = proj / "local.yaml"
    if local_yaml.exists():
        try:
            import yaml

            from src.config.layered_settings import read_project_settings

            data = read_project_settings(local_yaml.parent)
            notif_cfg = data.get("notifications", {})
            backend_name = notif_cfg.get("backend", "log")
            backend_config = notif_cfg.get(backend_name, {})
        except Exception:
            pass

    backend_name = os.environ.get("SPEC_EDITOR__NOTIFIER_BACKEND", backend_name)

    if backend_name == "slack":
        webhook = backend_config.get("webhook_url", "")
        if not webhook:
            webhook = os.environ.get("SLACK_WEBHOOK_URL", "")
        if not webhook:
            return LogNotifier()  # fallback
        return SlackNotifier(webhook_url=os.path.expandvars(webhook))

    elif backend_name == "telegram":
        return TelegramNotifier(proj)

    elif backend_name == "email":
        from_addr = backend_config.get("from", "spec-editor@localhost")
        to_addrs = backend_config.get("to", [])
        return EmailNotifier(
            smtp_host=os.path.expandvars(backend_config.get("smtp_host", "localhost")),
            smtp_port=int(backend_config.get("smtp_port", 587)),
            smtp_user=os.path.expandvars(backend_config.get("smtp_user", "")),
            smtp_password=os.path.expandvars(backend_config.get("smtp_password", "")),
            from_addr=os.path.expandvars(from_addr),
            to_addrs=[os.path.expandvars(a) for a in to_addrs],
        )

    else:
        return LogNotifier()
