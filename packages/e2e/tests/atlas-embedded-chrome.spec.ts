import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";
import { atlasLayoutProbe } from "./atlas-layout-probe.js";

async function expectEmbeddedFrame(page: Page, state: string): Promise<void> {
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toHaveAttribute("data-layout-state", "ready");
  await expect(canvas).toHaveAttribute("data-camera-state", "ready");
  await page.evaluate(() => document.fonts.ready);
  const overview = page.getByRole("button", { name: "Project overview", exact: true });
  await expect(overview).toHaveCount(1);
  await expect(page.getByText("Project overview", { exact: true })).toHaveCount(1);
  await expect(page.getByRole("navigation", { name: "Breadcrumb", exact: true }).getByRole("button", { name: "Project overview", exact: true })).toBeVisible();
  await expect(page.locator("#atlas-toolbar-host").getByText("Project overview", { exact: true })).toHaveCount(0);

  // Move off the controls so :hover cannot obscure their base token values.
  await page.mouse.move(0, 899);
  const colours = await page.evaluate(() => {
    const probe = document.createElement("div");
    document.body.appendChild(probe);
    try {
      const samples = [
        { selector: '[data-testid="canvas"]', properties: { color: "--text", "background-color": "--bg" } },
        { selector: ".atlas-host-row", properties: { "background-color": "--bg-panel", "border-bottom-color": "--border" } },
        { selector: '#atlas-toolbar-host button[aria-label="Read summary"]', properties: { color: "--text-muted", "background-color": "--bg-input", "border-top-color": "--border" } },
      ];
      return samples.flatMap(({ selector, properties }) => {
        const style = getComputedStyle(document.querySelector(selector)!);
        return Object.entries(properties).map(([property, token]) => {
          probe.style.setProperty(property, `var(${token})`);
          return { selector, property, token, actual: style.getPropertyValue(property), expected: getComputedStyle(probe).getPropertyValue(property) };
        });
      });
    } finally {
      probe.remove();
    }
  });
  const layout = await atlasLayoutProbe(page);
  await test.info().attach(`atlas-frame-${state}`, {
    body: JSON.stringify({ layout, colours }, null, 2), contentType: "application/json",
  });
  expect(layout.rows.length, JSON.stringify(layout.rows)).toBeGreaterThan(0);
  expect(layout.rows.length, JSON.stringify(layout.rows)).toBeLessThanOrEqual(2);
  expect(layout.height).toBeGreaterThan(0);
  expect(layout.height).toBeLessThanOrEqual(90);
  expect(layout.duplicates).toEqual([]);
  expect(layout.backArrows).toBe(0);
  expect(layout.horizontalOverflow).toEqual([]);
  expect(layout.clippedControls).toEqual([]);
  expect(layout.occludedControls).toEqual([]);
  for (const colour of colours) {
    expect(colour.actual, `${colour.selector} ${colour.property} follows ${colour.token}`).toBe(colour.expected);
  }
}

async function shot(page: Page, name: string): Promise<void> {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

// Keep visual evidence even when an acceptance assertion fails.
test.afterEach(async ({ page }, testInfo) => {
  if (page.isClosed()) return;
  const path = testInfo.outputPath("atlas-embedded-chrome.png");
  await page.screenshot({ path, fullPage: true });
  await testInfo.attach("atlas-embedded-chrome", { path, contentType: "image/png" });
});

async function expectSelectedElement(page: Page, id: string): Promise<void> {
  const row = page.locator(".element-item.selected");
  await expect(row).toHaveCount(1);
  await expect(row).toHaveAttribute("data-element-id", id);
  await expect(row).toBeVisible();
  // A highlighted tree row alone does not prove that selectedId reached Atlas.
  await expect(page.getByTestId(`element-${id}`)).toBeVisible();
  await expect(page.getByTestId(`element-${id}`)).toBeInViewport();
  await expect(page.getByTestId(`element-${id}`).locator(".uml-glyph")).toHaveClass(/\bmember-selected\b/);
  await expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveText(id);
  await expect.poll(() => page.evaluate(() => new URL(location.href).searchParams.get("element"))).toBe(id);
}

/** @implements REQ-175 — check the root crumb and embedded chrome in every selection state. */
async function expectOverviewChrome(page: Page): Promise<void> {
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toHaveAttribute("data-layout-state", "ready");
  await expect(canvas).toHaveAttribute("data-camera-state", "ready");
  const overview = page.getByRole("button", { name: "Project overview", exact: true });
  await expect(overview).toHaveCount(1);
  await expect(page.getByText("Project overview", { exact: true })).toHaveCount(1);
  const crumbs = page.getByRole("navigation", { name: "Breadcrumb", exact: true });
  await expect(crumbs.getByRole("button").first()).toHaveText("Project overview");
  await expect(crumbs.getByRole("button", { name: /back|←|‹/i })).toHaveCount(0);
  expect((await atlasLayoutProbe(page)).backArrows, "No plugin breadcrumb back arrow").toBe(0);
  await expect(page.locator(".se-atlas .sidebar, .se-atlas .brand, .se-atlas header.topbar, .se-atlas .statusbar, .se-atlas .canvas-footer, footer")).toHaveCount(0);
  await expect(page.getByText(/Spec Editor Viz|KNOWLEDGE MAP/)).toHaveCount(0);
  const [overviewBox, canvasBox] = await Promise.all([overview.boundingBox(), canvas.boundingBox()]);
  expect(overviewBox).not.toBeNull();
  expect(canvasBox).not.toBeNull();
  expect(overviewBox!.y + overviewBox!.height, "Project overview sits above the canvas").toBeLessThanOrEqual(canvasBox!.y);
}

/**
 * Embedded Atlas runs in host-chrome mode: the element tree is the only aspect
 * selector, no plugin branding or footer statistics, no host view header
 * (Project overview is the plugin's root crumb), header controls in the shell
 * toolbar row.
 *
 * @implements REQ-175
 * @implements REQ-176
 * @implements REQ-177
 * @implements REQ-179
 * @implements COM-1585
 *
 * Regression: the fixture stand holds DEPLOY-1 with a commit reference (a
 * dangling relationship target); the real host snapshot must still render the
 * graph without an "Inconsistent unresolved target" error.
 */
for (const theme of ["light", "dark"] as const) {
  test(`embedded atlas syncs selection with one overview crumb, compact rows and host tokens in ${theme} @atlas-embedded-chrome`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    const consoleErrors: string[] = [];
    page.on("console", (message) => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    const snapshotResponse = page.waitForResponse(
      (response) => new URL(response.url()).pathname === "/api/model/snapshot" && response.request().method() === "GET",
    );
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });

    const response = await snapshotResponse;
    expect(response.ok()).toBe(true);
    const snapshot = await response.json() as {
      revision: string;
      capture: { durationMs: number; parallelWorkers: number; consistency: string };
      elements: { id: string }[];
      relationships: { source: string; target: string; relationshipType: string; unresolved: boolean }[];
    };
    const loaded = new Set(snapshot.elements.map((element) => element.id));
    expect(snapshot.relationships.filter((rel) => rel.unresolved !== !loaded.has(rel.target))).toEqual([]);
    expect(snapshot.relationships).toContainEqual(expect.objectContaining({
      source: "DEPLOY-1", target: "abc1234", relationshipType: "commit", unresolved: true,
    }));

    await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
    await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
    await expect(page.getByTestId("view-atlas").locator(".se-atlas")).toHaveAttribute("data-chrome", "host");
    await expect(page.getByTestId("view-atlas").locator(".se-atlas")).toHaveAttribute("data-theme", theme);
    await expect(page.getByText("Spec Editor Viz")).toHaveCount(0);
    await expect(page.locator(".se-atlas .brand")).toHaveCount(0);
    await expect(page.getByText("KNOWLEDGE MAP")).toHaveCount(0);
    await expect(page.locator("footer")).toHaveCount(0);
    await expect(page.locator(".se-atlas .statusbar, .se-atlas .canvas-footer")).toHaveCount(0);
    const canvasRegion = page.getByRole("region", { name: "Knowledge canvas" });
    // These statistics may appear in the inspector, but never under the canvas.
    await expect(canvasRegion.getByText(/Source captured in|Atlas layout .*ms|visible elements ·/)).toHaveCount(0);
    await expect(page.getByTestId("atlas-project-overview")).toHaveCount(0);
    await expect(canvasRegion.getByText("Project overview", { exact: true })).toBeVisible();
    await expect(page.locator("#atlas-toolbar-host")).toBeVisible();
    await expect(page.locator("#atlas-toolbar-host").getByRole("toolbar", { name: "Diagram controls" })).toBeVisible();
    // The element tree is the only aspect selector: no plugin sidebar with an aspect list.
    await expect(page.getByTestId("tree-aspect-modules")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("tree-aspect-modules")).toHaveCount(1);
    await expect(page.locator('.se-atlas [data-testid^="tree-aspect-"]')).toHaveCount(0);
    await expect(page.locator(".nav-item")).toHaveCount(0);
    await expect(page.getByRole("navigation", { name: "Methodology aspects" })).toHaveCount(0);
    await expect(page.getByTestId("visible-count")).toHaveCount(0);
    // @atlas-inspector-meta: the inspector carries no View statistics block.
    await expect(page.getByTestId("view-statistics")).toHaveCount(0);
    await expectEmbeddedFrame(page, "initial-overview");
    await shot(page, "atlas-tree-only-selector");

    // Tree aspect -> Atlas: the shell's selector opens the same aspect.
    const modules = page.getByTestId("tree-aspect-modules");
    await modules.click();
    await expect(modules).toHaveClass(/\bactive\b/);
    await expect(canvasRegion.locator(".breadcrumbs")).toContainText("Software System Modules");
    await expect.poll(() => new URL(page.url()).searchParams.get("element")).toBe("modules");
    await expectEmbeddedFrame(page, "tree-aspect");
    const overview = page.getByRole("button", { name: "Project overview", exact: true });
    await overview.click();
    await expect(overview).toHaveAttribute("aria-current", "page");
    await expect.poll(() => new URL(page.url()).searchParams.get("element")).toBeNull();
    await expectEmbeddedFrame(page, "cleared-aspect");
    await modules.click();

    // Tree element -> Atlas: verify the rendered focus and inspector identity.
    const elementId = "MOD-1";
    await page.locator(`.element-item[data-element-id="${elementId}"]`).click();
    await expectSelectedElement(page, elementId);
    await expectEmbeddedFrame(page, "tree-element");
    // REQ-208: the element inspector carries no View statistics block either.
    await expect(page.getByTestId("view-statistics")).toHaveCount(0);
    await shot(page, "atlas-tree-selects-canvas");

    // Canvas -> tree: selecting a canvas node selects the tree row through onSelect.
    // Start from another tree selection so a stale MOD-1 highlight cannot pass.
    await page.getByTestId("tree-aspect-sources").click();
    await expect(page.locator(".element-item.selected")).toHaveCount(0);
    await modules.click();
    const canvas = page.getByTestId("canvas");
    const elementNode = canvas.getByTestId(`element-${elementId}`);
    await expect(elementNode).toBeVisible({ timeout: 30_000 });
    // Collapse the host group: onSelect must reveal the selected row as well.
    await modules.getByRole("button").click();
    await expect(page.locator(`.element-item[data-element-id="${elementId}"]`)).toHaveCount(0);
    await elementNode.click();
    await expectSelectedElement(page, elementId);
    await expectEmbeddedFrame(page, "canvas-element");
    await shot(page, "atlas-canvas-reveals-tree-selection");

    await overview.click();
    await expect(overview).toHaveAttribute("aria-current", "page");
    await expect(page.locator(".element-item.selected")).toHaveCount(0);
    await expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveCount(0);
    await expect(canvas.locator(".member-selected")).toHaveCount(0);
    await expect(canvas.getByTestId("aspect-modules")).toBeVisible();
    await expect.poll(() => new URL(page.url()).searchParams.get("element")).toBeNull();
    await expectEmbeddedFrame(page, "cleared-element");

    await expect(page.getByText(/Inconsistent unresolved target/i)).toHaveCount(0);
    await expect(page.getByText(/missing field/i)).toHaveCount(0);
    await expect(page.locator('[data-state="error"]')).toHaveCount(0);
    await expect(page.getByRole("alert").filter({ hasText: /error|failed|rejected/i })).toHaveCount(0);
    expect(consoleErrors, "Atlas console errors").toEqual([]);
  });
}

/**
 * @implements REQ-175
 */
for (const selection of ["aspect", "element"] as const) {
  test(`project overview appears once and clears the ${selection} selection @atlas-single-overview @atlas-project-overview-clears`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    const consoleErrors: string[] = [];
    page.on("console", message => {
      if (message.type() === "error") consoleErrors.push(message.text());
    });
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
    await expectOverviewChrome(page);
    const overview = page.getByRole("button", { name: "Project overview", exact: true });
    await expect(overview).toHaveCount(1);
    await expect(page.getByText("Project overview", { exact: true })).toHaveCount(1);
    await expect(overview).toHaveAttribute("aria-current", "page");
    await expect(page.locator("#atlas-toolbar-host").getByText("Project overview", { exact: true })).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Knowledge canvas" }).locator(".breadcrumbs").getByText("Project overview", { exact: true })).toHaveCount(1);

    await page.getByTestId("tree-aspect-modules").click();
    if (selection === "element") {
      await page.locator('.element-item[data-element-id="MOD-1"]').click();
      await expectSelectedElement(page, "MOD-1");
    } else {
      await expect.poll(() => new URL(page.url()).searchParams.get("element")).toBe("modules");
      await expect(page.getByRole("region", { name: "Knowledge canvas" }).locator(".breadcrumbs")).toContainText("Software System Modules");
    }
    await expect(overview).toHaveCount(1);
    await expect(overview).not.toHaveAttribute("aria-current", "page");
    await expectOverviewChrome(page);
    await shot(page, "atlas-project-overview-before-clear");

    await overview.click();
    await expect(overview).toHaveAttribute("aria-current", "page");
    await expect(page.getByTestId("canvas")).toHaveAttribute("data-camera-state", "ready");
    await expect(page.locator(".element-item.selected")).toHaveCount(0);
    await expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveCount(0);
    await expect(page.getByTestId("canvas").locator(".member-selected")).toHaveCount(0);
    await expect(page.getByTestId("canvas").getByTestId("aspect-modules")).toBeVisible();
    await expect.poll(() => page.evaluate(() => new URL(location.href).searchParams.get("element"))).toBeNull();
    await expectOverviewChrome(page);
    const path = test.info().outputPath("atlas-project-overview.png");
    await page.screenshot({ path, fullPage: true });
    await test.info().attach("atlas-project-overview", { path, contentType: "image/png" });
    expect(consoleErrors, "Console errors").toEqual([]);
  });
}

/** @implements REQ-175 — include deferred tooltip text as well as rendered product text. */
async function expectNoProductName(page: Page): Promise<void> {
  const found = await page.evaluate(() => {
    const word = /\batlas\b/i;
    const hits: string[] = [];
    if (word.test(document.title)) hits.push(`document.title: ${document.title}`);
    if (word.test(document.body.innerText)) hits.push("visible text");
    for (const el of document.querySelectorAll("[title], [aria-label], [data-tip]")) {
      for (const attr of ["title", "aria-label", "data-tip"]) {
        const value = el.getAttribute(attr);
        if (value && word.test(value)) hits.push(`${el.tagName} ${attr}="${value}"`);
      }
    }
    return hits;
  });
  expect(found, "The word Atlas must not appear in visible text, title, aria-label or tooltips").toEqual([]);
}

/**
 * Atlas is an internal name: the word never reaches visible text, titles or aria-labels.
 *
 * @implements REQ-175
 */
test("embedded view shows the word Atlas nowhere @atlas-embedded-chrome @atlas-no-product-name", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  const consoleErrors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  await expect(page.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  await expectNoProductName(page);
  await page.getByTestId("tree-aspect-modules").click();
  await page.evaluate(() => document.fonts.ready);
  await expect(page.getByRole("navigation", { name: "Breadcrumb", exact: true })).toContainText("Software System Modules");
  await expectNoProductName(page);
  // Hover the active view tab so the dynamically rendered tooltip is checked too.
  const viewTab = page.getByTestId("axis-view-atlas");
  await viewTab.hover();
  const tooltip = page.getByRole("tooltip");
  await expect(tooltip).toBeVisible();
  await expect(tooltip).not.toBeEmpty();
  await expect(tooltip).not.toContainText(/\batlas\b/i);
  await expectNoProductName(page);
  await shot(page, "atlas-no-product-name");
  expect(consoleErrors, "Console errors").toEqual([]);
});

/**
 * The host search hint line never overlaps the Project overview title or the scope row.
 *
 * @implements REQ-205
 * @implements REQ-176
 */
for (const theme of ["light", "dark"] as const) {
  for (const width of [1440, 1100]) {
    test(`atlas header rows do not overlap the search hint at ${width}px in ${theme} @atlas-header-no-overlap`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
      const consoleErrors: string[] = [];
      page.on("console", message => {
        if (message.type() === "error") consoleErrors.push(message.text());
      });
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      const canvas = page.getByTestId("canvas");
      await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
      await expect(canvas).toHaveAttribute("data-camera-state", "ready");
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      await expect(page.getByTestId("view-atlas").locator(".se-atlas")).toHaveAttribute("data-theme", theme);
      await expect(page.locator("#atlas-toolbar-host input[data-atlas-omnibox]")).toBeVisible();
      // The host keeps the hint in flow. Measure a real, nonempty hint so
      // this regression cannot pass just because its selector matched nothing.
      const hint = page.locator("#atlas-toolbar-host").getByTestId("voice-message");
      await expect(hint).toHaveCount(1);
      await expect(hint).toBeVisible();
      await expect(hint).not.toBeEmpty();
      const row = page.getByRole("region", { name: "Knowledge canvas" }).locator(".atlas-host-row");
      const title = row.getByRole("button", { name: "Project overview", exact: true });
      await expect(title).toBeVisible();
      await expect(row.getByTestId("scope")).toHaveText("Scope: entire project");
      await expect(row.getByRole("button", { name: "Lifecycle status", exact: true })).toBeVisible();
      await expect(row.getByRole("button", { name: "More canvas tools", exact: true })).toBeVisible();
      await page.evaluate(() => document.fonts.ready);

      const geometry = await page.evaluate(() => {
        const toolbar = document.querySelector('#atlas-toolbar-host')!.closest('.slim-toolbar')!;
        const searchControls = document.querySelector('#atlas-toolbar-host .voice-controls')!;
        const header = document.querySelector('.se-atlas .atlas-host-row')!;
        const title = header.querySelector('.crumb-root')!;
        const scope = header.querySelector('[data-testid="scope"]')!;
        const tools = header.querySelector('.atlas-host-tools')!;
        const hints = [...document.querySelectorAll('#atlas-toolbar-host [data-testid="voice-message"]')];
        const visible = (el: Element) => {
          const r = el.getBoundingClientRect();
          const style = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && style.visibility === "visible" && style.display !== "none";
        };
        const box = (el: Element) => {
          const { left, top, right, bottom, width, height } = el.getBoundingClientRect();
          return { left, top, right, bottom, width, height };
        };
        const scopeParts = [scope, tools].map(box);
        // The scope chip and its adjacent buttons share a row with the title.
        // Measure their combined bounds, excluding the title itself.
        const scopeRow = {
          left: Math.min(...scopeParts.map(r => r.left)), top: Math.min(...scopeParts.map(r => r.top)),
          right: Math.max(...scopeParts.map(r => r.right)), bottom: Math.max(...scopeParts.map(r => r.bottom)),
        };
        const targets = [title, scope, tools, ...tools.querySelectorAll('button, input, select')].filter(visible);
        const clipped: string[] = [];
        const occluded: string[] = [];
        // Outer bounds can fit even when a flex item truncates its own text.
        for (const el of [title, scope]) {
          const label = el.textContent?.trim();
          if (el.scrollWidth > el.clientWidth + 1) clipped.push(`${label}: text clips horizontally`);
          if (el.scrollHeight > el.clientHeight + 1) clipped.push(`${label}: text clips vertically`);
        }
        for (const el of targets) {
          const r = box(el);
          const label = el.getAttribute("aria-label") || el.textContent?.trim() || el.className;
          if (r.left < 0 || r.top < 0 || r.right > innerWidth || r.bottom > innerHeight) clipped.push(`${label}: viewport`);
          for (let ancestor = el.parentElement; ancestor; ancestor = ancestor.parentElement) {
            const a = box(ancestor), style = getComputedStyle(ancestor);
            // The clipping area excludes borders and scrollbars. Comparing
            // outer border boxes can miss a control cut at those inner edges.
            const left = a.left + ancestor.clientLeft, top = a.top + ancestor.clientTop;
            const right = left + ancestor.clientWidth, bottom = top + ancestor.clientHeight;
            if (/(auto|scroll|hidden|clip)/.test(style.overflowX) && (r.left < left - 0.5 || r.right > right + 0.5)) clipped.push(`${label}: ${ancestor.className} clips horizontally`);
            if (/(auto|scroll|hidden|clip)/.test(style.overflowY) && (r.top < top - 0.5 || r.bottom > bottom + 0.5)) clipped.push(`${label}: ${ancestor.className} clips vertically`);
          }
          // Bounds alone cannot detect another panel painted over a control.
          // Sample each edge as well as the center to catch partial coverage.
          const centerX = (r.left + r.right) / 2, centerY = (r.top + r.bottom) / 2;
          const insetX = Math.min(1, r.width / 2), insetY = Math.min(1, r.height / 2);
          const points = [
            { edge: "center", x: centerX, y: centerY },
            { edge: "top", x: centerX, y: r.top + insetY },
            { edge: "bottom", x: centerX, y: r.bottom - insetY },
            { edge: "left", x: r.left + insetX, y: centerY },
            { edge: "right", x: r.right - insetX, y: centerY },
          ];
          for (const point of points) {
            const hit = document.elementFromPoint(point.x, point.y);
            if (!hit || !el.contains(hit)) occluded.push(`${label}: ${point.edge} covered by ${hit?.tagName ?? "viewport"}`);          }
        }
        return {
          toolbar: box(toolbar), searchControls: box(searchControls), header: box(header), title: box(title), scopeRow, scope: box(scope), tools: box(tools),
          hintCount: hints.length, hints: hints.filter(visible).map(box),
          controls: targets.map(el => ({ label: el.getAttribute("aria-label") || el.textContent?.trim(), box: box(el) })),
          clipped, occluded,
        };
      });
      await test.info().attach(`atlas-header-boxes-${width}-${theme}`, {
        body: JSON.stringify(geometry, null, 2), contentType: "application/json",
      });
      await shot(page, `atlas-header-${width}-${theme}`);
      expect(geometry.hintCount, "Exactly one host search hint renders").toBe(1);
      expect(geometry.hints, "The hint must be visible for the spacing regression").toHaveLength(1);
      expect(geometry.title.width).toBeGreaterThan(0);
      expect(geometry.title.height).toBeGreaterThan(0);
      expect(geometry.scope.width).toBeGreaterThan(0);
      expect(geometry.scope.height).toBeGreaterThan(0);
      expect(geometry.tools.width).toBeGreaterThan(0);
      expect(geometry.tools.height).toBeGreaterThan(0);
      expect(geometry.clipped, "Title, scope and every visible scope control must fit without clipping").toEqual([]);
      expect(geometry.occluded, "Title, scope and every visible scope control must be uncovered at their center and edges").toEqual([]);
      // The hint must clear the whole header, including its padding; it
      // cannot occupy a gap between the title and scope in an overlay.
      for (const hint of geometry.hints) {
        // A hint displaced below the header could avoid the title and scope
        // while still floating over the canvas. Its own space is in the toolbar.
        expect(hint.left, "Search hint starts inside the toolbar").toBeGreaterThanOrEqual(geometry.toolbar.left);
        expect(hint.right, "Search hint ends inside the toolbar").toBeLessThanOrEqual(geometry.toolbar.right);
        expect(hint.top, "Search hint starts inside the toolbar").toBeGreaterThanOrEqual(geometry.toolbar.top);
        expect(hint.bottom, "Toolbar reserves the full search hint height").toBeLessThanOrEqual(geometry.toolbar.bottom);
        expect(hint.top, "Search hint reserves its own line below the search controls").toBeGreaterThanOrEqual(geometry.searchControls.bottom);
        expect(hint.bottom, "Search hint ends before the Atlas header").toBeLessThanOrEqual(geometry.header.top);
        const header = geometry.header;
        const overlap = hint.left < header.right && header.left < hint.right
          && hint.top < header.bottom && header.top < hint.bottom;
        expect(overlap, `Search hint intersects the header: ${JSON.stringify({ hint, header })}`).toBe(false);
      }
      const regions = [
        { name: "Project overview", box: geometry.title },
        { name: "scope row and buttons", box: geometry.scopeRow },
        ...geometry.hints.map(box => ({ name: "search hint", box })),
      ];
      for (let i = 0; i < regions.length; i++) {
        for (const other of regions.slice(i + 1)) {
          const a = regions[i].box, b = other.box;
          const overlap = a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
          expect(overlap, `${regions[i].name} intersects ${other.name}: ${JSON.stringify({ a, b })}`).toBe(false);
        }
      }
      expect(consoleErrors, "Atlas console errors").toEqual([]);
    });
  }
}

/**
 * @implements REQ-241
 * The canvas header buttons keep one right-aligned position with the
 * Inspector open or closed, and the Inspector never covers them.
 */
for (const [width, height] of [[1440, 900], [1100, 800]] as const) {
  test(`atlas header buttons keep one right-aligned position at ${width}x${height} @atlas-header-buttons-aligned`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width, height });
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    const canvas = page.getByTestId("canvas");
    await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
    await expect(canvas).toHaveAttribute("data-camera-state", "ready");
    const row = page.getByRole("region", { name: "Knowledge canvas" }).locator(".atlas-host-row");
    await expect(row.getByRole("button", { name: "More canvas tools", exact: true })).toBeVisible();
    const toggle = page.locator("#atlas-toolbar-host").getByRole("button", { name: "Toggle inspector" });
    await expect(toggle).toBeVisible();

    const measure = () => page.evaluate(() => {
      const row = document.querySelector(".se-atlas .atlas-host-row")!;
      const scope = row.querySelector('[data-testid="scope"]')!;
      const lifecycle = row.querySelector('button[aria-label="Lifecycle status"]')!;
      const more = row.querySelector('button[aria-label="More canvas tools"]')!;
      const toolbar = document.querySelector("#atlas-toolbar-host")!.closest(".slim-toolbar")!.getBoundingClientRect();
      const inspector = document.querySelector(".se-atlas .inspector")?.getBoundingClientRect() ?? null;
      const boxes = [scope, lifecycle, more].map(el => el.getBoundingClientRect());
      const covered = inspector
        ? boxes.some(b => b.left < inspector.right && b.right > inspector.left && b.top < inspector.bottom && b.bottom > inspector.top)
        : false;
      return {
        lefts: boxes.map(b => Math.round(b.left)),
        rights: boxes.map(b => Math.round(b.right)),
        toolbarRight: Math.round(toolbar.right),
        inspector: Boolean(inspector),
        covered,
      };
    });

    const inspectorCount = () => page.locator(".se-atlas .inspector").count();
    if (await inspectorCount() === 0) await toggle.click();
    await expect.poll(inspectorCount).toBeGreaterThan(0);
    const open = await measure();
    await toggle.click();
    await expect.poll(inspectorCount).toBe(0);
    const closed = await measure();

    expect(open.inspector).toBe(true);
    expect(open.covered).toBe(false);
    expect(closed.lefts).toEqual(open.lefts);
    expect(closed.rights).toEqual(open.rights);
    expect(Math.abs(open.rights[2] - open.toolbarRight)).toBeLessThanOrEqual(16);
    expect(Math.abs(closed.rights[2] - closed.toolbarRight)).toBeLessThanOrEqual(16);
  });
}

/**
 * @implements CON-207
 * The view question sits in the breadcrumb row after the last crumb, never in the toolbar row.
 */
for (const theme of ["light", "dark"] as const) {
  for (const width of [1440, 1100]) {
    test(`atlas view question follows the last crumb at ${width}px in ${theme} @atlas-view-question`, async ({ page }) => {
      test.setTimeout(120_000);
      await page.setViewportSize({ width, height: 900 });
      await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
      const consoleErrors: string[] = [];
      page.on("console", message => {
        if (message.type() === "error") consoleErrors.push(message.text());
      });
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      const canvas = page.getByTestId("canvas");
      await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
      await page.getByTestId("tree-aspect-modules").click();
      const crumbs = page.getByRole("region", { name: "Knowledge canvas" }).locator(".breadcrumbs");
      await expect(crumbs).toContainText("Software System Modules");
      const question = crumbs.getByTestId("atlas-view-question");
      await expect(question).toBeVisible();
      await expect(question).toHaveText(/^: \S.*\?.*$/);
      await expect(page.locator(".slim-toolbar").getByTestId("view-question-line")).toHaveCount(0);
      await page.evaluate(() => document.fonts.ready);
      const fit = await question.evaluate((el) => ({
        clipped: el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1,
        title: el.getAttribute("title"),
        text: el.textContent,
      }));
      expect(fit.clipped, "The question is never cut").toBe(false);
      expect(fit.text).toBe(`: ${fit.title}`);
      await question.hover();
      await expect(question).toHaveAttribute("title", fit.title!);
      await shot(page, `atlas-view-question-${width}-${theme}`);
      expect(consoleErrors, "Atlas console errors").toEqual([]);
      await expect(page.getByRole("alert").filter({ hasText: /error|failed|rejected/i })).toHaveCount(0);
    });
  }
}
