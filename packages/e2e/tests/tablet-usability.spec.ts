import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * REQ-517 — every screen of the web UI stays usable at tablet width (portrait
 * 768×1024 and landscape 1024×768) without overlapping panels, without panels
 * intercepting pointer/touch input intended for another panel, and without
 * hover-only interactive controls.
 *
 * @implements REQ-517
 */
type Screen = {
  name: string;
  slug: string;
  view: string;
  time: "design" | "run";
  media: "text" | "image" | "dynamic";
  root: string;
  elementId?: string;
  tab?: string;
  metric?: string;
  /** Screens with committed tablet reference screenshots. */
  snapshot?: boolean;
};

const views: Screen[] = [
  { name: "Spec", slug: "spec", view: "diagram", time: "design", media: "text", root: '[data-testid="view-diagram"]' },
  { name: "Report", slug: "report", view: "report", time: "design", media: "text", root: '[data-testid="trace-report"]', snapshot: true },
  { name: "Model", slug: "model", view: "atlas", time: "design", media: "image", root: '[data-testid="view-atlas"]', snapshot: true },
  { name: "Traces", slug: "traces", view: "trace", time: "design", media: "image", root: '[data-testid="view-trace"]' },
  { name: "Overview", slug: "overview", view: "overview", time: "design", media: "image", root: '[data-testid="view-overview"]' },
  { name: "Interaction", slug: "interaction", view: "interaction", time: "design", media: "dynamic", elementId: "DSC-029", root: '[data-testid="interaction-view"]' },
  { name: "Agents", slug: "agents", view: "timeline", time: "design", media: "dynamic", root: '[data-spec-id="SCR-010"]' },
  { name: "Delivery", slug: "delivery", view: "delivery", time: "design", media: "dynamic", root: '[data-testid="delivery-board"]', snapshot: true },
  { name: "Log", slug: "log", view: "run-log", time: "run", media: "text", root: '[data-testid="run-text-log"]' },
  { name: "Inbox", slug: "inbox", view: "inbox", time: "run", media: "text", root: '[data-testid="view-inbox"]', snapshot: true },
  { name: "Workspace", slug: "workspace", view: "workspace", time: "run", media: "text", root: '[data-testid="view-workspace"]', snapshot: true },
  { name: "Trace", slug: "trace", view: "lifecycle", time: "run", media: "image", root: '[data-testid="view-run-image"]' },
  { name: "Run interaction", slug: "run-interaction", view: "run-interaction", time: "run", media: "image", elementId: "DSC-029", root: '[data-testid="run-interaction-view"]' },
  { name: "Events", slug: "events", view: "run-events", time: "run", media: "dynamic", root: '[data-testid="view-event-graph"]' },
  { name: "Profiler", slug: "profiler", view: "run-profile", time: "run", media: "dynamic", root: '[data-spec-id="WID-147"]' },
];

const screens: Screen[] = [
  ...views,
  ...["files", "agents", "remote"].map((tab): Screen => ({
    name: `Workspace ${tab}`,
    slug: `workspace-${tab}`,
    view: "workspace",
    time: "run",
    media: "text",
    root: `[data-testid="workspace-panel-${tab}"]`,
    tab,
  })),
  { name: "Delivery features", slug: "delivery-features", view: "delivery", time: "design", media: "dynamic", root: '[data-testid="delivery-tab-features"]', tab: "features" },
  { name: "Element design", slug: "element-design", view: "diagram", time: "design", media: "text", elementId: "MOD-1", root: '[data-testid="element-design-text"]', snapshot: true },
  { name: "Element runtime", slug: "element-runtime", view: "run-log", time: "run", media: "text", elementId: "MOD-1", root: '[data-testid="element-runtime-text"]' },
  { name: "Metrics dashboard", slug: "metrics-dashboard", view: "diagram", time: "design", media: "text", metric: "dashboard", root: '[data-testid="metric-card-cross-aspect"]' },
];

const TABLET_VIEWPORTS = [
  { width: 768, height: 1024, label: "portrait-768" },
  { width: 1024, height: 768, label: "landscape-1024" },
] as const;

interface TabletAuditResult {
  panelsChecked: number;
  controlsChecked: number;
  problems: string[];
}

/**
 * Inspects panel non-overlap, horizontal overflow, pointer/touch hit-testing
 * (`document.elementFromPoint`), and absence of hover-only interactive controls.
 *
 * @implements REQ-517
 */
async function auditTabletScreen(page: Page, opts: { drawerOpen?: boolean } = {}): Promise<TabletAuditResult> {
  return page.evaluate(({ drawerOpen }) => {
    const problems = new Set<string>();
    const intersects = (a: DOMRect, b: DOMRect) =>
      Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
      Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
    const label = (el: Element) =>
      `${el.tagName.toLowerCase()}[${el.getAttribute("data-testid") || el.getAttribute("data-spec-id") || el.getAttribute("aria-label") || el.getAttribute("class")?.split(/\s+/)[0] || ""}]`;

    const isVisible = (el: Element): boolean => {
      if (!(el instanceof HTMLElement || el instanceof SVGElement)) return false;
      const st = getComputedStyle(el);
      if (st.display === "none" || st.visibility !== "visible") return false;
      const r = el.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return false;
      if ("checkVisibility" in el && typeof el.checkVisibility === "function" && !el.checkVisibility()) return false;
      return true;
    };

    const viewport = new DOMRect(0, 0, innerWidth, innerHeight);

    // 1. No horizontal page overflow at tablet width.
    if (document.documentElement.scrollWidth > innerWidth + 1) {
      problems.add(`page overflows horizontally (${document.documentElement.scrollWidth}px > ${innerWidth}px)`);
    }

    // 2. Sibling layout panels must never cover one another.
    const panelSelectors = [
      ".panel-left",
      ".main-column",
      ".slim-toolbar",
      ".panel-center",
      ".view-card-slot",
      ".panel-right",
      ".trace-map-inspector",
      ".pipeline-inspector",
      ".workspace-panel",
      ".shell-widget-dock",
      ".files-panel-tree",
      ".files-panel-viewer",
    ];
    const panels: { el: Element; rect: DOMRect; name: string }[] = [];
    for (const el of document.querySelectorAll(panelSelectors.join(", "))) {
      if (!isVisible(el)) continue;
      const rect = el.getBoundingClientRect();
      if (!intersects(rect, viewport)) continue;
      panels.push({ el, rect, name: label(el) });
    }

    for (let i = 0; i < panels.length; i++) {
      const a = panels[i];
      for (let j = i + 1; j < panels.length; j++) {
        const b = panels[j];
        if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
        // When the tablet drawer is intentionally open (<= 900px), .panel-left overlays .main-column via backdrop (WID-014/CON-133).
        if (drawerOpen && (a.el.matches(".panel-left") || b.el.matches(".panel-left"))) continue;
        if (intersects(a.rect, b.rect)) {
          problems.add(`panel overlap: ${a.name} covers ${b.name}`);
        }
      }
    }

    // 3. Visible interactive controls must be touch-reachable (no other panel intercepts hit-testing,
    //    not hidden behind hover-only opacity:0 or pointer-events:none, and not clipped off-screen).
    const controlSelector = 'button, a[href], input:not([type="hidden"]), select, textarea, summary, [role="button"], [role="tab"]';
    const panelBoundary = ".panel-left, .slim-toolbar, .panel-center, .view-card-slot, .panel-right, .trace-map-inspector, .pipeline-inspector, .workspace-panel, .shell-widget-dock";
    let controlsChecked = 0;

    for (const el of document.querySelectorAll(controlSelector)) {
      if (!(el instanceof HTMLElement)) continue;
      if (el.closest('script, style, [aria-hidden="true"], .sidebar-drawer-backdrop')) continue;
      if (drawerOpen && !el.closest(".panel-left")) continue;
      const st = getComputedStyle(el);
      if (st.display === "none" || st.visibility !== "visible") continue;
      if ("checkVisibility" in el && typeof el.checkVisibility === "function" && !el.checkVisibility()) continue;
      const rect = el.getBoundingClientRect();
      if (rect.width <= 1 || rect.height <= 1) continue;

      // Skip controls outside the viewport or scrolled out of their scrollport.
      let vis = new DOMRect(
        Math.max(rect.left, 0),
        Math.max(rect.top, 0),
        Math.min(rect.right, innerWidth) - Math.max(rect.left, 0),
        Math.min(rect.bottom, innerHeight) - Math.max(rect.top, 0),
      );
      let clippedOut = vis.width <= 1 || vis.height <= 1;
      for (let p = el.parentElement; !clippedOut && p; p = p.parentElement) {
        const pst = getComputedStyle(p);
        if (/auto|scroll|hidden|clip/.test(pst.overflowX) || /auto|scroll|hidden|clip/.test(pst.overflowY)) {
          const pr = p.getBoundingClientRect();
          const left = /auto|scroll|hidden|clip/.test(pst.overflowX) ? Math.max(vis.left, pr.left) : vis.left;
          const right = /auto|scroll|hidden|clip/.test(pst.overflowX) ? Math.min(vis.right, pr.right) : vis.right;
          const top = /auto|scroll|hidden|clip/.test(pst.overflowY) ? Math.max(vis.top, pr.top) : vis.top;
          const bottom = /auto|scroll|hidden|clip/.test(pst.overflowY) ? Math.min(vis.bottom, pr.bottom) : vis.bottom;
          if (right - left <= 1 || bottom - top <= 1) {
            clippedOut = true;
          } else {
            vis = new DOMRect(left, top, right - left, bottom - top);
          }
        }
      }
      if (clippedOut) continue;

      controlsChecked++;
      const disabled =
        (el as HTMLButtonElement | HTMLInputElement).disabled ||
        el.getAttribute("aria-disabled") === "true";

      // Custom-styled toggle checkboxes inside a visible <label> (e.g. AtlasEditSwitch) are touch-activated via their visible label/track.
      const styledLabelCheckbox =
        el instanceof HTMLInputElement &&
        (el.type === "checkbox" || el.type === "radio") &&
        Boolean(el.closest("label")) &&
        parseFloat(getComputedStyle(el.closest("label")!).opacity) > 0;

      if (!disabled && !styledLabelCheckbox && parseFloat(st.opacity) === 0) {
        problems.add(`hover-only/invisible control (opacity: 0): ${label(el)}`);
      }
      if (!disabled && st.pointerEvents === "none") {
        problems.add(`unreachable control (pointer-events: none): ${label(el)}`);
      }

      // Check real pointer hit-test at the center of the visible portion of the control.
      const cx = vis.left + vis.width / 2;
      const cy = vis.top + vis.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      if (!hit) {
        problems.add(`control unreachable by elementFromPoint: ${label(el)}`);
        continue;
      }
      if (hit === el || el.contains(hit) || hit.contains(el)) continue;
      const elPanel = el.closest(panelBoundary);
      const hitPanel = hit.closest(panelBoundary);
      if (elPanel && hitPanel && elPanel !== hitPanel) {
        problems.add(`panel ${label(hitPanel)} intercepts pointer/touch for ${label(el)} in ${label(elPanel)}`);
      } else if (!hit.closest("label") && !el.closest("label")) {
        let isStickyOverlay = false;
        for (let p: Element | null = hit; p && p !== document.body; p = p.parentElement) {
          if (getComputedStyle(p).position === "sticky") {
            isStickyOverlay = true;
            break;
          }
        }
        if (!isStickyOverlay && !hit.classList.contains("panel-resizer")) {
          problems.add(`control ${label(el)} covered by ${label(hit)}`);
        }
      }
    }

    return { panelsChecked: panels.length, controlsChecked, problems: [...problems] };
  }, opts);
}

async function stabilizeStandHeader(page: Page): Promise<void> {
  await page.addInitScript(() => {
    localStorage.setItem("theme", "light");
    const realFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (typeof init?.body === "string" && init.body.includes('"pipeline_status"')) {
        try {
          const parsed = JSON.parse(init.body) as { id?: unknown; method?: string; params?: { name?: string } };
          if (parsed?.method === "tools/call" && parsed?.params?.name === "pipeline_status") {
            return new Response(
              JSON.stringify({
                jsonrpc: "2.0",
                id: parsed.id,
                result: {
                  content: [
                    {
                      type: "text",
                      text: JSON.stringify({ engine_running: false, roles: {}, lifecycle: { state: "running" } }),
                    },
                  ],
                },
              }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            );
          }
        } catch {
          // Fall through to real fetch.
        }
      }
      return realFetch(input, init);
    };
  });
}

async function openScreenAtTablet(page: Page, screen: Screen, width: number, height: number): Promise<void> {
  await page.setViewportSize({ width, height });
  await openElementViewByUrl(page, screen);

  if (screen.tab) {
    const tab = page.getByTestId(`${screen.view === "workspace" ? "workspace" : "delivery"}-tab-${screen.tab}`);
    await tab.click();
    await expect(tab).toHaveAttribute("aria-selected", "true");
  }
  if (screen.metric) {
    await page.locator('[data-spec-id="WID-008"]').getByRole("button", { name: "Metrics", exact: true }).click();
    if (screen.metric !== "dashboard") await page.getByTestId(`metric-card-${screen.metric}`).click();
  }
  await expect(page.locator(screen.root).first()).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(".main-body .loading-state")).toHaveCount(0);
  if (screen.view === "atlas") {
    await expect(page.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready");
    await expect(page.getByTestId("canvas")).toHaveAttribute("data-camera-state", "ready");
  }
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
  });
}

function screenshotMasks(page: Page) {
  return [
    page.locator('[data-testid="pipeline-indicator"]'),
    page.locator(".toolbar-update-reason, .toolbar-btn-action"),
    page.locator('[data-testid="inbox-row-wait"]'),
    page.locator('[data-testid="inbox-row-date"]'),
    page.locator(".ui-date-input"),
    page.locator(".element-design-text-updated"),
    page.locator(".files-panel-tree"),
    page.locator('[data-testid="delivery-time-in-stage"]'),
    page.locator('[data-testid="delivery-parallelism-kpi"]'),
    page.locator('[data-testid="event-graph-axis-x"]'),
    page.locator(".card-age, .card-event"),
  ];
}

test.describe("REQ-517 tablet usability @tablet-usability", () => {
  test("registered web UI screen catalog is complete @tablet-usability", async ({ page }) => {
    await page.setViewportSize({ width: 1024, height: 768 });
    await openElementViewByUrl(page, views[0]);
    const registered = await page.evaluate(() => (window as unknown as {
      __specEditor: { api: { getRegisteredViewIds(): string[] } };
    }).__specEditor.api.getRegisteredViewIds());
    expect(registered.sort()).toEqual(views.map((v) => v.view).sort());
  });

  for (const screen of screens) {
    test(`${screen.name} stays non-overlapping and touch-reachable at tablet widths @tablet-usability`, async ({ page }) => {
      const errors: string[] = [];
      page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
      page.on("pageerror", (err) => errors.push(err.message));
      await stabilizeStandHeader(page);

      const allProblems: string[] = []; [];
      for (const vp of TABLET_VIEWPORTS) {
        await openScreenAtTablet(page, screen, vp.width, vp.height);
        const result = await auditTabletScreen(page);
        expect(result.panelsChecked, `${screen.name} at ${vp.label} checked panels`).toBeGreaterThan(0);
        expect(result.controlsChecked, `${screen.name} at ${vp.label} checked controls`).toBeGreaterThan(0);
        for (const p of result.problems) {
          allProblems.push(`[${screen.name} @ ${vp.label}] ${p}`);
        }
        if (screen.snapshot) {
          await page.mouse.move(0, 0);
          await expect(page).toHaveScreenshot(`tablet-${screen.slug}-${vp.label}.png`, {
            animations: "disabled",
            maxDiffPixelRatio: 0.05,
            mask: screenshotMasks(page),
          });
        }
      }
      expect(allProblems, `tablet usability issues for ${screen.name}:\n${allProblems.join("\n")}`).toEqual([]);
      expect(errors, `console errors for ${screen.name}`).toEqual([]);
    });
  }

  test("tablet panels, drawer, and touch-only controls stay usable without hover @tablet-usability", async ({ page }) => {
    test.setTimeout(120_000);
    const errors: string[] = [];
    page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
    page.on("pageerror", (err) => errors.push(err.message));
    await stabilizeStandHeader(page);

    // Portrait 768x1024: navigation drawer toggle is touch-sized (>=44x44) and opens/closes cleanly.
    await openScreenAtTablet(page, views[0], 768, 1024);
    const drawerToggle = page.locator(".sidebar-drawer-toggle");
    await expect(drawerToggle).toBeVisible();
    const toggleBox = await drawerToggle.boundingBox();
    expect(toggleBox).not.toBeNull();
    expect(toggleBox!.width).toBeGreaterThanOrEqual(44);
    expect(toggleBox!.height).toBeGreaterThanOrEqual(44);
    await drawerToggle.click();
    await expect(page.locator('[data-spec-id="WID-014"]')).toBeVisible();
    const drawerAudit = await auditTabletScreen(page, { drawerOpen: true });
    expect(drawerAudit.problems, "open drawer audit").toEqual([]);
    await page.locator(".sidebar-drawer-toggle").click();
    await expect(page.locator('[data-spec-id="WID-014"]')).toBeHidden();

    // Inbox with RightDetailPanel open at both 768x1024 and 1024x768: no overlap, actions touch-reachable.
    for (const vp of TABLET_VIEWPORTS) {
      await openScreenAtTablet(page, views.find((v) => v.view === "inbox")!, vp.width, vp.height);
      const firstRow = page.locator(".owner-inbox-screen-row").first();
      if (await firstRow.count()) {
        await firstRow.click();
        await expect(page.locator(".panel-right")).toBeVisible();
        const inboxAudit = await auditTabletScreen(page);
        expect(inboxAudit.problems, `Inbox detail panel at ${vp.label}`).toEqual([]);
      }
    }

    // Delivery board at tablet width: question link on Owner cards is visible and reachable without hover.
    await openScreenAtTablet(page, views.find((v) => v.view === "delivery")!, 1024, 768);
    await page.mouse.move(0, 0);
    const ownerCard = page.locator('[data-testid="delivery-lane-owner"] [data-testid="delivery-row"]').first();
    if (await ownerCard.count()) {
      const qLink = ownerCard.getByTestId("delivery-question-link");
      await expect(qLink).toBeVisible();
    }

    // Workspace Files panel at tablet widths: narrow side-by-side pane stacks tree above viewer without overlap.
    for (const vp of TABLET_VIEWPORTS) {
      await openScreenAtTablet(page, screens.find((s) => s.slug === "workspace-files")!, vp.width, vp.height);
      const filesDir = await page.locator(".files-panel").first().evaluate((el) => getComputedStyle(el).flexDirection);
      expect(filesDir, `FilesPanel stacks vertically inside tablet Workspace pane at ${vp.label}`).toBe("column");
      const filesAudit = await auditTabletScreen(page);
      expect(filesAudit.problems, `Workspace Files at ${vp.label}`).toEqual([]);
    }

    // Events view (ownInspector: false) with Element Detail opened via tree selection at tablet widths:
    // RightDetailPanel must not stack alongside view-card-slot or crush panel-center.
    for (const vp of TABLET_VIEWPORTS) {
      await openScreenAtTablet(page, views.find((v) => v.view === "run-events")!, vp.width, vp.height);
      if (vp.width <= 900) {
        await page.locator(".sidebar-drawer-toggle").click();
      }
      const tree = page.locator('[data-spec-id="WID-014"]');
      const modItem = tree.locator('[data-element-id="MOD-1"]').first();
      if (!(await modItem.isVisible())) {
        await tree.locator('[data-testid="tree-aspect-modules"]').click();
      }
      await expect(modItem).toBeVisible();
      await modItem.click();
      if (vp.width <= 900 && (await page.locator(".sidebar-drawer-backdrop").count())) {
        await page.locator(".sidebar-drawer-toggle").click();
      }
      await expect(page.locator(".panel-right")).toBeVisible();
      await expect(page.locator(".view-card-slot")).toHaveCount(0);
      const centerBox = await page.locator(".panel-center").boundingBox();
      expect(centerBox, `panel-center box at ${vp.label}`).not.toBeNull();
      expect(centerBox!.width, `panel-center retains usable width at ${vp.label}`).toBeGreaterThanOrEqual(300);
      const detailAudit = await auditTabletScreen(page);
      expect(detailAudit.problems, `Events + RightDetailPanel at ${vp.label}`).toEqual([]);

      // Closing Element Detail restores view-card-slot cleanly without overlap.
      await page.locator(".panel-right .panel-close").click();
      await expect(page.locator(".panel-right")).toHaveCount(0);
      await expect(page.locator(".view-card-slot")).toBeVisible();
      const afterCloseAudit = await auditTabletScreen(page);
      expect(afterCloseAudit.problems, `Events after closing RightDetailPanel at ${vp.label}`).toEqual([]);
    }

    // Report with element selected (RightDetailPanel open) at 1024x768 and 768x1024.
    for (const vp of TABLET_VIEWPORTS) {
      await openScreenAtTablet(page, {
        name: "Report detail",
        slug: "report-detail",
        view: "report",
        time: "design",
        media: "text",
        elementId: "MOD-1",
        root: '[data-testid="trace-report"]',
      }, vp.width, vp.height);
      const reportAudit = await auditTabletScreen(page);
      expect(reportAudit.problems, `Report detail at ${vp.label}`).toEqual([]);
    }

    expect(errors, "no console errors").toEqual([]);
  });
});
