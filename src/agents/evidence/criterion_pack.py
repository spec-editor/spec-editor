"""COM-268: the evidence pack of one acceptance criterion, in a fixed order.

:mod:`src.agents.evidence.pack` is the pack of a *run*. This module is the pack
of a *criterion*: what the tester hands the judge when it asks whether an
element's acceptance criterion is met.

The order is the requirement, not a preference. On 2026-09-24 (SRC-BUG-090) the
pack for COM-079 was one file of CLI scaffolding and for COM-045 nothing but
build scaffolding, while the plan's own tasks named the paths and the coder's
runs had recorded ``edited_paths``/``files_changed`` all along: the pack had
been filled by ranked search alone. So the sources are collected in one fixed
order and search comes last:

1. :attr:`EvidenceSource.PLAN_TASK_PATH` — the paths the element's plan tasks
   name;
2. :attr:`EvidenceSource.RUN_CHANGED_FILE` — the files the runs of those tasks
   changed (``edited_paths``, ``files_changed``);
3. :attr:`EvidenceSource.RUN_LOG` — those runs' logs;
4. :attr:`EvidenceSource.JUDGE_NAMED_FILE` — the files a previous pass of the
   judge said it was missing (COM-270's second pass adds them here, still ahead
   of search);
5. :attr:`EvidenceSource.SEARCH` — hits from the code index, a *supplement*.

Two rules keep that order from being decorative:

- :func:`reject_search_only` — a pack whose fragments are all search hits while
  the plan named paths or the runs changed files is a build error
  (:class:`SearchOnlyEvidenceError`), and :func:`collect_criterion_evidence`
  rebuilds rather than shipping it;
- every source is filtered through the shared ignore list of COM-267
  (:mod:`src.agents.evidence.ignored_paths`) before it is ranked, so no
  vendored, built or fixture file enters the pack at any position. When that
  leaves nothing, the pack says so — :attr:`CriterionEvidence.incomplete` — and
  is never topped up with what was just removed.




"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from src.agents.evidence.ignored_paths import (
    is_ignored,
    is_text_source,
    keep_project_paths,
)
from src.tracing import implements, implements_module

implements_module("COM-267", "COM-268", "COM-657")


__all__ = [
    "COLLECTION_ORDER",
    "INCOMPLETE_NO_PROJECT_FRAGMENTS",
    "PRIMARY_SOURCES",
    "CriterionEvidence",
    "EvidenceFragment",
    "EvidenceSource",
    "SearchOnlyEvidenceError",
    "build_criterion_evidence",
    "collect_criterion_evidence",
    "read_text_evidence",
    "reject_search_only",
    "search_fragments",
]


class EvidenceSource(StrEnum):
    """Where a fragment of the criterion's pack came from."""

    VERIFICATION_PLAN = "verification_plan"
    PLAN_TASK_PATH = "plan_task_path"
    RUN_CHANGED_FILE = "run_changed_file"
    RUN_LOG = "run_log"
    JUDGE_NAMED_FILE = "judge_named_file"
    SEARCH = "search"


#: The order sources are collected in, and therefore the order the judge reads
#: them in. Search is last by definition (COM-268).
COLLECTION_ORDER: tuple[EvidenceSource, ...] = (
    EvidenceSource.VERIFICATION_PLAN,
    EvidenceSource.PLAN_TASK_PATH,
    EvidenceSource.RUN_CHANGED_FILE,
    EvidenceSource.RUN_LOG,
    EvidenceSource.JUDGE_NAMED_FILE,
    EvidenceSource.SEARCH,
)

#: The sources that are evidence *about this work*. A pack carrying none of
#: them is not a pack of this element's criterion.
PRIMARY_SOURCES: frozenset[EvidenceSource] = frozenset(
    source for source in COLLECTION_ORDER if source is not EvidenceSource.SEARCH
)

#: Why a pack is incomplete when the shared ignore list left nothing (COM-267).
INCOMPLETE_NO_PROJECT_FRAGMENTS = (
    "no project fragments after the shared ignore list; not topped up with "
    "vendored or fixture files"
)


@implements("COM-268")
class SearchOnlyEvidenceError(RuntimeError):
    """The pack came out as search hits only while project paths existed."""


@implements("COM-268")
class EvidenceFragment(BaseModel):
    """One piece of the pack: a path, where it came from, optionally its text."""

    model_config = ConfigDict(frozen=True)

    path: str
    source: EvidenceSource
    text: str = ""
    #: The index's own score, kept only so a supplement can be shown as one.
    rank: float | None = None


@implements("COM-267", "COM-268")
class CriterionEvidence(BaseModel):
    """The criterion's pack: fragments in collection order, and its honesty bit."""

    model_config = ConfigDict(frozen=True)

    element_id: str = ""
    criterion_id: str = ""
    fragments: tuple[EvidenceFragment, ...] = ()
    #: ``True`` when the pack could not be filled from project files.
    incomplete: bool = False
    incomplete_reason: str = ""
    #: COM-657: files that looked like text but could not be read or decoded.
    skipped: tuple[str, ...] = ()

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(fragment.path for fragment in self.fragments)

    @property
    def sources(self) -> tuple[EvidenceSource, ...]:
        return tuple(fragment.source for fragment in self.fragments)

    @property
    def primary_fragments(self) -> tuple[EvidenceFragment, ...]:
        """Everything that is not a search hit — the pack's real evidence."""
        return tuple(
            fragment
            for fragment in self.fragments
            if fragment.source in PRIMARY_SOURCES
        )

    @property
    def search_only(self) -> bool:
        """``True`` when search hits are all there is."""
        return bool(self.fragments) and not self.primary_fragments

    def of_source(self, source: EvidenceSource) -> tuple[EvidenceFragment, ...]:
        return tuple(
            fragment for fragment in self.fragments if fragment.source is source
        )


@implements("COM-267")
def search_fragments(hits: Iterable[Any]) -> tuple[EvidenceFragment, ...]:
    """Code-index hits as fragments, ignored directories already dropped.

    A hit is a path, or a mapping carrying ``path``/``file`` plus optionally
    ``text``/``snippet`` and ``score``/``rank`` — the shapes the code-search
    tools answer in.


    """
    fragments: list[EvidenceFragment] = []
    for hit in hits:
        if isinstance(hit, Mapping):
            path = str(hit.get("path") or hit.get("file") or "")
            text = str(hit.get("text") or hit.get("snippet") or "")
            score = hit.get("score", hit.get("rank"))
            rank = float(score) if isinstance(score, int | float) else None
        else:
            path, text, rank = str(hit), "", None
        if not path or is_ignored(path):
            continue
        fragments.append(
            EvidenceFragment(
                path=path, source=EvidenceSource.SEARCH, text=text, rank=rank
            )
        )
    return tuple(fragments)


@implements("COM-657")
def _text_paths(paths: Iterable[str]) -> tuple[str, ...]:
    """Project paths that are text sources; a binary never enters (COM-657)."""
    return tuple(path for path in keep_project_paths(paths) if is_text_source(path))


@implements("COM-657")
def read_text_evidence(root: Path, evidence: CriterionEvidence) -> CriterionEvidence:
    """Fill fragment texts; an unreadable or undecodable file is skipped, not fatal.

    The skipped paths are recorded in :attr:`CriterionEvidence.skipped`.


    """
    kept: list[EvidenceFragment] = []
    skipped: list[str] = list(evidence.skipped)
    for fragment in evidence.fragments:
        if fragment.text or fragment.source is EvidenceSource.SEARCH:
            kept.append(fragment)
            continue
        try:
            text = (root / fragment.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            skipped.append(fragment.path)
            continue
        kept.append(fragment.model_copy(update={"text": text}))
    return evidence.model_copy(
        update={"fragments": tuple(kept), "skipped": tuple(skipped)}
    )


@implements("COM-267", "COM-268")
def build_criterion_evidence(
    *,
    element_id: str = "",
    criterion_id: str = "",
    plan_task_paths: Iterable[str] = (),
    run_changed_paths: Iterable[str] = (),
    run_log_paths: Iterable[str] = (),
    judge_named_paths: Iterable[str] = (),
    search_hits: Iterable[Any] = (),
) -> CriterionEvidence:
    """The criterion's pack, collected in :data:`COLLECTION_ORDER`.

    Every source is put through the shared ignore list first (COM-267), so a
    vendored file cannot enter the pack from *any* of them — not even as a plan
    task's path. Duplicates are dropped keeping the earliest, strongest source:
    a file the plan named and the search also found is plan evidence.

    When nothing survives, the pack comes back empty and
    :attr:`~CriterionEvidence.incomplete`; it is never padded.



    """
    ordered: list[EvidenceFragment] = []
    seen: set[str] = set()

    def add(path: str, source: EvidenceSource) -> None:
        if path in seen:
            return
        seen.add(path)
        ordered.append(EvidenceFragment(path=path, source=source))

    for path in _text_paths(plan_task_paths):
        add(path, EvidenceSource.PLAN_TASK_PATH)
    for path in _text_paths(run_changed_paths):
        add(path, EvidenceSource.RUN_CHANGED_FILE)
    for path in keep_project_paths(run_log_paths):
        add(path, EvidenceSource.RUN_LOG)
    for path in _text_paths(judge_named_paths):
        add(path, EvidenceSource.JUDGE_NAMED_FILE)
    for fragment in search_fragments(search_hits):
        if fragment.path in seen:
            continue
        seen.add(fragment.path)
        ordered.append(fragment)

    fragments = tuple(ordered)
    incomplete = not fragments
    return CriterionEvidence(
        element_id=element_id,
        criterion_id=criterion_id,
        fragments=fragments,
        incomplete=incomplete,
        incomplete_reason=INCOMPLETE_NO_PROJECT_FRAGMENTS if incomplete else "",
    )


@implements("COM-268")
def reject_search_only(
    evidence: CriterionEvidence,
    *,
    plan_task_paths: Iterable[str] = (),
    run_changed_paths: Iterable[str] = (),
) -> CriterionEvidence:
    """``evidence`` back, unless it is search hits over existing project paths.

    The build error COM-268 names: the plan's tasks named paths, or the runs
    changed files, and the pack still came out as ranked search alone. The
    paths are measured *after* the shared ignore list — a plan that named only
    vendored paths named nothing this pack could carry.


    """
    project_paths = keep_project_paths(plan_task_paths) + keep_project_paths(
        run_changed_paths
    )
    if project_paths and not evidence.primary_fragments:
        raise SearchOnlyEvidenceError(
            f"criterion {evidence.element_id}#{evidence.criterion_id}: pack holds "
            f"only search fragments while {len(project_paths)} project path(s) "
            f"were known — rebuilding"
        )
    return evidence


@implements("COM-268")
def collect_criterion_evidence(
    collect: Callable[[], CriterionEvidence],
    *,
    plan_task_paths: Iterable[str] = (),
    run_changed_paths: Iterable[str] = (),
    attempts: int = 2,
) -> CriterionEvidence:
    """Collect the pack, rebuilding it once when it comes out search-only.

    ``collect`` is the caller's own collection — the one that reads the plan,
    the runs and the index. It is called again (up to ``attempts`` times) when
    :func:`reject_search_only` refuses what it produced, which is COM-268's
    «the build is considered faulty and is repeated»; if the last attempt is refused
    too, the error propagates instead of a bad pack reaching the judge.


    """
    last: SearchOnlyEvidenceError | None = None
    for _attempt in range(max(1, attempts)):
        evidence = collect()
        try:
            return reject_search_only(
                evidence,
                plan_task_paths=plan_task_paths,
                run_changed_paths=run_changed_paths,
            )
        except SearchOnlyEvidenceError as error:
            last = error
    raise last if last else SearchOnlyEvidenceError("no collection attempt was made")
