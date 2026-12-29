"""COM-2565: the operations of an element as one list (code decorators + model)."""

from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from src.storage.models import Element
from src.tracing import implements

ORIGIN_CODE = "code"
ORIGIN_MODEL = "model"
ORIGIN_PLANNED = "planned"


@implements("COM-2565", "COM-2565.build_operation_list")
def build_operation_list(
    element: Element, code_addresses: Iterable[str] | None
) -> list[dict[str, Any]]:
    """Operations of `element`, each name once, each entry with its ``origin``.

    `code_addresses` are the ``<ID>.<operation>`` addresses bound by
    ``@implements`` in code (None = code unknown). A name found in code is
    ``code`` (the name comes from the decorator; the model entry only adds
    description, pre/post-conditions and invariants). A model-declared
    operation absent from code is ``planned`` when code was scanned, ``model``
    when code is unknown (None).
    """
    prefix = f"{element.id}."
    in_code = sorted(
        {
            a[len(prefix) :]
            for a in code_addresses or ()
            if a.startswith(prefix) and a[len(prefix) :]
        }
    )
    declared: dict[str, Mapping[str, Any]] = {}
    raw = (element.attributes or {}).get("operations")
    for op in raw if isinstance(raw, list) else []:
        name = str(op.get("name") or "").strip() if isinstance(op, Mapping) else ""
        if name:
            declared.setdefault(name, op)
    result: list[dict[str, Any]] = []
    for name in in_code:
        entry = {
            k: v
            for k, v in declared.get(name, {}).items()
            if k not in ("name", "inputs", "outputs")
        }
        signature = (
            code_addresses.get(prefix + name) or {}
            if isinstance(code_addresses, Mapping)
            else {}
        )
        result.append({"name": name, **entry, **signature, "origin": ORIGIN_CODE})
    missing = ORIGIN_PLANNED if code_addresses is not None else ORIGIN_MODEL
    for name, op in declared.items():
        if name not in in_code:
            result.append({**op, "name": name, "origin": missing})
    return result


def operation_names(element: Element, code_addresses: Iterable[str] | None) -> set[str]:
    """Names of the one operation list of `element`."""
    return {op["name"] for op in build_operation_list(element, code_addresses)}


@implements("COM-2565", "COM-1055")
def code_operation_addresses(
    project_root: Any,
    *,
    element_id: str | None = None,
    marker_index: Mapping[str, list[Any]] | None = None,
) -> dict[str, dict[str, Any]] | None:
    """Every ``<ID>.<operation>`` address bound by ``@implements`` in the project's code.

    Read from the held marker index (COM-1055): only files whose mtime or size
    changed are parsed again; no time-based cache. None when the root is unknown.
    When ``element_id`` is given, only addresses for that element are returned.
    """
    if marker_index is None:
        if not project_root or not Path(project_root).is_dir():
            return None
        from src.code_index.bindings import held_index  # noqa: PLC0415

        marker_index = held_index(project_root)

    prefix = f"{element_id}." if element_id else None
    result: dict[str, dict[str, Any]] = {}
    for address, rows in marker_index.items():
        if prefix is not None:
            if not address.startswith(prefix):
                continue
        elif "." not in address:
            continue
        signature: dict[str, Any] = {}
        for row in rows:
            if row.inputs or row.output:
                signature = {
                    "inputs": list(row.inputs),
                    "outputs": [row.output] if row.output else [],
                }
                break
        result[address] = signature
    return result
