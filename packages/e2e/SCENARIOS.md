# e2e/demo scenarios

## Release screencasts (REQ-284, REQ-285, REQ-286)

- `run.sh --demo --grep @release-demo-main-path`: on a copy of spec-editor's own
  model and methodology, open the Modules aspect diagram and zoom into MOD-001,
  then the User Scenarios use-case diagram zoomed into the sub-scenarios of
  HLS-005, and end with REQ-003 found by search: its wording, acceptance
  criteria and the Code panel of its @implements files in Design × Text.
- `run.sh --demo --grep @release-demo-traces`: open the aspect connectivity
  diagram, an edge's missing links, requirements with missing code/tests, the
  trace score, Only gaps, and the same gap element selected during warm-up.
- Each spec first performs the same clicks on the same stand, restores the
  opening view, then starts Film. Recordings use the light theme, a permanent
  cursor, caption-synchronised target highlights, and a limit of 180 seconds.
  The browsing stand has no delivery loop, so its unrelated pipeline status
  control is omitted from the presentation. Visible content errors, Retry
  buttons, console errors and loading states over one second fail filming.
- The run folder contains `main-path.mp4` / `traceability.mp4`, matching
  `.captions.vtt` files, `.frames/NN.png` caption screenshots, encoded
  `.first-frame.png` images and `.recording.json` completion evidence.
- `run.sh --demo` records the two screencasts and writes `gallery/index.html`.
  `--grep @release-gallery-videos` records them first in that invocation's
  folder, then opens the generated gallery and checks both videos, caption
  tracks and their text, current-run timestamps and file hashes. The gallery
  generator rejects recordings whose warm-up predates this run folder, even
  when their file hashes match. The gallery lists exactly
  these two screencasts and their captions; it excludes any separate model-browsing film
  and earlier recordings. Repeating a recording replaces its stable filenames
  and gallery entry. Review `gallery/videos.png` and `gallery/videos.json` for
  the saved page screenshot and listing, also attached to the test report.

Each scenario is at once a check (`tests/*.spec.ts`, the `e2e` Playwright
project) and a filming of that same walkthrough (`demos/*.spec.ts`, the
`demo` project): the clip can never show anything that isn't there, because
it's filmed from the very walkthrough that was being checked at that moment.

This suite covers the shell's own screens: the permanent element tree on
the left and, for the selection, the views of the two-axis switcher — time
(design / run) × media (text / image / dynamic). S1, S15 and S16 were
written for the earlier section layout (Diagram and Trace map as separate
views) and still describe it; S25 onwards follow the axes.

The intended content of several axis cells was redefined on 2026-10-05.
Until the views are rebuilt, S40 (element run-time text), S41 (delivery
lanes in run × text) and S45 (lifecycle strip in run × image) check the
content those cells show today, not the target content.

Most scenarios here run against the same synthetic, spec-only project —
`scripts/e2e_fixture.py::build_project` (see that module for the full
element/journal inventory; the same code is used by
`tests/test_e2e_views.py`). In short: `SRC-BUG-1` (an open bug, signature
`sig-timeout-checkout`) violates `MOD-1` (a module); `IMP-1` implements
`MOD-1` and resolves `SRC-BUG-1`. (Additional history and scenarios are
the plugin's own and live in the plugin's own e2e tree.)

`tests/reengineer-new-project.spec.ts` (`@reengineer-new-project`, COM-1705)
opens the production frontend against an isolated empty project with no agent
registry. It checks the enabled action, absolute-path label, checked phases,
queued progress, default execution worker, source scanning, confirmed modules
with file:line provenance and relationships, journal events and final element
count. A second empty-project run writes no elements and checks the failed
status, zero count and reason in both the progress view and completion events. Only the
model responses are scripted by the installed plugin's fixture; the queue,
worker, tools and storage run normally. The report includes a progress screenshot.

## AxisMatrix tablet drawer (CON-133)

Run these acceptance checks from the repository root with
`packages/e2e/run.sh --no-report --reporter=list --grep "<pattern>"`:

| Pattern | Checks |
| --- | --- |
| `s58-axis-matrix drawer geometry` | 860×700 and 768×1024, collapsed and expanded; column tops within 2px, readable labels, minimum target sizes, no close-control intersection with chips, cells or focus rings, and centre/corner hit testing. The header also reserves space when the close target grows to 72px tall. |
| `s58-axis-matrix drawer pointer` | Real pointer presses and clicks, named tablists, roving arrows and Tab, Inbox+TEXT selection, and path activation. |
| `s58-axis-matrix drawer rotation` | Portrait to landscape and back; 1024×768 and 1440×900 desktop geometry matches its pre-expansion measurements. |
| `s58-axis-matrix drawer screenshots` | Independent tests at all four review sizes save collapsed and expanded states before geometry assertions, so a desktop regression retains its visual evidence. |
| `s29` | Existing tree, backdrop hit testing, Escape, backdrop click, close button and rotation checks. |

For the screenshot review, open `drawer-<width>x<height>-collapsed.png` and
`drawer-<width>x<height>-expanded.png` in the run's `test-results/` folders for
860×700, 768×1024, 1024×768 and 1440×900. Desktop always shows the three-column
matrix: those two screenshots exercise the collapsed and expanded internal
states on either side of a tablet rotation. Confirm readable columns on one
row, an unwrapped view column, and an uncovered path and close control. Also
review the `-expanded-image.png` and `-expanded-dynamic.png` catalog variants.
The tablet geometry checks also save collapsed and expanded `-inbox-text.png`
screenshots. JSON attachments record the column, chip, close-control and target
bounds, label fit, focus outlines and centre hit-test results for each checked
state. These measurements are attached before geometry assertions, including
when a size, overlap or hit-test assertion fails.
A missing screenshot fails this review; test discovery or ARIA checks alone
do not establish visual acceptance.

## Element Discuss retains context on every turn (CON-044)

- `tests/element-discuss-chat-current-context.spec.ts` starts its own thread,
  opens Discuss from the selected fixture element, and verifies the id and fresh
  content in both fake LLM inputs, including a storage update before “edit this”.
  It attaches `element-discuss-two-turn-chat.png` and the request evidence, then
  restores the element and starts an empty thread for subsequent scenarios.
- Spec: `tests/element-discuss-chat-every-turn.spec.ts`.
- New spec: `tests/element-discuss-chat-two-turns.spec.ts` starts a separate
  thread, checks both turns against the fake LLM's echoed input, and attaches
  `element-discuss-two-turn-chat.png` plus the requests for the vision check.
- Select `SRC-BUG-1` in the fixture's element tree, open Discuss on its
  right-panel card, and send “What does this element do?”. Update the element
  through the real MCP server while keeping the chat open, then send “edit this”.
- Both browser requests carry `element_id`. The fixture's `FakeEchoProvider`
  echoes each latest LLM input, proving it contains the selected id and the
  content current at that turn. Turn two retains the history and uses the
  updated content; the original content is restored afterward.
- Attach both requests and LLM inputs as JSON, plus
  `element-discuss-two-turns.png` with the element header and full two-turn
  transcript for the vision check. Console errors and error notices fail the test.
- Run from `packages/e2e`: `npx playwright test --grep @element-discuss-every-turn`.

## Inbox question opens element chat (CON-045)

`tests/inbox-question-element-chat.spec.ts` runs the stored fixture question
through Inbox, the real MCP server and `FakeEchoProvider`. It renames the
fixture's product manager registry key to catch hard-coded agent names, then
checks that Discuss sends exactly one request with that key, `element_id`, the
full question and empty history. The fake LLM input must begin with the element
id, title and current content and end with the question. The saved turn must
carry the same registry key and fake reply. The shared element-card chat must
show the question first, and closing and reopening the card's Discuss entry must
restore the same question, reply and agent without another LLM request. The
question is scrolled fully into view before taking screenshots.

The report attaches the request, fake LLM result and saved thread as JSON,
`inbox-question-element-chat.png` showing the page without error toasts, and
`inbox-question-element-chat-card.png` showing the element header and open chat.
Run from the repository root:
`packages/e2e/run.sh --grep @inbox-question-element-chat`.

## Atlas migration of replaced views

The per-spec decisions for the seven replaced-view specs, their retained Atlas
coverage and snapshot removal are recorded with the SRC-539 migration list in
[REQ-154](../../aspects/non_functional/REQ-154.md#replaced-view-spec-decisions-req-206).
The scratch spec `zz-tmp.spec.ts` is removed too. Run
`python3 scripts/check_e2e_no_tmp_specs.py` from the repository root to check
for scratch names. The e2e runner performs the same lint before starting the
suite. The full `packages/e2e/run.sh --no-report` run must count
no failure from those seven specs or the scratch spec (REQ-206, REQ-207).

## Embedded Atlas — host chrome, selection, controls and colours

REQ-175, REQ-176 and REQ-177 run against the built Atlas plugin and the
fixture project's real model snapshot.

REQ-232 names the Design × Graph tiles **Model** (`view=atlas`, the default
Atlas view) and **Traces** (`view=trace`, the traces view). Their labels,
tooltips and current view titles use those names. The regression opens Model,
clicks Traces and returns to Model, checks the address and rendered content,
rejects the previous tile names, and attaches a screenshot. Console errors fail
the test.

```sh
packages/e2e/run.sh --no-report --grep @design-graph-tile-labels --reporter=list
```

- `tests/atlas-embedded-chrome.spec.ts` checks that the shell tree is the
  only aspect selector, plugin branding and footer statistics are absent,
  statistics appear in the inspector, and tree and canvas selections sync.
  The selection journey runs in light and dark, checking the single root
  crumb, row/height probe and host colours at overview, aspect and element
  focus, after canvas selection and after clearing either selection.
  The single Project overview breadcrumb clears both aspect and element
  selections, including the canvas highlight, inspector and URL.
- `tests/atlas-host-toolbar-theme-menu.spec.ts` checks toolbar placement
  and controls at 1440 and 1100 px in light and dark. The control-row probe
  covers overview and element focus, with and without the lifecycle legend:
  at most two rows and 90 px above the canvas, no repeated labels or
  breadcrumb Back arrow, no horizontal overflow, clipping or covered controls.
  Colour checks compare computed toolbar, input, canvas and lifecycle
  colours with host tokens, then override those tokens to verify inheritance.
- REQ-205's `@atlas-header-no-overlap` cases in
  `tests/atlas-embedded-chrome.spec.ts` open
  `?time=design&media=image&view=atlas` at 1440 and 1100 px in light and dark.
  They compare the search hint, Project overview title and scope row bounds,
  check that the title and scope controls are visible without clipping, and
  require a visible hint to occupy its own line inside the toolbar below the
  search controls. Console errors fail the test; screenshots and measured
  bounds are attached for every case.

Run the header regression from the repository root:

```sh
packages/e2e/run.sh --no-report --grep @atlas-header-no-overlap --reporter=list
```

Run from `packages/e2e`:

```sh
./run.sh --no-report atlas-embedded-chrome.spec.ts atlas-host-toolbar-theme-menu.spec.ts
```

Screenshots, computed colours and control-row measurements are attached to
the Playwright report under `runs/<timestamp>/`.

REQ-230 adds `tests/atlas-uml-frames.spec.ts` and
`tests/atlas-frame-contrast.spec.ts`. Both run in light and dark themes on a
real three-level hierarchy seeded through the Atlas host port in the worker
fixture: non-functional aspect (depth 0), model container (depth 1), leaf
(depth 2). They wait for the layout and camera, require both header bands
and all three nodes in view, and attach screenshots and computed styles.
Every console error or uncaught page error fails these scenarios.
The seeded elements are removed after each test, including failed assertions.

The UML checks require transparent container bodies, full-width named header
bands, dashed aspect frames, solid model frames, blue leaf fills, numeric
`data-depth` on every rendered node, and geometric nesting below the header
bands. Both specs verify the embedded theme matches the host. Overriding the
frame token also verifies that both border kinds and header bands follow it
while the leaf fill stays blue. Each screenshot has a stable filename in the
test output folder and is attached to the test result.
The contrast checks composite border alpha over the canvas background and
require at least 3:1 contrast on all four sides, with screen widths of 2 px
at aspect depth and 1 px below it (0.1 px rendering tolerance).

```sh
./run.sh --no-report --grep @atlas-uml-frames --reporter=list
./run.sh --no-report --grep @atlas-frame-contrast --reporter=list
```

## S1 — Trace map: filters and the reason for a violation

- **Given**: `SRC-BUG-1` --violates--> `MOD-1`; `IMP-1` --implements--> `MOD-1`.
- **When**: open the trace map, turn on the "Only unhealthy" filter, click
  the `MOD-1` node.
- **Then**: the graph draws at least one node; after the filter there are
  fewer nodes, but not zero; `MOD-1`'s inspector shows the "Violated" badge
  and the reason "Violated by SRC-BUG-1.".
- Spec: `tests/s01-trace-map.spec.ts`

## S15 — Navigation: the Spec tree by aspect

This is the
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

## S25 — Element view: one screenshot per time × media axis

**Given:** the fixture project (MOD-1) and `OSS_ELEMENT_VIEW_AXES` in
`tests/helpers.ts` (every axis combination the OSS shell registers).
**When:** each combination is opened by URL (`?element=MOD-1&time=&media=&window=`).
**Then:** the view's `data-testid` is visible and a screenshot is saved as the
acceptance artifact (REQ-063, COM-510). A new registered view must add an
entry to the list.

- Spec: `tests/s25-element-view-axis-screenshots.spec.ts`

## S17 — Tree: Orphans card opens the pre-filtered tree

- Spec: `tests/s17-tree-unlinked-filter.spec.ts`

## S18 — Workspace remote tab (WID-068)

- Spec: `tests/s18-workspace-remote-control.spec.ts`

## S19 — Workspace stand tab (WID-065)

- Spec: `tests/s19-workspace-stand.spec.ts`

## S20 — Workspace navigation (SCR-020)

- Spec: `tests/s20-workspace-navigation.spec.ts`

## S21 — Workspace files tab (WID-066)

- Spec: `tests/s21-workspace-files.spec.ts`

## S23 — Metric card keyboard activation and return (WID-032)

- Spec: `tests/s23-metric-card-keyboard.spec.ts`

## S24 — Metric report scoping and content (CON-013)

- Spec: `tests/s24-metric-report-content.spec.ts`

## S26 — Element view render budget (WID-080)

- Spec: `tests/s26-element-view-render-budget.spec.ts`

## S27 — Board and Inbox views (WID-079)

- Spec: `tests/s27-wid-079-board-inbox-views.spec.ts`

## S28 — View card behaviour (COM-515, WID-080)

- Spec: `tests/s28-view-card.spec.ts`
- Run: `./run.sh --no-report --grep @view-card` (also selects S26's 1,200-element render budget).
- S26 measures the first browser aggregate request and the first paint of the loaded card, tree and 1,200 lineage children. It checks the 200 ms aggregate and 1.5 s render budgets and attaches the card screenshot and measured timings. The card exposes `data-view-card-state` for its loading, error and ready states. S28 captures the source error and the recovered card after retry.
- Covers one aggregate call, shared lineage batch with its own source errors, deadline and repeated timeout retries, card-local errors/timeouts and retry, independent Code-source recovery, observation-window changes and late responses, and element-scoped SSE refreshes of both the aggregate and lineage limited to two redraws per second, including variable network latency and updates received during a pending lineage read.

## S29 — Permanent element tree (WID-014, COM-509)

- Spec: `tests/s29-element-tree.spec.ts`

## S30 — View acceptance runs (COM-209, COM-212, CON-020)

- Spec: `tests/s30-acceptance-views.spec.ts`

## S31 — Main screen (SCR-006)

- Spec: `tests/s31-main-screen.spec.ts`

## S32 — Axes switcher (WID-012, COM-510)

- Spec: `tests/s32-axes-switcher.spec.ts`

## S33 — Aspect overview (WID-081)

- Spec: `tests/s33-aspect-overview.spec.ts`

## S34 — English-only UI (REQ-072)

- Spec: `tests/s34-english-only.spec.ts`

## S35 — Page MCP call budget (REQ-073)

- Spec: `tests/s35-mcp-call-budget.spec.ts`

## S36 — View registry (COM-669)

- Spec: `tests/s36-view-registry.spec.ts`

## S37 — Duty summary (COM-356)

- Spec: `tests/s37-duty-summary.spec.ts`

## S38 — Inbox badge (WID-082)

- Spec: `tests/s38-inbox-badge.spec.ts`

## S39 — Aspect treemap (WID-083)

- Spec: `tests/s39-aspect-treemap.spec.ts`

## S40 — Element run-time text (COM-510)

- Spec: `tests/s40-element-runtime-text.spec.ts`

## S41 — Delivery board lanes (WID-084)

- Spec: `tests/s41-delivery-lanes.spec.ts`

## S42 — Agent log tab (WID-034)

- Spec: `tests/s42-agent-log-tab.spec.ts`

## S43 — Aspect overview drawn (WID-085, WID-086)

- Spec: `tests/s43-aspect-overview-drawn.spec.ts`

## S44 — Aspect treemap colour (WID-083, CON-024, CON-025)

- Spec: `tests/s44-aspect-treemap-colour.spec.ts`

## S45 — Lifecycle strip (WID-089, CON-027)

- Spec: `tests/s45-lifecycle-strip.spec.ts`

## S46 — Coverage matrix (WID-088, CON-026)

- Spec: `tests/s46-coverage-matrix.spec.ts`

## openView — the shared helper (REQ-081)

- Spec: `tests/open-view.spec.ts`

## Metric card routing (CON-013)

- Spec: `tests/e2e/metric-card-routing.spec.ts`

## How to run

```bash
cd packages/e2e
npm install                 # once; installs @playwright/test and links ../e2e-kit
npx playwright install chromium   # once; e2e-kit uses page.screencast

./run.sh                    # checks (tests/), ~20s for 3 scenarios, red exit code = red run
./run.sh --grep S1          # one scenario
./run.sh --demo             # film both screencasts and publish their gallery (REQ-284/285/286)
./run.sh --demo --grep @release-gallery-videos # record both screencasts and check their gallery (REQ-286)
./run.sh --demo --grep @release-gallery --no-report # release gallery only (REQ-201)
./run.sh --no-report        # never open the HTML report (CI/agent)
```

Each run creates `runs/<YYYY-MM-DD_HH-mm-ss>-<unique>/`: screenshots per step (inside
the Playwright HTML report, `report/` — the same folder as
`test-results/…/<step>.png`, which the report embeds); `<id>.mp4` +
`<id>.jpg` per demo scenario (`Film.start`'s `vertical: false` — owner
decision, 2026-09-19: video is filmed only for the web version, so there is
no vertical `<id>-vertical.mp4` — see `demos/demo-helpers.ts`'s
`filmOptions`); `summary.md` — total and passed counts, the pass percentage,
and a spec -> scenario -> status -> video -> poster -> seconds table.
Skipped and unrun tests stay in the percentage denominator; setup failure
before execution reports that the pass rate is unavailable.
`runs/latest` is a symlink to the most recent folder.
`runs/` and `.fixture/` (the built fixture project) are never committed.

The release gallery (`demos/gallery.spec.ts`, REQ-201) saves exactly 12 PNGs
under `runs/latest/gallery/`: `design-text-light.png`,
`design-image-light.png`, `design-dynamic-light.png`, `run-text-light.png`,
`run-image-light.png`, `run-dynamic-light.png`, and the same six names with
`dark` in place of `light`. Every image is 1440×900 and is also attached to
the HTML report. Copy this folder for the site or README after a UI change;
the filenames stay the same on the next run. Select it with
`--demo --grep @release-gallery`.
The gallery chooses one representative view per time × media pair, including
Atlas for Design × Graph, and opens each image in a fresh browser context.
It waits for each view's content, fonts, and Atlas layout/camera before
capturing; loading states, failed coverage cells, plugin failures, and uncaught
browser errors fail the run instead of producing a release image.
The default run rebuilds the clean seeded fixture and starts an isolated
production frontend and MCP stand. Each invocation chooses a free port range;
workers derive their MCP and frontend ports from that range and their index.
`E2E_PORT_BASE` pins the range when needed and fails setup if it is occupied.
Startup waits for each spawned server's own readiness message before probing
HTTP, so another run's listener cannot make a failed startup look ready.
After a failed test, the replacement worker waits up to 15 seconds for its
preferred ports, then chooses a fresh pair if they are still occupied. An
early MCP/frontend exit is retried up to three times, including an MCP exit
while the frontend is becoming ready. Each child writes a
new file under `worker-<index>-logs/`, outside the worker project that is
rebuilt on restart, and a startup error names the log and exit reason.
`tests/stand-restart.spec.ts` (`--grep @stand-restart`) checks an actual
Playwright worker replacement using a nested runner: its intended first
failure leaves both ports occupied, and its successor must serve the UI on
other ports with both servers' logs preserved across the restart. The outer
test checks the two results and attaches the nested report and logs. Child
exit/log coverage is also available through `npx vitest run stand-exit-log`
(REQ-237).
When using `SPEC_E2E_BASE_URL` and
`SPEC_E2E_MCP_URL`, provision that stand with the same clean seed first:
remote setup uses the supplied project without resetting it.

The release demo set (`demos/main-path.spec.ts`, REQ-284, and `demos/traceability.spec.ts`,
REQ-285) films two screencasts (main path, traceability); no separate model-browsing film is filmed. Each is converted by
`Film.stop()` using ffmpeg (with ffprobe for duration), which must be on PATH, and
saved as `runs/latest/<name>.mp4` with `<name>.captions.vtt`.
The release recording hides Playwright's locator/action labels. Each runner
invocation creates a unique run folder before setup and reports that exact
path, including when setup fails; `runs/latest` only changes at teardown.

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
  `tests/helpers.ts`'s `openView` fails within 20 s naming the address and
  the awaited element if that happens, and scaling the scenario count up a lot might eventually need restarting
  `next dev` between demos (not done today — it would complicate
  `global-setup.ts` for a rare case).

## S69 — Inbox counter on all sections (WID-048)

- Spec: `tests/s69-inbox-badge-all-sections.spec.ts`

## Scenario definition (REQ-160)

### REQ-191 — readable Interaction in Design and Run

- Open Interaction with no scenario, then with a remembered empty scenario:
  both choose DSC-029 and draw STP-4 → STP-5 exactly once.
- Choose DSC-032 in the left tree (COM-1870: no scenario dropdown): a punctuated sentence explains how to add next_step links
  or pick another scenario. Reopening chooses a drawable scenario again.
- Add an intervening lane: no lifeline segment intersects a label. Check
  selected values fit, search Add lane by title/id, pick and reload the choice.
- In both modes, search an augmented fixture with 2,500 extra lane options by
  title and id, clear the search to restore the list, and pick the match.
- Read every selected select value, including a long Run id and changing
  between that id and all runs: the complete label fits beside the dropdown
  arrow and the select is visible after scrolling the toolbar.
- Spec: `tests/req191-interaction.spec.ts`; screenshots are attached per scenario.
- Run AC-4: `packages/e2e/run.sh --no-report --reporter=list --grep @req191-interaction`.
- Run AC-5: `packages/e2e/run.sh --no-report --reporter=list --grep @req191-widths`.

An e2e criterion for a UI element is a user scenario: open an address, perform
at least one action (click, type, drag, keyboard, navigation), observe the
feature's own result, no console error and no error toast, screenshot attached.
A root marker, tab or count badge alone is never sufficient. Register new
scenarios with their steps here and in Product/ux-scenario-catalog.md §7.

## Console guard (REQ-160)

- Spec: `tests/console-guard.spec.ts` (`@console-guard`); fixture: `tests/console-guard.ts`
- Every spec imports `test` from `./console-guard.js`. Its auto fixture fails any
  test during which the page raised an uncaught error or showed the notice
  "plugin UI failed to load".
- Steps: open a clean page → observe it renders → the guard reports no
  problem; screenshot on failure.
