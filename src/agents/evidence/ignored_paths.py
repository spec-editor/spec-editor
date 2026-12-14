"""COM-267: the one declarative list of directories nothing indexes or judges.

A vendored bundle is not evidence about this project. When
``.vscode-test/.../workbench.desktop.main.js``, a mermaid or KaTeX bundle under
``node_modules``, or a built copy of the frontend under
``packages/frontend/.next`` reaches a ranking, it wins on sheer text volume —
and the judge of an acceptance criterion is then handed a pack made entirely of
files nobody in this project wrote. That is what happened on 2026-09-24 (see
SRC-BUG-090): every fragment came from a vendored bundle and the verdict came
back ``null``.

So the exclusion lives *here*, once, declaratively:

:data:`IGNORED_DIRECTORIES` / :data:`IGNORED_DIRECTORY_SUFFIXES`
    The directories — including the nested ``packages/frontend/.next`` and the
    ``<package>.egg-info`` shape a suffix is needed for — that are neither
    walked, indexed nor packed. One declaration, no per-caller copy and no
    per-caller ``endswith`` rule beside it to drift from.
:func:`is_ignored`
    Whether a path lies inside one of them. Segment-wise, so ``distinct/`` and
    ``outdoors/`` are project directories and only a real ``dist``/``out``
    segment is dropped.
:func:`is_ignored_dir_name`
    The same decision for a single directory name, for the consumers that
    prune a walk by ``dirnames``.
:func:`keep_project_paths` / :func:`keep_project_fragments`
    The filter applied by every consumer COM-267 names, none of which keeps a
    list of its own:

    1. the repository map — :mod:`repo_map`, the walk behind
       both the planner prompt and the task-path check;
    2. the code index — :mod:`code_index` (walk, chunker and
       annotation scan) and, on the answering side,
       :func:`filter_index_results`, wired into the code-search handlers in
       :mod:`src.agents.tools`;
    3. the acceptance judge's evidence pack —
       :mod:`src.agents.evidence.criterion_pack`;
    4. the source-fidelity path-name check —
       :mod:`analysis.skill`.

    The plugin side reaches all of this through the thin name-level view in
    :mod:`code_index.ignore_dirs`, which holds no data of
    its own.

Filtering is subtractive by construction — nothing here can *add* a path — so
an empty result after filtering means the project itself had nothing to show.
COM-267 spells out what must happen then, and :mod:`~src.agents.evidence.
criterion_pack` implements it: the pack is marked incomplete, and it is never
topped up with the vendored or fixture files that were just removed.


"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from os import PathLike
from typing import Any, TypeVar

from src.tracing import implements, implements_module

implements_module(
    "COM-267",
    "COM-1341",
    "COM-2781",
    "REQ-474",
    note="the release build's copy of the frontend; runner job output under result/",
)


__all__ = [
    "IGNORED_DIRECTORIES",
    "IGNORED_DIRECTORY_SUFFIXES",
    "filter_index_results",
    "guard_code_index_handler",
    "is_ignored",
    "is_ignored_dir_name",
    "is_text_source",
    "keep_project_fragments",
    "keep_project_paths",
    "path_parts",
]

#: Every directory whose content is vendored, built or a test fixture — the
#: shared ignore list COM-267 requires. Entries with a ``/`` match that exact
#: nesting (``packages/frontend/.next``), entries without one match a directory
#: of that name anywhere in the tree. ``logs`` is in this list per COM-267
#: AC-4 (it is a runtime output tree, not project source); the one path that
#: still needs to reach the pack from under it —
#: ``logs/llm-runs/<role>/<run_id>.jsonl`` (see :mod:`src.llm.
#: llm_run_recorder`), the project's own RUN_LOG evidence source — is passed
#: through :func:`build_criterion_evidence`'s ``run_log_paths`` as an
#: explicit, already-identified evidence source, not discovered by walking
#: or searching ``logs/``, so it does not go through :func:`keep_project_paths`.
IGNORED_DIRECTORIES: frozenset[str] = frozenset(
    {
        ".vscode-test",
        "node_modules",
        "dist",
        "out",
        "packages/frontend/.next",
        ".next",
        ".next-deploy",
        "build",
        "coverage",
        ".venv",
        "__pycache__",
        ".git",
        "test-results",
        "result",
        "playwright-report",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".deploy-snapshots",
        # operator hotfix 2026-10-22 02:24 MSK: release-check runtime state (smoke file queue grows ~2,700
        # files/day in the project root) exhausted the repo-map budget -> every plan draft refused
        ".release-check-queue",
        ".release-check",
        ".spec-editor-installation",
        ".spec-editor",
        ".blue-revisions",
        "questions.premigration",
        "logs",
        "journal",
        "runtime",
        "sources_raw",
        "aspects",
        "target",
        "egg-info",
        "fixtures",
        ".tox",
        "htmlcov",
        ".turbo",
        ".fixture",
        "venv",
        # path-level entries (COM-804): e2e run output, not code named ``runs``
        "e2e/runs",
        "e2e/replays",
        # export (src/ui/frontend_dist in the tree, ui/frontend_dist in the
        # wheel), a built bundle like packages/frontend/out
        "ui/frontend_dist",
    }
)

#: The other half of the one declarative list: directory names that are
#: ignored by what they END with, because the name carries the distribution
#: name in front of it (``spec_editor.egg-info``, ``<plugin>.
#: egg-info``). Declared here so no consumer has to keep its own
#: ``name.endswith("egg-info")`` rule beside the shared frozenset — that
#: local second rule is exactly the drift COM-267 forbids.
IGNORED_DIRECTORY_SUFFIXES: frozenset[str] = frozenset({".egg-info"})

#: :data:`IGNORED_DIRECTORIES` pre-split into the segment tuples
#: :func:`is_ignored` matches windows of a path against.
_IGNORED_SEGMENTS: tuple[tuple[str, ...], ...] = tuple(
    sorted(tuple(entry.strip("/").split("/")) for entry in IGNORED_DIRECTORIES)
)

#: The keys a code-index hit may carry its path under.
_PATH_KEYS = ("path", "file", "file_path", "filename", "relative_path")

#: The one path under the otherwise-ignored ``logs/`` tree that is itself a
#: project evidence source rather than a build/runtime output: RUN_LOG
#: records written by :mod:`src.llm.llm_run_recorder`. Named explicitly
#: rather than exempting all of ``logs/`` so COM-267 AC-4's requirement that
#: ``logs`` itself be in the shared ignore list still holds for every other
#: path under it.
_RUN_LOG_PREFIX = ("logs", "llm-runs")


def path_parts(path: str | PathLike[str]) -> tuple[str, ...]:
    """``path`` as plain segments: separators normalised, ``.`` dropped."""
    text = str(path).replace("\\", "/")
    return tuple(part for part in text.split("/") if part not in ("", "."))


@implements("COM-267")
def is_ignored_dir_name(name: str) -> bool:
    """Whether a single directory *name* is on the shared ignore list.

    The name-level view of the one list, for the consumers that prune a
    walk by ``dirnames`` rather than by full path (the repository map, the
    code indexer's annotation scan, the source-fidelity path check). Covers
    both halves of the list: an exact name in :data:`IGNORED_DIRECTORIES`
    and a name ending in one of :data:`IGNORED_DIRECTORY_SUFFIXES`.


    """
    if name in IGNORED_DIRECTORIES:
        return True
    return any(name.endswith(suffix) for suffix in IGNORED_DIRECTORY_SUFFIXES)


@implements("COM-267")
def is_ignored(path: str | PathLike[str]) -> bool:
    """Whether ``path`` lies inside one of :data:`IGNORED_DIRECTORIES`.

    Matched on whole segments: ``packages/frontend/.next/static/x.js`` is
    ignored, ``src/distribution/plan.py`` is not. A segment matching one of
    :data:`IGNORED_DIRECTORY_SUFFIXES` (``spec_editor.egg-info``) counts the
    same, so the suffix half of the list holds here too.


    """
    parts = path_parts(path)
    if not parts:
        return False
    if parts[: len(_RUN_LOG_PREFIX)] == _RUN_LOG_PREFIX:
        return False
    if any(
        part.endswith(suffix) for part in parts for suffix in IGNORED_DIRECTORY_SUFFIXES
    ):
        return True
    for segments in _IGNORED_SEGMENTS:
        width = len(segments)
        for start in range(len(parts) - width + 1):
            if parts[start : start + width] == segments:
                return True
    return False


#: The suffixes of the files the code index reads, and the only ones the judge is
#: shown (COM-657).
SOURCE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".js", ".jsx"})


@implements("COM-657")
def is_text_source(path: str | PathLike[str]) -> bool:
    """Whether ``path`` is a text source by the code index's own check."""
    parts = path_parts(path)
    if not parts:
        return False
    name = parts[-1]
    dot = name.rfind(".")
    return dot > 0 and name[dot:] in SOURCE_SUFFIXES and not is_ignored(path)


@implements("COM-267")
def keep_project_paths(paths: Iterable[str | PathLike[str]]) -> tuple[str, ...]:
    """``paths`` without the ignored ones, order and duplicates preserved."""
    return tuple(str(path) for path in paths if not is_ignored(path))


_FragmentT = TypeVar("_FragmentT")


@implements("COM-267")
def keep_project_fragments(
    fragments: Iterable[_FragmentT],
    path_of: Callable[[_FragmentT], str | PathLike[str]],
) -> tuple[_FragmentT, ...]:
    """``fragments`` whose path survives :func:`is_ignored`, in order.

    The pack's side of the shared list: whatever a fragment is — a model, a
    mapping, a ranked search hit — only its path decides, and the decision is
    the same one the index makes.


    """
    return tuple(
        fragment for fragment in fragments if not is_ignored(path_of(fragment))
    )


def _hit_path(hit: Any) -> str:
    """The path a code-index hit names, or ``""`` when it names none."""
    if isinstance(hit, Mapping):
        for key in _PATH_KEYS:
            value = hit.get(key)
            if isinstance(value, str) and value:
                return value
        return ""
    if isinstance(hit, str):
        return hit
    for key in _PATH_KEYS:
        value = getattr(hit, key, None)
        if isinstance(value, str) and value:
            return value
    return ""


@implements("COM-267")
def filter_index_results(result: Any) -> Any:
    """A code-index answer with every hit from an ignored directory removed.

    The index side of the shared list. Applied to what a code-search tool
    returns rather than to how any one indexer walks the tree, so the guarantee
    holds for every ranking the index can produce, including a semantic one
    that scores a vendored bundle highest.

    Shapes seen from the code tools: a list of hits, or a mapping carrying them
    under ``results``/``matches``/``files``/``hits``. A hit that names no path
    is left alone — there is nothing to judge it by.


    """
    if isinstance(result, Mapping):
        filtered = dict(result)
        for key in ("results", "matches", "files", "hits", "fragments"):
            value = filtered.get(key)
            if isinstance(value, Sequence) and not isinstance(value, str | bytes):
                filtered[key] = [
                    hit
                    for hit in value
                    if not (_hit_path(hit) and is_ignored(_hit_path(hit)))
                ]
        return filtered
    if isinstance(result, Sequence) and not isinstance(result, str | bytes):
        return [
            hit for hit in result if not (_hit_path(hit) and is_ignored(_hit_path(hit)))
        ]
    return result


@implements("COM-267")
def guard_code_index_handler(handler: Callable[..., Any]) -> Callable[..., Any]:
    """``handler`` with :func:`filter_index_results` over whatever it answers.

    How a plugin-owned code-search handler (``search_code``,
    ``search_semantic``, ``search_symbol``, ``get_file_tree``) is made to obey
    the shared list without the plugin having to know about it: the wrapper is
    what :mod:`src.agents.tools` registers. Sync and coroutine handlers both
    work — an awaitable result is filtered after it is awaited.


    """

    def guarded(*args: Any, **kwargs: Any) -> Any:
        result = handler(*args, **kwargs)
        if hasattr(result, "__await__"):

            async def awaited() -> Any:
                return filter_index_results(await result)

            return awaited()
        return filter_index_results(result)

    return guarded
