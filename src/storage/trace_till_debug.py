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

from src.mcp.runtime_tools import runtime_trace
from src.storage.trace_config import set_trace
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-572")


if TYPE_CHECKING:
    from src.storage.adapter import StorageAdapter


@implements("COM-572", "COM-572.trace_till_debug")
def trace_till_debug(
    project_path: str | Path,
    *,
    element: str,
    host: str,
    ttl: float,
    trace_id: str | None = None,
    storage: StorageAdapter | None = None,
    attach_to: str | None = None,
) -> dict[str, Any]:
    """Raise ``element`` to debug on ``host`` for ``ttl`` seconds.

    Without ``trace_id`` only the level is raised (call again after the
    failure is reproduced). With ``trace_id`` the run's operation inputs and
    outputs are returned, and when ``attach_to`` (a SRC-BUG or
    ``contract_drift`` remark id) and ``storage`` are given they are stored
    in that element's ``trace_evidence`` attribute.



    """
    result: dict[str, Any] = {
        "element": element,
        "host": host,
        "level": "debug",
        "ttl": ttl,
    }
    missing: list[str] = []
    try:
        raised = set_trace(
            project_path, element=element, host=host, level="debug", ttl=ttl
        )
    except Exception as exc:  # never block the caller
        raised = {"error": str(exc)}
    if "error" in raised:
        result["level"] = None
        missing.append(f"set_trace: {raised['error']}")

    if trace_id:
        result["trace_id"] = trace_id
        try:
            trace = runtime_trace(project_path, trace_id=trace_id)
        except Exception as exc:
            trace = {"error": str(exc)}
        if "error" in trace:
            fallback_ops: list[dict[str, Any]] = []
            try:
                from src.journal.store import is_unified_store, query_unified_op_events

                if is_unified_store(project_path):
                    q = query_unified_op_events(project_path, element=element, limit=25)
                    for ev in list(q.get("events") or []):
                        ev_payload = (
                            ev.get("payload")
                            if isinstance(ev.get("payload"), dict)
                            else {}
                        )
                        inputs = ev_payload.get("inputs")
                        outputs = ev_payload.get("outputs")
                        fallback_ops.append(
                            {
                                "element_id": ev.get("element_id")
                                or ev.get("element")
                                or element,
                                "operation": ev.get("operation")
                                or ev.get("event")
                                or ev.get("kind"),
                                "ts": ev.get("ts"),
                                "outcome": ev.get("outcome"),
                                "inputs": inputs,
                                "outputs": outputs,
                                "data_missing": inputs is None and outputs is None,
                            }
                        )
            except Exception:
                fallback_ops = []
            if fallback_ops:
                result["operations"] = fallback_ops
                result["chain"] = [
                    {"element": op["element_id"], "operation": op["operation"]}
                    for op in fallback_ops
                ]
            else:
                missing.append(f"runtime_trace: {trace['error']}")
                result["operations"] = []
                result["chain"] = []
        else:
            result["operations"] = trace["operations"]
            result["chain"] = [
                {"element": op["element_id"], "operation": op["operation"]}
                for op in trace["operations"]
            ]
    elif not missing:
        return result
    else:
        missing.append("trace_id not set: failure not reproduced")

    if missing:
        result["evidence_missing"] = "; ".join(missing)

    if attach_to and storage is not None and trace_id:
        try:
            target = storage.read_element(attach_to)
            evidence: dict[str, Any] = {
                "trace_id": trace_id,
                "operations": result["operations"],
            }
            if missing:
                evidence["evidence_missing"] = result["evidence_missing"]
            target.attributes["trace_evidence"] = evidence
            storage.write_element(target, dedupe_by_title=False)
            result["attached_to"] = attach_to
            try:
                emit_op_event(
                    "trace/evidence-attached",
                    "info",
                    "trace/evidence-attached",
                    {
                        "bug_id": attach_to,
                        "element": element,
                        "host": host,
                        "trace_id": trace_id,
                        "operation_count": len(result["operations"]),
                        "evidence_missing": bool(missing),
                    },
                    project_path=project_path,
                    elements=[attach_to],
                    element_id="COM-572",
                    delivery=True,
                    operation="trace_till_debug",
                )
            except Exception:
                pass
        except Exception as exc:
            result["attach_error"] = str(exc)
    return result


#: Debug window opened when a task goes blocked or a verify fails.
FAILURE_TRACE_TTL = 900.0
FAILURE_TRACE_HOST = "dev"


def _resolve_failure_host(project_path: str | Path, host: str | None) -> str:
    if host:
        return host
    env_host = os.environ.get("SPEC_EDITOR_HOST")
    if env_host:
        return env_host
    try:
        from src.journal.store import default_host

        return default_host(Path(project_path)) or FAILURE_TRACE_HOST
    except Exception:
        return FAILURE_TRACE_HOST


@implements("COM-572", "COM-572.trace_till_debug")
def raise_debug_on_failure(
    project_path: str | Path,
    element_id: str,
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
        host=_resolve_failure_host(project_path, host),
        ttl=FAILURE_TRACE_TTL,
        trace_id=trace_id,
        storage=storage,
        attach_to=attach_to,
    )
