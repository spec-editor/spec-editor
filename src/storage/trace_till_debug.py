"""MOD-011.trace_till_debug: from a failure with a ``trace_id`` to evidence.

Raises the element's trace level to debug on a host for a limited ``ttl``
(COM-569 ``set_trace``), and — once the failure has been reproduced —
returns the inputs and outputs of the run's operations (COM-571
``runtime_trace``) and attaches them to the SRC-BUG element or
``contract_drift`` remark. The level returns to the element default by
itself when the ``ttl`` expires (COM-569 ``get_trace``).


"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from src.mcp.runtime_tools import query_runtime, runtime_trace
from src.storage.trace_config import set_trace
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-572")


if TYPE_CHECKING:
    from src.storage.adapter import StorageAdapter


@implements("COM-572", "COM-572.trace_till_debug")
def trace_till_debug(
    project_path: str | Path,
    *,
    element: str | None = None,
    host: str | None = None,
    ttl: float,
    trace_id: str | None = None,
    storage: StorageAdapter | None = None,
    attach_to: str | None = None,
) -> dict[str, Any]:
    """Raise ``element`` to debug on ``host`` for ``ttl`` seconds.

    From a failure with ``trace_id`` or ``element``, builds the sequence of
    elements and operations (``chain``). Without ``trace_id`` only the level
    is raised unless ``attach_to`` is given, in which case partial evidence is
    attached noting that the failure was not reproduced. With ``trace_id`` the
    run's operation inputs and outputs are read via ``runtime_trace`` and,
    when ``attach_to`` (a SRC-BUG or ``contract_drift`` remark id) is given,
    stored in that element's ``trace_evidence`` attribute without retries or
    blocking the caller.
    """
    clean_element = (
        element.strip() if isinstance(element, str) and element.strip() else None
    )
    clean_host = host.strip() if isinstance(host, str) and host.strip() else None
    clean_trace_id = (
        trace_id.strip() if isinstance(trace_id, str) and trace_id.strip() else None
    )

    operations: list[dict[str, Any]] = []
    chain: list[dict[str, Any]] = []
    missing: list[str] = []
    trace_error: str | None = None

    if clean_trace_id is not None:
        try:
            trace = runtime_trace(project_path, trace_id=clean_trace_id)
        except Exception as exc:  # never block the caller
            trace = {"error": str(exc)}
        if "error" in trace:
            trace_error = f"runtime_trace: {trace['error']}"
        else:
            operations = list(trace.get("operations") or [])
            chain = _chain_from_operations(operations, fallback_element=clean_element)
            if clean_element is None:
                clean_element = next(
                    (
                        step["element"]
                        for step in chain
                        if isinstance(step.get("element"), str) and step["element"]
                    ),
                    None,
                )
    elif clean_element is not None:
        chain = _chain_from_element(project_path, clean_element, storage)

    level_set: str | None = "debug"
    if clean_host is None:
        level_set = None
        missing.append("host undefined")
    else:
        known_hosts = _known_host_ids(project_path, storage)
        if known_hosts and clean_host not in known_hosts:
            level_set = None
            missing.append(f"unknown host: {clean_host}")
        elif clean_element is None:
            level_set = None
            missing.append("element undefined")
        else:
            targets = list(
                dict.fromkeys(
                    el
                    for el in (clean_element, *(step.get("element") for step in chain))
                    if isinstance(el, str) and el
                )
            )
            for target_el in targets:
                try:
                    raised = set_trace(
                        project_path,
                        element=target_el,
                        host=clean_host,
                        level="debug",
                        ttl=ttl,
                    )
                except Exception as exc:  # never block the caller
                    raised = {"error": str(exc)}
                if "error" in raised:
                    level_set = None
                    missing.append(f"set_trace: {raised['error']}")
                    break

    if trace_error is not None:
        missing.append(trace_error)
    elif clean_trace_id is None and (attach_to is not None or bool(missing)):
        missing.append("trace_id not set: failure not reproduced")

    result: dict[str, Any] = {
        "element": clean_element,
        "host": clean_host,
        "level": level_set,
        "ttl": ttl,
        "operations": operations,
        "chain": chain,
    }
    if clean_trace_id is not None:
        result["trace_id"] = clean_trace_id
    if missing:
        result["evidence_missing"] = "; ".join(missing)

    clean_attach_to = (
        attach_to.strip() if isinstance(attach_to, str) and attach_to.strip() else None
    )
    if clean_attach_to is not None:
        attach_storage = _resolve_model_storage(project_path, storage)
        if attach_storage is None:
            result["attach_error"] = "storage unavailable"
        else:
            try:
                target = attach_storage.read_element(clean_attach_to)
                evidence: dict[str, Any] = {
                    "trace_id": clean_trace_id,
                    "operations": operations,
                    "chain": chain,
                }
                if missing:
                    evidence["evidence_missing"] = result["evidence_missing"]
                target.attributes["trace_evidence"] = evidence
                attach_storage.write_element(target, dedupe_by_title=False)
                result["attached_to"] = clean_attach_to
                try:
                    emit_op_event(
                        "trace/evidence-attached",
                        "info",
                        "trace/evidence-attached",
                        {
                            "bug_id": clean_attach_to,
                            "element": clean_element,
                            "host": clean_host,
                            "trace_id": clean_trace_id,
                            "operation_count": len(operations),
                            "evidence_missing": bool(missing),
                        },
                        project_path=project_path,
                        elements=[clean_attach_to],
                        element_id="COM-572",
                        delivery=True,
                        operation="trace_till_debug",
                    )
                except Exception:
                    pass
            except Exception as exc:
                result["attach_error"] = str(exc)
    return result


def _chain_from_operations(
    operations: list[dict[str, Any]],
    *,
    fallback_element: str | None = None,
) -> list[dict[str, Any]]:
    return [
        {
            "element": op.get("element_id") or fallback_element,
            "operation": op.get("operation"),
        }
        for op in operations
    ]


def _chain_from_element(
    project_path: str | Path,
    element_id: str,
    storage: StorageAdapter | None,
) -> list[dict[str, Any]]:
    """Build an element/operation sequence from ``element_id``'s trace or model."""
    try:
        queried = query_runtime(project_path, element=element_id, limit=50)
        events = list(queried.get("events") or []) if isinstance(queried, dict) else []
        if events:
            latest_run_id = next(
                (str(ev["run_id"]) for ev in reversed(events) if ev.get("run_id")),
                None,
            )
            run_events = events
            if latest_run_id is not None:
                full_run = query_runtime(project_path, run_id=latest_run_id, limit=200)
                if isinstance(full_run, dict) and full_run.get("events"):
                    run_events = list(full_run["events"])
            return [
                {
                    "element": ev.get("element_id") or ev.get("element") or element_id,
                    "operation": ev.get("operation") or ev.get("event"),
                }
                for ev in run_events
            ]
    except Exception:
        pass

    model_storage = _resolve_model_storage(project_path, storage)
    if model_storage is not None:
        try:
            el_obj = model_storage.read_element(element_id)
            declared_ops = el_obj.attributes.get("operations")
            if isinstance(declared_ops, list) and declared_ops:
                chain: list[dict[str, Any]] = []
                for item in declared_ops:
                    op_name = item.get("name") if isinstance(item, dict) else str(item)
                    if op_name:
                        chain.append({"element": element_id, "operation": op_name})
                return chain
        except Exception:
            pass
    return []


def _resolve_model_storage(
    project_path: str | Path,
    storage: StorageAdapter | None,
) -> StorageAdapter | None:
    if storage is not None:
        return storage
    try:
        from src.storage.filesystem import cached_shared_storage, shared_storage

        cached = cached_shared_storage(project_path)
        if cached is not None:
            return cached
        root = Path(project_path)
        if (root / "aspects").is_dir():
            return shared_storage(root)
    except Exception:
        return None
    return None


def _known_host_ids(
    project_path: str | Path,
    storage: StorageAdapter | None,
) -> set[str]:
    model_storage = _resolve_model_storage(project_path, storage)
    if model_storage is None:
        return set()
    try:
        return {
            s.id
            for s in model_storage.list_all()
            if getattr(s, "element_type", None) == "host"
        }
    except Exception:
        return set()


#: Debug window opened when a task goes blocked or a verify fails.
FAILURE_TRACE_TTL = 900.0
FAILURE_TRACE_HOST = "dev"


def _resolve_failure_host(
    project_path: str | Path,
    host: str | None,
    storage: StorageAdapter | None = None,
) -> str | None:
    if host is not None:
        return host
    env_host = (os.environ.get("SPEC_EDITOR_HOST") or "").strip()
    if env_host:
        return env_host
    known_hosts = _known_host_ids(project_path, storage)
    try:
        from src.journal.store import DEFAULT_HOST, default_host

        resolved = default_host(Path(project_path))
        if resolved and resolved != DEFAULT_HOST:
            if not known_hosts or resolved in known_hosts:
                return resolved
    except Exception:
        pass
    if known_hosts:
        for hid in sorted(known_hosts):
            if hid.lower().endswith("-local"):
                return hid
        return sorted(known_hosts)[0]
    return FAILURE_TRACE_HOST


@implements("COM-572", "COM-572.trace_till_debug")
def raise_debug_on_failure(
    project_path: str | Path,
    element_id: str | None,
    trace_id: str | None = None,
    *,
    host: str | None = None,
    storage: StorageAdapter | None = None,
    attach_to: str | None = None,
) -> dict[str, Any]:
    """Raise ``element_id`` to debug with a ``ttl`` after a blocked task or a
    failed verify, so the reproduction leaves a ``runtime_trace``.
    """
    return trace_till_debug(
        project_path,
        element=element_id,
        host=_resolve_failure_host(project_path, host, storage=storage),
        ttl=FAILURE_TRACE_TTL,
        trace_id=trace_id,
        storage=storage,
        attach_to=attach_to,
    )
