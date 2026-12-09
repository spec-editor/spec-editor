import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * SRC-BUG-1430: exercise every web screen at the minimum desktop width and
 * a wider viewport. Measure rendered labels, controls and panels rather than
 * comparing platform-dependent image baselines; retain screenshots as evidence.
 * @implements REQ-403
 */
type Screen = {
  name: string;
  view: string;
  time: "design" | "run";
  media: "text" | "image" | "dynamic";
  root: string;
  elementId?: string;
  tab?: string;
  metric?: string;
};

const views: Screen[] = [
  { name: "Spec", view: "diagram", time: "design", media: "text", root: '[data-testid="view-diagram"]' },
  { name: "Report", view: "report", time: "design", media: "text", root: '[data-testid="trace-report"]' },
  { name: "Model", view: "atlas", time: "design", media: "image", root: '[data-testid="view-atlas"]' },
  { name: "Traces", view: "trace", time: "design", media: "image", root: '[data-testid="view-trace"]' },
  { name: "Overview", view: "overview", time: "design", media: "image", root: '[data-testid="view-overview"]' },
  { name: "Interaction", view: "interaction", time: "design", media: "dynamic", elementId: "DSC-029", root: '[data-testid="interaction-view"]' },
  { name: "Agents", view: "timeline", time: "design", media: "dynamic", root: '[data-spec-id="SCR-010"]' },
  { name: "Delivery", view: "delivery", time: "design", media: "dynamic", root: '[data-testid="delivery-board"]' },
  { name: "Log", view: "run-log", time: "run", media: "text", root: '[data-testid="run-text-log"]' },
  { name: "Inbox", view: "inbox", time: "run", media: "text", root: '[data-testid="view-inbox"]' },
  { name: "Workspace", view: "workspace", time: "run", media: "text", root: '[data-testid="view-workspace"]' },
  { name: "Trace", view: "lifecycle", time: "run", media: "image", root: '[data-testid="view-run-image"]' },
  { name: "Run interaction", view: "run-interaction", time: "run", media: "image", elementId: "DSC-029", root: '[data-testid="run-interaction-view"]' },
  { name: "Events", view: "run-events", time: "run", media: "dynamic", root: '[data-testid="view-event-graph"]' },
  { name: "Profiler", view: "run-profile", time: "run", media: "dynamic", root: '[data-spec-id="WID-147"]' },
];

const screens: Screen[] = [
  ...views,
  ...["files", "agents", "remote"].map((tab): Screen => ({
    name: `Workspace ${tab}`, view: "workspace", time: "run", media: "text",
    root: `[data-testid="workspace-panel-${tab}"]`, tab,
  })),
  { name: "Benchmark", view: "delivery", time: "design", media: "dynamic", root: '[data-testid="view-benchmark"]', tab: "benchmark" },
  { name: "Element design", view: "diagram", time: "design", media: "text", elementId: "MOD-1", root: '[data-testid="element-design-text"]' },
  { name: "Element runtime", view: "run-log", time: "run", media: "text", elementId: "MOD-1", root: '[data-testid="element-runtime-text"]' },
  ...["dashboard", "cross-aspect", "aspect-breakdown"].map((metric): Screen => ({
    name: `Metrics ${metric}`, view: "diagram", time: "design", media: "text", metric,
    root: metric === "dashboard" ? '[data-testid="metric-card-cross-aspect"]' : '[data-testid="detail-report"]',
  })),
];

/** @implements REQ-403 -- inspect actual text fragments as well as control/panel bounds. */
async function layoutProblems(page: Page): Promise<{ checked: number; problems: string[] }> {
  return page.evaluate(() => {
    const problems = new Set<string>();
    const items: { el: Element; rect: DOMRect; name: string }[] = [];
    const controls = 'button, a[href], input:not([type="hidden"]), select, textarea, [role="button"], [role="tab"]';
    const boxes = '.panel-left, .main-column, .main-body, .slim-toolbar, section, article, fieldset, th, td, [role="dialog"], [role="tabpanel"], [data-spec-id], [data-testid^="metric-card-"]';
    const name = (el: Element) => `${el.tagName.toLowerCase()}[${el.getAttribute("data-testid") || el.getAttribute("data-spec-id") || el.getAttribute("aria-label") || el.textContent?.trim().slice(0, 60) || el.getAttribute("class")}]`;
    const intersects = (a: DOMRect, b: DOMRect) =>
      Math.min(a.right, b.right) - Math.max(a.left, b.left) > 1 &&
      Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top) > 1;
    const viewport = new DOMRect(0, 0, innerWidth, innerHeight);

    const add = (el: Element, rect: DOMRect, description: string, text = false) => {
      if (rect.width <= 0 || rect.height <= 0 || !intersects(rect, viewport)) return;
      // Designed truncation (text-overflow: ellipsis, full text in the TruncatedLabel tooltip)
      // is not a clipping defect: tree titles ellipsize by design (owner 13.11).
      if (text && getComputedStyle(el).textOverflow === "ellipsis") return;
      const clipped: string[] = [];
      let visible = rect;
      let verticallyScrollable = false;
      for (let parent = text ? el : el.parentElement; parent; parent = parent.parentElement) {
        const style = getComputedStyle(parent);
        const bounds = parent.getBoundingClientRect();
        const scrollX = /auto|scroll/.test(style.overflowX) && parent.scrollWidth > parent.clientWidth + 1;
        const scrollY = /auto|scroll/.test(style.overflowY) && parent.scrollHeight > parent.clientHeight + 1;
        verticallyScrollable ||= scrollY;
        // Content outside a scrollport is reachable by scrolling. Hidden/clip
        // overflow, in contrast, makes a label or target permanently unreadable.
        if (scrollX || scrollY) {
          const left = scrollX ? Math.max(visible.left, bounds.left) : visible.left;
          const top = scrollY ? Math.max(visible.top, bounds.top) : visible.top;
          const right = scrollX ? Math.min(visible.right, bounds.right) : visible.right;
          const bottom = scrollY ? Math.min(visible.bottom, bounds.bottom) : visible.bottom;
          if (right <= left || bottom <= top) return;
          visible = new DOMRect(left, top, right - left, bottom - top);
        }
        if (/hidden|clip/.test(style.overflowX) && (visible.left < bounds.left - 1 || visible.right > bounds.right + 1)) {
          clipped.push(`${description} clipped horizontally by ${name(parent)}`);
        }
        if (/hidden|clip/.test(style.overflowY) && (visible.top < bounds.top - 1 || visible.bottom > bounds.bottom + 1)) {
          clipped.push(`${description} clipped vertically by ${name(parent)}`);
        }
      }
      for (const problem of clipped) problems.add(problem);
      if (visible.left < -1 || visible.right > innerWidth + 1 ||
          !verticallyScrollable && (visible.top < -1 || visible.bottom > innerHeight + 1)) {
        problems.add(`${description} clipped by viewport`);
      }
      items.push({ el, rect: visible, name: description });
    };

    // A screen-reader-only box (1×1 px, overflow hidden) is never painted, so
    // neither it nor its text can overlap or be clipped for the viewer.
    const srOnly = new Map<Element, boolean>();
    const visuallyHidden = (el: Element | null): boolean => {
      if (!el) return false;
      let hidden = srOnly.get(el);
      if (hidden === undefined) {
        const rect = el.getBoundingClientRect();
        hidden = rect.width <= 1 && rect.height <= 1 && /hidden|clip/.test(getComputedStyle(el).overflow) ||
          visuallyHidden(el.parentElement);
        srOnly.set(el, hidden);
      }
      return hidden;
    };
    // Rows scrolled beneath an opaque sticky header are reachable by scrolling
    // back, exactly like content outside a scrollport.
    const sticky = new Map<Element, Element | null>();
    const stickyOf = (el: Element | null): Element | null => {
      if (!el || el === document.body) return null;
      let found = sticky.get(el);
      if (found === undefined) {
        found = getComputedStyle(el).position === "sticky" ? el : stickyOf(el.parentElement);
        sticky.set(el, found);
      }
      return found;
    };
    const scrolledUnder = (a: Element, b: Element) => {
      const header = stickyOf(a);
      if (!header || header.contains(b)) return false;
      for (let p = header.parentElement; p; p = p.parentElement) {
        if (p.scrollTop > 0 || p.scrollLeft > 0) return p.contains(b);
      }
      return false;
    };

    for (const el of document.querySelectorAll("body *")) {
      if (!(el instanceof HTMLElement || el instanceof SVGTextElement || el instanceof SVGTSpanElement) ||
          el.closest('script, style, option, [aria-hidden="true"]')) continue;
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility !== "visible" || !el.getClientRects().length) continue;
      // checkVisibility() also drops the content of a closed <details> (content-visibility: hidden).
      if (!el.checkVisibility() || visuallyHidden(el)) continue;
      if (el.matches(`${controls}, ${boxes}`)) add(el, el.getBoundingClientRect(), name(el));
      // Range rectangles expose truncated text even when the enclosing flex
      // item/control itself fits. Each wrapped line is checked independently.
      if (el.matches("select, textarea")) continue;
      for (const node of el.childNodes) {
        if (node.nodeType !== Node.TEXT_NODE || !node.textContent?.trim()) continue;
        const range = document.createRange();
        range.selectNodeContents(node);
        for (const rect of range.getClientRects()) add(el, rect, `${name(el)} text ${node.textContent.trim().slice(0, 60)}`, true);
      }
    }
    for (let i = 0; i < items.length; i++) {
      const a = items[i];
      for (const b of items.slice(i + 1)) {
        // A label inside its button, or a box inside its panel, is containment.
        if (a.el.contains(b.el) || b.el.contains(a.el) || !intersects(a.rect, b.rect)) continue;
        if (scrolledUnder(a.el, b.el) || scrolledUnder(b.el, a.el)) continue;
        problems.add(`${a.name} overlaps ${b.name}`);
      }
    }
    if (document.documentElement.scrollWidth > innerWidth + 1) problems.add("page overflows horizontally");
    return { checked: items.length, problems: [...problems] };
  });
}

/** Always attach evidence before asserting geometry. @implements REQ-403 */
async function checkLayout(page: Page, state: string): Promise<void> {
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
  });
  await page.mouse.move(0, 0);
  const result = await layoutProblems(page);
  await test.info().attach(`${state}.png`, { body: await page.screenshot({ animations: "disabled" }), contentType: "image/png" });
  await test.info().attach(`${state}-geometry`, { body: JSON.stringify(result, null, 2), contentType: "application/json" });
  expect(result.checked, "the layout probe inspected rendered content").toBeGreaterThan(0);
  expect.soft(result.problems, state).toEqual([]);
}

for (const width of [1280, 1920]) {
  for (const screen of screens) {
    test(`${screen.name} at ${width}px @layout1430`, async ({ page }) => {
      const errors: string[] = [];
      page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
      page.on("pageerror", error => errors.push(error.message));
      await page.setViewportSize({ width, height: 900 });
      await openElementViewByUrl(page, screen);

      // Fail when a newly registered view has no screen case in this catalog.
      const registered = await page.evaluate(() => (window as unknown as {
        __specEditor: { api: { getRegisteredViewIds(): string[] } };
      }).__specEditor.api.getRegisteredViewIds());
      expect(registered.sort()).toEqual(views.map(view => view.view).sort());

      if (screen.tab) {
        const tab = page.getByTestId(`${screen.view === "workspace" ? "workspace" : "delivery"}-tab-${screen.tab}`);
        await tab.click();
        await expect(tab).toHaveAttribute("aria-selected", "true");
      }
      if (screen.metric) {
        await page.locator('[data-spec-id="WID-008"]').getByRole("button", { name: "Metrics", exact: true }).click();
        if (screen.metric !== "dashboard") await page.getByTestId(`metric-card-${screen.metric}`).click();
      }
      await expect(page.locator(screen.root).first()).toBeVisible();
      await expect(page.locator(".main-body .loading-state")).toHaveCount(0);
      if (screen.view === "workspace") {
        // The stand must not duplicate shell controls inside Workspace.
        await expect(page.locator('[data-spec-id="WID-056"]')).toHaveCount(1);
        await expect(page.getByTestId("axis-inbox-tile")).toHaveCount(1);
        await expect(page.getByTestId("breakpoint-button")).toHaveCount(1);
        await expect(page.getByTestId("view-workspace").locator(
          '[data-spec-id="WID-056"], [data-testid="axis-inbox-tile"], [data-testid="breakpoint-button"]',
        )).toHaveCount(0);
      }
      // Traces without a tree scope shows the aspect diagram (WID-126), not a canvas.
      if (screen.view === "atlas") {
        await expect(page.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready");
        await expect(page.getByTestId("canvas")).toHaveAttribute("data-camera-state", "ready");
      }
      await checkLayout(page, `${screen.name}-${width}-opened`);

      // Real input on every screen. The path button toggles the collapsed
      // navigation; where the full axis grid is always shown it is hidden, so
      // focus a navigation cell by keyboard instead.
      const path = page.getByTestId("axis-path");
      if (await path.isVisible()) {
        const expanded = await path.getAttribute("aria-expanded");
        await path.click();
        await expect(path).toHaveAttribute("aria-expanded", expanded === "true" ? "false" : "true");
      } else {
        await page.locator("[data-axis-cell]").first().focus();
        await page.keyboard.press("ArrowDown");
      }
      await expect(page.locator(screen.root).first()).toBeVisible();
      await checkLayout(page, `${screen.name}-${width}-navigation-toggled`);
      if (await path.isVisible()) await path.click();

      // Inspect the other end of scrollable panels too, where footers, the last
      // table rows and long labels would otherwise escape the screenshot.
      await page.evaluate(() => {
        for (const el of document.querySelectorAll<HTMLElement>("body *")) {
          if (/auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight) el.scrollTop = el.scrollHeight;
        }
      });
      await checkLayout(page, `${screen.name}-${width}-scrolled`);
      expect(errors, "no console errors or uncaught exceptions").toEqual([]);
    });
  }
}
