"""Open-core traceability checks over the declared links of the model.

``verify_traceability`` walks the whole model (source -> requirement ->
component and the other aspects); ``verify_implements`` checks the
``implements`` links of the implementation elements. Both read only the
element summaries — no code index, no source files, no plugin.



"""

from typing import Any

from src.storage.adapter import StorageAdapter
from src.tracing import implements_module

implements_module("COM-1950", "COM-1951")


_MAX_GAPS = 200


def _gap(kind: str, element_id: str, target: str, message: str, severity: str) -> dict:
    return {
        "kind": kind,
        "element_id": element_id,
        "target": target,
        "severity": severity,
        "message": message,
    }


def _links(summary: Any) -> list[tuple[str, str]]:
    """Every declared (link type, target id) of one element summary."""
    out: list[tuple[str, str]] = []
    for link_type, entries in (summary.relationships or {}).items():
        out.extend((link_type, e.target) for e in entries)
    out.extend(("derived_from", t) for t in summary.derived_from or [])
    out.extend(("covered_by", t) for t in summary.covered_by or [])
    return out


def _broken_links(summaries: list[Any], known: set[str]) -> list[dict]:
    gaps = []
    for s in summaries:
        for link_type, target in _links(s):
            if target not in known:
                gaps.append(
                    _gap(
                        "broken_link",
                        s.id,
                        target,
                        f"{s.id} --{link_type}--> {target}: target does not exist",
                        "error",
                    )
                )
    return gaps


def _report(total: int, gaps: list[dict], **extra: Any) -> dict:
    return {
        "passed": not any(g["severity"] == "error" for g in gaps),
        "total_elements": total,
        "gap_count": len(gaps),
        "gaps": gaps[:_MAX_GAPS],
        **extra,
    }


async def verify_traceability_tool(
    storage: StorageAdapter, code_dir: str = "", language: str = ""
) -> dict:
    """Report broken links and untraced elements across all aspects.

    ``code_dir`` and ``language`` are accepted and ignored: the check reads
    declared links only.
    """
    storage.refresh_if_changed()
    summaries = [s for s in storage.list_all() if str(s.status) != "deprecated"]
    known = {s.id for s in storage.list_all()}
    gaps = _broken_links(summaries, known)

    source_ids = {s.id for s in summaries if s.aspect == "sources"}
    implemented: set[str] = set()
    for s in summaries:
        if s.aspect == "implementation":
            implemented.update(
                e.target for e in (s.relationships or {}).get("implements", [])
            )
    used_sources: set[str] = set()
    traced = 0
    for s in summaries:
        if s.aspect in ("sources", "implementation"):
            continue
        used_sources.update(t for t in s.derived_from or [] if t in source_ids)
        if s.derived_from:
            traced += 1
        else:
            gaps.append(
                _gap(
                    "no_source",
                    s.id,
                    "",
                    f"{s.id} has no derived_from link to a source",
                    "warning",
                )
            )
    return _report(
        len(summaries),
        gaps,
        sources=len(source_ids),
        sources_unused=len(source_ids - used_sources),
        traced=traced,
        implemented=len(implemented),
    )


async def verify_implements_tool(
    storage: StorageAdapter,
    code_dir: str = "",
    file_path: str = "",
    element_id: str = "",
) -> dict:
    """Check that implementation elements declare resolvable ``implements`` links.

    ``element_id`` limits the check to one element; otherwise every element
    of the implementation aspect is checked. ``code_dir`` and ``file_path``
    are accepted and ignored.
    """
    storage.refresh_if_changed()
    all_summaries = storage.list_all()
    known = {s.id for s in all_summaries}
    if element_id:
        if element_id not in known:
            return {"error": f"Element with ID '{element_id}' not found"}
        checked = [s for s in all_summaries if s.id == element_id]
    else:
        checked = [
            s
            for s in all_summaries
            if s.aspect == "implementation" and str(s.status) != "deprecated"
        ]
    gaps = []
    implemented = 0
    for s in checked:
        targets = [e.target for e in (s.relationships or {}).get("implements", [])]
        if not targets:
            gaps.append(
                _gap(
                    "no_implements",
                    s.id,
                    "",
                    f"{s.id} declares no implements link",
                    "warning",
                )
            )
        for target in targets:
            if target in known:
                implemented += 1
            else:
                gaps.append(
                    _gap(
                        "broken_link",
                        s.id,
                        target,
                        f"{s.id} --implements--> {target}: target does not exist",
                        "error",
                    )
                )
    return _report(len(checked), gaps, implemented=implemented)
