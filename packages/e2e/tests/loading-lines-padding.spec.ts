import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, stubInboxFeed } from "./helpers.js";
import { atlasFixture } from "./atlas-fixture.js";

/**
 * The Atlas and trace loading lines keep the main area's left padding: each
 * is the shared loading state (`.loading-state`, WID-011) with a non-zero left
 * padding, in the light and the dark theme, while the data calls are held.
 *
 * «Validating prepared view…» belongs to the plugin's prepared-view dialog,
 * which the host embedding turns off (`features.prepared: false`), so its line
 * is read from the plugin bundle the host serves.
 *
 * @implements COM-2081
 * @implements SCR-009
 * @implements WID-077
 * @implements WID-088
 * @implements WID-126
 */
const ERROR_UI = '[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid*="toast"]';
const MIN_LEFT_PX = 8;

function watchErrors(page: Page): () => Promise<string[]> {
  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));
  return async () => [...errors, ...(await page.locator(ERROR_UI).allInnerTexts())];
}

/** Holds every MCP `tools/call` of `tool`: the request never answers while the test runs. */
async function holdMcpTool(page: Page, tool: string): Promise<void> {
  const { mcpPort } = readPorts();
  await page.route((url) => url.port === String(mcpPort), (route) => {
    if ((route.request().postData() ?? "").includes(`"name":"${tool}"`)) return new Promise<void>(() => {});
    return route.fallback();
  });
}

/** The line carries the shared class, a non-zero left padding, and its text sits off the main area's left edge. */
async function expectPadded(page: Page, line: Locator, name: string, theme: string): Promise<void> {
  await expect(line).toBeVisible({ timeout: 30_000 });
  await expect(line).toHaveClass(/\bloading-state\b/);
  const box = await line.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const text = Array.from(range.getClientRects()).filter((r) => r.width > 0);
    const main = el.closest("main, .main-content, [data-testid^='view-']") ?? document.body;
    return {
      paddingLeft: parseFloat(getComputedStyle(el).paddingLeft),
      textLeft: Math.min(...text.map((r) => r.left)),
      areaLeft: main.getBoundingClientRect().left,
    };
  });
  expect(box.paddingLeft, `${name}: left padding`).toBeGreaterThan(0);
  expect(box.textLeft - box.areaLeft, `${name}: text off the main area's left edge`).toBeGreaterThanOrEqual(MIN_LEFT_PX);
  await test.info().attach(`loading-lines-${name}-${theme}`, { body: await page.screenshot(), contentType: "image/png" });
}

for (const theme of ["light", "dark"] as const) {
  test.describe(`loading lines, ${theme} theme`, () => {
    test.beforeEach(async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
    });

    test(`Traces «Loading aspect chart…» keeps the left padding in ${theme} @loading-lines-padding`, async ({ page }) => {
      const errors = watchErrors(page);
      await holdMcpTool(page, "list_all_elements");
      await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const line = page.locator('[data-testid="view-trace"] .loading-state').filter({ hasText: "Loading aspect chart…" });
      await expectPadded(page, line, "aspect-chart", theme);
      expect(await errors(), "no console error or error toast").toEqual([]);
    });

    test(`Traces «Loading diagram views…» keeps the left padding in ${theme} @loading-lines-padding`, async ({ page }) => {
      const errors = watchErrors(page);
      await atlasFixture(page, { pendingPrepared: true });
      await page.addInitScript(() => localStorage.setItem("specEditor.treeFilter", "MOD")); // WID-126: a filter makes Traces wait for the catalogue
      await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const line = page.locator(".loading-state").filter({ hasText: "Loading diagram views…" });
      await expectPadded(page, line, "atlas-views", theme);
      expect(await errors(), "no console error or error toast").toEqual([]);
    });

    test(`Model «Initializing Atlas…» keeps the left padding in ${theme} @loading-lines-padding`, async ({ page }) => {
      const errors = watchErrors(page);
      await atlasFixture(page, { pendingSnapshot: true });
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
      const line = page.locator(".se-atlas.loading-state").filter({ hasText: "Initializing Atlas…" });
      await expectPadded(page, line, "initializing-atlas", theme);
      expect(await errors(), "no console error or error toast").toEqual([]);
    });
  });
}

test("Atlas «Validating prepared view…» is the shared loading state with padding @loading-lines-padding", async ({ page }) => {
  // The loader reads the manifest from the MCP server's plugin listing: take the address the page used.
  const manifestResponse = page.waitForResponse((r) => r.url().includes("/plugins/atlas/manifest.json"));
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const response = await manifestResponse;
  const manifest = await response.json();
  const bundle = await page.evaluate((url) => fetch(url).then((r) => r.text()), new URL(manifest.entry, response.url()).href);
  const at = bundle.indexOf("Validating prepared view");
  expect(at, "the plugin bundle carries the line").toBeGreaterThan(-1);
  // The props of the element whose child is the line: from its `"p"` tag up to the text.
  const before = bundle.slice(Math.max(0, at - 300), at);
  const element = before.slice(before.lastIndexOf('"p"'));
  expect(element, "rendered as the shared loading state").toMatch(/className:\s*"loading-state"/);
  expect(element, "with the loading state's padding").toMatch(/style:\s*\{\s*padding:\s*40\s*\}/);
});

/** Left content edge of every visible text run, button and link in the viewport, offenders named. */
async function leftEdgeOffenders(page: Page): Promise<string[]> {
  return page.evaluate((min) => {
    const bad: string[] = [];
    const visible = (el: Element) => {
      const s = getComputedStyle(el);
      return s.visibility !== "hidden" && s.display !== "none" && Number(s.opacity) !== 0;
    };
    const check = (label: string, left: number, width: number) => {
      if (width > 0 && left < min && left + width > 0) bad.push(`${label} @${Math.round(left)}px`);
    };
    for (const el of Array.from(document.querySelectorAll("button, a[href], [role='button'], [role='link']"))) {
      if (!visible(el)) continue;
      // The content edge: a full-width row (a tree header) may span the panel while its content keeps the padding.
      const r = el.getBoundingClientRect();
      const s = getComputedStyle(el);
      const inset = parseFloat(s.borderLeftWidth) + parseFloat(s.paddingLeft);
      check(`${el.tagName.toLowerCase()} "${(el.textContent ?? "").trim().slice(0, 30)}"`, r.left + inset, r.width - inset);
    }
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const text = (n.textContent ?? "").trim();
      const parent = n.parentElement;
      if (!text || !parent || !visible(parent) || parent.closest("script, style, noscript")) continue;
      const range = document.createRange();
      range.selectNodeContents(n);
      for (const r of Array.from(range.getClientRects())) check(`text "${text.slice(0, 30)}"`, r.left, r.width);
    }
    return bad;
  }, MIN_LEFT_PX);
}

/** Opens the Inbox through its tile; at narrow width the tile sits in the collapsed drawer, so the drawer opens first. */
async function openInbox(page: Page): Promise<void> {
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript(`window.__SPEC_EDITOR_MCP_PORT__=${mcpPort};`);
  await page.goto(`${baseUrl}?time=run&media=text`, { waitUntil: "load" });
  await page.waitForFunction(
    () => (window as unknown as { __specEditor?: { plugins?: { status?: string } } }).__specEditor?.plugins?.status === "ready",
  );
  const drawerToggle = page.locator(".sidebar-drawer-toggle");
  if (await drawerToggle.isVisible()) {
    await drawerToggle.click();
    const inboxTile = page.getByTestId("axis-inbox-tile");
    if (!(await inboxTile.isVisible())) await page.getByTestId("axis-path").click();
    await inboxTile.click();
  } else {
    await page.locator('[data-spec-id="CON-103"]').first().click();
  }
  await page.locator('[data-testid="view-inbox"]').first().waitFor({ state: "visible", timeout: 20_000 });
  // The drawer covers the page it navigated to: close it so only the Inbox is measured.
  if (await page.locator(".sidebar-drawer-backdrop").isVisible()) await page.keyboard.press("Escape");
  await expect(page.locator(".sidebar-drawer-backdrop")).toHaveCount(0);
}

for (const [width, height] of [[860, 700], [1440, 900]] as const) {
  test(`Inbox duty summary and empty detail keep the left padding at ${width}x${height} @loading-lines-padding`, async ({ page }) => {
    const errors = watchErrors(page);
    await page.setViewportSize({ width, height });
    await stubInboxFeed(page, { open_count: 0, open_count_owner: 0, open_count_team: 0, questions: [] });
    await openInbox(page);
    await expect(page.getByTestId("duty-summary-panel").first()).toBeVisible();
    expect(await leftEdgeOffenders(page), "no text, button or link touches the viewport's left edge").toEqual([]);
    await test.info().attach(`inbox-left-edge-${width}x${height}`, { body: await page.screenshot(), contentType: "image/png" });
    expect(await errors(), "no console error or error toast").toEqual([]);
  });
}
