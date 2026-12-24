"""Feature-aware tracing with requirement linking and scenario filtering.

Links code symbols to specification elements via @implements, and provides
runtime log filtering by user scenario ID (SCN-* / DSC-* / STP-*).

The scenario filter is the in-process enabled set only; there is no
log-config backend branch in this module.





=== Static traceability ===

    from src.tracing import implements

    @implements("MOD-001")
    class MyModule:
        ...

=== Structured events ===

    from src.tracing import emit_op_event

    emit_op_event("request_started", "info", "request started", {"method": m}, element_id="MOD-001")
"""

from __future__ import annotations

import array
import ast
import asyncio
import atexit
import collections
import contextlib
import contextvars
import functools
import hashlib
import inspect
import json
import logging as _logging
import os
import queue
import re
import socket
import struct
import sys
import textwrap
import threading
import time
import uuid
import warnings
import zlib
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC
from pathlib import Path
from typing import Any, TypeVar

import frontmatter
import yaml

T = TypeVar("T")


# ------------------------------------------------------------------
# Runtime: operation registry (COM-546) and op/* event tree
# (COM-547: run_id; COM-549: span_id/parent_span_id span tree)
# ------------------------------------------------------------------

# Address ("<element>.<operation>") -> the function registered under it.
_operation_registry: dict[str, Callable] = {}

# Sequential run_id threaded through nested operation calls, so that a
# call tree emits op/* events under one shared identifier.
_run_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_run_id", default=None
)

# span_id of the operation call currently in progress, so a nested call can
# record it as its parent_span_id and the whole call tree can be
# reconstructed from op/* events (COM-549).
_span_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_span_id", default=None
)

# span_id of the caller of the operation call in progress (the actor run's
# span), so a silent operation can record it as its own event's parent (COM-1294).
_parent_span_id: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_parent_span_id", default=None
)

_ADDRESS_RE = re.compile(r"^([A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*)\.([a-z_][a-z0-9_]*)$")


# Marker declarations are available before tracing marks its own functions.
# Validate these declarations once all model lookup helpers have been defined.
_declaring_tracing = True
_pending_implementation_ids: list[tuple[str, ...]] = []

# Source file of the code whose marker ids are being checked (None = unknown).
_marking_source: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_marking_source", default=None
)


# COM-2613: armed state of every log point (operation address and outcome). Each address
# gets a dense base index once, at decoration; its outcome bytes follow in `_ARMED_OUTCOMES`
# order. An ok/empty/refused byte is non-zero when armed; the error byte counts the error
# records written (COM-2611) and stops at `_ERROR_RECORD_BUDGET`.
_ARMED_OUTCOMES = ("ok", "empty", "refused", "error")
_OK, _EMPTY, _REFUSED, _ERROR = range(len(_ARMED_OUTCOMES))
_ERROR_RECORD_BUDGET = 3
_ARMED_DEFAULT = bytes((1, 1, 1, 0))
_armed_state = bytearray()
# Address -> base index. Read at decoration and by refreshes, never on the call path.
_point_index: dict[str, int] = {}
# Marks read once at process start, by point name (`<address>:<outcome>`); applied to points
# decorated after the fill as well.
_armed_marks: dict[str, int] | None = None
# Point table and code index (COM-2629): dense index -> address, and address base // outcomes
# -> code fingerprint of the decorated function. Read by the background part only.
_point_table: list[str] = []
_code_index: list[str] = []

# COM-2631: the call path hands the background part point indexes only, appended to a
# preallocated array whose typecode follows the number of points, with the first-call
# duration (unsigned 4-byte microseconds) beside it. Both are shared through the buffer
# protocol; a full array drops the observation rather than grow on the call path.
_OBSERVATION_CAPACITY = 4096
_MAX_MICROS = 0xFFFFFFFF


def choose_index_typecode(points: int) -> str:
    """Typecode of the observation array for a point table of `points` points (COM-2631).

    ``H`` below 65 536 points, ``I`` from 65 536 up; there is no hard limit on the count.

    """
    return "H" if points < 0x10000 else "I"


def _observation_array(typecode: str, pending: Any = ()) -> array.array:
    itemsize = array.array(typecode).itemsize
    observations = array.array(typecode, bytes(_OBSERVATION_CAPACITY * itemsize))
    observations[: len(pending)] = array.array(typecode, pending)
    return observations


_observations = _observation_array(choose_index_typecode(0))
_observation_micros = array.array("I", bytes(_OBSERVATION_CAPACITY * 4))
_observation_origins = bytearray(_OBSERVATION_CAPACITY)
_observation_count = 0
_observation_lock = threading.Lock()
# Exceptions of error points, in the order their indexes were appended; at most
# _ERROR_RECORD_BUDGET per point, so the call path never queues more than that.
_pending_errors: collections.deque = collections.deque()


def _register_point(address: str, fingerprint: str = "") -> int:
    """Base index of `address` in the armed state, assigned once (COM-2613).

    A new decoration of the address is new code, so its bytes are armed again.
    """
    global _observations
    base = _point_index.get(address)
    if base is None:
        base = len(_armed_state)
        _point_index[address] = base
        _armed_state.extend(_ARMED_DEFAULT)
        _point_table.extend([address] * len(_ARMED_OUTCOMES))
        _code_index.append(fingerprint)
        # COM-2631: the point table outgrew the typecode; widen it, pending indexes kept.
        typecode = choose_index_typecode(len(_armed_state))
        if typecode != _observations.typecode:
            with _observation_lock:
                _observations = _observation_array(
                    typecode, _observations[:_observation_count]
                )
    else:
        _armed_state[base : base + len(_ARMED_OUTCOMES)] = _ARMED_DEFAULT
        if base // len(_ARMED_OUTCOMES) < len(_code_index):  # a test may swap the table
            _code_index[base // len(_ARMED_OUTCOMES)] = fingerprint
    if _armed_marks:
        _apply_marks(_armed_marks, (address,))
    return base


def _hand_over(
    index: int,
    micros: int = 0,
    error: tuple[BaseException, str] | None = None,
    *,
    origin: str,
) -> None:
    """Append the point `index` (and its first-call microseconds) for the background part.

    The integer-only call-path interface of COM-2613: the background part (COM-2629) can be
    replaced, e.g. by Rust reading the same buffers, without changing any call site. An
    error point (at most _ERROR_RECORD_BUDGET times) also leaves its exception and trace
    context for the background part to normalize (COM-2630).

    """
    global _observation_count
    with _observation_lock:
        count = _observation_count
        if count < _OBSERVATION_CAPACITY:
            _observations[count] = index
            _observation_micros[count] = micros if micros < _MAX_MICROS else _MAX_MICROS
            _observation_origins[count] = EVENT_ORIGINS.index(origin)
            _observation_count = count + 1
            if error is not None:
                _pending_errors.append(error)


def _apply_marks(marks: Mapping[str, int], addresses: Any = None) -> None:
    for address in _point_index if addresses is None else addresses:
        base = _point_index[address]
        for offset, outcome in enumerate(_ARMED_OUTCOMES):
            value = marks.get(f"{address}:{outcome}")
            if value is not None:
                cap = _ERROR_RECORD_BUDGET if offset == _ERROR else 255
                _armed_state[base + offset] = max(0, min(int(value), cap))


def fill_armed_state(marks: Mapping[str, int]) -> None:
    """Fill the armed state once at process start from the trace storage marks (COM-2613).

    `marks` maps a point name (`<address>:<outcome>`) to its byte; points not named keep
    the default (armed, no error record written). A second fill is refused: later changes
    go through `refresh_armed_state`.

    """
    global _armed_marks
    if _armed_marks is not None:
        raise RuntimeError(
            "fill_armed_state: the armed state is filled once per process"
        )
    _armed_marks = dict(marks)
    _apply_marks(_armed_marks)


def refresh_armed_state(marks: Mapping[str, int]) -> None:
    """Replace the bytes of the named points by index, off the call path (COM-2613).

    A changed code fingerprint arms a point again: pass ``1`` for its ok byte and ``0``
    for its error byte.

    """
    _apply_marks(marks)


_once_per_process_emitted: set[str] = set()
_once_per_process_lock = threading.Lock()


def _claim_once_per_process(address: str) -> bool:
    """Return True on the first call for `address` after the process project is bound."""
    if _process_project is None or address in _once_per_process_emitted:
        return False
    with _once_per_process_lock:
        if address in _once_per_process_emitted:
            return False
        _once_per_process_emitted.add(address)
        return True


def _wrap_operation(
    address: str,
    func: Callable,
    read_only: bool = False,
    storage_level: bool = False,
    silent: bool = False,
    once_per_process: bool = False,
) -> Callable:
    """Wrap `func` so each call runs inside `start_span(address)`."""
    code = getattr(func, "__code__", None)
    fingerprint = (
        hashlib.sha1(code.co_code + repr(code.co_consts).encode()).hexdigest()[:12]
        if code is not None
        else ""
    )
    base = _register_point(address, fingerprint)
    operation = address.partition(".")[2]
    ok_index, error_index = base + _OK, base + _ERROR
    if asyncio.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            if once_per_process and not _claim_once_per_process(address):
                return await func(*args, **kwargs)
            # A silent operation keeps its span: its own event needs the context (COM-1294).
            if silent:
                with start_span(
                    address,
                    read_only,
                    storage_level,
                    silent,
                    product_mark=True,
                    armed_index=base,
                ):
                    return await func(*args, **kwargs)
            if _armed_state[ok_index]:  # COM-2613.read_armed_state
                started = time.perf_counter_ns()  # COM-2631: the clock only when armed
                with start_span(
                    address,
                    read_only,
                    storage_level,
                    product_mark=True,
                    armed_index=base,
                ):
                    result = await func(*args, **kwargs)
                _hand_over(
                    ok_index,
                    (time.perf_counter_ns() - started) // 1000,
                    origin=stamp_event_origin(operation, {}),
                )
                return result
            try:
                return await func(*args, **kwargs)
            except Exception:
                if _armed_state[error_index] >= _ERROR_RECORD_BUDGET:
                    raise
                with start_span(address, product_mark=True, armed_index=base):
                    raise

        async_wrapper.__armed_index__ = base  # type: ignore[attr-defined]
        return async_wrapper

    @functools.wraps(func)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        if once_per_process and not _claim_once_per_process(address):
            return func(*args, **kwargs)
        if silent:
            with start_span(
                address,
                read_only,
                storage_level,
                silent,
                product_mark=True,
                armed_index=base,
            ):
                return func(*args, **kwargs)
        if _armed_state[ok_index]:  # COM-2613.read_armed_state
            started = time.perf_counter_ns()  # COM-2631: the clock only when armed
            with start_span(
                address, read_only, storage_level, product_mark=True, armed_index=base
            ):
                result = func(*args, **kwargs)
            _hand_over(
                ok_index,
                (time.perf_counter_ns() - started) // 1000,
                origin=stamp_event_origin(operation, {}),
            )
            return result
        try:
            return func(*args, **kwargs)
        except Exception:
            if _armed_state[error_index] >= _ERROR_RECORD_BUDGET:
                raise
            with start_span(address, product_mark=True, armed_index=base):
                raise

    sync_wrapper.__armed_index__ = base  # type: ignore[attr-defined]
    return sync_wrapper


# ------------------------------------------------------------------
# Static: @implements decorator
# ------------------------------------------------------------------


# COM-2554.migrate_markers has replaced the source markers before enabling COM-2564.
_SOURCE_MARKERS_STRICT = True


def _derived_elements(source_id: str) -> list[str]:
    """Read only held storage; never import storage, journal or plugins."""
    if _declaring_tracing:
        return []
    try:
        # Operator change 2026-11-20: only a storage that is ALREADY held is asked. This runs
        # while modules are being imported (the marker check of a decorator); building the
        # storage here loaded the methodology, the journal and the plugins in the middle of an
        # import, and the plugin then failed on a circular import (no stand could start).
        filesystem = sys.modules.get("src.storage.filesystem")
        if filesystem is None:
            return []
        storage = filesystem._shared_storage_cache.get(
            str(Path(_product_root()).resolve())
        )
        if storage is None:
            return []
        return sorted(
            e.id
            for e in storage.list_all()
            if not e.id.startswith("SRC-")
            and source_id in (getattr(e, "derived_from", None) or [])
        )
    except Exception:
        return []


def reject_source_marker(
    ids: tuple[str, ...], marker: str = "implements"
) -> tuple[str, ...]:
    """Drop source ids (SRC-*) from marker `ids` and return the rest (COM-2564).

    A source is not persistent: it is replaced by the elements derived from it, so it is never
    a marker target. Strict mode (once COM-2554 has migrated the markers) raises ValueError
    naming the file, the source id and the derived elements; lenient mode warns with the same
    text. The returned ids are what the code index may record as targets.

    """
    kept = tuple(i for i in ids if not i.startswith("SRC-"))
    for one in ids:
        if one in kept:
            continue
        derived = ", ".join(_derived_elements(one.partition(".")[0])) or "none found"
        message = (
            f"@{marker}('{one}') in {_marking_source.get() or '<unknown file>'}: "
            f"a source is not a marker target; name the elements derived from it ({derived})"
        )
        if _SOURCE_MARKERS_STRICT and _implements_mode() == "strict":
            raise ValueError(message)
        report_marker_warnings(message)
    return kept


_marker_warnings: list[str] = []


def report_marker_warnings(message: str | None = None) -> int:
    """Report the marker warnings of the product's own code once per process (COM-2600).

    With `message`, the warning is collected. The first one registers the single report, emitted
    at process exit as one line with the count of markers and the first message as an example,
    not one warning per marker. Without `message`, the collected warnings are reported now and
    cleared. Returns the number of markers reported (0 when nothing is collected).
    """
    if message is not None:
        if not _marker_warnings:
            atexit.register(report_marker_warnings)
        _marker_warnings.append(message)
        return 0
    count = len(_marker_warnings)
    if count:
        first = _marker_warnings[0]
        _marker_warnings.clear()
        warnings.warn(f"{count} source marker warning(s); first: {first}", stacklevel=2)
    return count


def _check_ids(ids: tuple[str, ...]) -> None:
    """Check every id against the product's own model (strict raises, soft warns)."""
    if _declaring_tracing:
        _pending_implementation_ids.append(ids)
        return
    for one in ids:
        if one.startswith("SRC-"):
            continue  # rejected by reject_source_marker (COM-2564)
        if _ADDRESS_RE.match(one):
            _check_operation_address(one)
        else:
            _check_element_id(one.partition(".")[0])


def implements(
    *ids: str,
    note: str | None = None,
    read_only: bool = False,
    storage_level: bool = False,
    silent: bool = False,
    once_per_process: bool = False,
) -> Callable[[T], T]:
    """The only marker that code implements elements (COM-546).

    Decorates a function or class with one or more plain element ids or
    operation addresses (`<element>.<operation>`); `note` carries a trailing
    remark. A plain element id returns the original function with no call
    wrapper. Each operation address is registered in
    the process-wide operation registry and records op/finished|op/failed on
    every call (COM-549); a plain id adds no per-call event (COM-838). The ids
    are checked against the product's own model at import time (strict raises,
    soft warns, per ``SPEC_EDITOR_IMPLEMENTS_MODE``). `read_only`,
    `storage_level` (event only when a trace level asks, COM-1060) and `silent`
    are declared here; a name prefix never makes an operation read-only.

    """
    if not ids:
        raise TypeError("implements() needs at least one element id")

    def decorator(target: T) -> T:
        if inspect.isfunction(target):
            unwrapped = inspect.unwrap(target)
            source: str | None = (
                unwrapped.__code__.co_filename
                if inspect.isfunction(unwrapped)
                else target.__code__.co_filename
            )
        else:
            source = getattr(sys.modules.get(target.__module__), "__file__", None)
        token = _marking_source.set(source)
        try:
            kept = reject_source_marker(ids)
            _check_ids(ids)
        finally:
            _marking_source.reset(token)
        primary = next(
            (i for i in kept if _ADDRESS_RE.match(i)), next(iter(kept), None)
        )
        target.__implements__ = primary  # type: ignore[attr-defined]
        target.__implements_ids__ = kept  # type: ignore[attr-defined]
        target.__implements_note__ = note  # type: ignore[attr-defined]
        if not inspect.isfunction(target):
            return target
        addresses = [i for i in kept if _ADDRESS_RE.match(i)]
        wrapped: Callable = target
        # The event writer cannot trace itself through its own span machinery.
        if not (silent and target.__module__ == __name__):
            for address in addresses:
                wrapped = _wrap_operation(
                    address, wrapped, read_only, storage_level, silent, once_per_process
                )
        wrapped.__implements__ = primary  # type: ignore[attr-defined]
        wrapped.__implements_ids__ = kept  # type: ignore[attr-defined]
        wrapped.__implements_note__ = note  # type: ignore[attr-defined]
        wrapped.__emits_op_events__ = bool(addresses) and not silent  # type: ignore[attr-defined]
        for address in addresses:
            _operation_registry[address] = wrapped
        return wrapped  # type: ignore[return-value]

    return decorator


def implements_module(*ids: str, note: str | None = None) -> None:
    """Declare, once at the top of a module, the elements it implements (COM-546).

    Checked against the product's own model at import time like `implements`;
    the ids are recorded in the calling module's ``__implements_module__``.

    """
    frame = inspect.currentframe()
    caller = frame.f_back if frame else None
    token = _marking_source.set(
        caller.f_code.co_filename if caller is not None else None
    )
    try:
        kept = reject_source_marker(ids, "implements_module")
        _check_ids(ids)
    finally:
        _marking_source.reset(token)
    if caller is not None:
        caller.f_globals["__implements_module__"] = {"ids": kept, "note": note}


def verifies(*ids: str, note: str | None = None) -> Callable[[T], T]:
    """Declare what a test checks; changes nothing about the test."""
    if not ids:
        raise TypeError("verifies() needs at least one element id")

    def decorator(target: T) -> T:
        code = getattr(target, "__code__", None)
        source = (
            code.co_filename
            if code
            else getattr(sys.modules.get(target.__module__), "__file__", None)
        )
        token = _marking_source.set(source)
        try:
            kept = reject_source_marker(ids, "verifies")
        finally:
            _marking_source.reset(token)
        target.__verifies__ = kept  # type: ignore[attr-defined]
        target.__verifies_note__ = note  # type: ignore[attr-defined]
        return target

    return decorator


implements_module(
    "COM-525",
    "COM-526",
    "COM-2554",
    "COM-2564",
    "COM-2564.reject_source_marker",
    "COM-2600",
    "COM-546",
    "COM-546.implements",
    "COM-547",
    "COM-549",
    "COM-838",
    "COM-2423.stamp_event_origin",
    "COM-2631.choose_index_typecode",
    "COM-2613.read_armed_state",
    note="bootstrap the decorator before migrating tracing itself.; keep the caller's origin beside each index.",
)


@implements("COM-2613", "COM-2613.read_armed_state", silent=True)
def read_armed_state(index: int) -> int:
    """The armed byte of a point and outcome at its dense `index` (COM-2613).

    The `implements` wrapper keeps the index from decoration and reads this byte (inlined
    as ``_armed_state[index]``) before it builds any record, so a disarmed point builds no
    string, dictionary or record.
    """
    return _armed_state[index]


@implements("COM-2627", "COM-2627.observe_first_state", silent=True)
def observe_first_state(index: int, origin: str) -> bool:
    """True when the point and outcome at `index` writes its observation (COM-2627).

    The emit hook reads the armed byte synchronously. An armed point writes, whatever the
    element status (COM-2596); a live observation disarms the byte at once in this process,
    so the point writes once per code fingerprint until a refresh or a new decoration arms
    it again. An observation of another origin is written with that origin and leaves the
    live point armed. A disarmed point writes nothing.
    """
    if not _armed_state[index]:
        return False
    if origin == "live":
        _armed_state[index] = 0
    return True


def operation_registry() -> dict[str, Callable]:
    """Return a snapshot of the process-wide operation registry (COM-546)."""
    return dict(_operation_registry)


def _type_repr(annotation: Any) -> str | None:
    """Render a type annotation as a human-readable string, or None if absent."""
    if annotation is inspect.Signature.empty:
        return None
    if isinstance(annotation, str):
        return annotation
    return getattr(annotation, "__name__", None) or str(annotation)


def _declared_errors(func: Callable) -> list[str]:
    """Exception type names declared for `func`, from its docstring's ``Raises:``.

    Falls back to the exception types named in top-level ``raise`` statements
    when the docstring has no ``Raises:`` section, so undocumented functions
    still yield the errors visible in their own source.
    """
    doc = inspect.getdoc(func) or ""
    lines = doc.splitlines()
    errors: list[str] = []
    in_raises = False
    for line in lines:
        stripped = line.strip()
        if re.match(r"^raises\s*:?$", stripped, re.IGNORECASE):
            in_raises = True
            continue
        if in_raises:
            if not stripped or re.match(r"^[A-Za-z ]+:$", stripped):
                break
            match = re.match(r"^([\w.]+)\s*[:\-]", stripped)
            if match:
                errors.append(match.group(1))
    if errors:
        return errors
    try:
        source = inspect.getsource(func)
        tree = ast.parse(textwrap.dedent(source))
    except (OSError, TypeError, SyntaxError):
        return []
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and node.exc is not None:
            exc_node = node.exc
            if isinstance(exc_node, ast.Call):
                exc_node = exc_node.func
            if isinstance(exc_node, ast.Name) and exc_node.id not in errors:
                errors.append(exc_node.id)
            elif isinstance(exc_node, ast.Attribute) and exc_node.attr not in errors:
                errors.append(exc_node.attr)
    return errors


@implements("COM-574", silent=True)
def extract_signature(address: str) -> dict[str, Any]:
    """Actual signature of the function registered under `address` (COM-574).

    Reads the real code signature — parameter names/types, return type and
    declared errors — of the function registered in the operation registry
    (COM-546) under `<element>.<operation>`, along with its file path and
    symbol name. Returns an empty signature (not an error) when `address`
    has no registered implementation.


    """
    func = _operation_registry.get(address)
    if func is None:
        return {
            "address": address,
            "file_path": None,
            "symbol": None,
            "parameters": [],
            "return_type": None,
            "errors": [],
        }
    target = inspect.unwrap(func)
    signature = inspect.signature(target)
    parameters = [
        {"name": name, "type": _type_repr(param.annotation)}
        for name, param in signature.parameters.items()
        if name not in ("self", "cls")
    ]
    try:
        file_path = inspect.getsourcefile(target)
    except TypeError:
        file_path = None
    return {
        "address": address,
        "file_path": file_path,
        "symbol": getattr(target, "__qualname__", getattr(target, "__name__", None)),
        "parameters": parameters,
        "return_type": _type_repr(signature.return_annotation),
        "errors": _declared_errors(target),
    }


@implements("COM-575", silent=True)
def contract_check(
    contract: dict[str, Any],
    signature: dict[str, Any],
    events: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Compare an operation's declared contract against two observations (COM-575).

    `contract` is one item of an element's `operations` attribute (COM-537):
    `inputs`/`outputs` are lists of `{"name": ...}`, `errors` a list of names.
    `signature` is the actual implementation signature from
    :func:`extract_signature` (COM-574): `parameters` a list of
    `{"name": ...}`, `errors` a list of names observed in code. `events` are
    operation events from the observation store (COM-555), each an optional
    `outcome` (``"error"`` with the exception name in `error`).

    Returns a list of discrepancies, each `{"kind", "field"}` with `kind` one
    of ``"unknown_field"`` (a signature parameter the contract never
    declared), ``"missing_output"`` (the contract declares an output but the
    signature returns nothing) or ``"undeclared_error"`` (an error observed
    in the signature or the events that the contract never declared). An
    empty list means the contract, the signature and the events agree.


    """
    events = events or []
    discrepancies: list[dict[str, Any]] = []

    declared_inputs = {
        item.get("name")
        for item in contract.get("inputs", [])
        if isinstance(item, dict)
    }
    for param in signature.get("parameters", []):
        if param.get("name") not in declared_inputs:
            discrepancies.append({"kind": "unknown_field", "field": param.get("name")})

    declared_outputs = [
        item.get("name")
        for item in contract.get("outputs", [])
        if isinstance(item, dict)
    ]
    if declared_outputs and not signature.get("return_type"):
        discrepancies.extend(
            {"kind": "missing_output", "field": name} for name in declared_outputs
        )

    declared_errors = set(contract.get("errors") or [])
    observed_errors = set(signature.get("errors") or [])
    for event in events:
        payload = event.get("payload")
        error_name = event.get("error") or (
            payload.get("error") if isinstance(payload, dict) else None
        )
        if not error_name:
            outcome = event.get("outcome") or ""
            if outcome.startswith("error:"):
                error_name = outcome.split(":", 1)[1]
        if error_name:
            observed_errors.add(error_name)
    discrepancies.extend(
        {"kind": "undeclared_error", "field": err}
        for err in sorted(observed_errors - declared_errors)
    )

    return discrepancies


def _implements_mode() -> str:
    """Strict (CI) vs soft (dev) address-checking mode, per COM-546.

    Controlled by ``SPEC_EDITOR_IMPLEMENTS_MODE`` (``strict``/``soft``).
    Defaults to strict when ``CI`` is set, soft otherwise.
    """
    mode = os.environ.get("SPEC_EDITOR_IMPLEMENTS_MODE")
    if mode:
        return mode.strip().lower()
    return "strict" if os.environ.get("CI") else "soft"


def _find_aspects_root(start: Path) -> Path | None:
    """Walk upward from ``start`` looking for a populated ``aspects/`` dir."""
    for candidate in [start, *start.parents]:
        aspects_dir = candidate / "aspects"
        if aspects_dir.is_dir() and any(aspects_dir.iterdir()):
            return aspects_dir
    return None


@implements("COM-1446", "COM-546", "COM-2565", silent=True)
def _model_has_operation(element_id: str, op_name: str) -> bool | None:
    """Whether `op_name` is an operation of `element_id` (COM-2565: the element is in the product's model).

    An @implements address is a mark of the product's own code, so it is
    checked in the product's model, never the folder the process runs in
    (COM-1446). Returns None (unknown/skip) when that model cannot be located.


    """
    aspects_root = _aspects_root_for_project(_product_root())
    if aspects_root is None:
        return None
    path = _find_element_path(aspects_root, element_id)
    if path is None:
        return False
    if op_name in _stat_cache(path, _read_only_declarations):
        return True
    # COM-2565: the operation list is built from the decorators in the product's code plus
    # the model, so a decorated name there is itself an entry of it. Code outside the
    # product's tree must name an operation the model declares (COM-546).
    source = _marking_source.get()
    return source is None or _in_product_tree(source, _product_root())


@functools.lru_cache(maxsize=1024)
def _in_product_tree(source: str, product_root: Path) -> bool:
    """Whether the file `source` lies under `product_root`."""
    return Path(source).resolve().is_relative_to(product_root.resolve())


_reading_trace_levels = threading.local()


@implements(
    "COM-1540",
    "COM-1540.read_trace_levels_from_index",
    "COM-1842",
    note="never walks the tree: emitting an event reads the held index.",
    silent=True,
)
def read_trace_levels_from_index(aspects_root: Path, element_id: str) -> dict | None:
    """`element_id`'s parent and trace from the shared storage index, or None
    when it isn't in the model (no frontmatter parsing of its own).




    """
    if getattr(_reading_trace_levels, "active", False):
        return None
    from src.storage.filesystem import shared_storage_if_ready
    from src.storage.remote import RemoteStorageError

    _reading_trace_levels.active = True
    try:
        storage = shared_storage_if_ready(aspects_root.parent, refresh=False)
        if storage is None:
            return None
        try:
            location = storage.element_location(element_id)
        except (KeyError, OSError, RemoteStorageError):
            return None
        if not location:
            return None
        return _stat_cache(Path(location), _read_trace_levels)
    finally:
        _reading_trace_levels.active = False


@implements("WID-080", silent=True)
def _read_trace_levels(path: Path) -> dict | None:
    """One element file's parent and own trace, parsed once per file change.

    The ancestor chain is re-resolved every poll period; re-parsing its YAML
    then held the GIL ~60 ms inside whichever call emitted the event (the
    first card load's own ``mcp/tool_called`` paid 140-200 ms under load).


    """
    from src.storage.filesystem import _fast_parse_file
    from src.storage.parser import ParseSchema

    # `trace` is a common attribute (COM-537): classify it as one whatever the methodology.
    schema = ParseSchema(frozenset(), {}, frozenset({"trace"}))
    parsed = _fast_parse_file(path, schema=schema)
    if parsed is None:
        return None
    summary = parsed[4]
    meta: dict = {"parent": summary.parent}
    if "trace" in (summary.attributes or {}):
        meta["trace"] = summary.attributes["trace"]
    return meta


@implements("COM-548", "COM-548.resolve_trace_level", silent=True)
def resolve_trace_level(element_id: str) -> Any | None:
    """Trace detail level for `element_id`, inherited down the model tree.

    An element's own ``trace`` attribute wins; an element with none takes
    the value of its nearest ancestor that declares one. Returns None when
    neither the element nor any ancestor declares ``trace``, or when the
    model cannot be located (COM-548).



    """
    aspects_root = _find_aspects_root(Path.cwd())
    if aspects_root is None:
        return None
    seen: set[str] = set()
    current: str | None = element_id
    while current and current not in seen:
        seen.add(current)
        metadata = read_trace_levels_from_index(aspects_root, current)
        if metadata is None:
            return None
        if "trace" in metadata:
            return metadata["trace"]
        current = metadata.get("parent")
    return None


# Effective trace level cache: (project_path, element_id, host) ->
# (last_polled_monotonic, host_config dict). Re-polled at most once every
# _TRACE_CONFIG_POLL_INTERVAL_S seconds, so a set_trace call takes effect
# in an already-running process without a restart (COM-570).
_host_trace_cache: dict[tuple[str, str, str], tuple[float, dict]] = {}
_TRACE_CONFIG_POLL_INTERVAL_S = 3.0
# Poll keys currently in a run of failures: one warning per outage (COM-570).
_failing_polls: set[tuple[str, str, str]] = set()


@implements("COM-570", "COM-570.get_trace", silent=True)
def get_trace(
    element_id: str,
    host: str | None = "default",
    project_path: str | Path | None = None,
) -> Any | None:
    """Effective trace level for `element_id` on `host`.

    The host's current configuration (`src/storage/trace_config`, COM-569)
    wins when set; otherwise falls back to the model-declared default
    (`resolve_trace_level`, COM-548/COM-537). The host configuration is re-read at
    most once every `_TRACE_CONFIG_POLL_INTERVAL_S` seconds rather than on
    every call, so a running process picks up a `set_trace` change within a
    few seconds without needing to restart.



    """
    root = Path(project_path) if project_path is not None else Path.cwd()
    host = host or "default"
    for candidate in _element_and_ancestors(element_id):
        config = poll_trace_config(root, candidate, host)
        if config.get("level") is not None:
            return config["level"]
    return _model_trace_level(element_id)


def _element_and_ancestors(element_id: str) -> list[str]:
    """`element_id` followed by its model ancestors, nearest first (COM-758).

    The chain is cached per poll period, so a traced call reads no element
    file from disk every time.
    """
    if getattr(_reading_trace_levels, "active", False):
        return [element_id]
    key = (str(Path.cwd()), element_id)
    now = time.monotonic()
    cached = _ancestor_chain_cache.get(key)
    if cached is not None and now - cached[0] < _TRACE_CONFIG_POLL_INTERVAL_S:
        return list(cached[1])
    chain = [element_id]
    aspects_root = _find_aspects_root(Path.cwd())
    if aspects_root is not None:
        metadata = read_trace_levels_from_index(aspects_root, element_id)
        while metadata and metadata.get("parent") and metadata["parent"] not in chain:
            chain.append(metadata["parent"])
            metadata = read_trace_levels_from_index(aspects_root, chain[-1])
    _ancestor_chain_cache[key] = (now, chain)
    return list(chain)


_ancestor_chain_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}


@implements("WID-080", silent=True)
def warm_trace_levels(*element_ids: str) -> None:
    """Hold the model index `_element_and_ancestors` reads before the first span.

    A read-only span resolves its element's ancestors in the model of the
    folder the process runs in; unwarmed, the first such span builds that
    whole index inside the call it traces (a stand started from a checkout
    with its own 5 000-element model paid ~0.5-1 s on the first card load).
    `element_ids` (events every call emits) also get their chain's files
    parsed here, not inside the first call.


    """
    from src.storage.filesystem import shared_storage_if_ready

    aspects_root = _find_aspects_root(Path.cwd())
    if aspects_root is not None:
        shared_storage_if_ready(aspects_root.parent, refresh=False)
    for element_id in element_ids:
        _element_and_ancestors(element_id)
        _model_trace_level(element_id)


# Model-declared trace level cache: (cwd, element_id) -> (last_read_monotonic,
# level). Re-read on the same period as the host configuration, so a traced
# call does not load element files from disk every time (COM-758).
_model_trace_cache: dict[tuple[str, str], tuple[float, Any]] = {}


def _model_trace_level(element_id: str) -> Any | None:
    """`resolve_trace_level`, read at most once per poll period (COM-758)."""
    key = (str(Path.cwd()), element_id)
    now = time.monotonic()
    cached = _model_trace_cache.get(key)
    if cached is None or now - cached[0] >= _TRACE_CONFIG_POLL_INTERVAL_S:
        cached = (now, resolve_trace_level(element_id))
        _model_trace_cache[key] = cached
    return cached[1]


def _snapshot_entry_live(config: dict) -> bool:
    expires_ms = config.get("ttl_expires_ms")
    return expires_ms is None or expires_ms > time.time() * 1000


@implements("COM-570.poll_trace_config", "COM-900", silent=True)
def poll_trace_config(root: Path, element_id: str, host: str) -> dict:
    """Host trace-config snapshot for `element_id`, re-polled on a timer.

    The storage is re-read at most once per `_TRACE_CONFIG_POLL_INTERVAL_S`;
    an entry whose ``ttl`` has expired stops applying immediately, without
    waiting for the next poll. If a poll fails, the previous snapshot (minus
    expired entries) is kept, a warning is emitted and the poll is retried
    next period; the caller is never interrupted.



    """
    from src.storage.trace_config import get_trace as _get_host_trace_config

    key = (str(root), element_id, host)
    now = time.monotonic()
    cached = _host_trace_cache.get(key)
    if cached is None or now - cached[0] >= _TRACE_CONFIG_POLL_INTERVAL_S:
        try:
            config = _get_host_trace_config(root, element=element_id, host=host)
        except Exception as exc:
            if key not in _failing_polls:
                _failing_polls.add(key)
                warnings.warn(
                    f"poll_trace_config: poll failed for '{element_id}' on '{host}', "
                    f"keeping previous snapshot: {exc}",
                    stacklevel=2,
                )
            config = cached[1] if cached is not None else {"level": None}
        else:
            if key in _failing_polls:
                _failing_polls.discard(key)
                _logging.getLogger(__name__).info(
                    "poll_trace_config: polling recovered for '%s' on '%s'",
                    element_id,
                    host,
                )
        _host_trace_cache[key] = (now, config)
    else:
        config = cached[1]

    if not _snapshot_entry_live(config):
        return {"element": element_id, "host": host, "level": None, "flag": None}
    return config


def _check_operation_address(address: str) -> None:
    """Validate `<element>.<operation>` against the model (COM-546)."""
    match = _ADDRESS_RE.match(address)
    if not match:
        return
    element_id, op_name = match.group(1), match.group(2)
    resolved = _model_has_operation(element_id, op_name)
    if resolved is None or resolved:
        return
    message = (
        f"@implements('{address}'): no operation '{op_name}' on element "
        f"'{element_id}' in the model"
    )
    # Operator change 2026-11-18 (SRC-1729, owner: the decorator is the one place an operation
    # is named): an element that exists but does not list this operation only warns; a missing
    # element still fails in strict mode. The model's operation lists follow the code.
    if (
        _implements_mode() == "strict"
        and _model_has_element(element_id, product_mark=True) is False
    ):
        raise ValueError(message)
    warnings.warn(message, stacklevel=3)


def _check_element_id(element_id: str) -> None:
    """Validate a plain element id against the model at import (COM-546)."""
    if _model_has_element(element_id, product_mark=True) is not False:
        return
    message = f"@implements('{element_id}'): element not in the model"
    if _implements_mode() == "strict":
        raise ValueError(message)
    warnings.warn(message, stacklevel=3)


@implements("COM-546.get_implementation", silent=True)
def get_implementation(address: str) -> Callable | None:
    """Function registered under `<element>.<operation>`, or None (COM-546)."""
    return _operation_registry.get(address)


_TRACE_LEVELS = ("error", "warn", "info", "debug", "trace")
_DEFAULT_TRACE_LEVEL = "warn"


def _normalise_level(level: Any) -> Any:
    """Stored spelling of `level`: ``warning`` is recorded as ``warn`` (COM-547)."""
    return "warn" if str(level or "").strip().lower() == "warning" else level


def _recording_host(project: Path, fields: Mapping[str, Any]) -> str:
    """HOST-* id an event is recorded for: `fields["host"]`, else the process's host.

    The process host is ``SPEC_EDITOR_HOST``, else the project's single stand
    (`default_host`), so the level filter and the stored host agree (COM-758).
    """
    explicit = fields.get("host") or os.environ.get("SPEC_EDITOR_HOST")
    if explicit:
        return str(explicit)
    key = str(project)
    host = _op_stand_hosts.get(key)
    if host is None:
        from src.journal.store import DEFAULT_HOST, default_host

        host = default_host(project)
        # Several stands and no SPEC_EDITOR_HOST (server, execution loop): the local stand.
        if host == DEFAULT_HOST:
            from src.config.host_lookup import shared_tree_host_id

            host = shared_tree_host_id(project) or host
        _op_stand_hosts[key] = host
    return host


# COM-2589: per-process caches of what emit_op_event resolves from the filesystem,
# each filled once per project / element.
_op_stand_hosts: dict[str, str] = {}
_op_in_model: set[tuple[str, str, str, bool]] = set()
# (project, element_id, host) -> (element and its ancestors, effective level,
# epoch ms at which a ttl level ends, None without one)
_op_trace_levels: dict[tuple[str, str, str], tuple[list[str], Any, int | None]] = {}


@implements("COM-2589", "COM-2589.resolve_op_event_context", silent=True)
def resolve_op_event_context(
    element_id: str,
    project: Path,
    host: str,
    *,
    model_project: Path | None = None,
    product_mark: bool = False,
    element_in_model: bool = False,
    trace_level: Any = None,
) -> tuple[bool | None, Any]:
    """Whether `element_id` is in the model and its effective trace level on `host`.

    Both are resolved from the filesystem once per element and held in the
    process: later emits make no stat, realpath or cwd lookup. Only a found
    element is remembered. `trace_level` given by the caller is used as is.
    `invalidate_op_event_trace` drops the level of the elements a set_trace covers.
    A level set with a ttl is resolved again once the ttl has ended (COM-570).
    """
    in_model: bool | None = True
    if not element_in_model:
        mark = (str(project), str(model_project), element_id, product_mark)
        if mark in _op_in_model:
            in_model = True
        else:
            in_model = _model_has_element(
                element_id, model_project, product_mark=product_mark
            )
            if in_model:
                _op_in_model.add(mark)
    if trace_level is not None:
        return in_model, trace_level
    key = (str(project), element_id, host)
    cached = _op_trace_levels.get(key)
    if cached is None or (cached[2] is not None and cached[2] <= time.time() * 1000):
        chain = _element_and_ancestors(element_id)
        level = get_trace(element_id, host)
        cached = (chain, level, _trace_level_expiry_ms(chain, host or "default"))
        _op_trace_levels[key] = cached
    return in_model, cached[1]


@implements("COM-570", silent=True)
def _trace_level_expiry_ms(chain: list[str], host: str) -> int | None:
    """Epoch ms at which the host level `get_trace` picks from `chain` ends."""
    for candidate in chain:
        config = poll_trace_config(Path.cwd(), candidate, host)
        if config.get("level") is not None:
            return config.get("ttl_expires_ms")
    return None


@implements("COM-2589", "COM-2589.resolve_op_event_context", silent=True)
def invalidate_op_event_trace(element_id: str) -> None:
    """Drop the cached trace level of `element_id` and of the elements below it.

    Called by set_trace; the entries of elements it does not cover are kept.
    """
    for key, (chain, _level, _expires) in list(_op_trace_levels.items()):
        if element_id in chain:
            _op_trace_levels.pop(key, None)


def _level_index(level: Any) -> int:
    """Severity rank of `level` (0 = most severe); unknown values rank as warn."""
    name = str(level or "").strip().lower()
    if name == "warning":
        name = "warn"
    if name not in _TRACE_LEVELS:
        name = _DEFAULT_TRACE_LEVEL
    return _TRACE_LEVELS.index(name)


# (element_id, operation | None, product_mark) of the current span or marked
# function. Preserve the id's source for both direct and generated events.
_current_element: contextvars.ContextVar[tuple[str, str | None, bool] | None] = (
    contextvars.ContextVar("_current_element", default=None)
)


@implements("COM-838", silent=True)
def _log_begin_end_enabled() -> bool:
    """Logger option: begin/end events of marked code, off by default (COM-838).

    Controlled by ``SPEC_EDITOR_LOG_BEGIN_END`` (``1``/``true``/``on``/``yes``).
    Does not affect direct `emit_op_event` calls.


    """
    value = os.environ.get("SPEC_EDITOR_LOG_BEGIN_END", "")
    return value.strip().lower() in ("1", "true", "on", "yes")


_FileFingerprint = tuple[int, int, int, int, int] | None
_stat_cache_entries: dict[tuple[Path, Callable], tuple[_FileFingerprint, Any]] = {}
_element_cache_lock = threading.RLock()


def _stat_cache(path: Path, parse: Callable[[Path], T]) -> T:  # noqa: UP047
    """`parse(path)`, re-computed only when the file's stat fingerprint changes.

    The module's only cache mechanism (COM-1446). ctime and identity also
    detect same-size atomic replacements whose mtime the writer preserved. A
    missing file has fingerprint None and is parsed too (parse handles it).
    One file may be cached by several parsers (an element file holds both its
    operation declarations and its trace levels), so each keeps its own entry.
    """
    key = (path, parse)
    try:
        st = path.stat()
        fingerprint: _FileFingerprint = (
            st.st_mtime_ns,
            st.st_ctime_ns,
            st.st_size,
            st.st_dev,
            st.st_ino,
        )
    except OSError:
        fingerprint = None
    # Parsed under the lock so concurrent readers of one change parse it once.
    with _element_cache_lock:
        cached = _stat_cache_entries.get(key)
        if cached is not None and cached[0] == fingerprint:
            return cached[1]
        value = parse(path)
        _stat_cache_entries[key] = (fingerprint, value)
        return value


def _parse_project_key(path: Path) -> str | None:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    key = data.get("key") if isinstance(data, dict) else None
    return str(key) if key else None


@implements("COM-1446", silent=True)
def _project_key(root: Path) -> str | None:
    """The `key` of `<root>/project.yaml` (COM-1241), or None when absent."""
    return _stat_cache(root / "project.yaml", _parse_project_key)


_aspects_roots: dict[str, Path | None] = {}
_found_elements: dict[tuple[Path, str], Path] = {}
_missing_elements: dict[tuple[Path, str], float] = {}
_MISSING_ELEMENT_TTL_S = 60.0
# The product's own tree: its model holds the ids of the product's marks.
_PRODUCT_ROOT: Path | None = None


@functools.lru_cache(maxsize=4)
@implements(
    "COM-2029",
    "COM-2085",
    "COM-2168",
    "COM-642",
    "REQ-218",
    silent=True,
    note="resolve the immutable module location once per source.",
)
def _source_root(module_file: str) -> Path:
    """"""
    return Path(module_file).resolve().parent.parent


def _product_root() -> Path:
    return _PRODUCT_ROOT or _source_root(__file__)


def _aspects_root_for_project(project: Path | None = None) -> Path | None:
    """The `aspects/` of `project` (default: the bound process project),
    resolved once per project.

    Never the folder the process was started in (COM-1446).
    """
    project = project or _process_project
    if project is None:
        return None
    memo_key = str(project)
    root = _aspects_roots.get(memo_key)
    if root is not None and root.is_dir():
        return root
    aspects = project / "aspects"
    root = aspects if aspects.is_dir() and any(aspects.iterdir()) else None
    _aspects_roots[memo_key] = root
    return root


def _find_element_path(aspects_root: Path, element_id: str) -> Path | None:
    """The file of `element_id` under `aspects_root`, at any depth, or None.

    One lookup for existence and declarations: a found path is remembered
    (and re-searched if the file is gone), an unknown id is not searched again
    for 60 s.
    """
    key = (aspects_root, element_id)
    with _element_cache_lock:
        path = _found_elements.get(key)
        if path is not None:
            if path.exists():
                return path
            del _found_elements[key]
        expiry = _missing_elements.get(key)
        if expiry is not None and expiry > time.monotonic():
            return None
    # Components nest under their module directory (aspects/modules/MOD-001/COM-*.md).
    path = next(aspects_root.glob(f"**/{element_id}.md"), None)
    with _element_cache_lock:
        if path is not None:
            _found_elements[key] = path
            _missing_elements.pop(key, None)
        else:
            # The glob walks the whole model, and an unknown id is emitted
            # many times in a row.
            if len(_missing_elements) > 4096:
                _missing_elements.clear()
            _missing_elements[key] = time.monotonic() + _MISSING_ELEMENT_TTL_S
    return path


@implements(
    "COM-546",
    "COM-1446",
    "REQ-420",
    note="a runner checkout carries no product model.",
    silent=True,
)
def _model_has_element(
    element_id: str,
    project: Path | None = None,
    *,
    product_mark: bool = False,
) -> bool | None:
    """Whether `element_id` exists in the model; None when no model is found.

    The source of the id decides the model: an id taken from an @implements
    mark of the product's own code (`product_mark`) is checked against the
    product's model, whatever project the event is written to, even one
    carrying the product's key. An id the caller names is checked in the
    model of `project`: the event's project_path, else the bound process
    project. None when the selected project has no model, and None for an id
    not in the event project's model when the product's model cannot be
    located (a checkout without `aspects/`): it may be a product id.




    """
    product_root = _aspects_root_for_project(_product_root())
    roots = [product_root]
    if not product_mark:
        # A caller-named id is also accepted when the product's model holds it.
        roots.insert(0, _aspects_root_for_project(project))
    searched = [root for root in roots if root is not None]
    if not searched:
        return None
    if any(_find_element_path(root, element_id) is not None for root in searched):
        return True
    return False if product_root is not None else None


# Project root bound once at process start (COM-1371); the single source of
# the project for op events and journal writes. A plain global, not a
# ContextVar: the writer thread must see what the main thread bound.
_process_project: Path | None = None

PROCESS_PROJECT_ENV = "SPEC_EDITOR_PROJECT"


@implements("COM-1371", "MOD-001.bind_process_project", silent=True)
def bind_process_project(
    project: str | Path | None = None, env: Mapping[str, str] | None = None
) -> Path:
    """Bind the process project at start, from `project` or the explicit `env`.

    Only the mapping passed in is read, never ``os.environ`` and never the
    current directory. Raises ValueError when neither names a project, or
    when the process is already bound to another project.



    """
    global _process_project
    raw = project or (env or {}).get(PROCESS_PROJECT_ENV)
    if not raw:
        raise ValueError(
            "bind_process_project: no project given (argument or child env)"
        )
    bound = Path(raw).resolve()
    if _process_project is not None and _process_project != bound:
        raise ValueError(
            f"bind_process_project: already bound to {_process_project}, refusing {bound}"
        )
    _process_project = bound
    return bound


@implements("COM-1371", "COM-1371.bind_from_args_or_env", silent=True)
def bind_from_args_or_env(
    project: str | Path | None = None, env: Mapping[str, str] | None = None
) -> Path:
    """The one helper every process entry point calls: bind from the start argument or the child env."""
    return bind_process_project(project, env)


#: Stage 1 of the native core is exactly the component ``model``.
NATIVE_CORE_ALLOWED = (
    "model",
    "journal-reads",
    "folds",
    "tracestorage",
    "model-history",
    "policies",
    "code-index",
)
NATIVE_CORE_ENV = "SPEC_EDITOR_NATIVE_CORE"
CODE_INDEX_CUTOVER_MAX_DAYS = 3
CODE_INDEX_SWITCHED_AT_ENV = "SPEC_EDITOR_CODE_INDEX_SWITCHED_AT"
#: Worker threads of the native parallel parse; more add memory, not load speed.
NATIVE_CORE_THREADS = 8
NATIVE_CORE_ACTIVATION_REFUSED = "native-core activation refused"


def _parse_cutover_timestamp(value: Any) -> Any:
    from datetime import date, datetime

    if isinstance(value, datetime):
        return (
            value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        )
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("code-index switch date must not be empty")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        parsed = datetime.fromisoformat(text)
        return (
            parsed.replace(tzinfo=UTC)
            if parsed.tzinfo is None
            else parsed.astimezone(UTC)
        )
    raise ValueError(f"invalid code-index switch date: {value!r}")


def _python_code_index_present() -> bool:
    return (Path(__file__).resolve().parent / "code_index" / "bindings.py").exists()


@implements("COM-3102", "COM-3102.enforce_code_index_cutover_window", silent=True)
def enforce_code_index_cutover_window(
    switched_at: Any,
    *,
    now: Any = None,
    python_present: bool | None = None,
    rust_active: bool = True,
    max_days: int = CODE_INDEX_CUTOVER_MAX_DAYS,
    strict: bool = True,
) -> dict[str, Any]:
    """Enforce the 3-day Python/Rust code-index coexistence limit after switch.

    Allows coexistence while ``now - switched_at <= max_days`` days, or when
    the Python code-index implementation has already been retired
    (``python_present=False``) or Rust code-index is not active. After the
    window elapses with both implementations present, raises ``RuntimeError``
    when ``strict=True`` or returns ``{"allowed": False, "expired": True, ...}``
    when ``strict=False``.
    """
    from datetime import datetime, timedelta

    if max_days < 0:
        raise ValueError("max_days must be non-negative")
    py_present = (
        _python_code_index_present() if python_present is None else bool(python_present)
    )
    switched_dt = (
        _parse_cutover_timestamp(switched_at) if switched_at is not None else None
    )
    switched_iso = switched_dt.isoformat() if switched_dt is not None else None
    if not rust_active:
        return {
            "allowed": True,
            "coexisting": False,
            "expired": False,
            "retired": not py_present,
            "switched_at": switched_iso,
            "elapsed_days": 0.0,
            "remaining_days": float(max_days),
            "max_days": max_days,
            "reason": None,
        }
    now_dt = _parse_cutover_timestamp(now) if now is not None else datetime.now(UTC)
    elapsed = now_dt - switched_dt if switched_dt is not None else timedelta(0)
    elapsed_days = elapsed.total_seconds() / 86400.0
    if not py_present:
        return {
            "allowed": True,
            "coexisting": False,
            "expired": False,
            "retired": True,
            "switched_at": switched_iso,
            "elapsed_days": elapsed_days,
            "remaining_days": 0.0,
            "max_days": max_days,
            "reason": None,
        }
    if switched_dt is None:
        return {
            "allowed": True,
            "coexisting": True,
            "expired": False,
            "retired": False,
            "switched_at": None,
            "elapsed_days": 0.0,
            "remaining_days": float(max_days),
            "max_days": max_days,
            "reason": None,
        }
    limit = timedelta(days=max_days)
    expired = elapsed > limit
    remaining_days = max(0.0, (limit - elapsed).total_seconds() / 86400.0)
    if expired:
        reason = (
            f"code-index cutover window expired ({elapsed_days:.2f}d > {max_days}d "
            f"since {switched_iso}): retire Python code-index implementation"
        )
        if strict:
            raise RuntimeError(reason)
        return {
            "allowed": False,
            "coexisting": True,
            "expired": True,
            "retired": False,
            "switched_at": switched_iso,
            "elapsed_days": elapsed_days,
            "remaining_days": 0.0,
            "max_days": max_days,
            "reason": reason,
        }
    return {
        "allowed": True,
        "coexisting": True,
        "expired": False,
        "retired": False,
        "switched_at": switched_iso,
        "elapsed_days": elapsed_days,
        "remaining_days": remaining_days,
        "max_days": max_days,
        "reason": None,
    }


@implements(
    "COM-1537",
    "MOD-001.resolve_native_core",
    "COM-1623",
    "COM-1623.install_core_in_control_process",
    "COM-1629",
    "COM-1629.report_native_core_install",
    "COM-1976",
    "COM-1976.journal_install_outcome",
    "COM-1999.select_single_element_store",
    "COM-2000",
    "COM-3102",
    note="each native parse worker keeps its parsed",
    silent=True,
)
def resolve_native_core(
    project: str | Path, env: Any = None, *, control: bool | None = False
) -> frozenset[str]:
    """Map ``native_core`` of local.yaml to SPEC_EDITOR_NATIVE_CORE and install it.

    An env value already set overrides the list. An unknown or unsafe value
    (all, journal-cache, 1, true, yes ...) raises ValueError naming the value
    and the allowed ones, so the process refuses to start. With nothing
    selected the native bridge is not imported. Only the live control-loop
    process (``control=True``, after ``acquire_control_loop``) installs,
    passing ``confirm_live=True`` and the verified build receipt; every other
    process (``control=False``) stays on Python and journals
    nothing. ``control=None`` only validates and exports
    the selection: the server start defers the install to its control-loop
    claim. Installation reports exactly one ``native-core/installed`` with
    non-empty replacements or ``native-core/error`` for this process/project.
    Receipt, import and installation failures report an error.










    """
    import os

    environ = os.environ if env is None else env
    local_cfg: dict[str, Any] | None = None
    raw = environ.get(NATIVE_CORE_ENV)
    if raw is None or not str(raw).strip():
        from src.config.layered_settings import _read_yaml

        local_cfg = _read_yaml(Path(project) / "local.yaml")
        listed = local_cfg.get("native_core") or []
        if not isinstance(listed, list):
            listed = [listed]
        raw = ",".join(str(v).strip() for v in listed)
    selected = [part.strip().lower() for part in str(raw).split(",") if part.strip()]
    for value in selected:
        if value not in NATIVE_CORE_ALLOWED:
            raise ValueError(
                f"native_core: {value!r} is not allowed; allowed: {', '.join(NATIVE_CORE_ALLOWED)}"
            )
    if "code-index" in selected:
        switched_at = environ.get(CODE_INDEX_SWITCHED_AT_ENV)
        if switched_at is None or not str(switched_at).strip():
            if local_cfg is None:
                from src.config.layered_settings import _read_yaml

                local_cfg = _read_yaml(Path(project) / "local.yaml")
            switched_at = local_cfg.get("code_index_switched_at")
        if switched_at is not None and str(switched_at).strip():
            cutover = enforce_code_index_cutover_window(
                switched_at, rust_active=True, strict=True
            )
            if cutover.get("switched_at"):
                environ[CODE_INDEX_SWITCHED_AT_ENV] = cutover["switched_at"]
    if selected:
        environ[NATIVE_CORE_ENV] = ",".join(selected)

        # records in its own glibc arena, so resident memory grows with the
        # core count (a runner host: core on 183 MB vs off 180 MB); an operator's
        # own RAYON_NUM_THREADS wins.
        environ.setdefault(
            "RAYON_NUM_THREADS", str(min(NATIVE_CORE_THREADS, os.cpu_count() or 1))
        )
    if not control:
        # Validation and pre-claim calls have no installation side effects.
        return frozenset()
    if not selected:
        _journal_native_core(project, "absent", {"reason": "native_core is empty"})
        return frozenset()
    with _native_core_install_lock:
        return _install_selected_native_core(project, selected)


def _install_selected_native_core(
    project: str | Path, selected: list[str]
) -> frozenset[str]:
    """Install once after the loop claim, serialized across startup callers."""
    project_key = str(Path(project).resolve())
    if (project_key, "outcome") in _native_core_journaled:
        return _native_core_selected.get(project_key, frozenset())
    try:
        receipt = _verified_native_core_receipt(project)
        from spec_editor_core_bridge import install_core

        result = install_core(
            frozenset(selected),
            confirm_live=True,
            build_receipt=_native_core_build_root() / NATIVE_CORE_RECEIPT,
        )
        if not isinstance(result, dict) or not result.get("replaced"):
            raise RuntimeError("install_core reported no replaced functions")
        installed = frozenset(result.get("installed") or ())
        if not set(selected) <= installed:
            raise RuntimeError(
                f"install_core did not install selected components: {selected}"
            )
        if "tracestorage" in selected:
            from spec_editor_core_bridge.receiver import ensure_receiver

            ensure_receiver(project)
        payload = {
            "revision": receipt.get("revision"),
            "components": sorted(installed),
            "wheel": _native_wheel_identity(),
            "replaced": sorted(result["replaced"]),
            "refused_by_guard": sorted(result.get("refused_by_guard") or []),
        }
    except Exception as exc:
        _journal_native_core(
            project,
            "error",
            {
                "components": sorted(selected),
                "error": str(exc),
                "exception": type(exc).__name__,
            },
        )
        if getattr(exc, "native_storage_refusal", False) and exc.migrated:  # type: ignore[attr-defined]
            raise
        return frozenset()
    _native_core_selected[project_key] = frozenset(selected)
    _journal_native_core(project, "installed", payload)
    return frozenset(selected)


_native_core_selected: dict[str, frozenset[str]] = {}
_native_core_journaled: set[tuple[str, str]] = set()
_native_core_install_lock = threading.RLock()

NATIVE_CORE_RECEIPT = ".native-core-build.json"


@implements("COM-1537", silent=True)
def _verified_native_core_receipt(project: str | Path) -> dict[str, Any]:
    """Read and verify ``.native-core-build.json`` of the build this process runs from.

    Raises ValueError when it is missing, not version 1, written for another
    project or build root, or lists a module whose sha256 differs.


    """
    import hashlib
    import json

    root = _native_core_build_root()
    try:
        receipt = json.loads((root / NATIVE_CORE_RECEIPT).read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{root / NATIVE_CORE_RECEIPT} unreadable: {exc}") from exc
    if not isinstance(receipt, dict) or receipt.get("version") != 1:
        raise ValueError("receipt is not version 1")
    if Path(str(receipt.get("build_root"))).resolve() != root:
        raise ValueError("receipt build_root is not this build")
    built = _build_root_revision(root)
    if receipt.get("revision") != built:
        raise ValueError(
            f"receipt revision {receipt.get('revision')!r} differs from "
            f"build root revision {built!r}"
        )
    recorded = (receipt.get("project") or {}).get("path")
    if not recorded or Path(recorded).resolve() != Path(project).resolve():
        raise ValueError("receipt is for another project")
    modules = receipt.get("modules") or {}
    if not modules:
        raise ValueError("receipt lists no modules")
    for name, entry in modules.items():
        try:
            # Relative to the build root; an older absolute path stays absolute.
            digest = hashlib.sha256((root / entry["path"]).read_bytes()).hexdigest()
        except (OSError, KeyError, TypeError) as exc:
            raise ValueError(f"module {name} unreadable: {exc}") from exc
        if digest != entry.get("sha256"):
            raise ValueError(f"module {name} differs from the receipt")
    return receipt


def _native_core_build_root() -> Path:
    """The build root this process runs from."""
    return Path(__file__).resolve().parent.parent


def _build_root_revision(root: Path) -> str | None:
    """The revision of the build root: ``.blue-revision.json`` written at promote."""
    import json

    try:
        marker = json.loads((root / ".blue-revision.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return marker.get("revision") if isinstance(marker, dict) else None


def _native_wheel_identity() -> dict[str, Any]:
    """Version, build and mtime of the installed spec_editor_core_bridge wheel."""
    import importlib.metadata as metadata
    import importlib.util

    spec = importlib.util.find_spec("spec_editor_core_bridge")
    origin = Path(spec.origin) if spec and spec.origin else None
    try:
        version = metadata.version("spec-editor-core-bridge")
    except metadata.PackageNotFoundError:
        version = None
    mtime = origin.stat().st_mtime if origin and origin.exists() else None
    build = None
    if origin is not None and origin.exists():
        import hashlib

        build = hashlib.sha256(origin.read_bytes()).hexdigest()[:12]
    return {"version": version, "build": build, "mtime": mtime}


@implements("COM-1606", silent=True)
def _journal_native_core(
    project: str | Path, kind: str, payload: dict[str, Any]
) -> None:
    """Journal ``native-core/<kind>`` once per start (per process and project)."""
    key = (
        str(Path(project).resolve()),
        "outcome" if kind in {"installed", "error"} else kind,
    )
    if key in _native_core_journaled:
        return
    _native_core_journaled.add(key)
    try:
        from src.journal.writer import JournalWriter

        JournalWriter(Path(project)).append(f"native-core/{kind}", payload)
    except Exception:
        _native_core_journaled.discard(key)


def selected_native_core(project: str | Path) -> list[str]:
    """The ``native_core`` components listed in the project's local.yaml."""
    from src.config.layered_settings import _read_yaml

    listed = _read_yaml(Path(project) / "local.yaml").get("native_core") or []
    if not isinstance(listed, list):
        listed = [listed]
    return [str(v).strip() for v in listed if str(v).strip()]


@implements("COM-1608", "COM-1607", silent=True)
def native_core_state(project: str | Path) -> dict[str, Any]:
    """Latest ``native-core/installed`` payload of the current start, else None.

    A start is counted from its first ``server/starting`` event (the one after
    the previous start's ``bind`` phase), never from its last phase event.

    Each component carries ``active``: true only when the record's ``replaced``
    list names at least one function.



    """
    from src.journal.reader import read_events

    starts = read_events(project, kinds=["server/starting"], tail=64)
    first = starts[-1] if starts else None
    for index in range(len(starts) - 2, -1, -1):
        if (starts[index].payload or {}).get("phase") == "bind":
            break
        first = starts[index]
    since = first.seq if first else 0
    found = read_events(
        project, kinds=["native-core/installed"], min_seq=since + 1, tail=1
    )
    payload = found[-1].payload if found else None
    replaced = (payload or {}).get("replaced") or []
    return {
        "components": [
            {"name": name, "active": bool(replaced)}
            for name in (payload or {}).get("components", [])
        ],
        "replaced": replaced,
        "wheel": (payload or {}).get("wheel"),
        "installed": payload is not None,
        "active": bool(replaced),
    }


@implements("COM-1371", "REQ-010", silent=True)
def _bound_project(caller: str | None = None) -> Path:
    """The bound process project; an unbound process is refused with RuntimeError.

    No fallback to a caller's `project_path` (REQ-010): every entry point
    binds through `bind_from_args_or_env` before its first traced call. The
    "falls back and warns once" clause of COM-1371 yields to the active
    constraint REQ-010, so an unbound emit with a `project_path` is refused
    as well and stores nothing.



    """
    if _process_project is None:
        raise RuntimeError(
            f"process project is not bound ({caller or 'unknown'}): "
            "call bind_from_args_or_env at start"
        )
    return _process_project


EVENT_ORIGINS = ("live", "model_edit", "test_run", "verification_copy")
# Operations that edit the model: an element edit is not a run of the element.
_MODEL_EDIT_OPERATIONS = frozenset(
    {
        "write_element",
        "write_elements",
        "delete_element",
        "add_relationship",
        "remove_relationship",
        "allocate_id",
    }
)


@implements("COM-2423", "COM-2423.stamp_event_origin", silent=True)
def stamp_event_origin(operation: str | None, fields: dict[str, Any]) -> str:
    """The origin of an operation event: live, model_edit, test_run or verification_copy.


    An explicit `origin` field wins, then ``SPEC_EDITOR_EVENT_ORIGIN`` (set in a
    verification copy), then a running pytest (test_run), then a model-editing
    operation (model_edit); anything else is live. Live evidence, KPIs and the
    unobservable check read only live events.



    """
    if "origin" in fields:
        origin = fields["origin"]
    elif "SPEC_EDITOR_EVENT_ORIGIN" in os.environ:
        origin = os.environ["SPEC_EDITOR_EVENT_ORIGIN"]
    else:
        if "PYTEST_CURRENT_TEST" in os.environ:
            origin = "test_run"
        elif operation in _MODEL_EDIT_OPERATIONS:
            origin = "model_edit"
        else:
            origin = "live"
    if origin not in EVENT_ORIGINS:
        # Outside the closed set: stored as not live (never guessed to be a run).
        return "model_edit"
    return origin


_build_revision_cache: list[str] = []
_resolved_file_cache: tuple[str, Path] | None = None


def _resolve_build_revision() -> str:
    global _resolved_file_cache
    env = os.environ.get("SPEC_EDITOR_REVISION", "").strip()
    if env:
        return env
    # Operator change 2026-11-18 (SRC-BUG-1687): the server and the loop restarted by a release
    # get no SPEC_EDITOR_REVISION and a pinned build has no .git, so every event said
    # "unknown". A pinned build lives in <builds>/<project>/revisions/<revision>/src/: that
    # directory name is the revision delivery/blue-promoted records.
    cached_file = _resolved_file_cache
    if cached_file is None or cached_file[0] != __file__:
        here = Path(__file__).resolve()
        _resolved_file_cache = (__file__, here)
    else:
        here = cached_file[1]
    if here.parent.name == "src" and here.parents[2].name == "revisions":
        return here.parents[1].name
    if not _build_revision_cache:
        import subprocess

        try:
            out = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parent,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out = ""
        # No git (or not a checkout): name the tree by its tracing.py mtime, never "unknown".
        if not out:
            try:
                out = f"unversioned-{int(Path(__file__).stat().st_mtime)}"
            except OSError:
                out = "unversioned"
        _build_revision_cache.append(out)
    return _build_revision_cache[0]


@implements("COM-2523", "COM-2523.stamp_build_revision", once_per_process=True)
def stamp_build_revision() -> str:
    """The revision of the build this server was started from; never an empty string.

    ``SPEC_EDITOR_REVISION`` (set by the build and release launchers), else the
    name of the pinned build revision directory the module lives in, else the
    git HEAD of the running source tree (never used for a pinned build).
    """
    return _resolve_build_revision()


@implements(
    "COM-547.emit_op_event",
    "COM-954",
    "COM-844",
    "COM-1147",
    "COM-1047",
    "COM-758",
    "COM-758.emit_op_event",
    "COM-897",
    "REQ-088",
    "COM-900",
    "COM-1371",
    "COM-1296",
    "COM-1446",
    "COM-2029",
    "COM-2085",
    "COM-2168",
    "COM-642",
    "REQ-218",
    "COM-2523",
    "COM-2423.stamp_event_origin",
    note="filtered events skip host discovery.; journal evidence keeps the emitted origin.",
    silent=True,
)
def emit_op_event(
    event: str,
    level: str,
    message: str,
    payload: Any = None,
    *,
    element_id: str | None = None,
    operation: str | None = None,
    element_in_model: bool = False,
    **fields: Any,
) -> Any:
    """Write one event to the operations journal (COM-547): the single direct-write action.

    The element id is taken from the calling function's `@implements` marker
    or passed explicitly; a call with neither raises ValueError. The
    operation name is required too (explicit, from the address, or the marker's). An id absent
    from the model raises ValueError in strict mode (COM-546). A product mark
    uses the product's model; a caller-named id uses the caller's `project_path`
    or the bound project (COM-1446). `operation` (or the marker's operation) is recorded
    with the event.

    `element_in_model=True` declares the element present in its own model
    (the subject element the storage just wrote, COM-1294), so no model
    lookup is made: a new id would otherwise glob the whole tree on every
    write (COM-1296).

    COM-758: an event is recorded only when its `level` is at least as severe
    as the element's effective level, taken from `trace_level` in `fields`
    (else `get_trace`), with warn when unset. Delivery events
    (`delivery=True`) are always recorded.

    COM-954: `event` must match `<namespace>/<name>`; any other kind is
    rejected (nothing is recorded) and logged at error once per kind, with
    the kind and the validation error.

    The event's `host` is the HOST-* id in `fields["host"]`, else the
    ``SPEC_EDITOR_HOST`` environment variable of the running process.

    COM-897: a delivery-pipeline event (`delivery=True`) is also appended to
    the project's journal under its own kind (`event`) and payload, with the
    journal fields in `fields` (`project_path`, `run_id`, `parent_run_id`,
    `agent`, `elements`, `env`, `ts`), so projections and engine rules read
    it unchanged. The write is made synchronously, so the event is readable
    in this process as soon as the call returns; a store still locked after
    200 ms sends it to the writer queue with ``deferred: true`` in its
    payload; journal reads in this process include it until it is stored
    (COM-844). It never blocks or raises on a store error (REQ-088); nothing
    is returned.

    COM-1147: a telemetry-class journal event (`telemetry=True`, no
    `delivery=True`; a heartbeat, a role fallback, a tool call) is written to
    the journal the same way and queued like a delivery event: retried with
    exponential back-off, then spilled to the process's spill file and
    drained in order; no `journal/dropped` event is written.

    COM-1047: `batched=True` skips the inline journal attempt and joins
    the operation-event writer queue immediately, retaining retries and spill.
















    """
    # COM-1371: unbound -> refused, nothing stored
    project = _bound_project(element_id or operation)
    # COM-1446: a caller-named id is checked in its project_path's model.
    model_project = Path(fields["project_path"]) if fields.get("project_path") else None
    fields["project_path"] = str(project)
    product_mark = False
    if not element_id:
        current = _current_element.get()
        if current is None:
            raise ValueError(
                "emit_op_event: element id required (mark the caller with "
                "@implements or pass element_id)"
            )
        element_id, marker_op, product_mark = current
        operation = marker_op or operation
    elif "." in element_id:
        element_id, _, address_op = element_id.partition(".")
        operation = address_op or operation
    if not operation:
        raise ValueError(
            "emit_op_event: operation name required (pass operation or use "
            "an @implements address)"
        )
    host = None if "trace_level" in fields else _recording_host(project, fields)
    in_model, effective = resolve_op_event_context(
        element_id,
        project,
        host or "",
        model_project=model_project,
        product_mark=product_mark,
        element_in_model=element_in_model,
        trace_level=fields.get("trace_level"),
    )
    if in_model is False:
        message_err = f"emit_op_event: element '{element_id}' is not in the model"
        if _implements_mode() == "strict":
            raise ValueError(message_err)
    # COM-954: a kind outside <namespace>/<name> is rejected, logged at error once per kind.
    from src.journal.models import _KIND_PATTERN

    if not _KIND_PATTERN.match(str(event)):
        from src.journal.store import record_dropped_event

        record_dropped_event(
            str(event),
            ValueError(
                f"Invalid event kind {event!r}: must match '<namespace>/<name>' "
                f"(pattern {_KIND_PATTERN.pattern!r})"
            ),
        )
        return None
    if _dropped_tally and time.monotonic() - _dropped_since[0] >= _DROPPED_REPORT_S:
        report_dropped_events()
    delivery = bool(fields.get("delivery"))
    telemetry = not delivery and bool(fields.get("telemetry"))  # COM-1147
    journaled = delivery or telemetry
    level = _normalise_level(level)
    admitted = _level_index(level) <= _level_index(effective)
    if not journaled and not admitted:
        return None
    revision = _resolve_build_revision()  # COM-2523
    if isinstance(payload, dict):
        payload = {**payload, "build_revision": revision}
    elif payload is None:
        payload = {"build_revision": revision}
    else:
        payload = {"value": payload, "build_revision": revision}
    record = {
        "writer_id": {"revision": revision},
        "element_id": element_id,
        "operation": operation,
        "event": event,
        "level": level,
        "message": message,
        "run_id": fields.get("run_id") or _run_id.get(),
        "span_id": fields.get("span_id") or _span_id.get(),
        "parent_span_id": fields.get("parent_span_id"),
        "outcome": fields.get("outcome"),
        "duration_ms": fields.get("duration_ms"),
        "payload": payload,
        "host": host or _recording_host(project, fields),
        "origin": stamp_event_origin(operation, fields),
    }
    if journaled and event in {"op/finished", "op/failed"}:
        payload["origin"] = record["origin"]
    # COM-956: a warning/error op event carries its signature; debug/info none.
    from src.utils.log_signature import SIGNATURE_KEY, log_signature

    signature = log_signature(element_id, event, message, level)
    if signature is not None:
        record[SIGNATURE_KEY] = signature
    if journaled:
        _write_delivery_event(event, payload, fields)
        if not admitted:
            return None  # journal only: an op_events row when the trace level asks
    # COM-2880: never write runtime/op_events.db into a workspace a coding run edits.
    if _op_store_isolated(project):
        return None
    # COM-1061: delivery events are never counted against the cap nor dropped by it.
    if not delivery and not _admit_op_event(project):
        return None
    _op_event_queue.put((project, record))
    _ensure_op_event_writer()
    if not journaled:
        produced = getattr(_op_event_producer, "count", 0) + 1
        _op_event_producer.count = produced
        if produced % _OP_EVENT_PRODUCER_YIELD == 0:
            # COM-1059: let the journal thread regain the GIL between I/O
            # calls during a CPU-bound producer burst. Never wait on the store.
            time.sleep(0.001)
    return None


@implements(
    "COM-2627.observe_first_state", "COM-2596.gate_op_events_by_status", silent=True
)
def _observe_state_outcome(outcome: str, fields: dict[str, Any]) -> bool:
    """True when an empty or refused outcome of the current operation is written.

    An armed point writes its observation even on a confirmed element; a disarmed point
    writes only while its element is not confirmed. An outcome outside a registered point
    is written as before.
    """
    address = fields.get("address") or (
        fields["element_id"] if "." in (fields.get("element_id") or "") else None
    )
    if not address:
        current = _current_element.get()
        if current is None or not current[1]:
            return True
        address = f"{current[0]}.{current[1]}"
    point = _point_index.get(address)
    if point is None:
        return True
    index = point + _ARMED_OUTCOMES.index(outcome)
    if observe_first_state(
        index, stamp_event_origin(address.partition(".")[2], fields)
    ):
        return True
    root = (
        Path(fields["project_path"]) if fields.get("project_path") else _process_project
    )
    return root is None or not gate_op_events_by_status(address.partition(".")[0], root)


OPERATION_OUTCOMES = ("ok", "empty", "refused", "error")
# COM-2422: the level an outcome is logged at; success and empty are never error.
_OUTCOME_LEVELS = {"ok": "info", "empty": "info", "refused": "warn", "error": "error"}


@implements("COM-2422", "COM-2422.finish_operation_event", silent=True)
def finish_operation_event(
    event: str,
    outcome: str,
    message: str,
    payload: Any = None,
    *,
    duration_ms: float | None = None,
    started: float | None = None,
    reason: str | None = None,
    level: str | None = None,
    **fields: Any,
) -> Any:
    """Emit one operation event with outcome, duration, a matching level and a reason.

    `outcome` is one of ok, empty, refused, error. The level follows it: ok and
    empty are info, refused is warn, error is error; an explicit `level` may only
    raise a success above info, never put ok/empty at error. An empty or refused
    outcome requires `reason` (the fact that explains it, such as an empty rule
    set); it is stored in the payload. `duration_ms` is given, else measured from
    `started` (a ``time.monotonic()`` value). The recorder is `emit_op_event`,
    unchanged; other arguments go to it as is.



    """
    if outcome not in OPERATION_OUTCOMES:
        raise ValueError(
            f"finish_operation_event: outcome {outcome!r} not in {OPERATION_OUTCOMES}"
        )
    if outcome in ("empty", "refused") and not reason:
        raise ValueError(f"finish_operation_event: a {outcome} outcome needs a reason")
    if outcome in ("empty", "refused") and not _observe_state_outcome(outcome, fields):
        return None
    if duration_ms is None and started is not None:
        duration_ms = round((time.monotonic() - started) * 1000, 2)
    effective_level = _OUTCOME_LEVELS[outcome]
    if (
        level
        and outcome in ("ok", "empty")
        and _normalise_level(level)
        in (
            "debug",
            "trace",
        )
    ):
        effective_level = _normalise_level(level)  # a quieter level is allowed
    if reason:
        payload = (
            {**payload, "reason": reason}
            if isinstance(payload, dict)
            else (
                {"reason": reason}
                if payload is None
                else {"value": payload, "reason": reason}
            )
        )
    return emit_op_event(
        event,
        effective_level,
        message,
        payload,
        outcome=outcome,
        duration_ms=duration_ms,
        **fields,
    )


RECEIVER_UNAVAILABLE_EVENT = "tracestorage/receiver-unavailable"


@implements("COM-1646", "COM-1646.receiver_status", silent=True)
def emit_receiver_unavailable(message: str, payload: Any = None, **fields: Any) -> None:
    """Journal ``tracestorage/receiver-unavailable``: a CONTROL operation event of level warning.

    The event belongs to the project's local stand host (read from the host
    elements; this operation's own element when there is none), operation
    ``tracestorage/receiver``, and is a
    delivery event (always recorded). The payload holds counts, modes and
    timestamps only, never descriptor contents, token or address.



    """
    from src.config.host_lookup import shared_tree_host_id

    host = (
        shared_tree_host_id(_process_project) if _process_project is not None else None
    )
    emit_op_event(
        RECEIVER_UNAVAILABLE_EVENT,
        "warning",
        message,
        payload,
        element_id=host or "COM-1646",
        operation="tracestorage/receiver",
        element_in_model=True,
        delivery=True,
        **fields,
    )


_DELIVERY_WRITE_TIMEOUT_S = 0.15  # <= 200 ms (COM-844); headroom for the queue fallback

# Journal fields a delivery event carries into its journal record (COM-897).
_JOURNAL_FIELDS = (
    "project_path",
    "run_id",
    "parent_run_id",
    "agent",
    "elements",
    "env",
    "ts",
)


@implements(
    "COM-897",
    "COM-844",
    "COM-1147",
    "COM-1146",
    "COM-1047",
    "COM-2689",
    note="tool-call telemetry joins the op-event writer; reads do not wait for queued telemetry.",
    silent=True,
)
def _write_delivery_event(event: str, payload: Any, fields: dict[str, Any]) -> None:
    """Append a delivery event to the journal now, else queue it as deferred (COM-897).

    The inline write waits at most ``_DELIVERY_WRITE_TIMEOUT_S`` on a locked
    store; then the event, marked ``deferred: true``, goes to the writer queue,
    which retries until it is stored, and stays readable by this process's
    journal reads meanwhile. Store errors are reported once, never raised.
    A telemetry-class event (``telemetry`` in ``fields``, no ``delivery``) is
    queued, retried and spilled the same way (COM-1147). An event the
    continuity check refused is already spilled by the writer: it is neither
    queued nor spilled again, so it is stored once (COM-1146).





    """
    started = (
        time.monotonic()
    )  # the whole inline write, cold start included, shares 200 ms
    journal_fields = {
        k: fields[k] for k in _JOURNAL_FIELDS if fields.get(k) is not None
    }
    try:
        from src.journal import get_journal, store
        from src.journal.context import emit as _journal_append
        from src.journal.context import get_run_context
        from src.journal.models import JournalEvent, check_privacy, now_ts

        # A payload the journal refuses would never be stored: report, don't queue.
        check_privacy(event, dict(payload) if isinstance(payload, dict) else {})
        # Stamped now, so a deferred event keeps the moment it happened.
        journal_fields.setdefault("ts", now_ts())

        # immediately, without a synchronous journal write on the caller thread.
        batched = bool(fields.get("batched"))
        if not batched:
            token = store.busy_deadline.set(started + _DELIVERY_WRITE_TIMEOUT_S)
            refused = store.refused_spilled.set(False)
            try:
                if _journal_append(event, payload, **journal_fields) is not None:
                    return
                if store.refused_spilled.get():
                    # Refused by the continuity check and already spilled: never queued again (COM-1146).
                    run = journal_fields.get("run_id") or get_run_context()["run_id"]
                    _log_writer_outcome(
                        (None, {"event": event, "run_id": run}), "spilled", None
                    )
                    return
            finally:
                store.refused_spilled.reset(refused)
                store.busy_deadline.reset(token)
        queued = dict(payload) if isinstance(payload, dict) else {}
        if not batched:
            queued["deferred"] = True
        ambient = get_run_context()
        project = (
            journal_fields.get("project_path")
            or ambient["project_path"]
            or os.environ.get("SPEC_EDITOR_PROJECT")
        )
        writer = get_journal(project) if project else None
        # A real JournalWriter stamps every event from project.yaml (FIE-028);
        # without that manifest the write can never succeed, so drop instead of
        # retrying for 30 s and stalling wait_for_own_events.
        from src.journal.writer import JournalWriter

        journaled = bool(
            project
            and writer is not None
            and (
                not isinstance(writer, JournalWriter)
                or (Path(project) / "project.yaml").is_file()
            )
        )
        journal_project: str | Path = project or ""
        pending = None
        if journaled:
            pending = JournalEvent(
                seq=1,
                ts=journal_fields["ts"],
                kind=event,
                elements=list(journal_fields.get("elements", ())),
                payload=queued,
                **{
                    k: journal_fields.get(k) or ambient[k]
                    for k in ("run_id", "parent_run_id", "agent", "env")
                },
            )
            # Telemetry is queued and retried like delivery, then spilled (COM-1147).
            store.add_pending(
                journal_project, pending, wait_on_read=bool(fields.get("delivery"))
            )
        else:
            _count_telemetry_drop(
                project, event
            )  # no journal to hold it: lost, but counted
            return
        # Run in the caller's context so the ambient run ids still apply.
        ctx = contextvars.copy_context()
        # The writer waits the store's full busy_timeout (>= 5 s), never the caller's 200 ms.
        ctx.run(store.busy_deadline.set, None)

        def _append_raising() -> Any:
            writer = get_journal(journal_project)
            if writer is None:
                return None
            ctx_ids = get_run_context()
            return writer.append(
                event,
                queued,
                run_id=journal_fields.get("run_id") or ctx_ids["run_id"],
                parent_run_id=journal_fields.get("parent_run_id")
                or ctx_ids["parent_run_id"],
                agent=journal_fields.get("agent") or ctx_ids["agent"],
                elements=list(journal_fields.get("elements", ())),
                env=journal_fields.get("env") or ctx_ids["env"],
                ts=journal_fields.get("ts"),
            )

        def write_deferred() -> None:
            # Raises on a store error: a retried attempt is not a lost event (COM-1147).
            ctx.run(store.refused_spilled.set, False)
            try:
                stored = ctx.run(_append_raising)
            finally:
                # A refusal the writer already spilled is not spilled again (COM-1146).
                deferred.refused_spilled = ctx.get(store.refused_spilled, False)
            if stored is not None:
                deferred.seq = getattr(stored, "seq", None)
                if pending is not None:
                    store.discard_pending(journal_project, pending)
            elif pending is not None:
                # The writer loop retries until the store takes it: nothing is lost.
                raise RuntimeError(f"journal store unavailable for deferred {event}")

        # The writer's log line reads these function attributes; Any keeps them untyped.
        deferred: Any = write_deferred
        # What the writer's log line names (COM-844).
        deferred.kind = event
        deferred.run = journal_fields.get("run_id") or ambient["run_id"]
        deferred.seq = None
        deferred.project = project
        # Still locked after the back-off: the event goes to the process's spill file.
        deferred.spill = (
            (lambda: store.spill_event(journal_project, pending))
            if pending is not None
            else None
        )
        deferred.discard = (
            (lambda: store.discard_pending(journal_project, pending))
            if pending is not None
            else None
        )
        _op_event_queue.put(write_deferred)
        _ensure_op_event_writer()  # the caller may return before it starts the writer
    except Exception as exc:
        from src.journal.store import record_dropped_event, report_error_once

        record_dropped_event(event, exc)  # error log once per kind (COM-954)
        report_error_once("emit_op_event", exc)


@implements("COM-897", silent=True)
def drain_op_events(timeout: float = _DELIVERY_WRITE_TIMEOUT_S) -> None:
    """Wait up to ``timeout`` s for queued events to be written (read-after-write, COM-897).

    Does nothing on the writer thread itself or with an empty queue, and
    gives up at the deadline so a locked store never stalls a reader.


    """
    q = _op_event_queue
    if q.unfinished_tasks == 0 or threading.current_thread() is _op_event_writer:
        return
    deadline = time.monotonic() + timeout
    with q.all_tasks_done:
        while q.unfinished_tasks:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            q.all_tasks_done.wait(remaining)


_op_event_queue: queue.Queue = queue.Queue()
_op_event_writer: threading.Thread | None = None
_op_event_lock = threading.Lock()
_op_event_exit_registered = False
_isolated_op_event_lock = threading.Lock()
_isolated_op_event_workspaces: dict[Path, int] = {}


def _op_store_isolated(project: Path) -> bool:
    """True when ``project/runtime/op_events.db`` falls inside an active coding workspace (COM-2880)."""
    if not _isolated_op_event_workspaces:
        return False
    target = (project / "runtime" / "op_events.db").resolve()
    with _isolated_op_event_lock:
        workspaces = tuple(_isolated_op_event_workspaces)
    return any(target.is_relative_to(workspace) for workspace in workspaces)


@contextlib.contextmanager
@implements("COM-2880", "COM-2880.isolate_coding_op_events", silent=True)
def isolate_coding_op_events(workspace: str | Path):
    """Prevent operation event store writes from landing inside ``workspace`` (COM-2880)."""
    resolved = Path(workspace).resolve()
    with _isolated_op_event_lock:
        _isolated_op_event_workspaces[resolved] = (
            _isolated_op_event_workspaces.get(resolved, 0) + 1
        )
    try:
        yield resolved
    finally:
        with _isolated_op_event_lock:
            remaining = _isolated_op_event_workspaces.get(resolved, 0) - 1
            if remaining > 0:
                _isolated_op_event_workspaces[resolved] = remaining
            else:
                _isolated_op_event_workspaces.pop(resolved, None)


_OP_EVENT_STOP = object()  # queue marker: flush what precedes it, then end the writer
_OP_EVENT_STOP_JOIN_S = 10.0
_op_event_stopped = False  # set at interpreter exit: the writer is never restarted
# Set when the stop's join timed out: the writer writes nothing more (COM-1059).
_op_event_abandon = threading.Event()
_OP_EVENT_RETRY_S = 0.5
_OP_EVENT_BACKOFF_MAX_S = 30.0


def _log_writer_outcome(item: Any, outcome: str, exc: BaseException | None) -> None:
    """One log line per failed write: kind, seq or run, outcome (COM-844)."""
    import logging

    if callable(item):
        kind = getattr(item, "kind", "deferred")
        seq, run = getattr(item, "seq", None), getattr(item, "run", None)
    else:
        record = item[1]
        kind, seq, run = record.get("event"), None, record.get("run_id")
    logging.getLogger(__name__).warning(
        "event write failed: kind=%s seq=%s run=%s outcome=%s error=%s",
        kind,
        seq,
        run,
        outcome,
        exc,
    )


_DROPPED_REPORT_S = 60.0  # one log line per dropped kind per minute (COM-1147)
_dropped_tally: dict[
    tuple[str, str], int
] = {}  # (project, kind) -> drops not yet reported
_dropped_since = [0.0]  # monotonic moment of the first unreported drop
_dropped_lock = threading.Lock()


@implements("COM-1147", silent=True)
def _count_telemetry_drop(
    project: Any, kind: str, exc: BaseException | None = None
) -> None:
    """Count a telemetry event dropped under pressure, per kind.

    Feeds the process counter ``agent_health`` shows (COM-955) and the tally
    :func:`report_dropped_events` writes out.


    """
    from src.journal.store import record_dropped_event

    record_dropped_event(kind, exc or RuntimeError("event store unavailable"))
    with _dropped_lock:
        if not _dropped_tally:
            _dropped_since[0] = time.monotonic()
        key = (str(project), kind)
        _dropped_tally[key] = _dropped_tally.get(key, 0) + 1


@implements("COM-1147", silent=True)
def report_dropped_events() -> None:
    """Log one {kind, count} line per kind of op events dropped since the last report.

    Runs from ``emit_op_event`` once a minute has passed since the first
    unreported drop; without drops it logs nothing. No ``journal/dropped``
    event is written (COM-1147).


    """
    with _dropped_lock:
        tally = sorted(_dropped_tally.items())
        _dropped_tally.clear()
    import logging

    for (project, kind), count in tally:
        logging.getLogger(__name__).warning(
            "%s: %d %s op event(s) dropped", project, count, kind
        )


_OP_EVENT_RATE_CAP = 2000  # op events per minute per process (COM-1064)
_OP_EVENT_PRODUCER_YIELD = 100
_OP_EVENT_BATCH = 500
_OP_EVENT_COALESCE_S = 0.005
_OP_EVENT_COALESCE_WINDOW_S = 0.02
_OP_EVENT_COALESCE_THRESHOLD = 32
_op_event_producer = threading.local()
_rate_lock = threading.Lock()
_rate_window = [0.0, 0, False]  # minute start, admitted in minute, overflow stored


@implements("COM-1064", "COM-1061", silent=True)
def _admit_op_event(project: Path) -> bool:
    """Per-process cap of 2000 op events per minute; the excess is dropped and
    the minute gets one op/overflow record. Delivery events never reach it.



    """
    now = time.monotonic()
    with _rate_lock:
        if now - _rate_window[0] >= 60.0:
            _rate_window[0], _rate_window[1], _rate_window[2] = now, 0, False
        if _rate_window[1] < _OP_EVENT_RATE_CAP:
            _rate_window[1] += 1
            return True
        if _rate_window[2]:
            return False
        _rate_window[2] = True
    _op_event_queue.put(
        (
            project,
            {
                "element_id": "COM-1064",
                "operation": "emit_op_event",
                "event": "op/overflow",
                "level": "warn",
                "message": f"op event rate above {_OP_EVENT_RATE_CAP}/min: excess dropped",
                "payload": {"cap_per_minute": _OP_EVENT_RATE_CAP},
            },
        )
    )
    return False


@implements("COM-1059", "COM-844", "COM-1146", silent=True)
def _op_event_loop(
    events: queue.Queue, append_op_events: Callable[[Path, list[dict]], None]
) -> None:
    """The one batch writer of the process: drains the queue, writes each run of
    records of one project in one transaction.




    """
    stopping = False
    burst_project: Path | None = None
    burst_window_start = 0.0
    burst_window_count = 0
    while not stopping:
        first = events.get()
        items = [first]
        if first is not _OP_EVENT_STOP and not callable(first):
            while len(items) < _OP_EVENT_BATCH:
                try:
                    item = events.get_nowait()
                except queue.Empty:
                    break
                items.append(item)
                if item is _OP_EVENT_STOP or callable(item):
                    break
            now = time.monotonic()
            first_project = first[0]
            if (
                first_project != burst_project
                or now - burst_window_start >= _OP_EVENT_COALESCE_WINDOW_S
            ):
                burst_project = first_project
                burst_window_start = now
                burst_window_count = 0
            burst_window_count += len(items)
            # COM-1059: isolated events and warn/error records flush immediately
            # (0 ms delay); once a single-project burst is underway, coalesce
            # briefly into larger WAL transactions.
            has_urgent = any(
                isinstance(it, tuple)
                and it[1].get("level") in ("warn", "warning", "error")
                for it in items
            )
            if (
                not has_urgent
                and burst_window_count >= _OP_EVENT_COALESCE_THRESHOLD
                and len(items) < _OP_EVENT_BATCH
                and items[-1] is not _OP_EVENT_STOP
                and not callable(items[-1])
            ):
                deadline = now + _OP_EVENT_COALESCE_S
                while len(items) < _OP_EVENT_BATCH:
                    try:
                        item = events.get_nowait()
                    except queue.Empty:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        try:
                            item = events.get(timeout=remaining)
                        except queue.Empty:
                            break
                    items.append(item)
                    burst_window_count += 1
                    if (
                        item is _OP_EVENT_STOP
                        or callable(item)
                        or (
                            isinstance(item, tuple)
                            and (
                                item[0] != first_project
                                or item[1].get("level") in ("warn", "warning", "error")
                            )
                        )
                    ):
                        break
        if items[-1] is _OP_EVENT_STOP:
            # Everything queued before the stop marker is written, then the thread ends.
            stopping = True
            items.pop()
            events.task_done()
        pending = items
        failures = 0
        # A write that cannot be made (store locked/unavailable) is retried on
        # this thread, so later events wait behind it in order and none is lost.
        while pending:
            if _op_event_abandon.is_set():
                # The stop gave up waiting: the store closes next, so nothing is written.
                for _ in pending:
                    events.task_done()
                return
            item = pending[0]
            done = 1
            try:
                if callable(item):
                    item()
                else:
                    project = item[0]
                    while (
                        done < len(pending)
                        and not callable(pending[done])
                        and (pending[done][0] == project)
                    ):
                        done += 1
                    if not _op_store_isolated(project):
                        append_op_events(
                            project, [record for _, record in pending[:done]]
                        )
            except ValueError as exc:
                # A refused record (empty id/operation, COM-842) never succeeds: drop it.
                from src.journal.store import report_error_once

                report_error_once("append_op_event", exc)
                discard = getattr(item, "discard", None) if callable(item) else None
                if discard is not None:
                    discard()
            except Exception as exc:
                # Exponential back-off 0.5 s .. 30 s, one log line per failed write (COM-844).
                failures += 1
                from src.journal.store import report_error_once
                from src.journal.writer import (
                    JournalContinuityError,
                    report_journal_write_refused,
                )

                if isinstance(exc, JournalContinuityError):
                    for entry in pending[:done]:  # COM-1246
                        target = (
                            getattr(entry, "project", None)
                            if callable(entry)
                            else entry[0]
                        )
                        if target:
                            report_journal_write_refused(target, exc)
                report_error_once("emit_op_event", exc)
                if not callable(item):
                    # An op_events row (not a journal event) lost after a store error: counted (COM-1147).
                    for project, record in pending[:done]:
                        _count_telemetry_drop(project, str(record.get("event")), exc)
                    _log_writer_outcome(item, "dropped", exc)
                    failures = 0
                    del pending[:done]
                    for _ in range(done):
                        events.task_done()
                    continue
                spill = getattr(item, "spill", None)
                if spill is not None and getattr(item, "refused_spilled", False):
                    spill = lambda: None  # noqa: E731 - the writer spilled it on the refusal (COM-1146)
                elif (
                    spill is not None
                    and _OP_EVENT_RETRY_S * (2**failures - 1) < _OP_EVENT_BACKOFF_MAX_S
                ):
                    spill = None  # still within the back-off: retried
                if spill is not None:
                    try:
                        spill()
                        item.discard()
                    except Exception as spill_exc:
                        _log_writer_outcome(item, "retrying", spill_exc)
                    else:
                        _log_writer_outcome(item, "spilled", exc)
                        failures = 0
                        del pending[:done]
                        for _ in range(done):
                            events.task_done()
                        continue
                _log_writer_outcome(item, "retrying", exc)
                # A stop that gives up wakes the back-off at once (COM-1059).
                _op_event_abandon.wait(
                    min(
                        _OP_EVENT_BACKOFF_MAX_S, _OP_EVENT_RETRY_S * 2 ** (failures - 1)
                    )
                )
                continue
            if failures:
                _log_writer_outcome(item, "written after retry", None)
            failures = 0
            del pending[:done]
            for _ in range(done):
                events.task_done()


@implements("COM-1059.stop_event_writer", "COM-1059", silent=True)
def stop_event_writer(timeout: float = _OP_EVENT_STOP_JOIN_S) -> None:
    """Flush the queued op events, then stop and join the writer thread.

    Does nothing when this process never started the writer. Registered with
    ``atexit`` by the first :func:`_ensure_op_event_writer`, so every process
    that started the writer (a short-lived CLI process or script included)
    ends it before the interpreter shuts down and before the journal store
    closes its connections: no write happens after the store is closed.
    A writer still busy after ``timeout`` (a locked store's back-off) is told
    to write nothing more and joined again, so it does not outlive the call.



    """
    with _op_event_lock:
        writer = _op_event_writer
        if writer is None or not writer.is_alive():
            return
        if threading.current_thread() is writer:
            return
        _op_event_queue.put(_OP_EVENT_STOP)
    writer.join(timeout)
    if writer.is_alive():
        _op_event_abandon.set()
        writer.join(timeout)


@implements("COM-1059.stop_event_writer", silent=True)
def _stop_event_writer_at_exit() -> None:
    """"""
    global _op_event_stopped
    with _op_event_lock:
        # Before the stop: an event emitted while it joins (another thread, a
        # later exit hook) must not start a second writer that outlives the store.
        _op_event_stopped = True
    stop_event_writer()


@implements("COM-842", "COM-844", "COM-1059", silent=True)
def _ensure_op_event_writer() -> None:
    """Start the background writer so emit_op_event never blocks on the store."""
    global _op_event_writer, _op_event_exit_registered
    with _op_event_lock:
        if _op_event_stopped:
            return
        if _op_event_writer is None or not _op_event_writer.is_alive():
            # Imported on the caller's thread: an import inside the writer
            # thread races the caller's own import of src.journal. COM-2237:
            # the writer's connect and card_rows.apply_event import projection
            # submodules; a submodule import takes its own lock before the
            # package's, so it deadlocks against the caller's import of
            # src.journal.projections. Import them here first.
            import src.journal.projections.card_details  # noqa: F401
            import src.journal.projections.card_rows  # noqa: F401
            import src.journal.projections.element_versions  # noqa: F401
            from src.journal.store import append_op_events

            if not _op_event_exit_registered:
                # After the store's import: atexit runs LIFO, so the writer
                # stops before the store closes its connections.
                atexit.register(_stop_event_writer_at_exit)
                _op_event_exit_registered = True

            _op_event_abandon.clear()
            _op_event_writer = threading.Thread(
                target=_op_event_loop,
                args=(_op_event_queue, append_op_events),
                daemon=True,
            )
            _op_event_writer.start()


def _read_only_declarations(path: Path) -> dict[str, bool]:
    """Parse operation names and their read-only flags once for both checks."""
    try:
        operations = frontmatter.load(path).metadata.get("operations")
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    # Any-match rule: a later non-read-only duplicate must not override an
    # earlier read_only: true declaration.
    if not isinstance(operations, list):
        return {}
    declarations: dict[str, bool] = {}
    for op in operations:
        if isinstance(op, dict) and isinstance(op.get("name"), str):
            name = op["name"]
            declarations[name] = (
                declarations.get(name, False) or op.get("read_only") is True
            )
    return declarations


@implements("REQ-048", "COM-1446", silent=True)
def _model_operation_read_only(
    element_id: str,
    op_name: str,
    project: Path | None = None,
    *,
    product_mark: bool = False,
) -> bool:
    """Read COM-546 declarations once per file version; edits apply next span.

    The declaration is found with the same `**/{id}.md` lookup as the
    existence check, in the model selected by the id's source, so an element
    nested at any depth is found.




    """
    aspects_root = _aspects_root_for_project(
        _product_root() if product_mark else project
    )
    if aspects_root is None:
        return False
    path = _find_element_path(aspects_root, element_id)
    if path is None:
        return False
    return _stat_cache(path, _read_only_declarations).get(op_name, False)


# Status snapshot per project root: (confirmed element ids, {element: [(host,
# ttl_expires_ms)]} of set_trace levels with a ttl). Built by a background
# refresher, so a call reads no model, file or store (COM-2596).
_status_snapshots: dict[
    str, tuple[frozenset[str], dict[str, list[tuple[str, int]]]]
] = {}
_STATUS_SNAPSHOT_REFRESH_S = 2.0
_status_refresher: threading.Thread | None = None
_status_refresher_lock = threading.Lock()
_status_refresher_wake = threading.Event()


@implements("COM-2038.run_continuous_validation", silent=True)
def _reinit_after_fork_in_child() -> None:
    """

    The validation child is forked from the threaded server: a lock another thread
    held at the fork stays held forever in the child. The child gets fresh locks,
    and an empty op-event queue with no writer, so it neither blocks on the
    parent's writer nor writes the parent's pending events a second time.
    """
    global _observation_lock, _element_cache_lock, _native_core_install_lock
    global _once_per_process_emitted, _once_per_process_lock
    global _op_event_queue, _op_event_writer, _op_event_lock, _op_event_abandon
    global _isolated_op_event_lock, _isolated_op_event_workspaces
    global _dropped_lock, _op_event_producer, _rate_lock
    global _status_refresher, _status_refresher_lock, _status_refresher_wake
    _observation_lock = threading.Lock()
    _once_per_process_emitted = set()
    _once_per_process_lock = threading.Lock()
    _element_cache_lock = threading.RLock()
    _native_core_install_lock = threading.RLock()
    _op_event_queue = queue.Queue()
    _op_event_writer = None
    _op_event_lock = threading.Lock()
    _op_event_abandon = threading.Event()
    _isolated_op_event_lock = threading.Lock()
    _isolated_op_event_workspaces = {}
    _dropped_lock = threading.Lock()
    _op_event_producer = threading.local()
    _rate_lock = threading.Lock()
    _status_refresher = None
    _status_refresher_lock = threading.Lock()
    _status_refresher_wake = threading.Event()


os.register_at_fork(after_in_child=_reinit_after_fork_in_child)


def _refresh_status_snapshot(root: Path) -> None:
    """Rebuild the confirmed-element and ttl-override snapshot of `root`."""
    from src.storage.filesystem import shared_storage_if_ready
    from src.storage.trace_config import list_trace

    storage = shared_storage_if_ready(root, refresh=True)
    if storage is None:
        return
    confirmed = frozenset(
        s.id for s in storage.list_all() if s.status.value == "confirmed"
    )
    overrides: dict[str, list[tuple[str, int]]] = {}
    try:
        records = list_trace(root)
    except Exception:  # an unreadable store keeps the logging on for no element
        records = []
    for record in records:
        if record.get("ttl_expires_ms") is not None and record.get("level") is not None:
            overrides.setdefault(record["element"], []).append(
                (record["host"], record["ttl_expires_ms"])
            )
    _status_snapshots[str(root)] = (confirmed, overrides)


@implements("COM-2695.order_startup_recovery_first", silent=True)
def _status_refresher_loop() -> None:
    # A refresher replaced by another one (a reset of the registered thread) stops.
    while _status_refresher is threading.current_thread():
        for key in list(_status_snapshots_roots):
            try:
                from src.mcp.restart import hold_until_startup_recovery

                hold_until_startup_recovery(key)
                _refresh_status_snapshot(Path(key))
            except Exception as exc:
                _logging.getLogger(__name__).debug("status snapshot refresh: %s", exc)
        _status_refresher_wake.wait(_STATUS_SNAPSHOT_REFRESH_S)
        _status_refresher_wake.clear()


_status_snapshots_roots: set[str] = set()


@implements("COM-2596.gate_op_events_by_status", silent=True)
def note_trace_override(
    root: str | Path, element_id: str, host: str, expires_ms: int | None
) -> None:
    """Apply a set_trace record to the status snapshot of `root` at once.

    A ttl level turns logging on for a confirmed element from the set_trace
    call, not from the next refresh, so a ttl shorter than the refresh still
    applies; a level without ttl drops the host's override.
    """
    snapshot = _status_snapshots.get(str(Path(root)))
    if snapshot is None:
        return
    confirmed, overrides = snapshot
    entries = [e for e in overrides.get(element_id, ()) if e[0] != host]
    if expires_ms is not None:
        entries.append((host, expires_ms))
    _status_snapshots[str(Path(root))] = (confirmed, {**overrides, element_id: entries})


@implements("COM-2596.gate_op_events_by_status", silent=True)
def gate_op_events_by_status(
    element_id: str, root: Path, host: str | None = None
) -> bool:
    """True when a call of `element_id` writes no event below error (COM-2596).

    Only a confirmed element is gated, from a local snapshot refreshed every
    `_STATUS_SNAPSHOT_REFRESH_S` by a background thread: the call itself does no
    model lookup, stat or store write. A set_trace level with a ttl keeps logging
    on until it ends. Without a snapshot yet (first call of a root) nothing is
    gated. Events of level error and above are never gated by the caller.
    """
    global _status_refresher
    key = str(root)
    snapshot = _status_snapshots.get(key)
    if snapshot is None:
        if key not in _status_snapshots_roots:
            with _status_refresher_lock:
                _status_snapshots_roots.add(key)
                if _status_refresher is None or not _status_refresher.is_alive():
                    _status_refresher = threading.Thread(
                        target=_status_refresher_loop,
                        name="status-snapshot",
                        daemon=True,
                    )
                    _status_refresher.start()
            _status_refresher_wake.set()
        return False
    confirmed, overrides = snapshot
    if element_id not in confirmed:
        return False
    now_ms = time.time() * 1000
    return not any(
        expires > now_ms and (host is None or entry_host in (host, "default"))
        for entry_host, expires in overrides.get(element_id, ())
    )


@contextlib.contextmanager
@implements("COM-549.start_span", "COM-838", "COM-1060", silent=True)
def start_span(
    address: str,
    read_only: bool = False,
    storage_level: bool = False,
    silent: bool = False,
    *,
    project_path: str | Path | None = None,
    product_mark: bool = False,
    armed_index: int | None = None,
):
    """Open a span for a call of marked code (COM-549).

    `armed_index` is the point's dense index kept by the @implements wrapper (COM-2613):
    an error record is written only while the point's error byte is below the budget.

    `address` is a plain element id or `<element>.<operation>`. Nests under
    the caller's span and carries the journal run_id (a new one is minted when
    no run is active); makes the element id available to `emit_op_event`
    inside. Always emits op/finished or op/failed (exception re-raised) on exit
    with outcome and duration; the logger option only adds op/started.
    A read_only operation (declared, never by name) emits an event only when
    the element's trace level admits debug (COM-838). A storage-level operation
    (declared with ``storage_level``) emits one only when the trace level admits
    info, so it records nothing by default (COM-1060).

    An explicit address uses `project_path`, else the bound project's model.
    The @implements wrapper sets `product_mark` to use the product's model.




    """
    if getattr(_reading_trace_levels, "active", False):
        yield None
        return
    element_id, _, operation = address.partition(".")
    span_root = Path(project_path) if project_path is not None else _process_project
    # COM-2596: an armed ok point records whatever the status; a disarmed point of a
    # confirmed element writes no span event below error and looks nothing up.
    point = armed_index if armed_index is not None else _point_index.get(address)
    ok_armed = point is not None and bool(_armed_state[point + _OK])
    gated = (
        span_root is not None
        and not silent
        and not ok_armed
        and gate_op_events_by_status(element_id, span_root)
    )
    # COM-2589: a silent operation records no span event, so its declarations
    # (read-only, storage level) and trace levels are not looked up.
    read_only = read_only or (
        bool(operation)
        and not silent
        and not gated
        and _model_operation_read_only(
            element_id,
            operation,
            Path(project_path) if project_path is not None else None,
            product_mark=product_mark,
        )
    )
    log = _log_begin_end_enabled() and not read_only and not silent and not gated
    # COM-1060: a storage-level end event passes the level filter like any info event.
    end_level = "debug" if read_only else "info" if storage_level else None
    if span_root is None:
        # Operator change 2026-11-18 (SRC-1729 migration): a decorated operation called in a
        # process that never bound a project (deploy scripts, helpers) runs without its
        # automatic span events instead of failing the caller; an explicit emit_op_event in
        # an unbound process is still refused (REQ-010).
        yield None
        return
    span_host = (
        _recording_host(span_root, {}) if span_root is not None and not gated else None
    )
    end_trace = (
        get_trace(element_id, span_host, span_root)
        if (read_only or storage_level) and not silent and not gated
        else "trace"
    )
    parent_span_id = _span_id.get()
    run_id = _run_id.get() or uuid.uuid4().hex
    span_id = uuid.uuid4().hex
    run_token = _run_id.set(run_id)
    span_token = _span_id.set(span_id)
    parent_token = _parent_span_id.set(parent_span_id)
    element_token = _current_element.set((element_id, operation or None, product_mark))
    ids: dict[str, Any] = {
        "address": address,
        "operation": operation or None,
        "run_id": run_id,
        "span_id": span_id,
        "parent_span_id": parent_span_id,
    }
    if project_path is not None:
        ids["project_path"] = str(project_path)
    start = time.monotonic()
    try:
        # A strict model refusal at span entry must restore the caller's context.
        if log:
            emit_op_event(
                "op/started",
                "info",
                f"{address} started",
                trace_level=get_trace(element_id, span_host, span_root),
                **ids,
            )
        yield span_id
    except Exception as exc:
        if silent:  # the operation records its own subject-element event (COM-1294)
            raise
        if armed_index is not None:  # COM-2613: the error byte stops at the budget
            error_index = armed_index + _ERROR
            if _armed_state[error_index] >= _ERROR_RECORD_BUDGET:
                raise
            _armed_state[error_index] += 1
            # COM-2630: the background part normalizes the signature off the call path.
            _hand_over(
                error_index,
                error=(exc, run_id),
                origin=stamp_event_origin(operation, {}),
            )
        # Error events are always recorded, whatever the status (COM-2596).
        finish_operation_event(
            "op/failed",
            "error",
            f"{address} failed: {exc}",
            {"error": type(exc).__name__, "detail": str(exc)},
            trace_level=end_trace,
            started=start,
            error=type(exc).__name__,
            **ids,
        )
        raise
    else:
        # COM-2627: an armed ok point writes its observation; a live one disarms at once.
        if (
            not silent
            and not gated
            and (
                not ok_armed
                or point is None
                or observe_first_state(point + _OK, stamp_event_origin(operation, {}))
            )
        ):
            finish_operation_event(
                "op/finished",
                "ok",
                f"{address} finished",
                trace_level=end_trace,
                started=start,
                level=end_level,
                **ids,
            )
    finally:
        _current_element.reset(element_token)
        _parent_span_id.reset(parent_token)
        _span_id.reset(span_token)
        _run_id.reset(run_token)


# COM-2630: tables of the error records. Class and trace context indexes are 2 bytes; the
# full message and stack are kept once per signature (class index, message hash).
_exception_classes: dict[str, int] = {}
_trace_contexts: dict[str, int] = {}
_error_signatures: dict[tuple[int, int], dict[str, str]] = {}
_NORMALIZE_MESSAGE = re.compile(r"'[^']*'|\"[^\"]*\"|0x[0-9a-fA-F]+|\d+")
# Marks recorded by the consumer of the background part, by point name (COM-2629).
_trace_storage_marks: dict[str, int] = {}
# COM-2629: the live trace session of this process, named once in every batch header.
_trace_session = os.environ.get("SPEC_EDITOR_TRACE_SESSION") or uuid.uuid4().hex


def _table_index(table: dict[str, int], key: str) -> int:
    index = table.get(key)
    if index is None:
        index = table[key] = min(len(table), 0xFFFF)
    return index


@implements("COM-2630.encode_error_record", silent=True)
def normalize_error_message(message: str) -> str:
    """The message with quoted values, hex and numbers replaced, so one cause is one hash."""
    return _NORMALIZE_MESSAGE.sub(
        lambda m: "<s>" if m.group()[0] in "'\"" else "<n>", message
    ).strip()


@implements("COM-2630.encode_error_record", silent=True)
def encode_error_record(
    point_index: int,
    class_index: int,
    message_hash: int,
    context_index: int,
    typecode: str = "H",
) -> bytes:
    """An error record: point index (observation typecode), 2-byte exception class index,
    4-byte normalized-message hash, 2-byte trace context index, little-endian (COM-2630).

    """
    return struct.pack(
        f"<{typecode}HIH", point_index, class_index, message_hash, context_index
    )


def _error_record(
    index: int, exc: BaseException, context: str, typecode: str
) -> tuple[bytes, int]:
    """Normalize the signature of `exc` and keep its full message and stack once (COM-2630)."""
    import traceback

    class_index = _table_index(_exception_classes, type(exc).__name__)
    message_hash = zlib.crc32(normalize_error_message(str(exc)).encode()) & 0xFFFFFFFF
    _error_signatures.setdefault(
        (class_index, message_hash),
        {
            "class": type(exc).__name__,
            "message": str(exc),
            "stack": "".join(traceback.format_exception(exc)),
        },
    )
    context_index = _table_index(_trace_contexts, context)
    return (
        encode_error_record(index, class_index, message_hash, context_index, typecode),
        message_hash,
    )


def _record_trace_marks(marks: Mapping[str, int]) -> None:
    _trace_storage_marks.update(marks)


@implements(
    "COM-2629.run_observation_writer",
    "COM-2631.choose_index_typecode",
    "COM-2630.encode_error_record",
    "COM-2423.stamp_event_origin",
    silent=True,
)
def run_observation_writer(
    project: str | Path | None = None,
    *,
    store: Callable[[Path, list[dict[str, Any]]], None] | None = None,
    mark: Callable[[Mapping[str, int]], None] = _record_trace_marks,
) -> dict[str, Any] | None:
    """The background part, off the call path (COM-2629).

    Takes the point indexes the call path appended to the shared array, resolves each to
    element, operation, outcome and code fingerprint through the point table and code
    index, stamps the time, builds and serializes the records, writes them to the operation
    event store (`store`, default the journal's ``append_op_events``; none without a
    project), runs the consumer `mark` recording the trace-storage marks by point name, and
    normalizes error signatures (COM-2630). Build revision, host, process, trace session and
    the observation typecode go once into the batch header. None when nothing was appended.

    """
    global _observation_count
    with _observation_lock:
        count = _observation_count
        indexes = _observations[:count].tolist()
        micros = _observation_micros[:count].tolist()
        origins = _observation_origins[:count]
        typecode = _observations.typecode
        errors = list(_pending_errors)
        _pending_errors.clear()
        _observation_count = 0
    if not indexes:
        return None
    from datetime import UTC, datetime

    root = Path(project) if project is not None else _process_project
    header = {
        "build_revision": _resolve_build_revision(),
        "host": _recording_host(root, {}) if root is not None else socket.gethostname(),
        "process": os.getpid(),
        "trace_session": _trace_session,
        "typecode": typecode,
    }
    stamp = datetime.now(UTC).isoformat()
    outcomes = len(_ARMED_OUTCOMES)
    pending = iter(errors)
    records: list[dict[str, Any]] = []
    error_records: list[bytes] = []
    marks: dict[str, int] = {}
    for index, duration, origin in zip(indexes, micros, origins, strict=True):
        address = _point_table[index]
        outcome = _ARMED_OUTCOMES[index % outcomes]
        element_id, _, operation = address.partition(".")
        record: dict[str, Any] = {
            "point": index,
            "element_id": element_id,
            "operation": operation or None,
            "outcome": outcome,
            "code_fingerprint": _code_index[index // outcomes],
            "ts": stamp,
            "duration_us": duration,
            "origin": EVENT_ORIGINS[origin],
        }
        if index % outcomes == _ERROR:
            exc, context = next(pending, (None, ""))
            if exc is not None:
                encoded, message_hash = _error_record(index, exc, context, typecode)
                error_records.append(encoded)
                record["error"] = type(exc).__name__
                record["signature"] = f"{message_hash:08x}"
        records.append(record)
        marks[f"{address}:{outcome}"] = _armed_state[index]
    serialized = json.dumps(
        {
            "header": header,
            "records": records,
            "errors": [encoded.hex() for encoded in error_records],
        },
        separators=(",", ":"),
    ).encode()
    if root is not None and not (store is None and _op_store_isolated(root)):
        if store is None:
            from src.journal.store import append_op_events

            store = append_op_events
        store(
            root,
            [
                {
                    "ts": record["ts"],
                    "element_id": record["element_id"],
                    "operation": record["operation"],
                    "event": "op/failed"
                    if record["outcome"] == "error"
                    else "op/finished",
                    "level": "error" if record["outcome"] == "error" else "info",
                    "message": f"{record['element_id']}.{record['operation']} observed",
                    "outcome": record["outcome"],
                    "duration_ms": record["duration_us"] / 1000,
                    "payload": {
                        "code_fingerprint": record["code_fingerprint"],
                        **header,
                    },
                    "host": header["host"],
                    "signature": record.get("signature"),
                    "run_id": header["trace_session"],
                    # COM-2628: the origin is the level of the observation mark.
                    "origin": record["origin"],
                }
                for record in records
                if record["operation"]
            ],
        )
    mark(marks)
    return {
        "header": header,
        "records": records,
        "errors": error_records,
        "serialized": serialized,
    }


@implements("COM-2425.check_observable", "COM-2425")
def check_observable(
    element: Any, *, project_path: str | Path | None = None
) -> dict[str, Any]:
    """Flag runtime elements without a decorated operation address; never refuse or raise.

    Documents, data and configuration need shipping evidence only. With a
    project path, inspect that project's code, never the product's registry.



    """
    element_id = element if isinstance(element, str) else element.id
    attrs = getattr(element, "attributes", None)
    no_runtime = bool(isinstance(attrs, dict) and attrs.get("no_runtime"))
    runtime = (not no_runtime) and getattr(element, "element_type", None) not in {
        "document",
        "documentation",
        "data",
        "configuration",
        "config",
        "schema",
        "source",
        "decision",
        "kpi",
        "metric",
        "constant",
    }
    addresses: Iterable[str]
    if project_path is None:
        addresses = _operation_registry
    else:
        from src.code_index.bindings import held_index

        addresses = {
            address
            for address, bindings in held_index(project_path).items()
            if any(
                binding.symbol and "tests" not in Path(binding.rel_path).parts
                for binding in bindings
            )
        }
    operations = sorted(
        address
        for address in addresses
        if _ADDRESS_RE.fullmatch(address)
        and (address == element_id or address.startswith(element_id + "."))
    )
    return {
        "element_id": element_id,
        "operations": operations,
        "runtime": runtime,
        "verdict": "observable" if operations or not runtime else "unobservable",
        "reason": "decorated operations"
        if operations
        else (
            "no runtime behaviour" if not runtime else "no decorated operation address"
        ),
    }


def _load_storage_elements(storage: Any) -> tuple[Any, list[Any]]:
    """Return (storage_obj, elements) from a storage instance, path, or iterable."""
    if isinstance(storage, (str, Path)):
        from src.storage.filesystem import shared_storage

        storage = shared_storage(storage)
    if hasattr(storage, "list_all"):
        return storage, list(storage.list_all())
    return storage, list(storage)


def _relationship_targets(element: Any, role: str) -> list[str]:
    """Extract target IDs for a given relationship role from an element or summary."""
    relationships = getattr(element, "relationships", None) or {}
    targets: list[str] = []
    if isinstance(relationships, Mapping):
        for rel_role, entries in relationships.items():
            for entry in entries or ():
                entry_role = (
                    entry.get("role", rel_role)
                    if isinstance(entry, Mapping)
                    else getattr(entry, "role", rel_role)
                )
                if rel_role != role and entry_role != role:
                    continue
                target = (
                    entry.get("target")
                    if isinstance(entry, Mapping)
                    else getattr(
                        entry, "target", entry if isinstance(entry, str) else None
                    )
                )
                if isinstance(target, str) and target not in targets:
                    targets.append(target)
    return targets


def _module_tested_components(module_id: str, storage: Any) -> list[Any]:
    """Return every tested component belonging to ``module_id``, sorted by id."""
    storage_obj, elements = _load_storage_elements(storage)
    by_id = {el.id: el for el in elements}
    module = by_id.get(module_id)
    direct_members: set[str] = set()
    if module is not None:
        direct_members.update(getattr(module, "children", None) or ())
        direct_members.update(_relationship_targets(module, "consists_of"))

    components: list[Any] = []
    for element in elements:
        if getattr(element, "element_type", None) != "component":
            continue
        status = getattr(element, "status", None)
        if str(getattr(status, "value", status)) != "tested":
            continue
        parent = getattr(element, "parent", None)
        belongs = parent == module_id or (
            element.id in direct_members and parent in (None, module_id)
        )
        if not belongs:
            continue
        if hasattr(storage_obj, "read_element"):
            try:
                element = storage_obj.read_element(element.id)
            except Exception:
                pass
        components.append(element)
    components.sort(key=lambda el: el.id)
    return components


@implements("COM-3021.check_module_observable", "COM-3021")
def check_module_observable(
    module_id: str, storage: Any, *, project_path: str | Path | None = None
) -> dict[str, Any]:
    """Verify every tested component of ``module_id`` has a decorated operation address or no_runtime."""
    effective_path = (
        project_path
        if project_path is not None
        else (Path(storage) if isinstance(storage, (str, Path)) else None)
    )
    components = _module_tested_components(module_id, storage)
    observable_count = 0
    no_runtime_count = 0
    unobservable: list[str] = []
    results: dict[str, dict[str, Any]] = {}
    for component in components:
        info = check_observable(component, project_path=effective_path)
        results[component.id] = info
        if not info["runtime"]:
            no_runtime_count += 1
        elif info["verdict"] == "observable":
            observable_count += 1
        else:
            unobservable.append(component.id)
    return {
        "module_id": module_id,
        "passed": len(unobservable) == 0,
        "tested_count": len(components),
        "observable_count": observable_count,
        "no_runtime_count": no_runtime_count,
        "unobservable": unobservable,
        "results": results,
    }


def current_code_fingerprint(address: str) -> str | None:
    """The code fingerprint of a registered operation point, or None when unregistered."""
    base = _point_index.get(address)
    if base is None or base // len(_ARMED_OUTCOMES) >= len(_code_index):
        return None
    return _code_index[base // len(_ARMED_OUTCOMES)]


@implements(
    "COM-2553.derive_live_evidence",
    "COM-2553",
    "COM-2423.stamp_event_origin",
    "COM-2597.ignore_silence_of_confirmed",
    "COM-2915",
)
def derive_live_evidence(
    element: Any,
    promotion: Any,
    observations: list[Any] | None = None,
    *,
    project_path: str | Path | None = None,
    now: Any = None,
    marks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Derive confirmation, a finding or waiting from the shipped operations.

    Confirmed only when every decorated operation's ok outcome has a live mark for its
    current code fingerprint; a missing mark leaves the element waiting.

    """
    from datetime import UTC, datetime, timedelta
    from statistics import median

    def record(value):
        return value.model_dump() if hasattr(value, "model_dump") else value

    def timestamp(value):
        if isinstance(value, datetime):
            return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp

    observable = check_observable(element, project_path=project_path)
    if observable["verdict"] == "unobservable":
        return {**observable, "verdict": "unobservable"}
    waiting = {**observable, "verdict": "waiting", "expected_at": None}
    if promotion is None:
        return {**waiting, "reason": "no shipping promotion"}
    shipped = record(promotion)
    payload = shipped.get("payload") or {}
    revision = payload.get("revision") or payload.get("to_revision")
    tested_at = getattr(element, "attributes", {}).get("tested_at")
    if not revision or (tested_at and timestamp(shipped["ts"]) <= timestamp(tested_at)):
        return {**waiting, "reason": "no shipping promotion"}
    if not observable["runtime"]:
        return {**observable, "verdict": "confirmed", "promotion": shipped}
    if observations is None:
        if project_path is None:
            raise ValueError("project_path is required to read operation evidence")
        from src.config.live_signals import read_operation_history

        observations = read_operation_history(project_path, element.id)
    history = []
    for observation in observations:
        event = record(observation)
        details = event.get("payload") or {}
        operation = (
            details.get("address")
            or event.get("address")
            or details.get("operation")
            or event.get("operation")
        )
        address = (
            operation if operation and "." in operation else f"{element.id}.{operation}"
        )
        event_element = event.get("element_id")
        elements = event.get("elements") or ([event_element] if event_element else [])
        if (
            element.id not in elements
            or address not in observable["operations"]
            or event.get("kind", event.get("event")) not in {"op/finished", "op/failed"}
            or event.get("env") not in {"live", "prod"}
            or details.get("fixture")
            or event.get("origin", details.get("origin")) != "live"
            or (
                payload.get("host")
                and details.get("host", event.get("host")) != payload["host"]
            )
        ):
            continue
        history.append((address, event, details))
    current = [
        (event, details)
        for _, event, details in history
        if timestamp(event["ts"]) > timestamp(shipped["ts"])
        and (details.get("build_revision") or details.get("revision")) == revision
    ]
    failures = [
        event
        for event, _ in current
        if event.get("kind", event.get("event")) == "op/failed"
    ]
    if failures:
        return {
            **observable,
            "verdict": "finding",
            "reason": "operation failed",
            "observation": max(failures, key=lambda event: timestamp(event["ts"])),
            "promotion": shipped,
        }
    # An op/finished alone never confirms: each operation's ok outcome needs a live mark for
    # the current code fingerprint; stand, test and verification copy marks do not count.
    if marks is None:
        if project_path is None:
            marks = []
        else:
            from src.services.observation_marks import read_observation_marks

            marks = read_observation_marks(project_path, "live")
    marked = {
        (mark["element_id"], mark["operation"], mark["code_fingerprint"])
        for mark in marks
        if mark.get("level") == "live" and mark.get("outcome") == "ok"
    }

    def marked_live(address):
        fingerprint = current_code_fingerprint(address)
        operation = address.removeprefix(f"{element.id}.")
        return (
            fingerprint is not None and (element.id, operation, fingerprint) in marked
        )

    if observable["operations"] and all(map(marked_live, observable["operations"])):
        return {**observable, "verdict": "confirmed", "promotion": shipped}
    if str(getattr(element.status, "value", element.status)) == "confirmed":
        # A confirmed element's logging is gated (COM-2596): silence is no failed signal.
        return {
            **observable,
            "verdict": "confirmed",
            "reason": "silence of a confirmed element is not a failure",
            "promotion": shipped,
        }
    expected = []
    for address in observable["operations"]:
        times = sorted(
            {
                timestamp(event["ts"])
                for operation, event, _ in history
                if operation == address
                and timestamp(event["ts"]) < timestamp(shipped["ts"])
            }
        )
        if len(times) >= 2:
            interval = median((b - a).total_seconds() for a, b in zip(times, times[1:]))
            expected.append(timestamp(shipped["ts"]) + timedelta(seconds=interval))
    return {
        **waiting,
        "reason": "no call since promotion",
        "expected_at": min(expected).isoformat() if expected else None,
    }


@implements("COM-3022.plan_observability_rollout", "COM-3022")
def plan_observability_rollout(
    storage: Any, *, seed_modules: tuple[str, ...] = ("MOD-011", "MOD-001")
) -> list[str]:
    """Order modules for observability rollout, starting with dependencies of ``seed_modules``."""
    _, elements = _load_storage_elements(storage)
    modules: dict[str, Any] = {}
    for element in elements:
        if getattr(element, "element_type", None) != "module":
            continue
        status = getattr(element, "status", None)
        if str(getattr(status, "value", status)) == "deprecated":
            continue
        modules[element.id] = element

    deps: dict[str, list[str]] = {mod_id: [] for mod_id in modules}
    for mod_id, module in modules.items():
        found: set[str] = set()
        for target in _relationship_targets(module, "depends_on"):
            if target in modules and target != mod_id:
                found.add(target)
        for child_id in getattr(module, "children", None) or ():
            if child_id in modules and child_id != mod_id:
                found.add(child_id)
        parent = getattr(module, "parent", None)
        if parent in modules and parent != mod_id:
            deps[parent].append(mod_id)
        deps[mod_id].extend(found)
    for mod_id in deps:
        deps[mod_id] = sorted(set(deps[mod_id]))

    order: list[str] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(mod_id: str) -> None:
        if mod_id in visited or mod_id in visiting or mod_id not in modules:
            return
        visiting.add(mod_id)
        for dep_id in deps.get(mod_id, ()):
            visit(dep_id)
        visiting.discard(mod_id)
        visited.add(mod_id)
        order.append(mod_id)

    for seed in seed_modules:
        visit(seed)
    for mod_id in sorted(modules):
        visit(mod_id)
    return order


@implements("COM-3022.verify_module_live_marks", "COM-3022")
def verify_module_live_marks(
    module_id: str,
    storage: Any,
    promotion: Any,
    *,
    project_path: str | Path | None = None,
    observations: list[Any] | None = None,
    marks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify a module has zero unobservable tested components and post-release ok live marks."""
    effective_path = (
        project_path
        if project_path is not None
        else (Path(storage) if isinstance(storage, (str, Path)) else None)
    )
    observability = check_module_observable(
        module_id, storage, project_path=effective_path
    )
    components = _module_tested_components(module_id, storage)
    confirmed: list[str] = []
    waiting: list[str] = []
    findings: list[str] = []
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for component in components:
        evidence = derive_live_evidence(
            component,
            promotion,
            observations,
            project_path=effective_path,
            marks=marks,
        )
        evidence_by_id[component.id] = evidence
        verdict = evidence["verdict"]
        if verdict == "confirmed":
            confirmed.append(component.id)
        elif verdict == "waiting":
            waiting.append(component.id)
        elif verdict == "finding":
            findings.append(component.id)
    return {
        "module_id": module_id,
        "passed": bool(observability["passed"] and not waiting and not findings),
        "observability": observability,
        "confirmed": confirmed,
        "waiting": waiting,
        "findings": findings,
        "unobservable": observability["unobservable"],
        "evidence": evidence_by_id,
    }


MULTILANG_TRACE_LANGUAGES: frozenset[str] = frozenset(
    {"typescript", "javascript", "rust", "golang", "java", "csharp"}
)


def _normalise_trace_language(language: str) -> str:
    value = str(language or "").strip().lower()
    if value == "c#":
        value = "csharp"
    if value not in MULTILANG_TRACE_LANGUAGES:
        allowed = ", ".join(sorted(MULTILANG_TRACE_LANGUAGES))
        raise ValueError(
            f"Unsupported tracing language {language!r}; expected one of: {allowed}"
        )
    return value


@implements("COM-3159.ingest_multilang_op_event", "COM-3159", silent=True)
def ingest_multilang_op_event(
    project_path: str | Path,
    language: str,
    trace: Mapping[str, Any],
    *,
    host: str | None = None,
    origin: str = "live",
) -> dict[str, Any]:
    """Ingest one native runtime execution trace from a non-Python language into
    ``runtime/tracestorage/events.sqlite``.

    Supports ``typescript``, ``javascript``, ``rust``, ``golang``, ``java``, and
    ``C#`` (normalized to ``csharp``). Each ingested row carries ``operation``,
    ``outcome``, ``duration_ms``, ``span_id``, ``parent_span_id``, ``run_id``,
    ``level``, and ``payload`` in the unified ``op_events`` table.
    """
    import sqlite3
    from datetime import datetime

    from src.journal.models import _KIND_PATTERN
    from src.journal.store import (
        _OP_EVENTS_DDL,
        OP_EVENT_FIELDS,
        default_host,
    )
    from src.storage.store_ops import STORE_DIR, STORE_FILE
    from src.utils.log_signature import SIGNATURE_KEY, log_signature

    if not isinstance(trace, Mapping):
        raise TypeError("ingest_multilang_op_event: trace must be a mapping")
    normalized_language = _normalise_trace_language(language)
    project = Path(project_path)

    raw_element_id = trace.get("element_id")
    raw_operation = trace.get("operation")
    element_id = str(raw_element_id).strip() if raw_element_id is not None else ""
    operation = str(raw_operation).strip() if raw_operation is not None else ""
    if "." in element_id:
        element_id, _, address_op = element_id.partition(".")
        element_id = element_id.strip()
        operation = operation or address_op.strip()
    if not element_id or not operation:
        raise ValueError(
            "ingest_multilang_op_event: non-empty element_id and operation are required"
        )

    raw_outcome = trace.get("outcome")
    outcome: str | None = None
    if raw_outcome is not None and str(raw_outcome).strip() != "":
        outcome = str(raw_outcome).strip().lower()
        if outcome not in OPERATION_OUTCOMES:
            raise ValueError(
                f"ingest_multilang_op_event: invalid outcome {raw_outcome!r}; "
                f"expected one of: {', '.join(OPERATION_OUTCOMES)}"
            )

    raw_duration = trace.get("duration_ms")
    duration_ms: float | None = None
    if raw_duration is not None:
        duration_ms = float(raw_duration)
        if duration_ms < 0:
            raise ValueError(
                "ingest_multilang_op_event: duration_ms must be non-negative"
            )

    raw_level = trace.get("level")
    if raw_level is None or str(raw_level).strip() == "":
        level = _OUTCOME_LEVELS.get(outcome or "ok", "info")
    else:
        level = _normalise_level(str(raw_level))

    raw_event = trace.get("event")
    if raw_event is None or str(raw_event).strip() == "":
        event = "op/failed" if outcome == "error" else "op/finished"
    else:
        event = str(raw_event).strip()
    if not _KIND_PATTERN.match(event):
        raise ValueError(
            f"Invalid event kind {event!r}: must match '<namespace>/<name>' "
            f"(pattern {_KIND_PATTERN.pattern!r})"
        )

    raw_message = trace.get("message")
    message = (
        str(raw_message)
        if raw_message is not None and str(raw_message) != ""
        else f"{element_id}.{operation} ({normalized_language})"
    )

    revision = _resolve_build_revision()
    raw_payload = trace.get("payload")
    if isinstance(raw_payload, Mapping):
        payload: dict[str, Any] = {
            **dict(raw_payload),
            "language": normalized_language,
            "build_revision": raw_payload.get("build_revision", revision),
        }
    elif raw_payload is None:
        payload = {"language": normalized_language, "build_revision": revision}
    else:
        payload = {
            "value": raw_payload,
            "language": normalized_language,
            "build_revision": revision,
        }

    row_host = (
        host
        or (str(trace["host"]).strip() if trace.get("host") else "")
        or default_host(project)
    )
    ts = str(trace["ts"]).strip() if trace.get("ts") else datetime.now(UTC).isoformat()
    run_id = str(trace["run_id"]) if trace.get("run_id") is not None else None
    span_id = str(trace["span_id"]) if trace.get("span_id") is not None else None
    parent_span_id = (
        str(trace["parent_span_id"])
        if trace.get("parent_span_id") is not None
        else None
    )
    row_origin = str(trace.get("origin") or origin)
    signature = trace.get(SIGNATURE_KEY)
    if signature is None:
        signature = log_signature(element_id, event, message, level)

    record: dict[str, Any] = {
        "ts": ts,
        "element_id": element_id,
        "operation": operation,
        "event": event,
        "level": level,
        "message": message,
        "run_id": run_id,
        "span_id": span_id,
        "parent_span_id": parent_span_id,
        "outcome": outcome,
        "duration_ms": duration_ms,
        "payload": payload,
        "host": row_host,
        "signature": signature,
        "origin": row_origin,
    }

    if _op_store_isolated(project):
        return record

    store_path = project / STORE_DIR / STORE_FILE
    store_path.parent.mkdir(parents=True, exist_ok=True)
    serialized_payload = json.dumps(payload, default=str)
    values = tuple(
        serialized_payload if field == "payload" else record.get(field)
        for field in OP_EVENT_FIELDS
    )
    insert_sql = (
        f"INSERT INTO op_events ({', '.join(OP_EVENT_FIELDS)}) "
        f"VALUES ({', '.join('?' * len(OP_EVENT_FIELDS))})"
    )
    conn = sqlite3.connect(str(store_path), timeout=30.0)
    try:
        conn.execute(_OP_EVENTS_DDL)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS op_events_element ON op_events (element_id, seq)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS op_events_run ON op_events (run_id, seq)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS op_events_ts ON op_events (ts)")
        conn.execute(insert_sql, values)
        conn.commit()
    finally:
        conn.close()
    return record


# Finish declaring this module before validating its own marker addresses.
_declaring_tracing = False
for _ids in _pending_implementation_ids:
    _check_ids(_ids)
_pending_implementation_ids.clear()
