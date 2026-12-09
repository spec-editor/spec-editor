"""Telegram Hook — reads messages from chats, saves to source/.

Reduced to the channel: the Telethon client, the hook configuration and the
message processor live in :mod:`src.channels.backends.telegram_chat`, the one
module that talks to the Telegram API.


"""

from src.channels.backends.telegram_chat import (
    HookConfig,
    MessageProcessor,
    TelegramWatcher,
)
from src.tracing import implements_module

implements_module("COM-2438")


__all__ = ["HookConfig", "MessageProcessor", "TelegramWatcher"]
