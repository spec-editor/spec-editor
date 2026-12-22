import { expect } from "@playwright/test";
import fs from "node:fs";
import net from "node:net";
import path from "node:path";
import { sampleProcess } from "../stand-watchdog.js";
import { pythonBin } from "../stand.js";
import { test } from "./console-guard.js";
import { openElementViewByUrl, stubInboxFeed } from "./helpers.js";

/**
 * S42 — Inbox tile of the axis matrix (CON-103, CON-104, CON-105), the app bar
 * project ticker (WID-108) and the tile's exclusion from the time axis.
 * Run with `--grep @axis-inbox`.
 *
 * @implements WID-012
 * @implements CON-103
 * @implements CON-103.render_inbox_tile
 * @implements CON-104
 * @implements CON-105
 * @implements CON-114
 * @implements CON-115
 * @implements CON-117
 * @implements WID-114
 * @implements WID-108
 */
const open = { elementId: "MOD-1", time: "design", media: "text", window: "7d" };
const matrix = (page: import("@playwright/test").Page) => page.locator('[data-spec-id="WID-012"]');
const param = (page: import("@playwright/test").Page, key: string) => new URL(page.url()).searchParams.get(key);
const PROJECT_NAME = "Checkout demo";

/** The fixture project configures no project name, so WID-108 would render
 * nothing; stub one into the `get_methodology` result, as AC-9 describes. */
async function withProjectName(page: import("@playwright/test").Page): Promise<void> {
  await page.route("**/mcp", async (route) => {
    if (!(route.request().postData() ?? "").includes('"get_methodology"')) return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    const parsed = JSON.parse(body.result.content[0].text);
    parsed.project_name = PROJECT_NAME;
    body.result.content[0].text = JSON.stringify(parsed);
    await route.fulfill({ response, json: body });
  });
}

test.use({ viewport: { width: 1440, height: 900 } });

/** @implements CON-103 @implements CON-104 @implements CON-105 */
test("inbox tile sits on top of column 1 and opens the Owner Inbox @axis-inbox @axis-inbox-tile-contract", async ({ page }) => {
  await openElementViewByUrl(page, open);
  // CON-130: the Inbox tile is its own tablist on top of column 1, above Design and Run.
  await expect(matrix(page).locator('[data-testid="axis-switcher-time"] [role="tab"]')).toHaveCount(2);
  const inbox = matrix(page).getByRole("tablist", { name: "Inbox", exact: true }).getByRole("tab");
  await expect(inbox).toHaveCount(1);
  await expect(inbox).toHaveAttribute("data-testid", "axis-inbox-tile");
  await expect(inbox).toBeVisible();
  expect(await matrix(page).locator('[data-axis-cell="1"]').evaluateAll((cells) => cells.map((cell) => cell.getAttribute("data-testid")))).toEqual([
    "axis-inbox-tile", "axis-time-design", "axis-time-run",
  ]);
  const tileBox = (await inbox.boundingBox())!;
  const designBox = (await page.locator('[data-testid="axis-time-design"]').boundingBox())!;
  const runBox = (await page.locator('[data-testid="axis-time-run"]').boundingBox())!;
  expect(tileBox.x).toBe(designBox.x);
  expect(tileBox.x).toBe(runBox.x);
  expect(tileBox.y + tileBox.height).toBeLessThanOrEqual(designBox.y);
  expect(designBox.y + designBox.height).toBeLessThanOrEqual(runBox.y);
  await page.locator('[data-testid="axis-inbox-tile"]').click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
});

/** @implements CON-104 @implements WID-048 @implements REQ-192 */
for (const ownerCount of [3, 0]) {
  test(`inbox tile uses owner count ${ownerCount} and hides the badge at zero @axis-inbox @axis-inbox-tile-contract`, async ({ page }) => {
    // Counts deliberately disagree with the returned rows and the all-audience total.
    await stubInboxFeed(page, {
      open_count: ownerCount + 7,
      open_count_owner: ownerCount,
      open_count_team: 7,
      questions: [],
    });
    await openElementViewByUrl(page, open);
    const tile = matrix(page).getByTestId("axis-inbox-tile");
    await expect(tile).toBeVisible();
    await tile.click();
    // The header confirms the feed has rendered, so zero cannot pass while pending.
    await expect(page.getByTestId("inbox-owner-count")).toContainText(`(${ownerCount})`);
    const badge = tile.getByTestId("axis-inbox-count");
    if (ownerCount > 0) {
      await expect(badge).toHaveText(String(ownerCount));
      await expect(badge).toHaveAttribute("data-spec-id", "WID-048");
    } else {
      await expect(badge).toHaveCount(0);
    }
    await expect(tile).toBeVisible();
    await expect(tile).toHaveAttribute("aria-selected", "true");
  });
}

test("inbox tile opens by keyboard @axis-inbox", async ({ page }) => {
  await openElementViewByUrl(page, open);
  await page.locator('[data-testid="axis-time-design"]').focus();
  await page.keyboard.press("ArrowUp");
  await expect(page.locator('[data-testid="axis-inbox-tile"]')).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
});

/** @implements CON-134 @implements CON-071 @implements WID-012 — SRC-BUG-809: stable geometry in every state. */
test("axis-matrix geometry is identical in Design x Graph, Run x Text and with Inbox open @axis-inbox @axis-geometry @stand-threads", async ({ page }, testInfo) => {
  // Reproduce the reported two-digit badge while retaining the fixture's real feed.
  await page.route("**/mcp", async (route) => {
    if (!(route.request().postData() ?? "").includes('"inbox"')) return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    const feed = JSON.parse(body.result.content[0].text);
    feed.open_count_owner = 60;
    body.result.content[0].text = JSON.stringify(feed);
    await route.fulfill({ response, json: body });
  });
  const capture = async (state: string) => {
    const root = matrix(page);
    await expect(root.getByTestId("axis-inbox-count")).toHaveText("60");
    await page.evaluate(() => document.fonts.ready);
    const geometry = await root.evaluate((root) => {
      const box = (el: Element) => {
        const { x, y, width, height } = el.getBoundingClientRect();
        return { x, y, width, height };
      };
      return {
        matrix: box(root),
        columns: [...root.querySelectorAll(":scope > .axis-switcher-group")].map((column) => ({
          box: box(column),
          rows: [...column.querySelectorAll("[data-axis-cell], [data-axis-hidden]")].map(box),
        })),
        labelsFit: [...root.querySelectorAll<HTMLElement>(".section-tab")]
          .every((el) => el.scrollWidth <= el.clientWidth + 1 && el.scrollHeight <= el.clientHeight + 1),
      };
    });
    const path = testInfo.outputPath(`axis-matrix-${state}.png`);
    await page.screenshot({ path });
    await testInfo.attach(`axis-matrix-${state}`, { path, contentType: "image/png" });
    await testInfo.attach(`axis-matrix-${state}-geometry`, {
      body: JSON.stringify(geometry, null, 2),
      contentType: "application/json",
    });
    expect(geometry.labelsFit, "every possible label fits its column").toBe(true);
    expect(geometry.columns).toHaveLength(3);
    expect(geometry.matrix.height).toBe(Math.max(...geometry.columns.map((column) => column.box.height)));
    for (const column of geometry.columns) {
      expect(column.box.y).toBe(geometry.matrix.y);
      expect(column.rows.length).toBeGreaterThanOrEqual(3);
      for (const [i, row] of column.rows.entries()) {
        expect(row.x).toBe(column.box.x);
        expect(row.width).toBe(column.box.width);
        expect(row.width).toBeGreaterThanOrEqual(44);
        expect(row.height).toBe(32);
        expect(row.y).toBe(geometry.matrix.y + i * 40);
      }
    }
    return geometry;
  };
  await openElementViewByUrl(page, { ...open, time: "design", media: "image" });
  await expect(matrix(page).getByTestId("axis-media-image")).toHaveAttribute("aria-selected", "true");
  const design = await capture("design-graph");
  await matrix(page).getByTestId("axis-time-run").click();
  await matrix(page).getByTestId("axis-media-text").click();
  await expect(matrix(page).getByTestId("axis-time-run")).toHaveAttribute("aria-selected", "true");
  await expect(matrix(page).getByTestId("axis-media-text")).toHaveAttribute("aria-selected", "true");
  const run = await capture("run-text");
  await page.locator('[data-testid="axis-inbox-tile"]').click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  const inbox = await capture("inbox");
  expect(run).toEqual(design);
  expect(inbox).toEqual(design);
  await expect(matrix(page).locator('[data-testid="axis-media-image"]')).toHaveCount(0);
  await expect(matrix(page).locator('[data-testid="axis-media-dynamic"]')).toHaveCount(0);
  await expect(matrix(page).getByTestId("axis-switcher-view").getByRole("tab")).toHaveCount(0);
  for (const media of ["image", "dynamic"]) {
    const placeholder = matrix(page).locator(`[data-axis-hidden="${media}"]`);
    await expect(placeholder).toBeHidden();
    await expect(placeholder).toHaveAttribute("aria-hidden", "true");
    expect(await placeholder.evaluate((el) => {
      (el as HTMLElement).focus();
      return document.activeElement === el;
    })).toBe(false);
  }
});

/** @implements CON-134 @implements CON-069 @implements WID-012 */
test("axis-matrix hides unavailable cells after choosing Inbox @axis-inbox @axis-unavailable @stand-threads", async ({ page }) => {
  await openElementViewByUrl(page, { ...open, media: "dynamic", view: "interaction" });
  const text = matrix(page).locator('[data-testid="axis-media-text"]');
  const graph = matrix(page).locator('[data-testid="axis-media-image"]');
  const dynamic = matrix(page).locator('[data-testid="axis-media-dynamic"]');
  await expect(dynamic).toHaveAttribute("aria-selected", "true");
  const inbox = matrix(page).locator('[data-testid="axis-inbox-tile"]');
  await inbox.click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  await expect(graph).toHaveCount(0);
  await expect(dynamic).toHaveCount(0);
  await expect(text).toHaveAttribute("aria-selected", "true");
  await expect(text).toHaveClass(/active/);
  await inbox.focus();
  await page.keyboard.press("Tab");
  await expect(text).toBeFocused();
  for (const key of ["ArrowDown", "ArrowUp", "w", "e", "Enter"]) {
    await page.keyboard.press(key);
    await expect(text).toBeFocused();
    await expect(inbox).toHaveAttribute("aria-selected", "true");
  }
  await page.locator('[data-testid="axis-time-design"]').click();
  await expect(dynamic).toBeVisible();
});

test("inbox tile is not a time axis value, resets the selection while open and restores nothing @axis-inbox", async ({ page }) => {
  await openElementViewByUrl(page, open);
  const tile = page.locator('[data-testid="axis-inbox-tile"]');
  await expect(tile).toHaveAttribute("aria-selected", "false");
  await expect(tile).not.toHaveAttribute("data-axis-column", /.*/);
  await tile.click();
  await expect(page.locator('[data-testid="view-inbox"]').first()).toBeVisible();
  expect(param(page, "time")).not.toBe("inbox");
  // CON-114: the Inbox replaces the selection — only the tile and TEXT are selected.
  await expect(tile).toHaveAttribute("aria-selected", "true");
  await expect(tile).toHaveClass(/active/);
  await expect(page.locator('[data-testid="axis-time-design"]')).toHaveAttribute("aria-selected", "false");
  await expect(page.locator('[data-testid="axis-media-text"]')).toHaveAttribute("aria-selected", "true");
  // Leaving via Design is a fresh selection and the tile goes inactive.
  await page.locator('[data-testid="axis-time-design"]').click();
  await expect(page.locator('[data-testid="view-inbox"]')).toHaveCount(0);
  await expect(tile).toHaveAttribute("aria-selected", "false");
  expect(param(page, "time")).toBe("design");
});

test("inbox has its own address and is not a Run x Text view @inbox-own-address @axis-inbox", async ({ page }) => {
  // WID-114: feed stubbed to two owner questions, so tile and header both read 2.
  const stamp = "2026-01-01T10:00:00.000Z";
  const feed = ["Q-4201", "Q-4202"].map((id) => ({
    id, kind: "question", filterKind: "question", status: "open", audience: "owner",
    title: `Question ${id}`, text: `Full text of ${id}`, timestamp: stamp, sourceLabel: "analyst", sourceKind: "agent",
  }));
  await page.route("**/mcp", async (route) => {
    if (!(route.request().postData() ?? "").includes('"inbox"')) return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    body.result.content[0].text = JSON.stringify({ questions: [], open_count: 0, open_count_owner: 0, open_count_team: 0 });
    await route.fulfill({ response, json: body });
  });
  await page.addInitScript((items) => {
    let shell: unknown;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value: { api: { registerOwnerInboxSource: (s: () => Promise<unknown[]>) => void } }) => {
        shell = value;
        value.api.registerOwnerInboxSource(async () => items);
      },
    });
  }, feed);
  await openElementViewByUrl(page, { time: "design", media: "text", view: "inbox", viewTestId: "view-inbox" });
  await expect(page.locator('[data-testid="axis-inbox-tile"]')).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-testid="axis-inbox-count"]')).toHaveText("2");
  await expect(page.locator('[data-testid="inbox-owner-count"]')).toContainText("(2)");
  await page
    .locator('[data-testid="view-inbox"] .owner-inbox-screen-row[data-question-id="Q-4201"] .owner-inbox-screen-row-title')
    .click();
  await expect(page.locator('.inbox-details-panel[data-spec-id="WID-047"]')).toContainText("Q-4201");
  await page.screenshot({ path: "test-results/inbox-screen-wid-114.png" });
  await test.info().attach("inbox-screen-wid-114", { path: "test-results/inbox-screen-wid-114.png", contentType: "image/png" });
  // CON-117: exactly one control labelled Inbox on the main screen.
  await expect(page.getByRole("tab", { name: /^Inbox/ })).toHaveCount(1);
  await expect(page.getByRole("button", { name: /^Inbox/ })).toHaveCount(0);

  await openElementViewByUrl(page, { time: "run", media: "text" });
  await expect(page.locator('[data-testid="view-inbox"]')).toHaveCount(0);
  const tablist = page.locator('[data-testid="axis-switcher-view"]');
  await expect(tablist.getByRole("tab", { name: /Inbox/ })).toHaveCount(0);
  await expect(page.locator('[data-testid="axis-inbox-tile"]')).toHaveAttribute("aria-selected", "false");
  await expect(page.getByRole("tab", { name: /^Inbox/ })).toHaveCount(1);
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

test("app bar project ticker is shown and has no Inbox button @axis-inbox", async ({ page }) => {
  await withProjectName(page);
  await openElementViewByUrl(page, open);
  await expect(page.locator('[data-spec-id="WID-108"]')).toBeVisible();
  await expect(page.locator(".appbar-inbox-badge-count")).toHaveCount(0);
});

test("inbox tile screenshot @axis-inbox", async ({ page }) => {
  await stubInboxFeed(page, { open_count: 1, open_count_owner: 1, open_count_team: 0, questions: [] });
  await openElementViewByUrl(page, open);
  await expect(matrix(page).getByTestId("axis-inbox-count")).toHaveText("1");
  await expect(matrix(page)).toHaveScreenshot("axis-matrix-inbox-tile.png");
});

/** @implements CON-103 @implements CON-103.render_inbox_tile @implements CON-134 */
test("inbox tile centers INBOX label when counter is empty and preserves column widths @axis-inbox @axis-inbox-empty-centered", async ({ page }) => {
  let ownerCount = 2;
  await page.route("**/mcp", async (route) => {
    let req: { id?: unknown; params?: { name?: string } } | undefined;
    try {
      req = route.request().postDataJSON();
    } catch {
      req = undefined;
    }
    if (req?.params?.name !== "inbox") return route.fallback();
    await route.fulfill({
      contentType: "application/json",
      json: {
        jsonrpc: "2.0",
        id: req.id,
        result: {
          content: [{
            type: "text",
            text: JSON.stringify({ open_count: ownerCount + 7, open_count_owner: ownerCount, open_count_team: 7, questions: [] }),
          }],
        },
      },
    });
  });

  const measureGeometry = () =>
    matrix(page).evaluate((root) => {
      const tile = root.querySelector<HTMLElement>('[data-testid="axis-inbox-tile"]')!;
      const tileBox = tile.getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(tile);
      const labelBox = range.getBoundingClientRect();
      const columnWidths = [...root.querySelectorAll(":scope > .axis-switcher-group")].map(
        (col) => col.getBoundingClientRect().width,
      );
      return {
        tileWidth: tileBox.width,
        labelWidth: labelBox.width,
        leftMargin: labelBox.left - tileBox.left,
        rightMargin: tileBox.right - labelBox.right,
        columnWidths,
      };
    });

  await openElementViewByUrl(page, open);
  await expect(matrix(page).getByTestId("axis-inbox-count")).toHaveText("2");
  await page.evaluate(() => document.fonts.ready);
  const nonZero = await measureGeometry();
  expect(nonZero.columnWidths).toHaveLength(3);

  ownerCount = 0;
  await openElementViewByUrl(page, open);
  const tile = matrix(page).getByTestId("axis-inbox-tile");
  await tile.click();
  // Confirm the zero-count inbox feed response has rendered in React.
  await expect(page.getByTestId("inbox-owner-count")).toContainText("(0)");
  await expect(tile.getByTestId("axis-inbox-count")).toHaveCount(0);
  await page.evaluate(() => document.fonts.ready);
  const emptyInboxOpen = await measureGeometry();
  expect(emptyInboxOpen.columnWidths).toEqual(nonZero.columnWidths);
  expect(emptyInboxOpen.tileWidth).toBe(nonZero.tileWidth);
  expect(emptyInboxOpen.labelWidth).toBeGreaterThan(0);
  expect(Math.abs(emptyInboxOpen.leftMargin - emptyInboxOpen.rightMargin)).toBeLessThanOrEqual(1.5);

  // Return to Design x Text so the matrix screenshot matches the reference layout with an empty counter.
  await matrix(page).getByTestId("axis-time-design").click();
  await expect(matrix(page).getByTestId("axis-time-design")).toHaveAttribute("aria-selected", "true");
  await expect(tile.getByTestId("axis-inbox-count")).toHaveCount(0);
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
  await page.mouse.move(0, 600);
  const emptyDesign = await measureGeometry();
  expect(emptyDesign.columnWidths).toEqual(nonZero.columnWidths);
  expect(emptyDesign.tileWidth).toBe(nonZero.tileWidth);
  expect(Math.abs(emptyDesign.leftMargin - emptyDesign.rightMargin)).toBeLessThanOrEqual(1.5);
  await expect(matrix(page)).toHaveScreenshot("axis-matrix-inbox-tile-empty.png");
});

test.describe("project ticker geometry 1280x720 @axis-inbox", () => {
  test.use({ viewport: { width: 1280, height: 720 } });

  test("project ticker tops the left column @axis-inbox", async ({ page }) => {
    await withProjectName(page);
    await openElementViewByUrl(page, open);
    const ticker = page.locator('[data-spec-id="WID-108"]');
    await expect(ticker).toBeVisible();
    await expect(ticker).toContainText(PROJECT_NAME);
    const name = ((await ticker.textContent()) ?? "").trim();
    expect(name.length).toBeGreaterThan(0);
    const t = (await ticker.boundingBox())!;
    const m = (await matrix(page).boundingBox())!;
    expect(t.y).toBeGreaterThanOrEqual(0);
    expect(t.y).toBeLessThanOrEqual(8);
    expect(t.y + t.height).toBeLessThanOrEqual(m.y);
    const nameBox = (await ticker.locator(".project-ticker-name").boundingBox())!;
    expect(nameBox.height).toBeGreaterThan(0);
    const clipped = await ticker.locator(".project-ticker-name").evaluate((el) => el.scrollWidth > el.clientWidth + 1);
    expect(clipped).toBe(false);
    const before = page.url();
    await ticker.click();
    expect(page.url()).toBe(before);
    await page.locator('[data-testid="app-left-column"], .panel-left').first().screenshot({ path: "test-results/project-ticker-left-column.png" });
  });

  test("project ticker is absent without a project name @axis-inbox", async ({ page }) => {
    await page.route("**/mcp", async (route) => {
      if (!(route.request().postData() ?? "").includes('"get_methodology"')) return route.continue();
      const response = await route.fetch();
      const body = await response.json();
      const parsed = JSON.parse(body.result.content[0].text);
      delete parsed.project_name;
      delete parsed.project_logo;
      body.result.content[0].text = JSON.stringify(parsed);
      await route.fulfill({ response, json: body });
    });
    await openElementViewByUrl(page, open);
    await expect(matrix(page)).toBeVisible();
    await expect(page.locator('[data-testid="project-ticker"]')).toHaveCount(0);
    await expect(page.locator('[data-spec-id="WID-108"]')).toHaveCount(0);
    const column = page.locator(".panel-left").first();
    const c = (await column.boundingBox())!;
    const m = (await matrix(page).boundingBox())!;
    expect(m.y - c.y).toBeLessThanOrEqual(8);
    expect(await column.evaluate((el, id) => (el.firstElementChild as HTMLElement | null)?.contains(document.querySelector(`[data-spec-id="${id}"]`)) ?? false, "WID-012")).toBe(true);
    await column.screenshot({ path: "test-results/project-ticker-absent-left-column.png" });
    await page.unrouteAll({ behavior: "ignoreErrors" });
  });
});

/**
 * @implements REQ-225
 * The same worker runs @axis-geometry and @axis-unavailable above, then two
 * bursts of unfinished HTTP requests. An uncapped ThreadingHTTPServer starts
 * over 300 threads here even though no route has run. Hold each burst through
 * a watchdog tick and verify that released slots can serve real MCP requests.
 */
test("stand server threads stay below 300 across the axis specs and request retries @stand-threads", async ({ stand, request }, testInfo) => {
  test.setTimeout(60_000);
  expect(stand.mcpPid, "thread acceptance requires a local stand's native PID").toBeDefined();
  const csv = path.join(stand.runDir, "stand-threads.csv");
  const samples = () => fs.readFileSync(csv, "utf8").trim().split("\n").slice(1).map((row) => {
    const [timestamp, pid, threads, cpu] = row.split(",").map(Number);
    return { timestamp, pid, threads, cpu };
  });
  try {
    for (let round = 0; round < 2; round++) {
      const sockets: net.Socket[] = [];
      let rejected = 0;
      try {
        for (let i = 0; i < 320; i++) {
          const socket = net.createConnection({ host: "127.0.0.1", port: stand.mcpPort });
          sockets.push(socket);
          // An overflow socket may be reset while its partial headers are sent.
          socket.on("error", () => {});
          let response = "";
          let counted = false;
          socket.on("data", (data) => {
            response += data.toString();
            if (!counted && response.startsWith("HTTP/1.1 503")) {
              counted = true;
              rejected++;
            }
          });
          await new Promise<void>((resolve, reject) => {
            socket.setTimeout(2000, () => socket.destroy(new Error("stand connection timed out")));
            socket.once("error", reject);
            socket.once("connect", () => {
              socket.off("error", reject);
              socket.setTimeout(0);
              // Omit the final blank line so every admitted request holds its thread.
              socket.write("GET /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n");
              resolve();
            });
          });
        }
        await expect.poll(() => rejected, { timeout: 5000 }).toBeGreaterThan(0);
        const underPressure = sampleProcess(stand.mcpPid!, pythonBin());
        expect(underPressure, "MCP process must still be alive under load").not.toBeNull();
        expect(underPressure!.threads).toBeLessThan(300);
        const before = samples().length;
        await expect.poll(() => samples().length, { timeout: 10_000, intervals: [250] }).toBeGreaterThan(before);
        expect(stand.watchdogFailure?.()).toBeNull();
      } finally {
        await Promise.all(sockets.filter((socket) => !socket.closed).map((socket) => new Promise<void>((resolve) => {
          socket.once("close", () => resolve());
          // Finish admitted requests and drain their health response. Overflow
          // connections are already closed; failed connects are destroyed.
          if (socket.readyState === "open") {
            socket.setTimeout(5000, () => socket.destroy());
            socket.end("\r\n");
          } else {
            socket.destroy();
          }
        })));
      }
      await expect(async () => {
        const response = await request.post(`http://127.0.0.1:${stand.mcpPort}/mcp`, {
          headers: stand.headers,
          data: {
            jsonrpc: "2.0", id: round, method: "tools/call",
            params: { name: "read_element", arguments: { element_id: "MOD-1" } },
          },
        });
        expect(response.status()).toBe(200);
        const body = await response.json();
        expect(body.error).toBeUndefined();
        expect(body.result.isError).not.toBe(true);
        expect(JSON.parse(body.result.content[0].text).id).toBe("MOD-1");
      }).toPass({ timeout: 5000 });
    }
    const rows = samples();
    expect(rows.length).toBeGreaterThanOrEqual(3);
    for (const row of rows) {
      expect(row.pid).toBe(stand.mcpPid);
      expect(row.timestamp).toBeGreaterThan(0);
      expect(Number.isInteger(row.threads)).toBe(true);
      expect(row.threads).toBeGreaterThan(0);
      expect(row.threads, `sample at ${row.timestamp}`).toBeLessThan(300);
    }
    testInfo.annotations.push({ type: "threads", description: rows.map((row) => row.threads).join(",") });
  } finally {
    for (const [name, log] of [["stand-threads.csv", path.join(stand.runDir, "stand-threads.csv")], ["mcp.log", stand.mcpLog!]]) {
      if (fs.existsSync(log)) await testInfo.attach(name, {
        path: log, contentType: name.endsWith(".csv") ? "text/csv" : "text/plain",
      });
    }
  }
});

