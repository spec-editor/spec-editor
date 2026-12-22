"""Neighbours by history: the k past attempts that looked like this task.

A new task is embedded from its ``goal`` and the titles of the elements it
touches (fastembed, from the optional ``embeddings`` extra), and matched
against the same text of every stored task record. The k nearest come back
with their outcome, the class of their failure, their cost and the arm that
ran them — the posterior "how did each arm do on work like this" that routing
reads before it picks a first step, and the past-failure feature of the
pre-start difficulty estimate (:mod:`data.task_difficulty`, COM-337).

The result is written into ``neighbours[]`` **before** the attempt starts,
next to the class key, and is frozen there with it.

Empty history is not an error: with nothing stored yet the search returns
an empty list and the task starts on its class key alone. The index is
kept in step with the store — :meth:`NeighbourIndex.add` embeds a newly
stored record, and :meth:`NeighbourIndex.refresh` re-reads the whole store.

"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from math import fsum, sqrt
from typing import Any

from src.task_data.task_record import Neighbour, TaskRecord, TaskRecordStore
from src.tracing import implements_module

implements_module("COM-091")


_logger = logging.getLogger(__name__)

#: How many neighbours are returned unless the caller asks for another number.
DEFAULT_K = 5

#: The fastembed model the index uses by default — small, local, and the
#: same one for every project, so distances stay comparable.
DEFAULT_EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"

#: Embeds a batch of texts into a batch of vectors.
Encoder = Callable[[Sequence[str]], Sequence[Sequence[float]]]

__all__ = [
    "DEFAULT_EMBEDDING_MODEL",
    "DEFAULT_K",
    "Encoder",
    "FastEmbedEncoder",
    "NeighbourIndex",
    "neighbour_text",
]


def neighbour_text(goal: str | None, element_titles: Sequence[str] = ()) -> str:
    """The text a task is embedded by: its goal plus the element titles."""

    parts = [" ".join((goal or "").split())]
    parts += [" ".join(title.split()) for title in element_titles]
    return "\n".join(part for part in parts if part)


class FastEmbedEncoder:
    """The default encoder: fastembed, loaded on first use.

    The model is built lazily so that importing this module — or using the
    index with an injected encoder — never pays for loading it.
    """

    def __init__(self, model_name: str = DEFAULT_EMBEDDING_MODEL) -> None:
        self._model_name = model_name
        self._model: Any = None  # fastembed.TextEmbedding once built

    def __call__(self, texts: Sequence[str]) -> list[list[float]]:
        if self._model is None:
            try:
                from fastembed import TextEmbedding
            except ImportError as exc:
                raise RuntimeError(
                    "Embedding search needs the optional extra: "
                    'pip install "spec-editor[embeddings]"'
                ) from exc

            self._model = TextEmbedding(model_name=self._model_name)
        embed = self._model.embed
        return [[float(x) for x in vector] for vector in embed(list(texts))]


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity, 0.0 for a zero vector or a length mismatch."""

    if len(left) != len(right):
        return 0.0
    norm = sqrt(fsum(x * x for x in left)) * sqrt(fsum(y * y for y in right))
    if norm == 0.0:
        return 0.0
    return fsum(x * y for x, y in zip(left, right, strict=True)) / norm


class NeighbourIndex:
    """kNN over the stored task records, by goal and element titles.

    Holds one vector per ``(task_id, attempt)``. Records with no text to
    embed are skipped rather than embedded as an empty string, so they
    never come back as a spurious neighbour of everything.
    """

    def __init__(
        self,
        store: TaskRecordStore,
        *,
        k: int = DEFAULT_K,
        encoder: Encoder | None = None,
    ) -> None:
        self._store = store
        self._k = k
        self._encoder: Encoder = encoder if encoder is not None else FastEmbedEncoder()
        self._vectors: dict[tuple[str, int], list[float]] = {}
        self.refresh()

    def __len__(self) -> int:
        return len(self._vectors)

    def refresh(self) -> None:
        """Bring the index in step with the store.

        Embeds every stored record that is not in the index yet, in one
        batch, and drops vectors of records that are no longer stored.
        """

        self._embed_missing(self._store.records())
        stored = {record.key for record in self._store.records()}
        for key in list(self._vectors):
            if key not in stored:
                del self._vectors[key]

    def add(self, record: TaskRecord) -> None:
        """Index one freshly stored record."""

        self._embed_missing([record])

    def _embed_missing(self, records: Iterable[TaskRecord]) -> None:
        pending: list[tuple[tuple[str, int], str]] = []
        for record in records:
            if record.key in self._vectors:
                continue
            text = neighbour_text(record.goal, record.element_titles)
            if text:
                pending.append((record.key, text))
        if not pending:
            return
        try:
            vectors = self._encoder([text for _, text in pending])
        except Exception:
            _logger.warning(
                "Embedding task records failed; index left as is.", exc_info=True
            )
            return
        for (key, _), vector in zip(pending, vectors, strict=False):
            self._vectors[key] = [float(x) for x in vector]

    def search(
        self,
        goal: str | None,
        element_titles: Sequence[str] = (),
        *,
        k: int | None = None,
        exclude_task_id: str | None = None,
    ) -> list[Neighbour]:
        """The k nearest past attempts, nearest first.

        Returns an empty list — never an error — when there is no history
        to search, when the task has no text to embed, or when the encoder
        is unavailable. Ties break on ``(task_id, attempt)`` so equal
        distances do not reorder between runs.
        """

        limit = self._k if k is None else k
        text = neighbour_text(goal, element_titles)
        if limit <= 0 or not text or not self._vectors:
            return []
        try:
            query = [float(x) for x in self._encoder([text])[0]]
        except Exception:
            _logger.warning("Embedding the query failed; no neighbours.", exc_info=True)
            return []

        scored: list[tuple[float, tuple[str, int], TaskRecord]] = []
        for record in self._store.records():
            if exclude_task_id is not None and record.task_id == exclude_task_id:
                continue
            vector = self._vectors.get(record.key)
            if vector is None:
                continue
            scored.append((_cosine(query, vector), record.key, record))
        scored.sort(key=lambda item: (-item[0], item[1]))

        return [
            Neighbour(
                task_id=record.task_id,
                attempt=record.attempt,
                outcome=record.outcome,
                failure_class=record.failure_class,
                cost_usd=record.cost_usd,
                arm=record.arm,
                similarity=similarity,
            )
            for similarity, _, record in scored[:limit]
        ]

    def attach(self, record: TaskRecord, *, k: int | None = None) -> TaskRecord:
        """``record`` with ``neighbours[]`` filled in, ready to be stored.

        Called before the attempt starts. Past attempts of the same task
        are excluded: a retry is not its own neighbour.
        """

        record.neighbours = self.search(
            record.goal,
            record.element_titles,
            k=k,
            exclude_task_id=record.task_id,
        )
        return record
