# SRC-BUG-937 verification

Run from `packages/e2e`:

```sh
npm run test:bug937 -- E1
```

Replace `E1` with the required point. `bug937-coverage.mjs` lists the exact
spec files for each point; it anchors file names and accepts no grep filter.
Use `--list` to inspect collection, or `--workers=1` for serial execution.
E9 runs the complete e2e project.

The selectors match absolute spec paths, so another file with the same basename
cannot enter a point's run. A missing named file fails before Playwright starts;
it cannot silently reduce a point to its remaining files. Grep filters and a
different Playwright project are rejected.

Check these file sets against real Playwright collection from `packages/e2e`:

```sh
npm run test:bug937-coverage
```

This checks E1–E8 independently and E9 against every spec in the e2e project.
Collection does not execute browser tests or establish the release percentage.
E9's acceptance remains the 95 % judge over `make test-e2e` and the stated
reasons for any remaining failures.

The corresponding per-point commands, run from the repository root, are:

```sh
# E1
packages/e2e/run.sh --no-report s52-interaction-diagram.spec.ts s65-interaction-scenario-auto.spec.ts
# E2
packages/e2e/run.sh --no-report s31-main-screen.spec.ts run-axis-switcher.spec.ts run-dynamic.spec.ts run-image-lifecycle-single-tablist.spec.ts s25-element-view-axis-screenshots.spec.ts
# E3
packages/e2e/run.sh --no-report s01-trace-map.spec.ts s53-aspect-views.spec.ts atlas-e2e-migration.spec.ts run-image-trace.spec.ts s89-register-view-replace.spec.ts
# E4: Run × Text
packages/e2e/run.sh --no-report run-text-log.spec.ts
# E5
packages/e2e/run.sh --no-report s33-aspect-overview.spec.ts s43-aspect-overview-drawn.spec.ts s53-aspect-views.spec.ts
# E6: «Hold to talk»
packages/e2e/run.sh --no-report atlas-host-toolbar-theme-menu.spec.ts
# E7
packages/e2e/run.sh --no-report s58-axis-matrix.spec.ts s58-axis-matrix-placement.spec.ts
# E8
packages/e2e/run.sh --no-report s66-inbox-audience-groups.spec.ts s70-inbox-row-anatomy.spec.ts s71-inbox-row-detail.spec.ts s84-operator-on-duty-proposal.spec.ts s90-coordinator-rename.spec.ts
```

| Point | Collected tests | Spec files |
| --- | ---: | ---: |
| E1 | 25 | 2 |
| E2 | 50 | 5 |
| E3 | 13 | 5 |
| E4 | 12 | 1 |
| E5 | 10 | 3 |
| E6 | 21 | 1 |
| E7 | 41 | 2 |
| E8 | 12 | 5 |
| E9 | 677 | 171 |

E3 and E5 both include `s53-aspect-views.spec.ts`, as requested. E1–E8
cover 23 distinct spec files. These counts are collection results, not passes.

## Changes under test

- Interaction exposes the current scenario as a visible read-only field; the
  tree remains the scenario picker.
- The sidebar reserves room for every matrix column. Main-screen checks use
  the centre panel and the slim toolbar, replacing removed layout selectors.
- `view=overview` opens WID-081 through an explicit Overview tile alongside
  Atlas Model and Traces. Overview checks use that tile; runtime trace checks
  use the Run × Image container. A registration probe uses a distinct view id
  instead of attempting to register the already installed Atlas id again.
- The runtime event log mounts independently of the summary aggregate.
- The toolbar microphone stays visible before permission; denied permission
  or an unavailable speech provider disables it and explains why.
- Inbox checks identify the team chip independently of the handled chip.
- Matrix checks retain assertions for geometry and hit testing, and follow
  the current Inbox selection, fixed view slots and persistent release arrows.

## Verification on 2026-10-26

- 129 targeted frontend tests passed in 14 files, including new rendered
  component checks for scenario changes, overview selection, independent log
  loading, microphone availability and independent Inbox filters.
- TypeScript checking and the production frontend build passed. The frontend
  build used `.next-bug937` to avoid replacing the shared `.next`.
- The Atlas Vite plugin bundle built successfully, including the voice change.
- Every E1–E8 command collected exactly its named files; the complete suite
  collected 671 tests in 171 files.
- All 13 coverage checks passed: actual per-point collection, full-suite
  collection, refusal of missing files and refusal of coverage-changing options.
- Browser execution is **blocked**, before any test starts:
  `E2E_SETUP_FAILED: ... listen EPERM ... 127.0.0.1` (runner exit 87).
  This environment prohibits loopback listeners. E1–E8 browser results,
  screenshot comparisons and E9's 95% release threshold remain unverified.
  No screenshot baseline or requirement was changed to conceal a failure.

The saved one-worker run has failures in 50 additional spec files outside
E1–E8. Their current browser results cannot be inferred from component tests
or collection. E9 must run on a host that permits local e2e stands before
this bug can be accepted for release.

## E4/E6 coverage follow-up on 2026-10-26

Every Run × Text scenario now checks that the same log root has
`data-testid="run-text-log"` and `data-spec-id="WID-101"`. Added scenarios
open the whole-system log and exercise an element's logging controls when its
summary request times out, fails or reports no data. Toolbar scenarios check
the microphone before permission with a ready provider, and its visible,
disabled state when the provider is unavailable or returns HTTP 503.

The 20 focused frontend component tests passed, including log identity,
independent summary loading, microphone availability and toolbar portalling.
TypeScript checking of both named specs passed. Playwright collected 12 tests
for E4 and 21 for E6; the complete project collected 677 tests in 171 files.

Both exact acceptance commands above were attempted again after the coverage
changes. Each exited 87 during setup with `listen EPERM ... 127.0.0.1`, before
any browser test executed. Their run folders are
`runs/2026-10-26_05-57-47-40J5yD` (E4) and
`runs/2026-10-26_05-58-08-eHqtqL` (E6). These collection and component results
do not establish browser passes or the release percentage.
