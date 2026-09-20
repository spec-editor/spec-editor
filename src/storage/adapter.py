"""Abstract storage interface (StorageAdapter)."""

from abc import ABC, abstractmethod

from src.storage.models import Element, ElementSummary


class StorageAdapter(ABC):
    """Requirements element storage interface.

    Allows replacing file storage with a database without changing agent code.
    """

    @abstractmethod
    def read_element(self, element_id: str) -> Element:
        """Read a full element by ID."""
        ...

    @abstractmethod
    def write_element(self, element: Element, dedupe_by_title: bool = True) -> None:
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
        """
        ...

    @abstractmethod
    def delete_element(self, element_id: str) -> None:
        """Delete an element by ID."""
        ...

    @abstractmethod
    def list_aspect(self, aspect_name: str, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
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
    def find_related(self, element_id: str) -> list[ElementSummary]:
        """Find all elements related to this one."""
        ...

    @abstractmethod
    def search(self, query: str, offset: int = 0, limit: int = 0) -> list[ElementSummary]:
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
