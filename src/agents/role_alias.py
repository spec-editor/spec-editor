"""Input-only role alias map for the coordinator rename (REQ-167).



``project-manager`` -> ``delivery-coordinator`` and ``analyst-manager`` ->
``analysis-coordinator``. The old names are accepted on input only (config,
CLI arguments, ``manager_action`` ``role=`` payloads) and mapped to the
canonical name; nothing writes an old name. Journal-keyed projections use
:func:`fold_role` so the old and the new name are one role; the stored
journal is never rewritten. Delete this module and its tests after the
release (REQ-167 item 4).
"""

from __future__ import annotations

from collections.abc import Mapping
from threading import Lock
from typing import Any

from src.tracing import implements_module

implements_module("REQ-167")


ROLE_ALIASES: dict[str, str] = {
    "project-manager": "delivery-coordinator",
    "analyst-manager": "analysis-coordinator",
}

_noted: set[str] = set()
_note_lock = Lock()


class UnknownRoleError(ValueError):
    """The role is neither canonical nor an alias."""


def fold_role(role: str) -> str:
    """Pure fold for projections: old and new name are one role."""
    return ROLE_ALIASES.get(role, role)


def _note_once(old: str, new: str, source: str, project_path: Any = None) -> None:
    with _note_lock:
        if _noted:
            return
        _noted.add(old)
    from src.tracing import emit_op_event

    emit_op_event(
        "config/deprecated-name",
        "info",
        "config/deprecated-name",
        {"old": old, "canonical": new, "source": source},
        project_path=project_path,
        element_id="REQ-167",
        operation="note_once",
        delivery=True,
        outcome="ok",
    )


def canonical_role(
    role: str, known: Any = None, *, source: str = "input", project_path: Any = None
) -> str:
    """Map an input role to its canonical name.

    ``known`` is the collection of canonical roles; when given, a role that
    is neither in it nor an alias raises :class:`UnknownRoleError`.
    One ``config/deprecated-name`` journal note is emitted per process,
    shared by both old names and every input source.
    """
    new = ROLE_ALIASES.get(role)
    if new is not None:
        _note_once(role, new, source, project_path)
        return new
    if known is not None and role not in known:
        raise UnknownRoleError(
            f"unknown role {role!r}: not a canonical role "
            f"and not an alias ({', '.join(sorted(ROLE_ALIASES))})"
        )
    return role


def canonical_role_keys(
    data: Mapping[str, Any], *, source: str, project_path: Any = None
) -> dict[str, Any]:
    """Copy an input mapping with canonical keys; an explicit new key wins.

    Precedence is independent of YAML order. Mapping each config layer
    separately keeps the normal local-over-shared precedence intact.
    """
    out: dict[str, Any] = {}
    for role, value in data.items():
        name = canonical_role(role, source=source, project_path=project_path)
        if name == role or name not in data:
            out[name] = value
    return out


def fold_state_key(key: str) -> str:
    """Fold a role-keyed state key (``agent:<role>``, ``task:<role>-<hash>``)."""
    for prefix in ("agent:", "task:"):
        if key.startswith(prefix):
            rest = key[len(prefix) :]
            for old, new in ROLE_ALIASES.items():
                if rest == old or rest.startswith(old + "-"):
                    return prefix + new + rest[len(old) :]
    return key


def fold_state_keys(data: dict[str, Any]) -> dict[str, Any]:
    """Fold keys of a persisted pause/hold/standing-answer map; a key already
    written under the canonical name wins over the old one."""
    out: dict[str, Any] = {}
    for k, v in data.items():
        nk = fold_state_key(k) if isinstance(k, str) else k
        if nk != k and nk in data:
            continue
        out[nk] = v
    return out


def adopt_legacy_queue_dirs(tasks_dir: Any) -> list[str]:
    """Move file-queue state written under an old role name to the canonical
    role directory, renaming ``<old>-<hash>`` task ids. In-flight
    (``in_progress``) entries move back to ``pending`` so a canonical worker
    claims and finishes them. Returns the adopted task ids.
    """
    import json
    from pathlib import Path

    base = Path(tasks_dir)
    adopted: list[str] = []
    for old, new in ROLE_ALIASES.items():
        src_root = base / old
        if not src_root.is_dir():
            continue
        for sub in ("pending", "in_progress", "done"):
            src_dir = src_root / sub
            if not src_dir.is_dir():
                continue
            dst_dir = base / new / ("pending" if sub == "in_progress" else sub)
            dst_dir.mkdir(parents=True, exist_ok=True)
            for f in sorted(src_dir.glob("*.json")):
                tid = f.stem
                new_tid = new + tid[len(old) :] if tid.startswith(old + "-") else tid
                target = dst_dir / f"{new_tid}.json"
                if target.exists():
                    continue
                try:
                    data = json.loads(f.read_text())
                    if isinstance(data, dict):
                        if data.get("task_id") == tid:
                            data["task_id"] = new_tid
                        if data.get("role") == old:
                            data["role"] = new
                        target.write_text(json.dumps(data))
                    else:
                        f.replace(target)
                        continue
                    f.unlink()
                except (OSError, ValueError):
                    continue
                if sub != "done":
                    adopted.append(new_tid)
        _note_once(old, new, "queue-state")
    return adopted
