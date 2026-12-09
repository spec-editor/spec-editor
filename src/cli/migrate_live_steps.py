"""One-off journalled migration of live steps under deprecated scenarios (COM-2042).

``spec-editor migrate live-steps``: every non-deprecated step whose parent
scenario is deprecated is moved to the live scenario that replaced it, or
deprecated together with the parent when no live scenario replaced it.
Journalled as ``model/live_steps_migrated`` — REQ-010's migration exception.



"""

from collections.abc import Callable
from pathlib import Path

from src.storage.filesystem import shared_storage
from src.storage.models import ElementStatus
from src.tracing import emit_op_event, implements, implements_module

implements_module("COM-2042", "COM-2042.migrate_live_steps")


EmitFn = Callable[[str, str], None]

# Deprecated scenario -> {step: live scenario that took over that step's behaviour}.
# Any other live step of these scenarios is deprecated with its parent.
REPLACEMENTS: dict[str, dict[str, str]] = {
    # coverage is now `spec-editor coverage` (DSC-016): leaves + @implements scan
    "DSC-036": {"STE-050": "DSC-016", "STE-051": "DSC-016"},
    # the SSE client of the extension is the flow DSC-024 describes
    "DSC-025": {"STE-036": "DSC-024"},
}
DEPRECATED_SCENARIOS = (
    "DSC-001", "DSC-002", "DSC-003", "DSC-018", "DSC-021",
    "DSC-023", "DSC-025", "DSC-027", "DSC-030", "DSC-036",
)  # fmt: skip
MIGRATED_KIND = "model/live_steps_migrated"
ACTOR = "migrate:live-steps"


@implements("COM-2042.migrate_live_steps")
def migrate_live_steps(project_path: Path, *, dry_run: bool, emit: EmitFn) -> int:
    """Move or deprecate each live step of the deprecated scenarios."""
    storage = shared_storage(project_path)
    summaries = {s.id: s for s in storage.list_all()}
    plan: dict[str, str | None] = {}
    for scenario in DEPRECATED_SCENARIOS:
        for summary in summaries.values():
            if summary.parent != scenario or summary.status == ElementStatus.DEPRECATED:
                continue
            target = REPLACEMENTS.get(scenario, {}).get(summary.id)
            if target is not None and (
                target not in summaries
                or summaries[target].status == ElementStatus.DEPRECATED
            ):
                target = None
            plan[summary.id] = target
    if not plan:
        emit("SKIP", "live steps — none under a deprecated scenario")
        return 0
    if dry_run:
        for step_id, target in sorted(plan.items()):
            emit(
                "WOULD",
                f"live steps — {step_id}: "
                + (f"move to {target}" if target else "deprecate"),
            )
        return len(plan)

    moved: dict[str, str] = {}
    deprecated: list[str] = []
    for step_id, target in sorted(plan.items()):
        step = storage.read_element(step_id)
        old_parent = step.parent
        if target:
            step.parent = target
            for entry in step.relationships.get("refines", []):
                if entry.target == old_parent:
                    entry.target = target
            moved[step_id] = target
        else:
            step.status = ElementStatus.DEPRECATED
            deprecated.append(step_id)
        storage.write_element(step, dedupe_by_title=False, actor=ACTOR)
        if target:
            assert old_parent is not None
            for rel in ("consists_of",):
                old = storage.read_element(old_parent)
                old.relationships[rel] = [
                    e for e in old.relationships.get(rel, []) if e.target != step_id
                ]
                storage.write_element(old, dedupe_by_title=False, actor=ACTOR)
        emit(
            "OK",
            f"live steps — {step_id}: "
            + (f"moved to {target}" if target else "deprecated"),
        )
    emit_op_event(
        MIGRATED_KIND,
        "info",
        MIGRATED_KIND,
        {"moved": moved, "deprecated": deprecated},
        project_path=str(project_path),
        elements=sorted(plan),
        element_id="COM-2042",
        delivery=True,
        operation=MIGRATED_KIND,
        outcome="ok",
    )
    return len(plan)
