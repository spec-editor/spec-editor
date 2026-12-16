"""Dry-run storage adapter — reads from real project, writes to temp dir."""

import traceback
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from src.storage.adapter import StorageAdapter
from src.storage.filesystem import element_to_summary, shared_storage
from src.storage.models import Element, ElementSummary, WriteResult
from src.tracing import emit_op_event, implements


@implements("REQ-005")
class DryRunStorage(StorageAdapter):
    """Storage that writes to a temp directory while reading from the real project.

    Used by spec-editor run --dry-run to test agent output without
    modifying the real specification.
    """

    def __init__(self, project_path: Path, output_dir: Path) -> None:
        try:
            self._read_storage = shared_storage(project_path)
            self._write_storage = shared_storage(output_dir)
        except Exception:
            emit_op_event(
                "dry_run/init_failed",
                "error",
                "dry_run_init_failed",
                {
                    "project_path": str(project_path),
                    "output_dir": str(output_dir),
                    "traceback": traceback.format_exc(),
                },
                element_id="REQ-005",
                operation="dry_run_init_failed",
                outcome="error",
            )
            raise
        self._output_dir = output_dir
        emit_op_event(
            "dry_run/init",
            "info",
            "dry_run_init",
            {"project_path": str(project_path), "output_dir": str(output_dir)},
            element_id="REQ-005",
            operation="dry_run_init",
            outcome="ok",
        )

    # ------------------------------------------------------------------
    # Read operations — delegate to real storage
    # ------------------------------------------------------------------

    def read_element(self, element_id: str) -> Element:
        # First try the write storage (newly created elements)
        if self._write_storage.exists(element_id):
            emit_op_event(
                "dry_run/read_from_write",
                "debug",
                "dry_run_read_from_write",
                {"element_id": element_id},
                element_id="REQ-005",
                operation="dry_run_read_from_write",
            )
            return self._write_storage.read_element(element_id)
        emit_op_event(
            "dry_run/read_from_real",
            "debug",
            "dry_run_read_from_real",
            {"element_id": element_id},
            element_id="REQ-005",
            operation="dry_run_read_from_real",
        )
        return self._read_storage.read_element(element_id)

    def list_aspect(
        self, aspect_name: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        real = {s.id: s for s in self._read_storage.list_aspect(aspect_name)}
        temp = {s.id: s for s in self._write_storage.list_aspect(aspect_name)}
        real.update(temp)
        result = list(real.values())
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        emit_op_event(
            "dry_run/list_aspect",
            "debug",
            "dry_run_list_aspect",
            {"aspect": aspect_name, "count": len(result)},
            element_id="REQ-005",
            operation="dry_run_list_aspect",
        )
        return result

    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        real = {s.id: s for s in self._read_storage.list_all()}
        temp = {s.id: s for s in self._write_storage.list_all()}
        real.update(temp)
        result = list(real.values())
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        emit_op_event(
            "dry_run/list_all",
            "debug",
            "dry_run_list_all",
            {"count": len(result)},
            element_id="REQ-005",
            operation="dry_run_list_all",
        )
        return result

    def find_related(self, element_id: str) -> list[ElementSummary]:
        try:
            element = self.read_element(element_id)
        except KeyError:
            return []

        related_ids: set[str] = set()
        if element.parent:
            related_ids.add(element.parent)
        related_ids.update(element.children)
        for entries in element.relationships.values():
            for entry in entries:
                related_ids.add(entry.target)
        related_ids.update(element.derived_from)
        related_ids.update(element.covered_by)

        result: list[ElementSummary] = []
        for rid in related_ids:
            try:
                el = self.read_element(rid)
                result.append(element_to_summary(el))
            except KeyError:
                pass

        emit_op_event(
            "dry_run/find_related",
            "debug",
            "dry_run_find_related",
            {"element_id": element_id, "count": len(result)},
            element_id="REQ-005",
            operation="dry_run_find_related",
        )
        return result

    def count_all(self) -> int:
        """Total element count (merged from both storages)."""
        return len(self.list_all())

    def count_aspect(self, aspect_name: str) -> int:
        """Element count for a specific aspect (merged, deduplicated by ID)."""
        real = {s.id for s in self._read_storage.list_aspect(aspect_name)}
        temp = {s.id for s in self._write_storage.list_aspect(aspect_name)}
        return len(real | temp)

    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        real = {s.id: s for s in self._read_storage.search(query)}
        temp = {s.id: s for s in self._write_storage.search(query)}
        real.update(temp)
        result = list(real.values())
        if offset:
            result = result[offset:]
        if limit:
            result = result[:limit]
        emit_op_event(
            "dry_run/search",
            "debug",
            "dry_run_search",
            {"query": query, "count": len(result)},
            element_id="REQ-005",
            operation="dry_run_search",
        )
        return result

    def get_element_path(self, element_id: str) -> str | None:
        if self._write_storage.exists(element_id):
            return self._write_storage.get_element_path(element_id)
        return self._read_storage.get_element_path(element_id)

    @implements("COM-3018", "COM-3018.element_location")
    def element_location(self, element_id: str) -> str | None:
        if self._write_storage.exists(element_id):
            return self._write_storage.element_location(element_id)
        return self._read_storage.element_location(element_id)

    @implements("COM-3018", "COM-3018.model_revision")
    def model_revision(self) -> str:
        return (
            f"{self._read_storage.model_revision()}:"
            f"{self._write_storage.model_revision()}"
        )

    @implements("COM-3018", "COM-3018.list_by_type")
    def list_by_type(self, aspect_name: str, element_type: str) -> list[ElementSummary]:
        real = {
            s.id: s for s in self._read_storage.list_by_type(aspect_name, element_type)
        }
        temp = {
            s.id: s for s in self._write_storage.list_by_type(aspect_name, element_type)
        }
        real.update(temp)
        return [real[eid] for eid in sorted(real)]

    @implements("COM-3018", "COM-3018.subtree_ids")
    def subtree_ids(self, roots: str | Iterable[str]) -> set[str]:
        root_set = {roots} if isinstance(roots, str) else set(roots)
        if not root_set:
            return set()
        by_parent: dict[str, list[str]] = {}
        for summary in self.list_all():
            if summary.parent:
                by_parent.setdefault(summary.parent, []).append(summary.id)
        found, pending = set(root_set), list(root_set)
        while pending:
            for child in by_parent.get(pending.pop(), ()):
                if child not in found:
                    found.add(child)
                    pending.append(child)
        return found

    def exists(self, element_id: str) -> bool:
        exists = self._read_storage.exists(element_id) or self._write_storage.exists(
            element_id
        )
        emit_op_event(
            "dry_run/exists",
            "debug",
            "dry_run_exists",
            {"element_id": element_id, "exists": exists},
            element_id="REQ-005",
            operation="dry_run_exists",
        )
        return exists

    # ------------------------------------------------------------------
    # Write operations — only to temp storage
    # ------------------------------------------------------------------

    def write_element(
        self,
        element: Element,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
    ) -> WriteResult:
        emit_op_event(
            "dry_run/write_element",
            "info",
            "dry_run_write_element",
            {"element_id": element.id, "title": element.title},
            element_id="REQ-005",
            operation="dry_run_write_element",
            outcome="ok",
        )
        try:
            return self._write_storage.write_element(
                element,
                dedupe_by_title=dedupe_by_title,
                id_prefix=id_prefix,
                intent=intent,
                actor=actor,
                run_id=run_id,
            )
        except Exception:
            emit_op_event(
                "dry_run/write_element_failed",
                "error",
                "dry_run_write_element_failed",
                {"element_id": element.id, "traceback": traceback.format_exc()},
                element_id="REQ-005",
                operation="dry_run_write_element_failed",
                outcome="error",
            )
            raise

    def allocate_id(self, prefix: str) -> str:
        """Reserve the next free id for ``prefix``, accounting for ids that
        already exist in the real project as well as ones written so far
        into the temp output dir — reserved in the write storage so two
        calls in the same dry run never collide.
        """
        real_nums = [
            int(s.id.split("-")[-1])
            for s in self._read_storage.list_all()
            if s.id.startswith(f"{prefix}-") and s.id.split("-")[-1].isdigit()
        ]
        with self._write_storage._rebuild_lock:
            self._write_storage._reserved_ids.update(
                f"{prefix}-{n:03d}" for n in real_nums
            )
            return self._write_storage._allocate_id(prefix)

    def delete_element(self, element_id: str) -> None:
        if self._write_storage.exists(element_id):
            emit_op_event(
                "dry_run/delete_element",
                "info",
                "dry_run_delete_element",
                {"element_id": element_id},
                element_id="REQ-005",
                operation="dry_run_delete_element",
                outcome="ok",
            )
            try:
                self._write_storage.delete_element(element_id)
            except Exception:
                emit_op_event(
                    "dry_run/delete_element_failed",
                    "error",
                    "dry_run_delete_element_failed",
                    {"element_id": element_id, "traceback": traceback.format_exc()},
                    element_id="REQ-005",
                    operation="dry_run_delete_element_failed",
                    outcome="error",
                )
                raise

    # ------------------------------------------------------------------
    # Dry-run specific
    # ------------------------------------------------------------------

    def _rebuild_index(self) -> None:
        """Rebuild internal indexes in both storages.

        Called by list_all_elements tool to pick up disk changes
        from external tools (reengineer CLI, etc.).
        """
        self._read_storage._rebuild_index()
        self._write_storage._rebuild_index()

    def refresh_if_changed(self) -> bool:
        """Refresh both wrapped storages from disk if either changed.

        Cheap fingerprint-gated equivalent of ``_rebuild_index`` above —
        delegates to each wrapped storage's own ``refresh_if_changed`` when
        it exposes one (both ``_read_storage`` and ``_write_storage`` are
        ``FilesystemStorage`` instances, which always do).
        """
        changed = False
        for storage in (self._read_storage, self._write_storage):
            refresh = getattr(storage, "refresh_if_changed", None)
            if callable(refresh) and refresh():
                changed = True
        return changed

    @property
    def output_dir(self) -> Path:
        return self._output_dir
