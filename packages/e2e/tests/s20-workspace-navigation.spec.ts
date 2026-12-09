import type { Page } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openWorkspace, readPorts, step, uiLabel } from "./helpers.js";

/**
 * S20 — Workspace (SCR-020): deep-linked tab restore, URL-only tab
 * switching (no reload, Back restores the previous tab), swipe-to-switch,
 * the ≥768px tablet layout vs. the <768px single-panel layout, the 44×44
 * CSS px touch targets, and `data-spec-id` on the screen and every panel.
 *
 * `openWorkspace` (helpers.ts) navigates straight to `?view=workspace&tab=<...>`,
 * the shape a real deep link arrives as.
 */

/**
 * Stubs `window.EventSource` before the app's first navigation, so
 * `useSseEvents` (`mcp/useSseEvents.ts`) opens a fake source instead of a
 * real connection to the dev MCP server's `/events`. There is no MCP tool
 * that appends a journal event from outside the running agent graph (it is
 * read-only — see `src/mcp/journal_tools.py`), so this is the only way an
 * e2e test can make a `journal_event` arrive on a live page without
 * reloading it: the fake source captures every `addEventListener` the real
 * `EventSource` would have gotten, and `dispatchFakeJournalEvent` below
 * replays one straight into the `journal_event` listener — the same
 * listener `useSseEvents` registers on a real connection.
 */
async function stubEventSource(page: Page): Promise<void> {
  await page.addInitScript(`
    window.__fakeEventSources = [];
    class FakeEventSource {
      constructor(url) {
        this.url = url;
        this.listeners = {};
        window.__fakeEventSources.push(this);
      }
      addEventListener(type, cb) {
        (this.listeners[type] ||= []).push(cb);
      }
      removeEventListener(type, cb) {
        this.listeners[type] = (this.listeners[type] || []).filter((l) => l !== cb);
      }
      close() {}
    }
    window.EventSource = FakeEventSource;
  `);
}

/** Replays one `journal_event` SSE message (see `JournalSseEvent`,
 * `mcp/useSseEvents.ts`) into every fake `EventSource` `stubEventSource`
 * installed, exactly as the real MCP server's `/events` stream would
 * deliver it. The app opens several independent SSE connections
 * (`pages/index.tsx`, `components/ElementTree.tsx`,
 * `shell/agentActivityStream.ts` each call `useSseEvents` separately), so
 * broadcasting to all of them is what a real server push does — only the
 * one behind the Workspace agents panel (`agentActivityStream.ts`) actually
 * has a `journal_event` listener that reacts to a `tool/call` kind. */
async function dispatchFakeJournalEvent(page: Page, event: Record<string, unknown>): Promise<void> {
  await page.evaluate((data) => {
    const sources = (window as unknown as {
      __fakeEventSources: Array<{ listeners: Record<string, Array<(e: MessageEvent) => void>> }>;
    }).__fakeEventSources;
    const messageEvent = { data: JSON.stringify(data) } as MessageEvent;
    for (const source of sources ?? []) {
      for (const listener of source.listeners?.["journal_event"] ?? []) {
        listener(messageEvent);
      }
    }
  }, event);
}

async function expectTouchTarget(page: Page, testId: string): Promise<void> {
  const box = await page.locator(`[data-testid="${testId}"]`).boundingBox();
  expect(box, `${testId} has no bounding box`).not.toBeNull();
  expect(box!.width, `${testId} width`).toBeGreaterThanOrEqual(44);
  expect(box!.height, `${testId} height`).toBeGreaterThanOrEqual(44);
}

test.describe("S20 Workspace navigation (SCR-020)", () => {
  test("deep link ?view=workspace&tab=agents restores the agents tab", async ({ page }) => {
    await openWorkspace(page, "agents");

    await expect(page.locator('[data-testid="workspace-tab-agents"]')).toHaveAttribute("aria-selected", "true");
    await expect(
      page.locator('[data-testid="workspace-panel-agents"] [data-testid="agents-log"]'),
    ).toBeVisible();
    await step(page, null, "Workspace deep link tab=agents");
  });

  test("no tab param opens the stand tab", async ({ page }) => {
    await openWorkspace(page);

    expect(page.url()).not.toContain("tab=");
    await expect(page.locator('[data-testid="workspace-tab-stand"]')).toHaveAttribute("aria-selected", "true");
    await expect(page.locator('[data-testid="workspace-panel-stand"]')).toBeVisible();
  });

  test("switching tabs updates the URL without a reload, and Back restores the previous tab", async ({ page }) => {
    await openWorkspace(page);
    // A marker set on `window` only survives as long as the document itself
    // does — a full navigation/reload would wipe it, a `pushState` won't.
    await page.evaluate(() => {
      (window as unknown as { __e2eNoReloadMarker?: boolean }).__e2eNoReloadMarker = true;
    });

    await page.locator('[data-testid="workspace-tab-files"]').click();
    await expect(page).toHaveURL(/tab=files/);
    await expect(page.locator('[data-testid="workspace-tab-files"]')).toHaveAttribute("aria-selected", "true");
    expect(await page.evaluate(() => (window as unknown as { __e2eNoReloadMarker?: boolean }).__e2eNoReloadMarker)).toBe(true);

    await page.locator('[data-testid="workspace-tab-agents"]').click();
    await expect(page).toHaveURL(/tab=agents/);
    expect(await page.evaluate(() => (window as unknown as { __e2eNoReloadMarker?: boolean }).__e2eNoReloadMarker)).toBe(true);

    await page.goBack();
    await expect(page).toHaveURL(/tab=files/);
    await expect(page.locator('[data-testid="workspace-tab-files"]')).toHaveAttribute("aria-selected", "true");
    expect(await page.evaluate(() => (window as unknown as { __e2eNoReloadMarker?: boolean }).__e2eNoReloadMarker)).toBe(true);
    await step(page, null, "Workspace tab switch: URL + Back");
  });

  test("a horizontal swipe over the panels area changes the tab in the URL", async ({ page }) => {
    await openWorkspace(page); // starts on "stand"

    await page.locator('[data-testid="workspace-panels"]').evaluate((el) => {
      function touchEvent(type: string, x: number, y: number): Event {
        const event = new Event(type, { bubbles: true });
        const point = { clientX: x, clientY: y };
        Object.defineProperty(event, "touches", { value: [point] });
        Object.defineProperty(event, "changedTouches", { value: [point] });
        return event;
      }
      el.dispatchEvent(touchEvent("touchstart", 300, 100));
      el.dispatchEvent(touchEvent("touchend", 200, 100));
    });

    await expect(page).toHaveURL(/tab=files/);
    await expect(page.locator('[data-testid="workspace-tab-files"]')).toHaveAttribute("aria-selected", "true");
    await step(page, null, "Workspace swipe changes tab");
  });
});

test.describe("S20 Workspace tablet layout at the 767/768px breakpoint (SCR-020)", () => {
  test("767px viewport: a single full-width panel, no secondary panel", async ({ page }) => {
    await page.setViewportSize({ width: 767, height: 900 });
    await openWorkspace(page);

    await expect(page.locator(".workspace-panel-secondary")).toHaveCount(0);
    const panelsBox = await page.locator('[data-testid="workspace-panels"]').boundingBox();
    const primaryBox = await page.locator(".workspace-panel-primary").boundingBox();
    expect(primaryBox).not.toBeNull();
    expect(panelsBox).not.toBeNull();
    expect(Math.abs(primaryBox!.width - panelsBox!.width)).toBeLessThanOrEqual(1);
    await step(page, null, "Workspace layout at 767px");
  });

  test("768px viewport: primary and secondary panels side by side", async ({ page }) => {
    await page.setViewportSize({ width: 768, height: 900 });
    await openWorkspace(page);

    const secondary = page.locator(".workspace-panel-secondary");
    await expect(secondary).toBeVisible();
    const primaryBox = await page.locator(".workspace-panel-primary").boundingBox();
    const secondaryBox = await secondary.boundingBox();
    expect(primaryBox).not.toBeNull();
    expect(secondaryBox).not.toBeNull();
    expect(primaryBox!.x).toBeLessThan(secondaryBox!.x);
    await step(page, null, "Workspace layout at 768px");
  });
});

test.describe("S20 Workspace touch targets and data-spec-id (SCR-020)", () => {
  test("every workspace tab meets the 44x44 CSS px touch target", async ({ page }) => {
    await openWorkspace(page);
    for (const tab of ["stand", "files", "agents", "remote"] as const) {
      await expectTouchTarget(page, `workspace-tab-${tab}`);
    }
  });

  test("the files panel's refresh button meets the touch target", async ({ page }) => {
    await openWorkspace(page, "files");
    await expectTouchTarget(page, "files-panel-refresh");
  });

  test("the screen and every panel carry their own data-spec-id", async ({ page }) => {
    await openWorkspace(page, "stand");
    await expect(page.locator('[data-testid="view-workspace"]')).toHaveAttribute("data-spec-id", "SCR-020");
    await expect(page.locator('[data-testid="workspace-panel-stand"]')).toHaveAttribute("data-spec-id", "WID-065");

    await page.locator('[data-testid="workspace-tab-files"]').click();
    await expect(page.locator('[data-testid="workspace-panel-files"]')).toHaveAttribute("data-spec-id", "WID-066");

    await page.locator('[data-testid="workspace-tab-agents"]').click();
    await expect(
      page.locator('[data-testid="workspace-panel-agents"] [data-testid="agents-log"]'),
    ).toHaveAttribute("data-spec-id", "WID-067");

    await page.locator('[data-testid="workspace-tab-remote"]').click();
    await expect(
      page.locator('[data-testid="workspace-panel-remote"] [data-testid="remote-control-panel"]'),
    ).toHaveAttribute("data-spec-id", "WID-068");
    await step(page, null, "Workspace data-spec-id on screen and panels");
  });
});

test.describe("S20 Workspace agents log live updates (WID-067)", () => {
  test("a new journal event appears in the agents panel's log without a reload", async ({ page }) => {
    await stubEventSource(page);
    await openWorkspace(page, "agents");

    const log = page.locator('[data-testid="workspace-panel-agents"] [data-testid="agents-log"]');
    await expect(log).toBeVisible();
    await expect(log.locator(".activity-entry")).toHaveCount(0);

    await dispatchFakeJournalEvent(page, {
      seq: 1,
      kind: "tool/call",
      ts: new Date().toISOString(),
      elements: [],
      agent: "agent-e2e-live",
      run_id: "run-e2e-live",
      payload: { call_id: "e2e-live-1", tool_name: "search" },
    });

    await expect(log.locator('[data-testid="activity-entry-e2e-live-1"]')).toBeVisible();
    await expect(log.locator(".activity-entry-title")).toHaveText(`${uiLabel("activityKind_action")}: search`);
    await step(page, null, "Workspace agents log live event");
  });

  test("the agent filter narrows the live-updated log to one agent", async ({ page }) => {
    await stubEventSource(page);
    await openWorkspace(page, "agents");
    const log = page.locator('[data-testid="workspace-panel-agents"] [data-testid="agents-log"]');

    for (const agent of ["agent-e2e-a", "agent-e2e-b"]) {
      await dispatchFakeJournalEvent(page, {
        seq: agent === "agent-e2e-a" ? 1 : 2,
        kind: "tool/call",
        ts: new Date().toISOString(),
        elements: [],
        agent,
        run_id: `run-${agent}`,
        payload: { call_id: `${agent}-call`, tool_name: "search" },
      });
    }
    await expect(log.locator(".activity-entry")).toHaveCount(2);

    await log.locator('[data-testid="agents-log-agent-filter"]').selectOption("agent-e2e-a");
    await expect(log.locator(".activity-entry")).toHaveCount(1);
    await expect(log.locator('[data-testid="activity-entry-agent-e2e-a-call"]')).toBeVisible();
  });
});
