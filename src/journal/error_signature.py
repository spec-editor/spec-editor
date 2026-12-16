"""Anonymized unhandled error signature capture for the project journal.

Records only the exception type, innermost product module and line number,
and product version — never exception message text, file paths, or stack
frames outside the product's own modules.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

from src.tracing import implements, implements_module

implements_module("COM-3078", "MOD-002.capture_error_signature")

ERROR_SIGNATURE_KIND = "error/signature"

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]{0,127}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")


def _is_product_module(module_name: str | None) -> bool:
    if not isinstance(module_name, str):
        return False
    cleaned = module_name.strip()
    if not cleaned or not _IDENT_RE.match(cleaned):
        return False
    return (
        cleaned == "src"
        or cleaned.startswith("src.")
        or cleaned.startswith("spec_editor_")
    )


def _frame_module_name(frame: Any) -> str | None:
    name = frame.f_globals.get("__name__")
    if name == "__main__":
        spec = frame.f_globals.get("__spec__")
        spec_name = getattr(spec, "name", None)
        if isinstance(spec_name, str) and spec_name:
            return spec_name
    return name if isinstance(name, str) else None


def _innermost_product_frame(tb: TracebackType | None) -> tuple[str, int] | None:
    innermost: tuple[str, int] | None = None
    cur = tb
    while cur is not None:
        module_name = _frame_module_name(cur.tb_frame)
        lineno = cur.tb_lineno
        if (
            _is_product_module(module_name)
            and isinstance(lineno, int)
            and not isinstance(lineno, bool)
            and lineno > 0
        ):
            assert module_name is not None
            innermost = (module_name.strip(), lineno)
        cur = cur.tb_next
    return innermost


def _sanitize_version(value: Any, fallback: str = "0.0.0") -> str:
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned and _VERSION_RE.match(cleaned):
            return cleaned
    return fallback


def _product_version() -> str:
    try:
        from src import __version__
    except Exception:
        return "0.0.0"
    return _sanitize_version(__version__, fallback="0.0.0")


@implements("COM-3078")
def build_error_signature(
    exc: BaseException,
    *,
    tb: TracebackType | None = None,
    version: str | None = None,
) -> dict[str, Any] | None:
    """Build an anonymized error signature dict from an exception.

    Returns ``None`` if no product stack frame exists in the traceback.
    Contains only ``exception_type``, ``module``, ``line``, and ``version``.
    """
    exc_type = type(exc).__name__
    if not _IDENT_RE.match(exc_type):
        return None
    frame = _innermost_product_frame(tb if tb is not None else exc.__traceback__)
    if frame is None:
        return None
    module, line = frame
    resolved_version = _sanitize_version(
        version if version is not None else _product_version(),
        fallback="0.0.0",
    )
    return {
        "exception_type": exc_type,
        "module": module,
        "line": line,
        "version": resolved_version,
    }


@implements("COM-3078", "MOD-002.capture_error_signature")
def capture_error_signature(
    project_path: str | Path | None,
    exc: BaseException,
    *,
    tb: TracebackType | None = None,
    version: str | None = None,
) -> dict[str, Any] | None:
    """Record an anonymized unhandled error signature in the project journal.

    Best-effort and never raises. Returns the recorded signature dict, or
    ``None`` if no product frame was present or writing was skipped.
    """
    if project_path is None:
        return None
    try:
        signature = build_error_signature(exc, tb=tb, version=version)
        if signature is None:
            return None
        from src.journal import get_journal

        writer = get_journal(project_path)
        if writer is None:
            return None
        writer.append(ERROR_SIGNATURE_KIND, signature)
        return signature
    except Exception:
        return None


@implements("COM-3078")
def wrap_excepthook(
    project_path: str | Path,
    previous_hook: Callable[
        [type[BaseException], BaseException, TracebackType | None], Any
    ]
    | None = None,
) -> Callable[[type[BaseException], BaseException, TracebackType | None], None]:
    """Return a ``sys.excepthook`` wrapper that records unhandled error signatures."""

    def _hook(
        exc_type: type[BaseException],
        exc: BaseException,
        tb: TracebackType | None,
    ) -> None:
        if isinstance(exc, Exception):
            capture_error_signature(project_path, exc, tb=tb)
        if previous_hook is not None:
            previous_hook(exc_type, exc, tb)

    return _hook
