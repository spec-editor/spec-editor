"""Public REST API key auth and per-project scoping.



A key is provisioned to exactly one project. A request without a key, or
with a key this store doesn't recognize, is rejected before any storage
read or write happens — the two cases are deliberately indistinguishable
to the caller. A recognized key scopes every subsequent lookup to its own
project's storage only, so an element id that belongs to another project
simply isn't found there — the same outcome as an id that doesn't exist
at all, never a distinct "wrong project" response.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from src.tracing import implements, implements_module

implements_module("COM-563")


class PublicApiAccessDeniedError(Exception):
    """Raised for a missing or unknown public API key."""


def _keys_file_path() -> Path:
    override = os.environ.get("SPEC_EDITOR_PUBLIC_API_KEYS")
    if override:
        return Path(override)
    return Path(__file__).parent.parent.parent / "public_api_keys.yaml"


def load_public_api_keys() -> dict[str, str]:
    """Map API key -> project_path, read from the public API keys file.

    A missing or empty file means no keys are provisioned, so every
    request is denied — there is no implicit default project.
    """
    path = _keys_file_path()
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text()) or {}
    keys = raw.get("keys") if isinstance(raw, dict) else None
    if not isinstance(keys, dict):
        return {}
    return {str(k): str(v) for k, v in keys.items()}


@implements("COM-563")
def authorize_public_api_request(
    key: str | None, keys: dict[str, str] | None = None
) -> str:
    """Return the project_path scoped to ``key``, or raise PublicApiAccessDeniedError.



    Call this before touching storage: a missing or unrecognized key never
    reaches a read or write.
    """
    if keys is None:
        keys = load_public_api_keys()
    project_path = keys.get(key) if key else None
    if project_path is None:
        raise PublicApiAccessDeniedError("missing or unknown public API key")
    return project_path
