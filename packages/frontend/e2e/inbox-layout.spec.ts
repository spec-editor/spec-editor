import { expect, type Locator, type Page, type TestInfo } from "@playwright/test";
import { test } from "../../e2e/tests/console-guard.js";
import { readPorts } from "../../e2e/tests/helpers.js";

/** @implements REQ-187 @implements REQ-188 @implements REQ-212 */
const TITLE = "A question with a long title whose complete text must remain available in a tooltip ".repeat(4).trim();
const questions = [
  { id: "Q-LAYOUT-1", question: `[team:delivery] ${TITLE}`, agent: "analyst" },
  { id: "Q-2", question: TITLE, agent: "product-manager" },
  { id: "Q-LAYOUT-333", question: `[REQ-187] ${TITLE}`, agent: "tester" },
].map((q) => ({ ...q, status: "open", audience: "team", options: ["accept", "retry", "reject"], free_text_allowed: true, timestamp: new Date().toISOString() }));

async function openInbox(page: Page) {
  const { baseUrl, mcpPort } = readPorts();
  await page.addInitScript((port) => { (window as any).__SPEC_EDITOR_MCP_PORT__ = port; }, mcpPort);
  await page.goto(`${baseUrl}?time=design&media=text&view=inbox&window=24h`, { waitUntil: "load" });
  await expect(page.getByTestId("view-inbox")).toBeVisible();
}

async function fixture(page: Page) {
  const answers: Record<string, unknown>[] = [];
  await page.route("**/mcp", async (route) => {
    const request = route.request().postDataJSON();
    const name = request?.params?.name;
    let result: unknown;
    if (name === "inbox") {
      result = { questions, open_count: 3, open_count_owner: 0, open_count_team: 3 };
    } else if (name === "answer_question") {
      answers.push(request.params.arguments);
      result = { status: "ok" };
    } else return route.continue();
    await route.fulfill({ json: { jsonrpc: "2.0", id: request.id, result: { content: [{ type: "text", text: JSON.stringify(result) }] } } });
  });
  return answers;
}

async function shot(page: Page, info: TestInfo, name: string) {
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path });
  await info.attach(name, { path, contentType: "image/png" });
}

async function centreClick(page: Page, button: Locator) {
  await expect(button).toBeVisible();
  await expect(button).toBeEnabled();
  await button.scrollIntoViewIfNeeded();
  const b = (await button.boundingBox())!;
  const point = { x: b.x + b.width / 2, y: b.y + b.height / 2 };
  expect(await button.evaluate((el, p) => el.contains(document.elementFromPoint(p.x, p.y)), point), "button owns its centre").toBe(true);
  await page.mouse.click(point.x, point.y);
}

async function contained(root: Locator) {
  const outside = await root.evaluate((el) => {
    const r = el.getBoundingClientRect();
    return [...el.querySelectorAll<HTMLElement>("*")].flatMap((node) => {
      const b = node.getBoundingClientRect();
      if (!b.width || !b.height || getComputedStyle(node).visibility === "hidden") return [];
      return b.left < r.left - 1 || b.right > r.right + 1 || b.top < r.top - 1 || b.bottom > r.bottom + 1
        ? [`${node.tagName}.${node.className}`] : [];
    });
  });
  expect(outside, "all Inbox elements fit inside the root, including clipped children").toEqual([]);
}

for (const theme of ["light", "dark"] as const) {
  for (const width of [1100, 1440]) {
    test(`REQ-187/212 Inbox ${width} ${theme}: dock, columns, centre clicks and restore`, async ({ page }, info) => {
      const consoleErrors: string[] = [];
      page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
      await page.setViewportSize({ width, height: 900 });
      await page.emulateMedia({ colorScheme: theme });
      const answers = await fixture(page);
      await openInbox(page);
      const root = page.getByTestId("view-inbox");
      const main = page.locator(".main-body");
      const list = root.getByRole("listbox");
      const panel = page.locator(".panel-right");
      const row = (id: string) => root.locator(`[data-question-id="${id}"]`);
      const first = row(questions[0].id);
      await page.locator('[data-spec-id="waiting-team-chip"] input').check();
      await expect(first).toBeVisible();
      await expect(panel).toHaveCount(0);
      await expect(page.locator(".view-card-slot,.inbox-details-panel-empty")).toHaveCount(0);
      const full = (await main.boundingBox())!;
      expect((await list.boundingBox())!.width).toBeCloseTo(full.width, 0);
      await contained(root);
      await shot(page, info, `inbox-${width}-${theme}-unselected`);

      await first.locator(".owner-inbox-screen-row-title").click();
      await expect(panel.getByRole("complementary", { name: "Inbox item details" })).toBeVisible();
      await expect(root.locator(".inbox-details-panel")).toHaveCount(0);
      await expect(page.locator(".view-card-slot")).toHaveCount(0);
      expect(await panel.evaluate((el) => !!el.parentElement?.parentElement?.classList.contains("main-body"))).toBe(true);
      expect((await list.boundingBox())!.width + (await panel.boundingBox())!.width).toBeCloseTo(full.width, 0);
      for (const cls of ["id", "title", "status", "source", "time"]) {
        const boxes = await Promise.all(questions.map((q) => row(q.id).locator(`.owner-inbox-screen-row-${cls}`).boundingBox()));
        for (const b of boxes) {
          expect(b!.x).toBeCloseTo(boxes[0]!.x, 0);
          expect(b!.width).toBeCloseTo(boxes[0]!.width, 0);
        }
      }
      for (const q of questions) {
        const id = row(q.id).locator(".owner-inbox-screen-row-id");
        expect(await id.evaluate((el) => getComputedStyle(el).whiteSpace)).toBe("nowrap");
        const title = row(q.id).locator(".owner-inbox-screen-row-title");
        await expect(title).toHaveAttribute("title", TITLE);
        expect(await title.evaluate((el) => el.clientWidth > 0 && el.scrollWidth > el.clientWidth)).toBe(true);
      }
      await expect(first.locator("button")).toHaveCount(0);
      await expect(panel.locator(".inbox-details-panel-options")).toHaveCount(0);
      const labels = await panel.locator(".inbox-details-panel-actions button").allTextContents();
      expect(labels).toEqual(["Accept as is", "Retry analysis", "Reject", "Other…"]);
      for (const label of labels) await expect(page.getByRole("button", { name: label, exact: true })).toHaveCount(questions.length);
      for (const button of await row(questions[1].id).locator("button").all()) await button.click({ trial: true });
      await contained(root);
      await contained(panel);
      await shot(page, info, `inbox-${width}-${theme}-open`);

      const handle = page.getByTestId("panel-right-resizer");
      await handle.focus();
      await page.keyboard.press("ArrowLeft");
      expect((await panel.boundingBox())!.width).toBe(336);
      expect((await list.boundingBox())!.width + 336).toBeCloseTo(full.width, 0);
      await page.keyboard.press("End");
      expect((await list.boundingBox())!.width).toBeGreaterThanOrEqual(400);
      await contained(root);
      await handle.dblclick();

      // A panel expanded on the wider viewport must not squeeze the list
      // below its minimum when the same open Inbox is narrowed to 1100.
      await page.setViewportSize({ width: 1440, height: 900 });
      await handle.focus();
      await page.keyboard.press("End");
      await page.setViewportSize({ width: 1100, height: 900 });
      await expect.poll(async () => (await list.boundingBox())!.width).toBeGreaterThanOrEqual(400);
      await contained(root);
      await contained(panel);
      await shot(page, info, `inbox-${width}-${theme}-resized`);
      await handle.dblclick();
      await page.setViewportSize({ width, height: 900 });
      await panel.getByRole("button", { name: "Close details panel" }).click();
      await expect(panel).toHaveCount(0);
      expect((await list.boundingBox())!.width).toBeCloseTo(full.width, 0);
      await expect(list).toBeFocused();
      await shot(page, info, `inbox-${width}-${theme}-closed`);

      // Actual pointer clicks at each action's centre, with a fresh open row
      // after successful answers. No forced click or mocked click handler.
      for (const label of labels) {
        await openInbox(page);
        await page.locator('[data-spec-id="waiting-team-chip"] input').check();
        await first.locator(".owner-inbox-screen-row-title").click();
        await centreClick(page, panel.getByRole("button", { name: label, exact: true }));
        if (label === "Reject") await centreClick(page, panel.getByRole("button", { name: "Confirm reject", exact: true }));
        if (label === "Other…") {
          await expect(first.locator("input")).toHaveCount(0);
          await panel.getByPlaceholder("Your answer…").fill("Custom answer");
          await centreClick(page, panel.getByRole("button", { name: "Send", exact: true }));
        }
        await expect.poll(() => answers.length).toBe(labels.indexOf(label) + 1);
      }
      expect(answers.map((a) => a.answer)).toEqual(["accept", "retry", "reject", "Custom answer"]);
      expect(consoleErrors).toEqual([]);
    });
  }
}

test("REQ-187 AC-2: live Inbox without selection fills the main area", async ({ page }, info) => {
  const errors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  await openInbox(page);
  await expect(page.locator(".panel-right,.view-card-slot,.inbox-details-panel")).toHaveCount(0);
  await expect(page.getByText("Select an item in the list to see its details", { exact: true })).toHaveCount(0);
  const main = (await page.locator(".main-body").boundingBox())!;
  const list = (await page.getByRole("listbox", { name: "Owner Inbox" }).boundingBox())!;
  expect(list.x).toBeCloseTo(main.x, 0);
  expect(list.width).toBeCloseTo(main.width, 0);
  await shot(page, info, "inbox-live-full-width");
  expect(errors).toEqual([]);
});

test("REQ-188 system status omits empty failing lists and empty headings", async ({ page }, info) => {
  await page.route("**/mcp", async (route) => {
    const request = route.request().postDataJSON();
    if (request?.params?.name !== "agent_health") return route.continue();
    const probe = { url: "http://127.0.0.1:3080", ok: true, status: 200, error: null };
    const host = { ui_port: 3080, mcp_port: 8088, current_revision: "layout-check", base_url_probe: probe, mcp_url_probe: probe, live: false };
    const result = { modules: [], hosts: [
      { ...host, id: "HOST-empty", failing_urls: [] },
      { ...host, id: "HOST-blank", failing_urls: ["", " ", ""] },
      { ...host, id: "HOST-failed", failing_urls: ["", "http://failed.example/mcp", " "] },
    ] };
    await route.fulfill({ json: { jsonrpc: "2.0", id: request.id, result: { content: [{ type: "text", text: JSON.stringify(result) }] } } });
  });
  await openInbox(page);
  await page.getByText("System status and usage", { exact: true }).click();
  const status = page.locator(".owner-inbox-diagnostics");
  await expect(page.getByTestId("host-HOST-empty")).toBeVisible();
  await expect(page.getByTestId("host-HOST-empty")).not.toContainText("failing:");
  await expect(page.getByTestId("host-HOST-blank")).not.toContainText("failing:");
  await expect(page.getByTestId("host-HOST-failed")).toContainText("failing: http://failed.example/mcp");
  await expect(status.getByRole("heading", { name: "Modules", exact: true })).toHaveCount(0);
  expect(await status.innerText()).not.toMatch(/,\s*,|failing:\s*(?:[,·]|$)/m);
  for (const heading of await status.getByRole("heading").all()) {
    expect(await heading.evaluate((el) => (el.parentElement?.textContent ?? "").slice(el.textContent?.length ?? 0).trim())).not.toBe("");
  }
  await shot(page, info, "system-status-no-empty-sections");
});
