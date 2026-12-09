"""Background check of the public index for a newer final release of the core.

Readers get the cached answer at once. When it is older than the interval, a
detached process refreshes it, so a short command neither waits for the request
nor kills it by exiting. The cache in the spec-editor home is shared by every
CLI and server process of the machine.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from src import __version__
from src.config.layered_settings import release_check_settings
from src.config.project_registry import registry_home
from src.storage.atomic_write import atomic_write_text
from src.tracing import implements, implements_module

implements_module("COM-2851")

INDEX_URL = "https://pypi.org/pypi/spec-editor/json"
RELEASE_URL = "https://github.com/spec-editor/spec-editor/releases/tag/v{version}"
CACHE_FILE = "release_check.json"
FETCH_TIMEOUT_S = 5.0

#: Run by the detached process: argv[1] is where ``src`` lives, argv[2] the cache.
_REFRESH_CODE = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from src.services.release_check import refresh_release_cache; "
    "refresh_release_cache(sys.argv[2])"
)


@dataclass(frozen=True)
class ReleaseStatus:
    installed: str
    newer: str | None = None
    notes_url: str | None = None


@implements("COM-2851.read_release_status", read_only=True)
def read_release_status(
    project_path: str | Path | None = None, *, wait: bool = False
) -> ReleaseStatus:
    """The installed version, the newer one if known, and its release notes link.

    Never raises and never waits for the network: a due check is only started.
    Only ``wait``, for the update command itself, runs a due check in place.
    """
    status = ReleaseStatus(__version__)
    try:
        enabled, interval = release_check_settings(project_path)
        if not enabled:
            return status
        cache = registry_home() / CACHE_FILE
        if _claim_check(cache, interval):
            (refresh_release_cache if wait else _start_refresh)(cache)
        latest = _read_cache(cache).get("latest")
        if latest and Version(latest) > Version(__version__):
            return ReleaseStatus(
                __version__, latest, RELEASE_URL.format(version=latest)
            )
    except Exception:  # noqa: BLE001 -- the check never fails its caller
        return status
    return status


def refresh_release_cache(cache_path: str | Path) -> None:
    """Ask the index and keep its answer; any failure keeps the previous result."""
    cache = Path(cache_path)
    try:
        latest = _latest_final(_fetch_index())
        with _locked(cache):
            _write_cache(cache, {**_read_cache(cache), "latest": latest})
    except Exception:  # noqa: BLE001 -- no network, an error or a malformed answer
        return


def _fetch_index() -> bytes:
    with urllib.request.urlopen(INDEX_URL, timeout=FETCH_TIMEOUT_S) as response:
        return response.read()


def _latest_final(body: bytes) -> str | None:
    """The greatest final, not yanked release; raises on a malformed answer."""
    releases = json.loads(body)["releases"]
    if not isinstance(releases, dict) or not releases:
        raise ValueError("the index answer lists no releases")
    final: list[tuple[Version, str]] = []
    for name, files in releases.items():
        if not isinstance(files, list):
            raise ValueError("a release of the index answer is not a list of files")
        try:
            version = Version(name)
        except InvalidVersion:
            continue
        # A release is yanked when no file of it is left; one without files too.
        if version.is_prerelease or all(f.get("yanked") for f in files):
            continue
        final.append((version, name))
    return max(final)[1] if final else None


def _claim_check(cache: Path, interval: float) -> bool:
    """Record the check time if a check is due; true for the one caller that got it."""
    with _locked(cache):
        data = _read_cache(cache)
        now = time.time()
        checked_at = data.get("checked_at")
        if isinstance(checked_at, (int, float)) and 0 <= now - checked_at < interval:
            return False
        _write_cache(cache, {**data, "checked_at": now})
    return True


def _start_refresh(cache: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    # -P and cwd: a ``src`` package in the caller's directory is never imported.
    process = subprocess.Popen(
        [sys.executable, "-P", "-c", _REFRESH_CODE, str(root), str(cache.resolve())],
        cwd=cache.parent,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # Reaps the child in a long-running server; never holds up an exit.
    threading.Thread(target=process.wait, daemon=True).start()


@contextlib.contextmanager
def _locked(cache: Path) -> Iterator[None]:
    cache.parent.mkdir(parents=True, exist_ok=True)
    with cache.with_suffix(".lock").open("a") as handle:
        if sys.platform != "win32":
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)  # released when the file closes
        yield


def _read_cache(cache: Path) -> dict[str, Any]:
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(cache: Path, data: dict[str, Any]) -> None:
    atomic_write_text(cache, json.dumps(data))
