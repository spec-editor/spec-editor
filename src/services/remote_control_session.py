"""The active Claude Code Remote Control session, as a data source.

``claude remote-control`` (or ``/remote-control`` inside a running session)
prints a URL/QR that opens the same session in the Claude app or claude.ai/code
from another device (see ``Product/tablet-workspace.md``). Spec-editor cannot
discover that URL itself — it is handed the URL the developer got from the CLI
— so this module only resolves it from where it was configured: the
``SPEC_EDITOR_REMOTE_CONTROL_SESSION_URL`` environment variable, falling back
to the project's ``local.yaml`` (``remote_control.session_url``). Neither
source set means no active session, reported as ``None`` rather than raised.


"""

from __future__ import annotations

import os
from pathlib import Path

from src.tracing import implements, implements_module

implements_module("WID-068")


#: Environment variable carrying the active session URL; checked first.
ENV_VAR = "SPEC_EDITOR_REMOTE_CONTROL_SESSION_URL"


@implements("WID-068")
def get_remote_control_session_url(
    project_path: str | Path | None = None,
) -> str | None:
    """The active Claude Code Remote Control session URL, or ``None``.

    Env var wins over ``local.yaml`` so a developer can override the
    configured session without editing the project file. ``None`` is
    returned whenever neither source names a non-blank URL — including when
    ``project_path`` is not given or its ``local.yaml`` is missing or
    unreadable — which is the "no active session" state WID-068's panel
    renders.


    """
    env_url = os.environ.get(ENV_VAR, "").strip()
    if env_url:
        return env_url
    if not project_path:
        return None
    try:
        local_yaml = Path(project_path) / "local.yaml"
        if not local_yaml.is_file():
            return None
        from src.config.layered_settings import read_project_settings

        data = read_project_settings(local_yaml.parent)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    section = data.get("remote_control")
    if not isinstance(section, dict):
        return None
    url = section.get("session_url")
    return url.strip() if isinstance(url, str) and url.strip() else None
