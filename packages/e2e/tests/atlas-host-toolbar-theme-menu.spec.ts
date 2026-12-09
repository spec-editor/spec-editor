import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";
import { atlasFixture } from "./atlas-fixture.js";
import { atlasLayoutProbe } from "./atlas-layout-probe.js";

/**
 * Embedded Atlas: header controls sit in the shell toolbar row (no second header
 * row), Atlas buttons and canvas surface follow the host tokens in both themes,
 * and the Design × Graph menu routes Traces and Model by `view=`, Back included.
 *
 * @implements REQ-175
 * @implements REQ-176
 * @implements REQ-177
 * @implements REQ-178
 */
const THEMES = ["light", "dark"] as const;
const WIDTHS = [1440, 1100] as const;

// Recording scenarios may use the microphone without a browser permission prompt.
test.beforeEach(async ({ context }) => {
  await context.grantPermissions(["microphone"]);
});

test.afterEach(async ({ page }, testInfo) => {
  if (testInfo.status !== testInfo.expectedStatus && !page.isClosed()) {
    await shot(page, "atlas-failed-state");
  }
});

async function shot(page: Page, name: string): Promise<void> {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path, fullPage: true });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test.describe("Model and Traces host toolbar, theme and menu", { tag: "@atlas-host-toolbar-theme-menu" }, () => {
  test("atlas microphone stays visible before permission is granted", async ({ page, context }) => {
    await context.clearPermissions();
    await page.route("**/api/atlas/speech/status", route => route.fulfill({ json: {
      engine: "test-provider", ready: true, model: "test-model", maxSeconds: 30,
    } }));
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
    const mic = page.locator("#atlas-toolbar-host").getByRole("button", { name: "Hold to talk", exact: true });
    await expect(mic).toBeVisible();
    await expect(mic).toBeEnabled();
  });

  for (const providerState of ["unavailable", "failed"] as const) {
    test(`atlas microphone stays in the host toolbar when speech is ${providerState}`, async ({ page }) => {
      await page.route("**/api/atlas/speech/status", route => route.fulfill({
        status: providerState === "failed" ? 503 : 200,
        json: { engine: "test-provider", ready: false, model: null, maxSeconds: 30 },
      }));
      await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
      await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
      const host = page.locator("#atlas-toolbar-host");
      const mic = host.getByRole("button", { name: "Hold to talk", exact: true });
      await expect(mic).toBeVisible();
      await expect(mic).toBeDisabled();
      await expect(mic).toHaveAttribute("title", "Voice input is not available on this server");
      await expect(host.locator("input[data-atlas-omnibox]")).toBeEnabled();
    });
  }

  test("atlas header controls sit in the shell toolbar row with no second header row @atlas-host-header", async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize({ width: 1440, height: 900 });
    await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
    const host = page.locator("#atlas-toolbar-host");
    await expect(host).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
    // Search/command input, Read summary, Conversation and the layout toggle render into the host container.
    await expect(host.locator("input[data-atlas-omnibox]")).toBeVisible();
    await expect(host.getByRole("button", { name: "Hold to talk", exact: true })).toBeVisible();
    await expect(host.getByRole("button", { name: "Run", exact: true })).toBeVisible();
    await expect(host.getByRole("button", { name: "Read summary" })).toBeVisible();
    await expect(host.getByRole("button", { name: /^Conversation/ })).toBeVisible();
    await expect(host.getByRole("button", { name: "Toggle inspector", exact: true })).toBeVisible();

    const toolbar = await page.locator(".slim-toolbar").boundingBox();
    const box = await host.boundingBox();
    expect(box && toolbar).toBeTruthy();
    expect(box!.y).toBeGreaterThanOrEqual(toolbar!.y);
    expect(box!.y + box!.height).toBeLessThanOrEqual(toolbar!.y + toolbar!.height);
    await expect(page.locator(".se-atlas header.topbar")).toHaveCount(0);
    // The toolbar toggle must operate the docked inspector.
    const inspector = page.getByRole("complementary", { name: "Selection inspector" });
    await expect(inspector).toBeVisible();
    await host.getByRole("button", { name: "Toggle inspector" }).click();
    await expect(inspector).toHaveCount(0);
    await host.getByRole("button", { name: "Toggle inspector" }).click();
    await expect(inspector).toBeVisible();
    await shot(page, "atlas-toolbar-row");
  });

  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      test(`atlas buttons and canvas surface use host tokens at ${width}px in ${theme} theme @atlas-host-theme`, async ({ page }) => {
        test.setTimeout(120_000);
        await page.setViewportSize({ width, height: 900 });
        // The host's own init script applies the stored theme before first paint.
        await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
        await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
        const canvas = page.getByTestId("canvas");
        await expect(canvas).toBeVisible({ timeout: 30_000 });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        // Project overview belongs to the plugin breadcrumb; use a real toolbar control.
        const button = page.locator("#atlas-toolbar-host").getByRole("button", { name: "Read summary", exact: true });
        await expect(button).toBeVisible();
        await page.getByRole("button", { name: "Lifecycle status", exact: true }).click();
        await expect(page.getByTestId("status-legend")).toBeVisible();
        await page.mouse.move(0, 899);

        const readColours = () => page.evaluate(() => {
          const probe = (decl: string) => {
            const el = document.createElement("div");
            el.style.cssText = decl;
            document.body.appendChild(el);
            const cs = getComputedStyle(el);
            const out = { color: cs.color, background: cs.backgroundColor, border: cs.borderTopColor };
            el.remove();
            return out;
          };
          const tokens = {
            text: probe("color:var(--text)").color,
            textMuted: probe("color:var(--text-muted)").color,
            bgInput: probe("background:var(--bg-input)").background,
            border: probe("border:1px solid var(--border);").border,
            bg: probe("background:var(--bg)").background,
          };
          const statusTokens = { draft: "--status-warn", reviewed: "--status-info", confirmed: "--status-ok", blocked: "--status-fail", deprecated: "--text-muted" };
          const statuses = Object.entries(statusTokens).map(([status, token]) => ({
            status,
            expected: probe(`background:var(${token})`).background,
            actual: getComputedStyle(document.querySelector(`[data-testid="status-legend"] [data-status="${status}"] i`)!).backgroundColor,
          }));
          const btn = getComputedStyle(document.querySelector('#atlas-toolbar-host button[aria-label="Read summary"]')!);
          const input = getComputedStyle(document.querySelector("#atlas-toolbar-host input[data-atlas-omnibox]")!);
          const cv = getComputedStyle(document.querySelector('[data-testid="canvas"]')!);
          const workspace = getComputedStyle(document.querySelector('[aria-label="Knowledge canvas"]')!);
          return {
            tokens,
            btn: { color: btn.color, background: btn.backgroundColor, border: btn.borderTopColor, fontFamily: btn.fontFamily },
            input: { color: input.color, background: input.backgroundColor, border: input.borderTopColor },
            canvas: { background: cv.backgroundColor, color: cv.color },
            workspace: { background: workspace.backgroundColor, color: workspace.color },
            bodyFont: getComputedStyle(document.body).fontFamily,
            statuses,
          };
        });
        const assertHostColours = (read: Awaited<ReturnType<typeof readColours>>) => {
          expect(read.btn.background).toBe(read.tokens.bgInput);
          expect(read.btn.border).toBe(read.tokens.border);
          expect(read.btn.color).toBe(read.tokens.textMuted);
          expect(read.btn.fontFamily).toBe(read.bodyFont);
          expect(read.input).toEqual({ color: read.tokens.text, background: read.tokens.bgInput, border: read.tokens.border });
          expect(read.canvas).toEqual({ background: read.tokens.bg, color: read.tokens.text });
          expect(read.workspace).toEqual({ background: read.tokens.bg, color: read.tokens.text });
          for (const status of read.statuses) expect(status.actual, status.status).toBe(status.expected);
        };
        const read = await readColours();
        await test.info().attach(`atlas-computed-colours-${width}-${theme}`, { body: JSON.stringify(read, null, 2), contentType: "application/json" });
        await shot(page, `atlas-theme-${width}-${theme}`);
        assertHostColours(read);

        // Distinct host colours catch a hard-coded plugin palette that happens
        // to match the default theme. Both the portal and canvas must update.
        await page.addStyleTag({
          // Host theme rules also apply to the plugin's themed portal root.
          content: `:root, [data-theme] {
            --text: rgb(31, 47, 61) !important; --text-muted: rgb(83, 97, 109) !important;
            --bg: rgb(223, 229, 233) !important; --bg-input: rgb(197, 211, 227) !important;
            --border: rgb(113, 127, 139) !important; --status-warn: rgb(173, 107, 19) !important;
            --status-info: rgb(43, 101, 181) !important; --status-ok: rgb(37, 131, 73) !important;
            --status-fail: rgb(193, 53, 67) !important;
          }`,
        });
        await expect(async () => {
          const changed = await readColours();
          expect(changed.tokens).not.toEqual(read.tokens);
          expect(changed.tokens.bg).toBe("rgb(223, 229, 233)");
          assertHostColours(changed);
        }).toPass({ timeout: 5_000 });
        await test.info().attach(`atlas-custom-host-colours-${width}-${theme}`, { body: JSON.stringify(await readColours(), null, 2), contentType: "application/json" });
      });
    }
  }

  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      for (const focus of ["overview", "element"]) {
        test(`atlas controls above the canvas: at most 2 rows, 90 px, no duplicate labels, ${width}px ${theme}, ${focus} @atlas-layout-probe`, async ({ page }) => {
          test.setTimeout(120_000);
          await page.setViewportSize({ width, height: 900 });
          await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
          await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
          const canvas = page.getByTestId("canvas");
          await expect(canvas).toBeVisible({ timeout: 30_000 });
          await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
          await expect(page.locator("#atlas-toolbar-host input[data-atlas-omnibox]")).toBeVisible();
          if (focus === "element") {
            await page.getByTestId("tree-aspect-modules").click();
            await page.locator('.element-item[data-element-id="MOD-1"]').click();
            await expect(page.getByTestId("element-MOD-1")).toBeInViewport();
            await expect(page.getByRole("complementary", { name: "Selection inspector" }).locator(".selected-id")).toHaveText("MOD-1");
          }
          await page.evaluate(() => document.fonts.ready);

          const probe = await atlasLayoutProbe(page);
          await test.info().attach(`atlas-layout-probe-${width}-${theme}-${focus}`, { body: JSON.stringify(probe, null, 2), contentType: "application/json" });
          await shot(page, `atlas-layout-probe-${width}-${theme}-${focus}`);
          expect.soft(probe.rows.length, JSON.stringify(probe.rows)).toBeGreaterThan(0);
          expect.soft(probe.rows.length, JSON.stringify(probe.rows)).toBeLessThanOrEqual(2);
          expect.soft(probe.height).toBeGreaterThan(0);
          expect.soft(probe.height).toBeLessThanOrEqual(90);
          expect.soft(probe.duplicates).toEqual([]);
          expect.soft(probe.backArrows).toBe(0);
          expect.soft(probe.horizontalOverflow).toEqual([]);
          expect.soft(probe.clippedControls).toEqual([]);
          expect.soft(probe.occludedControls).toEqual([]);
          // Search, Read summary, Conversation and the layout toggle sit inside the shell toolbar row.
          const toolbarBox = (await page.locator(".slim-toolbar").first().boundingBox())!;
          const host = page.locator("#atlas-toolbar-host");
          const members = [
            host.locator("input[data-atlas-omnibox]"),
            host.getByRole("button", { name: "Read summary", exact: true }),
            host.getByRole("button", { name: /^Conversation/ }),
            host.getByRole("button", { name: "Toggle inspector", exact: true }),
          ];
          for (const member of members) {
            const r = (await member.boundingBox())!;
            expect.soft(r.x).toBeGreaterThanOrEqual(toolbarBox.x);
            expect.soft(r.x + r.width).toBeLessThanOrEqual(toolbarBox.x + toolbarBox.width);
            expect.soft(r.y).toBeGreaterThanOrEqual(toolbarBox.y);
            expect.soft(r.y + r.height).toBeLessThanOrEqual(toolbarBox.y + toolbarBox.height);
          }
          if (width === 1100 && focus === "overview") {
            const search = (await members[0].boundingBox())!;
            expect.soft(search.x - toolbarBox.x).toBeLessThanOrEqual(16);
          }
          // A lens must not insert a third row or move the canvas down.
          await page.getByRole("button", { name: "Lifecycle status", exact: true }).click();
          await expect(canvas.getByTestId("status-legend")).toBeVisible();
          const withLegend = await atlasLayoutProbe(page);
          await test.info().attach(`atlas-layout-probe-with-legend-${width}-${theme}-${focus}`, { body: JSON.stringify(withLegend, null, 2), contentType: "application/json" });
          expect.soft(withLegend.rows.length).toBeLessThanOrEqual(2);
          expect.soft(withLegend.height).toBe(probe.height);
          expect.soft(withLegend.duplicates).toEqual([]);
          expect.soft(withLegend.backArrows).toBe(0);
          expect.soft(withLegend.horizontalOverflow).toEqual([]);
          expect.soft(withLegend.clippedControls).toEqual([]);
          expect.soft(withLegend.occludedControls).toEqual([]);
        });
      }
    }
  }

  for (const theme of THEMES) {
    for (const width of WIDTHS) {
      // REQ-176#AC-5 selects the 1100 px variants by @atlas-toolbar-1100.
      test(`atlas toolbar row is fully visible at ${width} px and the search starts at its left edge in ${theme} @atlas-toolbar-layout${width === 1100 ? " @atlas-toolbar-1100" : ""}`, async ({ page }) => {
        test.setTimeout(120_000);
        await page.setViewportSize({ width, height: 900 });
        await page.addInitScript((t) => window.localStorage.setItem("theme", t), theme);
        await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
        await expect(page.getByTestId("canvas")).toBeVisible({ timeout: 30_000 });
        await expect(page.locator("html")).toHaveAttribute("data-theme", theme);
        const search = page.locator("#atlas-toolbar-host input[data-atlas-omnibox]");
        await expect(search).toBeVisible();
        const host = page.locator("#atlas-toolbar-host");
        for (const name of ["Hold to talk", "Run", "Read summary", "Conversation", "Toggle inspector"]) {
          await expect(host.getByRole("button", { name, exact: true })).toBeVisible();
        }
        const toolbar = await page.locator(".slim-toolbar").first().boundingBox();
        const box = await search.boundingBox();
        expect(box!.x).toBeGreaterThanOrEqual(0);
        expect(box!.x - toolbar!.x).toBeLessThanOrEqual(16);
        for (const b of await page.locator("#atlas-toolbar-host button, #atlas-toolbar-host input").all()) {
          const r = await b.boundingBox();
          expect(r).not.toBeNull();
          expect(r!.x).toBeGreaterThanOrEqual(toolbar!.x);
          expect(r!.x + r!.width).toBeLessThanOrEqual(width);
          expect(r!.y).toBeGreaterThanOrEqual(toolbar!.y);
          expect(r!.y + r!.height).toBeLessThanOrEqual(toolbar!.y + toolbar!.height);
          expect(await b.evaluate(el => {
            const r = el.getBoundingClientRect();
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            return !!hit && (el === hit || el.contains(hit));
          }), `Toolbar control is covered: ${await b.getAttribute("aria-label") || await b.textContent()}`).toBe(true);
        }
        await shot(page, `atlas-toolbar-${width}-${theme}`);
      });
    }
  }

  test("Traces and Model tiles route to view=trace and view=atlas and Back returns @design-graph-two-views", async ({ page }) => {
    test.setTimeout(120_000);
    await atlasFixture(page, { prepared: true });
    await page.setViewportSize({ width: 1440, height: 900 });
    // WID-126: Traces without an element or tree filter shows only a prompt, so scope the section to MOD-1.
    await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", view: "diagram" });
    await expect(page.getByTestId("axis-view-diagram")).toHaveAttribute("aria-selected", "true");
    const previousSection = page.url();
    await page.getByTestId("axis-media-image").click();
    await expect(page).toHaveURL(/view=atlas/);
    await expect(page.getByTestId("axis-view-trace")).toHaveText("Traces");
    await expect(page.getByTestId("axis-view-atlas")).toHaveText("Model");
    // REQ-206: Traces and Model are Atlas tiles; WID-081 Overview is a separate third tab.
    await expect(page.getByTestId("axis-switcher-view").locator('[role="tab"]:enabled')).toHaveCount(3);
    await expect(page.getByTestId("axis-view-editor")).toHaveCount(0);

    await page.getByTestId("axis-view-trace").click();
    await expect(page).toHaveURL(/view=trace/);
    await expect(page.getByTestId("view-trace").getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("axis-view-trace")).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("view-trace")).toBeVisible();
    const plugin = await page.getByTestId("view-trace").locator(".se-atlas").elementHandle();
    expect(plugin).not.toBeNull();
    await expect(page.getByTestId("view-trace").locator(".se-atlas")).toHaveAttribute("data-chrome", "host");
    await shot(page, "menu-trace");

    await page.getByTestId("axis-view-atlas").click();
    await expect(page).toHaveURL(/view=atlas/);
    await expect(page.getByTestId("view-atlas").getByTestId("canvas")).toBeVisible();
    await expect(page.getByTestId("axis-view-atlas")).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("prepared-investigation")).toHaveAttribute("data-view-id", "fixture-prepared-traces");
    // Prepared controls live in the tools menu, keeping the breadcrumb as the
    // only visible header, even after switching back from Traces.
    const preparedLayout = await atlasLayoutProbe(page);
    expect(preparedLayout.rows.length).toBeLessThanOrEqual(2);
    expect(preparedLayout.duplicates).toEqual([]);
    expect(preparedLayout.horizontalOverflow).toEqual([]);
    await page.getByRole("button", { name: "More canvas tools", exact: true }).click();
    await expect(page.getByRole("group", { name: "Representation", exact: true })).toBeVisible();
    await page.getByRole("button", { name: "More canvas tools", exact: true }).click();
    await shot(page, "menu-atlas");

    await page.goBack();
    await expect(page).toHaveURL(/view=trace/);
    await expect(page.getByTestId("view-trace").getByTestId("trace-workspace")).toBeVisible();
    await expect(page.getByTestId("axis-view-trace")).toHaveAttribute("aria-selected", "true");
    await page.goForward();
    await expect(page).toHaveURL(/view=atlas/);
    await expect(page.getByTestId("view-atlas").getByTestId("canvas")).toBeVisible();
    expect(await plugin!.evaluate(el => el === document.querySelector('[data-testid="view-atlas"] .se-atlas'))).toBe(true);
    await expect(page.getByTestId("view-atlas").locator(".se-atlas")).toHaveAttribute("data-chrome", "host");
    await expect(page.locator("#atlas-toolbar-host").getByRole("toolbar", { name: "Diagram controls" })).toBeVisible();
    await expect(page.locator(".trace-map-view, .se-atlas .brand, .se-atlas .statusbar, .se-atlas footer")).toHaveCount(0);

    // Return through Traces and the cell's first tile to the original section.
    await page.goBack();
    await expect(page).toHaveURL(/view=trace/);
    await page.goBack();
    await expect(page).toHaveURL(/view=atlas/);
    await page.goBack();
    await expect(page).toHaveURL(previousSection);
    await expect(page.getByTestId("axis-view-diagram")).toHaveAttribute("aria-selected", "true");
  });
});
