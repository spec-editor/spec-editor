import { test, expect } from "@playwright/test";
import http from "node:http";
import { createServer } from "../demo/stub-server.mjs";

const TOKEN = "demo-owner-token";

function listen(server: http.Server): Promise<number> {
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      resolve((server.address() as { port: number }).port);
    });
  });
}

/** Grabs a currently-free port and immediately releases it, to simulate "server is down". */
async function closedPort(): Promise<number> {
  const probe = http.createServer();
  const port = await listen(probe);
  await new Promise<void>((resolve) => probe.close(() => resolve()));
  return port;
}

async function getCaptured(port: number): Promise<any[]> {
  const res = await fetch(`http://127.0.0.1:${port}/captured`);
  return res.json();
}

test.describe("spec-editor SDK demo (against the stub server)", () => {
  let server: http.Server;
  let port: number;

  test.beforeAll(async () => {
    server = createServer();
    port = await listen(server);
  });

  test.afterAll(async () => {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  });

  test.beforeEach(async () => {
    await fetch(`http://127.0.0.1:${port}/reset`, { method: "POST" });
  });

  test("hotkey select mode -> click -> note -> capture, with correct spec ids and redaction", async ({ page }) => {
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);

    await page.keyboard.press("Alt+Shift+B");
    await page.hover('[data-testid="order-42-total"]');
    // Hovering names the element the capture would bind to.
    await expect(page.locator(".outline-label")).toHaveText("WID-007");
    await page.click('[data-testid="order-42-total"]');

    const noteInput = page.locator('input[aria-label="Breakpoint note"]');
    await expect(noteInput).toBeVisible();
    await noteInput.fill("The total ignores the discount");
    await noteInput.press("Enter");

    const openLink = page.locator('a:has-text("Open in spec-editor")');
    await expect(openLink).toBeVisible();

    const captured = await getCaptured(port);
    expect(captured.length).toBe(1);
    const body = captured[0];

    expect(body.screen.spec_id).toBe("SCR-012");
    expect(body.element.spec_id).toBe("WID-007");
    expect(body.element.path).toContain("td");
    expect(body.state.form).not.toHaveProperty("password");
    expect(body.state.form.comment).toBeDefined();
    expect(body.note).toBe("The total ignores the discount");
    expect(body.schema).toBe("spec-editor/breakpoint-capture/v1");

    // screen.route carries the page's query string (endpoint/token used to configure
    // the demo) — the token param's value must be redacted, not leaked verbatim.
    expect(body.screen.route).toContain("token=[redacted]");
    expect(body.screen.route).not.toContain(TOKEN);
    expect(body.screen.route).toContain(`endpoint=http://127.0.0.1:${port}`); // non-sensitive params pass through

    const toastTitle = await page.locator(".toast .title").first().textContent();
    expect(toastTitle).toContain(body.id);
    expect(await openLink.getAttribute("href")).toBe(`http://127.0.0.1:4300/inbox/${body.id}`);

    const sessionId = await page.evaluate(() => (window as unknown as { sdk: { sessionId: string } }).sdk.sessionId);
    expect(body.session_id).toBe(sessionId);

    // A second capture on a DIFFERENT control (CTL-003) in the same page:
    // same session_id, and recorded as its own signature (not merged into WID-007's).
    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-spec-id="CTL-003"]');
    await page.click('.toast .actions button:has-text("Submit")'); // submit with no note this time

    await expect.poll(async () => (await getCaptured(port)).length).toBe(2);

    const second = (await getCaptured(port)).find((c) => c.element.spec_id === "CTL-003");
    expect(second).toBeTruthy();
    expect(second.session_id).toBe(sessionId);
    expect(second.note).toBeUndefined();
  });

  test("Cancel on the note toast leaves capture mode without creating a source", async ({ page }) => {
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);

    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-testid="order-42-total"]');

    const noteInput = page.locator('input[aria-label="Breakpoint note"]');
    await noteInput.fill("never mind");
    await page.click('.toast .actions button:has-text("Cancel")');

    await expect(page.locator(".toast")).toBeHidden();
    await page.waitForTimeout(200);
    expect((await getCaptured(port)).length).toBe(0);

    // Esc on the note field is the same Cancel — nothing posted either.
    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-testid="order-42-total"]');
    await noteInput.press("Escape");
    await page.waitForTimeout(200);
    expect((await getCaptured(port)).length).toBe(0);
  });

  // @implements CON-008
  // @implements CON-010
  test("success toast auto-dismisses after the configured delay", async ({ page }) => {
    await page.clock.install();
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);

    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-testid="order-42-total"]');
    await page.click('.toast .actions button:has-text("Submit")');

    await expect(page.locator(".toast .title")).toContainText("Breakpoint captured");
    await page.clock.runFor(4_999);
    await expect(page.locator(".toast")).toBeVisible();
    await page.clock.runFor(1);
    await expect(page.locator(".toast")).toBeHidden();
  });

  // @implements CON-008
  // @implements CON-010
  test("a rejected submit shows a retryable error, keeps the note, and retry succeeds", async ({ page }) => {
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);
    await fetch(`http://127.0.0.1:${port}/fail-once`, { method: "POST" });

    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-testid="order-42-total"]');
    const noteInput = page.locator('input[aria-label="Breakpoint note"]');
    await noteInput.fill("retry me");
    await noteInput.press("Enter");

    await expect(page.locator(".toast.error .title")).toHaveText("Breakpoint capture failed");
    expect((await getCaptured(port)).length).toBe(0);

    await page.click('.toast .actions button:has-text("Retry")');

    await expect(page.locator(".toast .title")).toContainText("Breakpoint captured");
    const captured = await getCaptured(port);
    expect(captured.length).toBe(1);
    // Retry re-posts the exact frame built at capture time — the note the
    // reporter typed survives the failed attempt untouched.
    expect(captured[0].note).toBe("retry me");
  });

  test("Esc during select mode cancels without capturing anything", async ({ page }) => {
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);
    await page.keyboard.press("Alt+Shift+B");
    await page.keyboard.press("Escape");
    await page.waitForTimeout(200);
    expect((await getCaptured(port)).length).toBe(0);
  });

  test("offline queue: a network failure is queued in localStorage and flushed on next init", async ({ page }) => {
    const deadPort = await closedPort();
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${deadPort}&token=${TOKEN}`);

    await page.keyboard.press("Alt+Shift+B");
    await page.click('[data-testid="order-42-total"]');
    await page.click('.toast .actions button:has-text("Submit")');

    await expect(page.locator(".toast.offline")).toBeVisible();

    await expect
      .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("specEditor.breakpoints.queue") || "[]").length))
      .toBe(1);

    // Reload the SAME origin (localStorage persists) but point the SDK at the working stub server.
    await page.goto(`http://127.0.0.1:${port}/?endpoint=http://127.0.0.1:${port}&token=${TOKEN}`);

    await expect
      .poll(() => page.evaluate(() => JSON.parse(localStorage.getItem("specEditor.breakpoints.queue") || "[]").length))
      .toBe(0);

    const captured = await getCaptured(port);
    expect(captured.length).toBe(1);
    expect(captured[0].element.spec_id).toBe("WID-007");
  });
});
