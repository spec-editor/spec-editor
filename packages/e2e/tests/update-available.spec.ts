import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page, type TestInfo } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, uiLabel } from "./helpers.js";

// @implements WID-162.show_update_button
/**
 * @update-available — the «Update available» header button, its confirmation
 * and the reconnect after the restart. The release result and the update of
 * `/api/update`, the route `spec-editor ui` serves, are faked, and the session
 * that server injects into the page is set by an init script. The update button
 * and the confirmation are compared with committed reference screenshots.
 * @report-slot compares both states of the header the two buttons share.
 *
 * @implements WID-162
 * @implements WID-027
 */
const CYCLE_PLUGIN = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "plugins", "cycle");
const HAS_REPORT_ACTION = process.env.SPEC_EDITOR_PROFILE !== "oss" && fs.existsSync(CYCLE_PLUGIN);
const NOTES = "https://github.com/spec-editor/spec-editor/releases/tag/v2.0.1";
const WORK = "spec-editor run (pid 4242)";

interface Answer {
  state: string;
  installed: string;
  newer: string | null;
  notes_url: string | null;
  running_work: string[];
  message: string;
  output: string;
  commands: string[];
}

const answer = (over: Partial<Answer> = {}): Answer => ({
  state: "idle",
  installed: "2.0",
  newer: "2.0.1",
  notes_url: NOTES,
  running_work: [],
  message: "",
  output: "",
  commands: [],
  ...over,
});
const RELEASED = answer();
const NOTHING_NEWER = answer({ newer: null, notes_url: null });
const UPDATED = answer({ installed: "2.0.1", newer: null, notes_url: null });

/** The fake server: the test sets what it answers; `down` is the restart gap. */
async function fakeServer(page: Page, first: Answer) {
  const server = { now: first, down: false, refusal: null as Answer | null, posts: [] as Array<{ session: string | null; body: unknown }> };
  const indexCalls: string[] = [];
  const consoleErrors: string[] = [];
  page.on("request", (request) => {
    if (/pypi\.org/.test(request.url())) indexCalls.push(request.url());
  });
  page.on("console", (message) => {
    if (message.type() === "error") consoleErrors.push(`${message.text()} (${message.location().url})`);
  });
  // `/api/update` is replaced inside the page: request interception makes the
  // browser refuse the plugin bundle of the stand's other origin (CORS).
  await page.exposeFunction("__fakeUpdate", (method: string, session: string | null, body: string | null) => {
    if (server.down) return null;
    if (method !== "POST") return { status: 200, answer: server.now };
    server.posts.push({ session, body: JSON.parse(body!) });
    if (server.refusal) return { status: 409, answer: server.refusal };
    server.now = { ...server.now, state: "updating" };
    return { status: 202, answer: { state: "updating", running_work: [] } };
  });
  await page.addInitScript(() => {
    const win = window as unknown as Record<string, any>;
    win.__SPEC_EDITOR_UPDATE_SESSION__ = "e2e-session";
    const real = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (input !== "/api/update") return real(input, init);
      const headers = (init?.headers ?? {}) as Record<string, string>;
      const reply = await win.__fakeUpdate(init?.method ?? "GET", headers["X-Spec-Editor-Session"] ?? null, init?.body ?? null);
      if (!reply) throw new TypeError("Failed to fetch");
      return new Response(JSON.stringify(reply.answer), { status: reply.status });
    };
  });
  const verifyQuiet = async () => {
    await expect(page.locator(".error-state")).toHaveCount(0);
    expect(indexCalls, "the browser never calls the package index").toEqual([]);
    expect(consoleErrors, "unexpected console errors").toEqual([]);
  };
  return { server, verifyQuiet };
}

// @implements WID-162
// @implements WID-162.show_update_button
async function shot(page: Page, testInfo: TestInfo, name: string) {
  const file = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "test-results", "update-available", `${name}.png`);
  await page.screenshot({ path: file });
  await testInfo.attach(name, { path: file, contentType: "image/png" });
}

const header = (page: Page) => page.locator('[data-spec-id="WID-056"]');
const updateButton = (page: Page) => header(page).getByTestId("update-available-button");

/** The test ids of the header buttons, in their order. */
const headerButtons = (page: Page) =>
  header(page).locator("button").evaluateAll((buttons) => buttons.map((b) => b.getAttribute("data-testid")));

/** The update button's fill differs from every other button of the header. */
async function expectOwnColour(page: Page) {
  const colours = await header(page).locator("button:visible").evaluateAll((buttons) =>
    buttons.map((b) => ({ own: b.getAttribute("data-testid") === "update-available-button", colour: getComputedStyle(b).backgroundColor })),
  );
  const own = colours.find((c) => c.own)!.colour;
  expect(colours.filter((c) => !c.own).map((c) => c.colour)).not.toContain(own);
}

for (const withReport of [true, false]) {
  const label = withReport ? "with-report-action" : "core-alone";

  test(`WID-162 update from the header and reconnect, ${label} @update-available`, async ({ page }, testInfo) => {
    test.skip(withReport && !HAS_REPORT_ACTION, "the report action comes from the cycle plugin");
    if (!withReport) await page.addInitScript("window.__SPEC_EDITOR_PLUGIN_MANIFESTS__=[];");
    const { server, verifyQuiet } = await fakeServer(page, NOTHING_NEWER);
    const report = header(page).getByTestId("report-bug-button");
    // What follows the report action's place: the next action of the plugin, or the theme switch in the core.
    const next = withReport ? "reengineer-shortcut" : "theme-switch";
    // The test id of the header button after `id`; an action may wrap its button.
    const followed = async (id: string) => {
      const ids = await headerButtons(page);
      return ids.includes(id) ? ids[ids.indexOf(id) + 1] : null;
    };

    // Nothing newer (or the check off): the header is unchanged.
    await openView(page, "diagram");
    await expect(header(page).getByTestId("theme-switch")).toBeVisible();
    await expect(report).toHaveCount(withReport ? 1 : 0);
    await expect(updateButton(page)).toHaveCount(0);
    if (withReport) await expect.poll(() => followed("report-bug-button")).toBe(next);
    else await expect.poll(() => headerButtons(page)).toContain(next);
    const unchanged = await headerButtons(page);
    await shot(page, testInfo, `${label}-1-no-newer-version`);

    server.now = { ...RELEASED, running_work: [WORK] };
    await page.reload();
    await expect(updateButton(page)).toHaveText("Update available");
    await expect(updateButton(page)).toHaveAttribute("data-spec-id", "WID-162");
    await expect(report).toHaveCount(0);
    await expect.poll(() => followed("update-available-button")).toBe(next);
    await expectOwnColour(page);
    // The rest of the header stays: the report action is replaced, or in the core one button is added.
    if (withReport) {
      await expect
        .poll(() => headerButtons(page))
        .toEqual(unchanged.map((id) => (id === "report-bug-button" ? "update-available-button" : id)));
    } else {
      await expect
        .poll(async () => (await headerButtons(page)).filter((id) => id !== "update-available-button"))
        .toEqual(unchanged);
      expect(await headerButtons(page)).toHaveLength(unchanged.length + 1);
    }

    // A disabled server check clears a previously known release. The UI
    // receives the same status as a check that found nothing newer.
    server.now = NOTHING_NEWER;
    await page.reload();
    await expect(header(page).getByTestId("theme-switch")).toBeVisible();
    await expect(updateButton(page), "a disabled check leaves the header unchanged").toHaveCount(0);
    await expect(report).toHaveCount(withReport ? 1 : 0);
    await expect.poll(() => headerButtons(page)).toEqual(unchanged);
    server.now = { ...RELEASED, running_work: [WORK] };
    await page.reload();
    await expect(updateButton(page)).toHaveText("Update available");
    await expect(updateButton(page)).toHaveScreenshot(`update-button-${label}.png`);
    await shot(page, testInfo, `${label}-2-update-available`);

    await updateButton(page).click();
    const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
    await expect(dialog.getByTestId("update-installed")).toHaveText("2.0");
    await expect(dialog.getByTestId("update-newer")).toHaveText("2.0.1");
    await expect(dialog.getByRole("link", { name: "Release notes" })).toHaveAttribute("href", NOTES);
    await expect(dialog).toContainText("The server restarts");
    await expect(dialog).toContainText("this page reconnects to the new version");
    await expect(dialog).toContainText("The update waits for it unless you choose to update now");
    await expect(dialog.getByTestId("update-running-work")).toContainText(WORK);
    await expect(dialog.getByTestId("update-confirm")).toHaveText("Update when work finishes");
    await expect(dialog.getByTestId("update-now")).toBeVisible();
    await expect(dialog).toHaveScreenshot(`update-confirmation-${label}.png`);
    await shot(page, testInfo, `${label}-3-confirmation`);
    expect(server.posts, "nothing starts without confirming").toEqual([]);

    await dialog.getByTestId("update-confirm").click();
    await expect(dialog.getByTestId("update-progress")).toHaveText("Updating…");
    expect(server.posts).toEqual([
      { session: "e2e-session", body: { package: "spec-editor", version: "2.0.1", now: false } },
    ]);
    server.down = true;
    await expect(dialog.getByTestId("update-progress")).toHaveText("Reconnecting to the server…");

    server.now = UPDATED;
    server.down = false;
    await expect(page.getByTestId("update-done")).toHaveText("Updated to spec-editor 2.0.1");
    await expect(updateButton(page)).toHaveCount(0);
    await expect(dialog).toHaveCount(0);
    await expect(report).toHaveCount(withReport ? 1 : 0);
    await expect.poll(() => headerButtons(page)).toEqual(unchanged);
    await shot(page, testInfo, `${label}-4-updated`);
    await verifyQuiet();
  });
}

test("WID-162 a failed update shows its output @update-available", async ({ page }, testInfo) => {
  const { server, verifyQuiet } = await fakeServer(page, RELEASED);
  await openView(page, "diagram");
  await updateButton(page).click();
  const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
  await dialog.getByTestId("update-confirm").click();
  await expect(dialog.getByTestId("update-progress")).toBeVisible();
  server.now = answer({
    state: "failed",
    message: "The update to 2.0.1 failed. spec-editor 2.0 stays installed.",
    output: "ImportError: broken release",
    commands: ["pip install spec-editor==2.0.1"],
  });
  await expect(dialog.getByTestId("update-message")).toContainText("2.0 stays installed");
  await expect(dialog.getByTestId("update-output")).toContainText("broken release");
  await expect(dialog.getByTestId("update-installed")).toHaveText("2.0");
  await expect(page.getByTestId("update-done")).toHaveCount(0);
  await expect(updateButton(page)).toHaveCount(1);
  expect(server.posts).toHaveLength(1);
  await shot(page, testInfo, "failed-update");
  await dialog.getByRole("button", { name: "Close", exact: true }).last().click();
  await updateButton(page).click();
  await expect(dialog.getByTestId("update-installed")).toHaveText("2.0");
  expect(server.posts).toHaveLength(1);
  await verifyQuiet();
});

test("WID-162 where a self-update cannot work the button shows the commands @update-available", async ({ page }, testInfo) => {
  const { server, verifyQuiet } = await fakeServer(
    page,
    answer({ message: "Cannot update: it runs in a container.", commands: ["docker compose pull"] }),
  );
  await openView(page, "diagram");
  await updateButton(page).click();
  const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
  await expect(dialog.getByTestId("update-commands")).toHaveText("docker compose pull");
  await expect(dialog.getByTestId("update-confirm")).toHaveCount(0);
  await shot(page, testInfo, "commands-only");
  expect(server.posts).toEqual([]);
  await verifyQuiet();
});

test("WID-162 a refused update shows its output @update-available", async ({ page }, testInfo) => {
  const { server, verifyQuiet } = await fakeServer(page, RELEASED);
  server.refusal = answer({ state: "refused", message: "Cannot update: permission denied.", output: "Installation is read-only", commands: ["pip install --user spec-editor==2.0.1"] });
  await openView(page, "diagram");
  await updateButton(page).click();
  const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
  await dialog.getByTestId("update-confirm").click();
  await expect(dialog.getByTestId("update-message")).toContainText("permission denied");
  await expect(dialog.getByTestId("update-output")).toHaveText("Installation is read-only");
  await expect(dialog.getByTestId("update-commands")).toContainText("pip install --user");
  await expect(dialog.getByTestId("update-confirm")).toHaveCount(0);
  await expect(dialog.getByTestId("update-installed")).toHaveText("2.0");
  await expect(page.getByTestId("update-done")).toHaveCount(0);
  await expect(updateButton(page)).toHaveCount(1);
  expect(server.posts).toHaveLength(1);
  await shot(page, testInfo, "refused-update");
  await dialog.getByRole("button", { name: "Close", exact: true }).last().click();
  await updateButton(page).click();
  await expect(dialog.getByTestId("update-installed")).toHaveText("2.0");
  expect(server.posts).toHaveLength(1);
  await verifyQuiet();
});

test("WID-162 a confirmed update waits for running work until update now @update-available", async ({ page }, testInfo) => {
  const { server, verifyQuiet } = await fakeServer(page, answer({ running_work: [WORK] }));
  await openView(page, "diagram");
  await updateButton(page).click();
  const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
  const confirm = dialog.getByTestId("update-confirm");
  await expect(confirm).toHaveText(uiLabel("updateWhenIdle"));
  await confirm.click();
  await expect(dialog.getByTestId("update-progress")).toBeVisible();
  server.now = answer({ state: "waiting", running_work: [WORK] });
  await expect(dialog.getByTestId("update-progress")).toHaveText(uiLabel("updateStateWaiting"));
  await expect(dialog.getByTestId("update-running-work")).toContainText(WORK);
  await shot(page, testInfo, "waiting-for-running-work");
  await dialog.getByTestId("update-now").click();
  await expect(dialog.getByTestId("update-progress")).toHaveText(uiLabel("updateStateUpdating"));
  expect(server.posts.map((post) => post.body)).toEqual([
    { package: "spec-editor", version: "2.0.1", now: false },
    { package: "spec-editor", version: "2.0.1", now: true },
  ]);
  await verifyQuiet();
});

test("WID-162 update now explicitly skips waiting for running work @update-available", async ({ page }) => {
  const { server, verifyQuiet } = await fakeServer(page, answer({ running_work: [WORK] }));
  await openView(page, "diagram");
  await updateButton(page).click();
  const dialog = page.getByRole("dialog", { name: "Update spec-editor" });
  await dialog.getByRole("button", { name: "Close", exact: true }).last().click();
  expect(server.posts).toEqual([]);
  await updateButton(page).click();
  await dialog.getByTestId("update-now").click();
  await expect(dialog.getByTestId("update-progress")).toHaveText("Updating…");
  expect(server.posts).toEqual([{ session: "e2e-session", body: { package: "spec-editor", version: "2.0.1", now: true } }]);
  await verifyQuiet();
});

/** The header holds the live pipeline chip; a fixed answer keeps its reference stable. */
async function stoppedPipeline(page: Page) {
  await page.addInitScript(() => {
    const real = window.fetch.bind(window);
    window.fetch = async (input, init) => {
      if (String(input).endsWith("/mcp") && typeof init?.body === "string") {
        const request = JSON.parse(init.body);
        if (request.method === "tools/call" && request.params?.name === "pipeline_status") {
          return new Response(JSON.stringify({ jsonrpc: "2.0", id: request.id, result: {
            content: [{ type: "text", text: JSON.stringify({ engine_running: false, roles: {} }) }],
          } }), { headers: { "Content-Type": "application/json" } });
        }
      }
      return real(input, init);
    };
  });
}

// @implements WID-027
// @implements WID-027.show_report_button
test("WID-027 the report button gives its header slot to the update button @report-slot", async ({ page }, testInfo) => {
  test.skip(!HAS_REPORT_ACTION, "the report action comes from the cycle plugin");
  await stoppedPipeline(page);
  const { server, verifyQuiet } = await fakeServer(page, NOTHING_NEWER);
  const report = header(page).getByTestId("report-bug-button");
  // Next.js keeps an empty alert on every page (its route announcer): only an alert with text is a toast.
  const noErrorToast = () =>
    expect(page.locator('[role="alert"]:visible, [data-testid$="-toast"]:visible').filter({ hasText: /\S/ })).toHaveCount(0);
  // The place of a button among the header buttons.
  const slot = async (id: string) => (await headerButtons(page)).indexOf(id);
  const compareHeader = async (name: string) => {
    await expect(header(page).getByTestId("pipeline-indicator")).toHaveText("Pipeline stopped");
    // No hover, focus or tooltip over the header under reference.
    await page.mouse.move(0, page.viewportSize()!.height - 1);
    await page.evaluate(() => {
      (document.activeElement as HTMLElement | null)?.blur();
      document.dispatchEvent(new CustomEvent("spec-editor:tooltip-hide"));
    });
    await expect(page.getByRole("tooltip")).toBeHidden();
    await testInfo.attach(name, { body: await header(page).screenshot(), contentType: "image/png" });
    await expect(header(page)).toHaveScreenshot(`${name}.png`);
  };

  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", window: "7d" });
  await expect(report).toBeVisible();
  await expect(updateButton(page)).toHaveCount(0);
  await compareHeader("report-slot-nothing-newer");
  const reportSlot = await slot("report-bug-button");

  await report.click();
  const form = page.getByRole("dialog", { name: "Report bug" });
  await expect(form.getByTestId("report-bug-form")).toBeVisible();
  await form.getByRole("button", { name: "Close" }).click();
  await expect(form).toHaveCount(0);
  await noErrorToast();

  server.now = RELEASED;
  await page.reload();
  await expect(updateButton(page)).toBeVisible();
  await expect(updateButton(page)).toHaveText("Update available");
  await expect(report).toHaveCount(0);
  // Polled: until the plugin registers its actions, the button stands first.
  await expect.poll(() => slot("update-available-button")).toBe(reportSlot);
  await expectOwnColour(page);
  await compareHeader("report-slot-newer-version");

  await updateButton(page).click();
  const confirmation = page.getByRole("dialog", { name: "Update spec-editor" });
  await expect(confirmation.getByTestId("update-newer")).toHaveText("2.0.1");
  await expect(confirmation.getByTestId("update-confirm")).toBeVisible();
  await noErrorToast();
  expect(server.posts, "nothing starts without confirming").toEqual([]);
  await verifyQuiet();
});
