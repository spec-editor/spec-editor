"""Import OpenSLO service-level objectives into the ``metrics`` aspect."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.storage.filesystem import FilesystemStorage
from src.storage.models import Element, ElementStatus, Provenance
from src.tracing import implements, implements_module

implements_module("COM-562")


@dataclass
class OpenSloImportReport:
    """Summary of one ``import_openslo`` call."""

    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    #: dry run only: titles of the elements the import would create
    would_create: list[str] = field(default_factory=list)


def _slo_target_value(spec: dict[str, Any]) -> str:
    """Best-effort textual target value from an OpenSLO ``SLO`` spec.

    OpenSLO expresses the target under ``objectives[].target`` (ratio SLOs)
    or ``objectives[].targetPercent``; either is rendered verbatim as a
    string since the ``target`` attribute on ``gauge`` is free-text.
    """
    objectives = spec.get("objectives") or []
    for objective in objectives:
        if "target" in objective:
            return str(objective["target"])
        if "targetPercent" in objective:
            return f"{objective['targetPercent']}%"
    return ""


def _iter_openslo_slos(documents: list[dict[str, Any]]):
    """Yield ``(name, spec)`` for every OpenSLO document of kind ``SLO``."""
    for doc in documents:
        if not isinstance(doc, dict) or doc.get("kind") != "SLO":
            continue
        metadata = doc.get("metadata") or {}
        name = metadata.get("name")
        spec = doc.get("spec") or {}
        if name:
            yield name, spec


def _origin(openslo_path: Path, slo_name: str) -> str:
    """Stable provenance string identifying one imported SLO.

    Reused on every re-import of the same file to find the gauge that was
    created from this exact SLO, regardless of any manual edits made to it
    since.
    """
    return f"openslo:{openslo_path}:{slo_name}"


@implements("COM-562", "COM-598")
def import_openslo(
    storage: FilesystemStorage, openslo_path: Path, *, dry_run: bool = False
) -> OpenSloImportReport:
    """Import an OpenSLO description as ``gauge`` elements of the ``metrics``
    aspect.

    Each SLO becomes (or updates) one ``gauge`` element carrying its name,
    the metric it measures (``metric_name``) and its target value
    (``target``); the element's ``provenance.source`` records which OpenSLO
    file and SLO it came from, so a repeat import of the same file updates
    those same elements instead of duplicating them. Elements of the
    ``metrics`` aspect that were not created by this importer (no matching
    ``openslo:`` provenance) are left untouched.

    With ``dry_run`` nothing is written: ``would_create`` names the titles of
    the elements that would be created, ``updated`` the ids that would change.
    """
    try:
        documents = list(yaml.safe_load_all(openslo_path.read_text(encoding="utf-8")))
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        raise ValueError(
            f"{openslo_path} is not an OpenSLO file: {exc}; supported formats: openslo"
        ) from exc
    if not any(
        isinstance(d, dict) and str(d.get("apiVersion", "")).startswith("openslo/")
        for d in documents
    ):
        raise ValueError(
            f"{openslo_path} is not an OpenSLO file (no apiVersion); "
            "supported formats: openslo"
        )

    existing_by_origin: dict[str, str] = {}
    for summary in storage.list_aspect("metrics"):
        if summary.element_type != "gauge":
            continue
        full = storage.read_element(summary.id)
        if full.provenance and full.provenance.source.startswith("openslo:"):
            existing_by_origin[full.provenance.source] = summary.id

    report = OpenSloImportReport()
    for name, spec in _iter_openslo_slos(documents):
        origin = _origin(openslo_path, name)
        service = spec.get("service", "")
        indicator = spec.get("indicatorRef") or spec.get("indicator", {}).get(
            "metadata", {}
        ).get("name", "")
        target = _slo_target_value(spec)
        description = spec.get("description", "")

        existing_id = existing_by_origin.get(origin)
        if dry_run:
            if existing_id:
                report.updated.append(existing_id)
            else:
                report.would_create.append(name)
            continue
        if existing_id:
            existing = storage.read_element(existing_id)
            storage.write_element(
                existing.model_copy(
                    update={
                        "title": name,
                        "content": description,
                        "attributes": {
                            **existing.attributes,
                            "metric_type": "gauge",
                            "metric_name": indicator or name,
                            "target": target,
                            "labels": service,
                        },
                    }
                )
            )
            report.updated.append(existing_id)
            continue

        element = Element(
            aspect="metrics",
            element_type="gauge",
            id="",
            title=name,
            content=description,
            status=ElementStatus.DRAFT,
            provenance=Provenance(source=origin),
            attributes={
                "metric_type": "gauge",
                "metric_name": indicator or name,
                "target": target,
                "labels": service,
            },
        )
        storage.write_element(element, id_prefix="GAU", dedupe_by_title=False)
        report.created.append(element.id)

    return report
