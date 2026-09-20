# e2e/demo scenarios

Contract 6.6 (`Product/v1-design-and-plan.md`, "e2e-kit, scenarios, video").
Each scenario is at once a check (`tests/*.spec.ts`, the `e2e` Playwright
project) and a filming of that same walkthrough (`demos/*.spec.ts`, the
`demo` project): the clip can never show anything that isn't there, because
it's filmed from the very walkthrough that was being checked at that moment.

This suite covers only the OSS shell's own views — Diagram and Trace map.
The plugin's own scenarios live in the plugin's own SCENARIOS.md instead
— split out so the public repository no longer describes or exercises
those plugin-owned views.

Every scenario here runs against the same synthetic, spec-only project —
`scripts/e2e_fixture.py::build_project` (see that module for the full
element/journal inventory; the same code is used by
`tests/test_e2e_views.py`). In short: `SRC-BUG-1` (an open bug, signature
`sig-timeout-checkout`) violates `MOD-1` (a module); `IMP-1` implements
`MOD-1` and resolves `SRC-BUG-1`. (Additional history and scenarios are
the plugin's own and live in the plugin's own e2e tree.)

## S1 — Trace map: filters and the reason for a violation

- **Given**: `SRC-BUG-1` --violates--> `MOD-1`; `IMP-1` --implements--> `MOD-1`.
- **When**: open the trace map, turn on the "Only unhealthy" filter, click
  the `MOD-1` node.
- **Then**: the graph draws at least one node; after the filter there are
  fewer nodes, but not zero; `MOD-1`'s inspector shows the "Violated" badge
  and the reason "Violated by SRC-BUG-1.".
- Spec: `tests/s01-trace-map.spec.ts` · demo: `demos/s01-trace-map.spec.ts`
- Video: `runs/<timestamp>/s01-trace-map.mp4` (poster `s1-trace-map.jpg`)

## S15 — Navigation: the Spec tree by aspect

Contract "Phase 9" (`Product/v1-design-and-plan.md`, task 9.1). This is the
Spec/tree half of the scenario — the Agents/Ops sidebar-tab half is
plugin-only and lives in the plugin's own SCENARIOS.md's own S15 section
instead.

- **Given**: the fixture's methodology has several aspects, including
  `modules` (`MOD-1`).
- **When**: open the "Diagram" view and click the "modules" aspect's header
  in the tree (the aspect chips are now hidden while the sidebar is open —
  owner decision 2026-09-20 #1); type into the tree's filter box; turn on
  "Only this aspect".
- **Then**: the "modules" group in the Spec tree expands and its header is
  marked active (`[data-testid=tree-aspect-modules]`, `MOD-1`'s row
  visible), the diagram breadcrumb reads "modules"; after the filter
  exactly one tree group remains; "Only this aspect" also leaves exactly
  one group.
- Spec: `tests/s15-sidebar-navigation.spec.ts` · demo:
  `demos/s15-sidebar-navigation.spec.ts`
- Video: `runs/<timestamp>/s15-sidebar-navigation.mp4`

## S16 — Diagram: zoom, click -> details, drill-down

Contract "Phase 9" (tasks 9.1/9.3): the diagram toolbar (`−`/`+`/`Fit`/
`100%`, mouse wheel, drag), a single click on a node selects the element
and opens "Element Detail", a double click drills into the element's own
sub-diagram (breadcrumbs + "↑ Up").

- **Given**: the `modules` aspect's only element is `MOD-1`.
- **When**: open the `modules` aspect diagram; press "+" twice, then "Fit";
  click the `MOD-1` node; press "Fit" again; double click the same node;
  press "↑ Up".
- **Then**: the zoom readout changes after "+" and shows a percentage after
  "Fit"; clicking the node opens `.panel-right` with `.detail-id` =
  `MOD-1`; the double click adds a `MOD-1` breadcrumb and an "↑ Up" button
  (`.diagram-breadcrumb-up`); "↑ Up" removes the breadcrumb and returns the
  diagram to the aspect root ("modules").
- Spec: `tests/s16-diagram-zoom-drilldown.spec.ts` · demo:
  `demos/s16-diagram-zoom-drilldown.spec.ts`
- Video: `runs/<timestamp>/s16-diagram-zoom-drilldown.mp4`

## How to run

```bash
cd packages/e2e
npm install                 # once; installs @playwright/test and links ../e2e-kit
npx playwright install chromium   # once; e2e-kit uses page.screencast

./run.sh                    # checks (tests/), ~20s for 3 scenarios, red exit code = red run
./run.sh --grep S1          # one scenario
./run.sh --demo             # film all clips (demos/), ~2 min for 3 scenarios
./run.sh --demo --grep S1   # film just one clip
./run.sh --no-report        # never open the HTML report (CI/agent)
```

Each run creates `runs/<YYYY-MM-DD_HH-mm-ss>/`: screenshots per step (inside
the Playwright HTML report, `report/` — the same folder as
`test-results/…/<step>.png`, which the report embeds); `<id>.mp4` +
`<id>.jpg` per demo scenario (`Film.start`'s `vertical: false` — owner
decision, 2026-09-19: video is filmed only for the web version, so there is
no vertical `<id>-vertical.mp4` — see `demos/demo-helpers.ts`'s
`filmOptions`); `summary.md` — a scenario -> status -> video -> poster ->
seconds table. `runs/latest` is a symlink to the most recent folder.
`runs/` and `.fixture/` (the built fixture project) are never committed.

Clips are filmed only for the web version of spec-editor (`packages/e2e`,
this suite). The VS Code extension (`packages/vscode-extension`) is not
filmed — its own e2e suite (`npm run test-e2e`, `@vscode/test-electron`,
Electron) is not part of this filming pipeline and runs separately.

The Python test `tests/test_e2e_views.py` at the repo root uses the same
`scripts/e2e_fixture.py` and must stay green:

```bash
.venv/bin/python -m pytest tests/test_e2e_views.py -q -p no:cacheprovider
```

## Known limitations

- Video is filmed strictly at 1920×1080 (see `packages/e2e-kit/README.md`,
  point 3): there is no upscaling, so on a different real screen resolution
  small text isn't automatically enlarged — use `Film.start`'s `zoom`, as
  every demo spec already does (`zoom: 1.15`).
- The Next.js dev server is started once for the whole demo run (~a few
  minutes under continuous screencast+ffmpeg load); occasionally, on one of
  the later scenarios, Fast Refresh reloads the page on its own for a
  second ("missing required error components, refreshing...") —
  `tests/helpers.ts`'s `openView` already survives this with a retry, but
  scaling the scenario count up a lot might eventually need restarting
  `next dev` between demos (not done today — it would complicate
  `global-setup.ts` for a rare case).
