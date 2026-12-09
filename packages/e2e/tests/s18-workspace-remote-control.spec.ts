import type { Page, Route } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import qrcode from "qrcode-generator";
import { openWorkspace, step } from "./helpers.js";

/**
 * S18 — Workspace "remote" tab: link + QR onto the active Claude Code
 * Remote Control session (WID-068).
 *
 * The fixture project (`scripts/e2e_fixture.py`) never configures
 * `remote_control.session_url`, so the real MCP server it starts already
 * answers "no active session" — the first test below needs no mocking at
 * all. The second test needs an *active* session without mutating that
 * shared fixture (every spec in this suite reuses the one server `global-
 * setup.ts` starts), so it intercepts just the one JSON-RPC call
 * (`spec_editor_system` / `remote_control_session_url`) the panel makes
 * and answers it with a fixed URL — every other MCP call still goes to the
 * real server untouched.
 */

const FAKE_SESSION_URL = "https://claude.ai/code/session/e2e-fixture-abc123";

async function mockActiveSession(page: Page): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    const request = route.request();
    let body: { id?: number; params?: { name?: string; arguments?: { command?: string } } } | undefined;
    try {
      body = request.postDataJSON();
    } catch {
      body = undefined;
    }
    const isSessionUrlCall =
      body?.params?.name === "spec_editor_system" &&
      body.params.arguments?.command === "remote_control_session_url";
    if (!isSessionUrlCall) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body!.id,
        result: {
          content: [{ type: "text", text: JSON.stringify({ status: "ok", url: FAKE_SESSION_URL }) }],
        },
      }),
    });
  });
}

/** Same module-grid encoding the panel uses (`RemoteControlPanel.tsx`'s own
 * `qrGrid`) — recomputed independently here so the test checks the
 * *rendered* QR against the exact URL under test. */
function expectedQrGrid(text: string): boolean[][] {
  const qr = qrcode(0, "M");
  qr.addData(text);
  qr.make();
  const count = qr.getModuleCount();
  return Array.from({ length: count }, (_, row) =>
    Array.from({ length: count }, (_, col) => qr.isDark(row, col)),
  );
}

async function openRemoteTab(page: Page) {
  await openWorkspace(page);
  await page.locator('[data-testid="workspace-tab-remote"]').click();
  return page.locator('[data-testid="workspace-panel-remote"]');
}

test.describe("S18 Workspace remote tab (WID-068)", () => {
  test("no active session: empty state, no link/QR/iframe", async ({ page }) => {
    const panel = await openRemoteTab(page);

    await expect(panel.locator('[data-testid="remote-control-empty"]')).toBeVisible();
    await expect(panel.locator('[data-testid="remote-control-link"]')).toHaveCount(0);
    await expect(panel.locator('[data-testid="remote-control-qr"]')).toHaveCount(0);
    await expect(page.locator('iframe[src*="claude.ai"]')).toHaveCount(0);
    await step(page, null, "Remote tab: empty state, no active session");
  });

  test("active session: link and QR share the URL, open externally, meet the 44x44 touch target", async ({
    page,
  }) => {
    await mockActiveSession(page);
    const panel = await openRemoteTab(page);

    const link = panel.locator('[data-testid="remote-control-link"]');
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", FAKE_SESSION_URL);
    await expect(link).toHaveAttribute("target", "_blank");
    await expect(link).toHaveAttribute("rel", "noopener");

    const linkBox = await link.boundingBox();
    expect(linkBox).not.toBeNull();
    expect(linkBox!.width).toBeGreaterThanOrEqual(44);
    expect(linkBox!.height).toBeGreaterThanOrEqual(44);

    const qr = panel.locator('[data-testid="remote-control-qr"]');
    await expect(qr).toBeVisible();
    const qrBox = await qr.boundingBox();
    expect(qrBox).not.toBeNull();
    expect(qrBox!.width).toBeGreaterThanOrEqual(44);
    expect(qrBox!.height).toBeGreaterThanOrEqual(44);

    // The QR encodes exactly the link's own href — reconstruct the module
    // grid actually rendered (the white background rect excluded, every
    // other `<rect>` a dark module at (x, y)) and compare it against an
    // independent encoding of that same URL.
    const size = await qr.evaluate((svg) => Number(svg.getAttribute("viewBox")!.split(" ")[2]));
    const darkCells = await qr.evaluate((svg) =>
      Array.from(svg.querySelectorAll("rect"))
        .filter((rect) => rect.getAttribute("fill") === "var(--qr-fg)")
        .map((rect) => [Number(rect.getAttribute("x")), Number(rect.getAttribute("y"))]),
    );
    const rendered: boolean[][] = Array.from({ length: size }, () => Array(size).fill(false));
    for (const [x, y] of darkCells) rendered[y][x] = true;
    expect(rendered).toEqual(expectedQrGrid(FAKE_SESSION_URL));

    await expect(page.locator('iframe[src*="claude.ai"]')).toHaveCount(0);
    await step(page, null, "Remote tab: active session link + QR");
  });
});
