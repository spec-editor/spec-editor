"""Abstract storage interface (StorageAdapter)."""

import contextlib
from abc import ABC, abstractmethod
from collections.abc import Iterable
from typing import Literal

from src.storage.models import Element, ElementSummary, WriteResult
from src.tracing import implements


class StorageAdapter(ABC):
    """Requirements element storage interface.

    Allows replacing file storage with a database without changing agent code.
    """

    def parent_update_lock(self) -> contextlib.AbstractContextManager:
        """Held around a read-modify-write of a parent element, so concurrent
        child creations do not overwrite each other's ``children`` entry
        (COM-515). Storages without concurrent writers need no lock."""
        return contextlib.nullcontext()

    @abstractmethod
    def read_element(self, element_id: str) -> Element:
        """Read a full element by ID."""
        ...

    @abstractmethod
    def write_element(
        self,
        element: Element,
        dedupe_by_title: bool = True,
        id_prefix: str | None = None,
        intent: Literal["create", "update"] | None = None,
        actor: str | None = None,
        run_id: str | None = None,
    ) -> WriteResult:
        """Create or update an element.

        Args:
            dedupe_by_title: When True (default) and this is a new element
                (no existing id match), a title collision within the same
                aspect merges into the existing element instead of creating
                a new one — see ``FilesystemStorage.write_element``. Pass
                False for system-created elements with their own unique,
                caller-assigned ids (e.g. plugin-owned element kinds),
                where a same-titled sibling is a legitimate new element,
                not a duplicate to merge away.
            id_prefix: When given, storage assigns the new element's id
                itself (any id the caller set is ignored) — the single
                "max + 1" issuance point for the whole model, computed and
                reserved atomically with the write. See
                ``FilesystemStorage.write_element``.
            intent: The caller's declared intent, executed as declared and
                never inferred from the index. ``"create"`` rejects a taken
                id (``ElementIdConflictError``); ``"update"`` of an id no
                element answers to raises ``ElementNotFoundForUpdateError``.
                Implied ``"create"`` by ``id_prefix``. A create merged by
                title returns the existing id with ``merged=True``. See
                ``FilesystemStorage.write_element``.
            actor: Who makes the write. Required when the write changes an
                existing element's status (``StatusChangeActorMissingError``
                otherwise); journaled with ``run_id`` on the transition.
            run_id: The run the write belongs to, journaled with ``actor``.
        """
        ...

    @abstractmethod
    def delete_element(self, element_id: str) -> None:
        """Delete an element by ID."""
        ...

    @abstractmethod
    def allocate_id(self, prefix: str) -> str:
        """Reserve and return the next free id for ``prefix`` (e.g. ``"MOD"``).

        The single "max + 1" issuance point for the whole model — the same
        one ``write_element(id_prefix=...)`` uses internally — exposed so a
        caller that needs the id before it can write the element (e.g. to
        reference it from a sibling being created in the same call) never
        has to compute it itself. See ``FilesystemStorage._allocate_id`` /
        COM-446.
        """
        ...

    @abstractmethod
    def list_aspect(
        self, aspect_name: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        """Get a list of all elements in an aspect (summary form).

        Args:
            aspect_name: Name of the aspect
            offset: Number of results to skip (0 = no skip)
            limit: Max results to return (0 = no limit)
        """
        ...

    @abstractmethod
    def list_all(self, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
        """Get a list of all project elements (summary form).

        Args:
            offset: Number of results to skip (0 = no skip)
            limit: Max results to return (0 = no limit)
        """
        ...

    @abstractmethod
    @implements("COM-3018", "COM-3018.list_by_type")
    def list_by_type(self, aspect_name: str, element_type: str) -> list[ElementSummary]:
        """Summaries of one aspect's elements of one type, sorted by id."""
        ...

    @abstractmethod
    @implements("COM-3018", "COM-3018.model_revision")
    def model_revision(self) -> str:
        """Return the current opaque revision token for the model."""
        ...

    @abstractmethod
    @implements("COM-3018", "COM-3018.subtree_ids")
    def subtree_ids(self, roots: str | Iterable[str]) -> set[str]:
        """Return ``roots`` plus every descendant ID reachable via parent links."""
        ...

    @abstractmethod
    @implements("COM-3018", "COM-3018.element_location")
    def element_location(self, element_id: str) -> str | None:
        """Return the backend-specific location of an element, or None if absent."""
        ...

    def get_summaries(self, element_ids: Iterable[str]) -> dict[str, ElementSummary]:
        """The summaries of the given ids; an id with no element is left out."""
        wanted = set(element_ids)
        return {s.id: s for s in self.list_all() if s.id in wanted}

    @abstractmethod
    def find_related(self, element_id: str) -> list[ElementSummary]:
        """Find all elements related to this one."""
        ...

    @abstractmethod
    def search(
        self, query: str, offset: int = 0, limit: int = 0
    ) -> list[ElementSummary]:
        """Full-text search across elements.

        Args:
            query: Search string
            offset: Number of results to skip (0 = no skip)
            limit: Max results to return (0 = no limit)
        """
        ...

    @abstractmethod
    def get_element_path(self, element_id: str) -> str | None:
        """Get the file path of an element by ID (for debugging)."""
        ...

    def get_element_paths(self) -> dict[str, str]:
        """``{element_id: file path}`` for every element, in one call (COM-2128)."""
        return {
            s.id: path for s in self.list_all() if (path := self.get_element_path(s.id))
        }

    def count_all(self) -> int:
        """Get total element count without loading summaries (scalability)."""
        return len(self.list_all())

    @abstractmethod
    def count_aspect(self, aspect_name: str) -> int:
        """Get element count for a specific aspect without loading summaries."""
        ...

    @abstractmethod
    def exists(self, element_id: str) -> bool:
        """Check if an element exists."""
        ...

    def batch_write(self):
        """Context manager around a batch of ``write_element`` calls.

        Default: no-op. ``FilesystemStorage`` takes the project lock and
        refreshes its index once for the whole batch (COM-923).
        """
        return contextlib.nullcontext()

    def refresh_if_changed(self) -> bool:
        """Refresh any cached index from disk if it has changed.

        Default no-op for adapters that don't maintain an in-memory index
        (e.g. a database-backed adapter where reads always hit fresh
        state). Adapters that do cache an index from disk (see
        ``FilesystemStorage``) override this with a cheap fingerprint
        check so callers can pick up external disk changes without paying
        for a full rebuild on every call.

        Returns:
            True if a refresh/rebuild was performed, False otherwise.
        """
        return False
