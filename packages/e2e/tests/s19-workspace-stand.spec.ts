import type { Page, Route } from "@playwright/test";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openWorkspace, readPorts, step } from "./helpers.js";

/**
 * S19 — Workspace "stand" tab: full-panel iframe onto a spec `host`
 * (HOST-*) element's `base_url` attribute (WID-065).
 *
 * The fixture project's two real HOST-* elements (`HOST-prod`, `HOST-test`,
 * `scripts/e2e_fixture.py`) never set `base_url`, so every scenario here
 * intercepts the one JSON-RPC call (`list_all_elements`) `StandPanel` makes
 * and answers it with a controlled environment list — the same technique
 * S18 (`s18-workspace-remote-control.spec.ts`) uses for its one MCP call,
 * scoped by `params.name` rather than by argument since `list_all_elements`
 * takes none. Every other MCP call (sidebar tree, validation, ...) still
 * goes to the real server untouched.
 *
 * No scenario here drives `StandPanel`'s "iframe failed to load" placeholder
 * (the `onErrorCapture` path `StandPanel.test.tsx` exercises with a
 * synthetic `dispatchEvent(new Event("error"))`): verified against a real
 * Chromium instance (connection-refused, DNS failure, and a malformed src),
 * an `<iframe>` never actually dispatches a DOM `error` event for a failed
 * navigation — Chromium loads its own error interstitial as a normal `load`
 * instead. So that branch is reachable in production only via a same-origin
 * page that renders its own visible error state inside the frame, not via
 * the network-level "environment is down" case AC-1 describes; this is a
 * product gap in WID-065, not a test gap.
 *
 * @implements REQ-054 — no scenario here may point an environment at the app's
 * own address and expect it to be embedded: the panel refuses that address on
 * purpose. The embeddable scenarios use `STAND_PATH`, a stand page served on a
 * route of its own by the same interception layer; the app's own address has a
 * scenario of its own, asserting the placeholder and the complete absence of an
 * iframe in the panel.
 */

interface MockEnv {
  id: string;
  title: string;
  baseUrl: string | null;
}

function toElement(env: MockEnv) {
  return {
    id: env.id,
    aspect: "implementation",
    element_type: "host",
    title: env.title,
    status: "reviewed",
    parent: null,
    children: [],
    relationships: {},
    derived_from: [],
    tags: [],
    attributes: env.baseUrl === null ? {} : { base_url: env.baseUrl },
  };
}

async function mockEnvironments(page: Page, envs: MockEnv[]): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    const request = route.request();
    let body: { id?: number; params?: { name?: string } } | undefined;
    try {
      body = request.postDataJSON();
    } catch {
      body = undefined;
    }
    if (!["list_all_elements", "element_attributes"].includes(body?.params?.name ?? "")) {
      await route.continue();
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body.id,
        result: {
          content: [{ type: "text", text: JSON.stringify(body?.params?.name === "element_attributes"
            ? { attributes: Object.fromEntries(envs.map((env) => [env.id, env.baseUrl ? { base_url: env.baseUrl } : {}])) }
            : { elements: envs.map(({ baseUrl, ...env }) => ({ ...toElement({ ...env, baseUrl }), attributes: undefined })) }) }],
        },
      }),
    });
  });
}

/**
 * A stand page that is *not* the spec-editor: same origin as the app (so the
 * iframe document stays inspectable, as a real same-origin stand would be) but
 * on a route of its own and with none of the app's markup, so REQ-054's guard
 * lets it through. Served from the interception layer rather than from the
 * app's own tree — the stand is somebody else's deployment, not a page of this
 * repository.
 */
const STAND_PATH = "/e2e-stand-fixture";

async function mockStandPage(page: Page): Promise<void> {
  await page.route(`**${STAND_PATH}**`, async (route: Route) => {
    await route.fulfill({
      status: 200,
      contentType: "text/html; charset=utf-8",
      body: "<!doctype html><html lang=\"ru\"><head><title>Стенд продукта</title></head><body><h1>Стенд продукта</h1></body></html>",
    });
  });
}

function standUrl(baseUrl: string, query = ""): string {
  return `${baseUrl}${STAND_PATH}${query}`;
}

async function openStandTab(page: Page) {
  await openWorkspace(page, "stand");
  return page.locator('[data-testid="workspace-panel-stand"]');
}

test.describe("S19 Workspace stand tab (WID-065)", () => {
  test("carries the WID-065 marker", async ({ page }) => {
    await mockEnvironments(page, [{ id: "HOST-1", title: "One", baseUrl: null }]);
    const panel = await openStandTab(page);
    await expect(panel).toHaveAttribute("data-spec-id", "WID-065");
    await step(page, null, "Stand tab: WID-065 marker");
  });

  test("single environment: iframe src is the HOST-* base_url, no selector", async ({ page }) => {
    const ports = readPorts();
    const stand = standUrl(ports.baseUrl);
    await mockStandPage(page);
    await mockEnvironments(page, [{ id: "HOST-1", title: "Stand", baseUrl: stand }]);
    const panel = await openStandTab(page);

    await expect(panel.locator('[data-testid="stand-panel-env-select"]')).toHaveCount(0);
    const iframe = panel.locator('[data-testid="stand-panel-iframe"]');
    await expect(iframe).toHaveAttribute("src", stand);
    await expect(panel.locator('[data-testid="stand-panel-missing-url"]')).toHaveCount(0);
    await step(page, null, "Stand tab: single environment iframe");
  });

  test("multiple environments: selector switches the iframe src and the ?host= query param", async ({ page }) => {
    const ports = readPorts();
    const envOne = standUrl(ports.baseUrl);
    const envTwo = standUrl(ports.baseUrl, "?stand=2");
    await mockStandPage(page);
    await mockEnvironments(page, [
      { id: "HOST-1", title: "First", baseUrl: envOne },
      { id: "HOST-2", title: "Second", baseUrl: envTwo },
    ]);
    const panel = await openStandTab(page);

    const select = panel.locator('[data-testid="stand-panel-env-select"] select');
    await expect(select).toBeVisible();
    await expect(panel.locator('[data-testid="stand-panel-iframe"]')).toHaveAttribute("src", envOne);
    await expect(page).not.toHaveURL(/host=/);

    await select.selectOption("HOST-2");

    await expect(panel.locator('[data-testid="stand-panel-iframe"]')).toHaveAttribute("src", envTwo);
    await expect(page).toHaveURL(/host=HOST-2/);
    await step(page, null, "Stand tab: environment switch updates iframe + URL");
  });

  test("missing base_url: placeholder names the missing HOST-* attribute, with a working retry", async ({
    page,
  }) => {
    await mockEnvironments(page, [{ id: "HOST-1", title: "No address", baseUrl: null }]);
    const panel = await openStandTab(page);

    await expect(panel.locator('[data-testid="stand-panel-iframe"]')).toHaveCount(0);
    const placeholder = panel.locator('[data-testid="stand-panel-missing-url"]');
    await expect(placeholder).toBeVisible();
    await expect(placeholder).toContainText("HOST-1");
    await expect(placeholder).toContainText("base_url");

    const retry = placeholder.locator('[data-testid="stand-panel-retry"]');
    await expect(retry).toBeVisible();
    await retry.click();
    await expect(placeholder).toBeVisible();
    await step(page, null, "Stand tab: missing base_url placeholder");
  });

  // @implements REQ-054
  test("an address pointing at spec-editor itself is not embedded: placeholder names it and the attribute", async ({
    page,
  }) => {
    const ports = readPorts();
    await mockEnvironments(page, [{ id: "HOST-1", title: "Loop", baseUrl: ports.baseUrl }]);
    const panel = await openStandTab(page);
    // Unusable hosts are only opened through an explicit selection (REQ-190).
    await page.goto(`${page.url()}&host=HOST-1`);

    const placeholder = panel.locator('[data-testid="stand-panel-self-reference"]');
    await expect(placeholder).toBeVisible();
    await expect(placeholder).toContainText("spec-editor");
    await expect(placeholder).toContainText("base_url");
    await expect(placeholder).toContainText("HOST-1");
    // No iframe at all — so no spec-editor inside the panel, at any depth.
    await expect(panel.locator('[data-testid="stand-panel-iframe"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="workspace-panel-stand"] iframe')).toHaveCount(0);
    await step(page, null, "Stand tab: self-embedding refused (REQ-054)");
  });

  test("no environment elements: general placeholder, no iframe", async ({ page }) => {
    await mockEnvironments(page, []);
    const panel = await openStandTab(page);

    await expect(panel.locator('[data-testid="stand-panel-iframe"]')).toHaveCount(0);
    await expect(panel.locator('[data-testid="stand-panel-missing-env"]')).toBeVisible();
    await step(page, null, "Stand tab: no HOST-* elements");
  });

  test("tablet layout: the stand panel fills its slot, both in portrait and after rotating to landscape", async ({
    page,
  }) => {
    const ports = readPorts();
    await mockStandPage(page);
    await mockEnvironments(page, [{ id: "HOST-1", title: "Stand", baseUrl: standUrl(ports.baseUrl) }]);

    // iPad portrait — at the SCR-020 ≥768px breakpoint, so stand renders as
    // the primary panel alongside a secondary one.
    await page.setViewportSize({ width: 768, height: 1024 });
    const panel = await openStandTab(page);
    const iframe = panel.locator('[data-testid="stand-panel-iframe"]');
    await expect(iframe).toBeVisible();

    const slot = page.locator('[data-testid="workspace-panels"] .workspace-panel-primary');
    const portraitSlot = await slot.boundingBox();
    const portraitIframe = await iframe.boundingBox();
    expect(portraitSlot).not.toBeNull();
    expect(portraitIframe).not.toBeNull();
    expect(Math.abs(portraitIframe!.width - portraitSlot!.width)).toBeLessThan(2);
    expect(Math.abs(portraitIframe!.height - portraitSlot!.height)).toBeLessThan(2);

    // Rotate to landscape — the panel must re-fill its (now differently
    // sized) slot without any JS resize handling (globals.css's 100%/flex
    // sizing, per StandPanel.tsx's module docstring).
    await page.setViewportSize({ width: 1024, height: 768 });
    const landscapeSlot = await slot.boundingBox();
    const landscapeIframe = await iframe.boundingBox();
    expect(landscapeSlot).not.toBeNull();
    expect(landscapeIframe).not.toBeNull();
    expect(Math.abs(landscapeIframe!.width - landscapeSlot!.width)).toBeLessThan(2);
    expect(Math.abs(landscapeIframe!.height - landscapeSlot!.height)).toBeLessThan(2);
    expect(landscapeSlot!.width).not.toBeCloseTo(portraitSlot!.width, 0);

    await step(page, null, "Stand tab: fills panel across orientation change");
  });
});
