"""REQ-044: a task that touched the frontend does not close on a broken build.

Two facts about a run's changed files decide this, both computed straight
from the paths the evidence pack already carries — no shell call is needed to
know them:

* :func:`misplaced_test_files` — a test file under
  ``packages/frontend/src/pages`` is a placement violation the moment it
  exists, because Next.js treats everything under ``src/pages`` as a page and
  the static export fails at "Collecting page data" over it (SRC-BUG-105).
  This is the static check REQ-044 requires to run *before* the build, and it
  needs no build to have run to say so.
* whether :data:`FRONTEND_BUILD_COMMAND` — the reproducible Make goal REQ-044
  names — was recorded in the run log with exit code 0. A task that touched
  the frontend and never ran it, or ran it and it failed, has not shown the
  production build it is required to.

:mod:`src.agents.evidence.tester_gate` folds both into ``missing_parts``: a
frontend change that fails either is ``evidence_incomplete``, refused at the
same door as a missing test run, not closed and returned to the executor
along with everything the log recorded of the attempt.





"""

from __future__ import annotations

from collections.abc import Iterable

from src.tracing import implements, implements_module

implements_module("REQ-044", "REQ-421", "REQ-422", "REQ-426")


__all__ = [
    "FRONTEND_BUILD_COMMAND",
    "FRONTEND_PAGES_PREFIX",
    "FRONTEND_PREFIX",
    "FRONTEND_TYPECHECK_COMMAND",
    "VITEST_DURATION_FIELD",
    "VITEST_FULL_SUITE_COMMAND",
    "vitest_command",
    "touched_frontend_test_files",
    "misplaced_test_files",
    "touches_frontend",
    "SPEC_ID_MARKUP_COMMAND",
    "touches_spec_id_markup_scope",
]

#: Any changed path under this prefix makes the task's checks include the two
#: below (REQ-044).
FRONTEND_PREFIX = "packages/frontend/"

#: Next.js's pages directory: a test file left here is collected as a page,
#: not as a test.
FRONTEND_PAGES_PREFIX = "packages/frontend/src/pages/"

#: The reproducible build goal REQ-044 requires — a real Make target
#: (Makefile: ``build-frontend``), not a description of one. It depends on
#: the placement check itself, so the static check runs first and a
#: violation is caught before the build is even attempted.
FRONTEND_BUILD_COMMAND = "make build-frontend"

#: Type check of the whole package, test files included (tsconfig.json
#: includes every ``**/*.ts(x)``).
FRONTEND_TYPECHECK_COMMAND = "npx tsc --noEmit -p tsconfig.json"

_TEST_FILE_MARKERS = (".test.", ".spec.")

#: Run from ``packages/frontend``; covers both vitest projects (frontend, atlas).
VITEST_FULL_SUITE_COMMAND = "npx vitest --run"

#: Field of the ``task/verify`` journal event carrying the seconds a coder task
#: spent in vitest (REQ-422), to compare with the 34 s full-suite baseline.
VITEST_DURATION_FIELD = "vitest_seconds"

_ATLAS_PREFIX = "plugins/atlas/"

#: The REQ-006 markup check the coder done gate runs (REQ-426).
SPEC_ID_MARKUP_COMMAND = "node scripts/check-spec-id-markup.mjs"
_SPEC_ID_MARKUP_PREFIXES = ("packages/frontend/src/", "plugins/atlas/src/")
_SHARED_NAMES = ("vitest.config.", "vitest.setup.", "vitest.workspace.")
_HELPER_MARKERS = (
    "/test-utils",
    "/testUtils",
    "/__helpers__/",
    "/test-helpers",
    "/testHelpers",
)


def _is_shared_test_input(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith(_SHARED_NAMES) or any(m in path for m in _HELPER_MARKERS)


@implements("REQ-421")
def vitest_command(
    changed: Iterable[str], criteria_tests: Iterable[str] = ()
) -> str | None:
    """The vitest command a coder and the task-done gate run from ``packages/frontend``.

    ``None`` when nothing under ``packages/frontend`` or ``plugins/atlas``
    changed. The whole suite only when the vitest config, a shared setup file
    or a test helper changed; otherwise ``vitest related`` over the changed
    files plus the tests the acceptance criteria name.


    """
    paths = [p for p in changed if p.startswith((FRONTEND_PREFIX, _ATLAS_PREFIX))]
    if not paths:
        return None
    if any(_is_shared_test_input(p) for p in paths):
        return VITEST_FULL_SUITE_COMMAND
    files = [
        p[len(FRONTEND_PREFIX) :] if p.startswith(FRONTEND_PREFIX) else "../../" + p
        for p in paths
    ]
    files.extend(t for t in criteria_tests if t not in files)
    return "npx vitest related " + " ".join(files) + " --run"


@implements("REQ-044")
def touched_frontend_test_files(paths: Iterable[str]) -> tuple[str, ...]:
    """Changed frontend test files, relative to ``packages/frontend/``."""
    return tuple(
        path[len(FRONTEND_PREFIX) :]
        for path in paths
        if path.startswith(FRONTEND_PREFIX)
        and any(marker in path.rsplit("/", 1)[-1] for marker in _TEST_FILE_MARKERS)
    )


def touches_frontend(paths: Iterable[str]) -> bool:
    """Whether any of ``paths`` belongs to the frontend package."""
    return any(path.startswith(FRONTEND_PREFIX) for path in paths)


@implements("REQ-426")
def touches_spec_id_markup_scope(paths: Iterable[str]) -> bool:
    """Whether any of ``paths`` is under ``packages/frontend/src`` or ``plugins/atlas/src``."""
    return any(path.startswith(_SPEC_ID_MARKUP_PREFIXES) for path in paths)


@implements("REQ-044")
def misplaced_test_files(paths: Iterable[str]) -> tuple[str, ...]:
    """Changed paths that are test files placed under the pages directory.

    A path counts as a test file when it sits under a ``__tests__`` directory
    of the pages tree, or its filename carries a ``.test.``/``.spec.``
    marker — the same two shapes ``scripts/check-frontend-test-placement.mjs``
    looks for.


    """
    found: list[str] = []
    for path in paths:
        if not path.startswith(FRONTEND_PAGES_PREFIX):
            continue
        name = path.rsplit("/", 1)[-1]
        if "__tests__" in path.split("/") or any(
            marker in name for marker in _TEST_FILE_MARKERS
        ):
            found.append(path)
    return tuple(found)
