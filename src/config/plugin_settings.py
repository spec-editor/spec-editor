"""A plugin-backed setting whose provider plugin is not installed.

A configuration file may carry a setting that only a plugin can read
(``registry_service``, ``REGISTRY_FILE``). On a build without that plugin the
setting has no reader: the loader ignores it and says so once per file and
setting per load, because refusing the whole file would stop every decision
that reads it. A setting marked required is the exception — the load fails
with the same one-line reason.


"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.tracing import implements_module

implements_module("MOD-005.skip_unavailable_plugin_setting")


logger = logging.getLogger(__name__)

#: The log event one ignored setting is reported as.
PLUGIN_SETTING_SKIPPED_EVENT = "config_plugin_setting_skipped"


class PluginSettingUnavailableError(ValueError):
    """A required setting's provider plugin is not installed."""


def is_required(raw: Any) -> bool:
    """Whether the setting's value marks itself ``required: true``."""
    return isinstance(raw, dict) and raw.get("required") is True


def skip_unavailable_plugin_setting(
    file: str | Path, setting: str, reason: str, *, required: bool = False
) -> None:
    """Ignore ``setting`` of ``file`` with one warning, or fail when required.

    Call once per setting per load.

    Raises:
        PluginSettingUnavailableError: ``required`` is set; the message is the
            same one line the warning carries.
    """
    line = f"{file}: {setting}: {reason}"
    if required:
        raise PluginSettingUnavailableError(line)
    logger.warning("%s %s", PLUGIN_SETTING_SKIPPED_EVENT, line)
