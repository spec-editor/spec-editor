import { expect, type Page, type Response, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * The Discuss widget's code and question controls (WID-079), on the real
 * fixture server with FakeEchoProvider. Only `code_bindings` and `read_file`
 * are answered here: both belong to the delivery plugin, which the OSS stand
 * may not load, and the file view is what is under test, not the index.
 *
 * @implements CON-143
 * @implements CON-144
 * @implements CON-145
 * @implements CON-146
 */
const ELEMENT = "SRC-BUG-1";
const FILE = "src/orders/service.py";
const LINE = 42;
const fileLines = Array.from({ length: 80 }, (_, i) => i + 1 === LINE ? "def place_order(order):" : `# line ${i + 1}`);

type Call = { name: string; args: Record<string, unknown> };

async function answerCodeTools(page: Page, calls: Call[]): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try { body = route.request().postDataJSON(); } catch { body = undefined; }
    const name = body?.params?.name, args = body?.params?.arguments ?? {};
    let answer: unknown;
    if (name === "code_bindings") {
      answer = { element_id: ELEMENT, bindings: [{
        element_id: ELEMENT, path: FILE, abs_path: `/work/shop/${FILE}`, line: LINE,
        symbol: "place_order", language: "python", revision: "4f2a9c1", drift: "marker_present",
      }] };
    } else if (name === "read_file") {
      const start = Number(args.start_line ?? 1), end = Number(args.end_line ?? fileLines.length);
      answer = { file: args.file_path, start_line: start, end_line: end, content: fileLines.slice(start - 1, end).join("\n") };
    }
    if (answer === undefined) return route.continue();
    calls.push({ name: name!, args });
    await route.fulfill({
      status: 200, contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body!.id, result: { content: [{ type: "text", text: JSON.stringify(answer) }] } }),
    });
  });
}

const isChat = (response: Response) => {
  const request = response.request();
  if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return false;
  const body = request.postDataJSON();
  return body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat";
};

async function openCard(page: Page) {
  await openElementViewByUrl(page, { elementId: ELEMENT, time: "design", media: "text", viewTestId: "element-design-text" });
  const card = page.getByTestId("element-design-text").first();
  await expect(card.getByTestId("design-header-id")).toHaveText(ELEMENT);
  return card;
}

async function openChat(page: Page) {
  const card = await openCard(page);
  await card.getByTestId("element-discuss-button").click();
  const chat = card.getByTestId("element-chat");
  await expect(chat.getByTestId("element-chat-input")).toBeEnabled();
  return { card, chat };
}

async function ask(page: Page, chat: ReturnType<Page["getByTestId"]>, message: string): Promise<string> {
  await chat.getByTestId("element-chat-input").fill(message);
  const response = page.waitForResponse(isChat);
  await chat.getByTestId("element-chat-send").click();
  const rpc = await (await response).json();
  expect(rpc.error).toBeUndefined();
  const result = JSON.parse(rpc.result.content[0].text) as { status: string; reply: string };
  expect(result.status, JSON.stringify(result)).toBe("ok");
  await expect(chat.getByTestId("element-chat-assistant").last()).toHaveText(result.reply);
  return result.reply;
}

async function expectFileView(page: Page, scope: ReturnType<Page["getByTestId"]>, calls: Call[]) {
  const viewer = scope.getByTestId("code-viewer");
  await expect(viewer).toBeVisible();
  await expect(viewer).toContainText(`${FILE}:${LINE}`);
  const active = viewer.getByTestId("code-viewer-line-active");
  await expect(active).toHaveCount(1);
  await expect(active).toHaveAttribute("data-line", String(LINE));
  await expect(active).toContainText("def place_order(order):");
  expect(await active.evaluate(node => getComputedStyle(node).backgroundColor)).not.toBe("rgba(0, 0, 0, 0)");
  // Read-only: nothing in the view can be edited.
  await expect(viewer.locator("textarea, input, [contenteditable='true']")).toHaveCount(0);
  const read = calls.filter(call => call.name === "read_file").at(-1);
  expect(read?.args).toMatchObject({ file_path: FILE });
  expect(Number(read?.args.start_line)).toBeLessThanOrEqual(LINE);
  expect(Number(read?.args.end_line)).toBeGreaterThanOrEqual(LINE);
  expect(page.url()).toContain(`element=${ELEMENT}`);
  return viewer;
}

const errorUi = (page: Page) => page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error');

test("a Code location opens a read-only file view at the line", { tag: "@code-location-opens-file" }, async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  const calls: Call[] = [];
  await answerCodeTools(page, calls);
  const card = await openCard(page);
  const location = card.getByTestId("design-code").getByTestId("code-location");
  await expect(location).toHaveText(`${FILE}:${LINE}`);
  await location.click();
  const viewer = await expectFileView(page, card, calls);
  await expect(errorUi(page)).toHaveCount(0);
  expect(consoleErrors).toEqual([]);
  await testInfo.attach("code-location-opens-file", { body: await viewer.screenshot(), contentType: "image/png" });
  await viewer.getByTestId("code-viewer-close").click();
  await expect(card.getByTestId("code-viewer")).toHaveCount(0);
});

test("the Discuss analyst answers with file:line references that open the file @mcp-write-delete", { tag: "@discuss-reads-code" }, async ({ page }, testInfo) => {
  const consoleErrors: string[] = [];
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  const calls: Call[] = [];
  await answerCodeTools(page, calls);
  const { chat } = await openChat(page);
  // FakeEchoProvider repeats the turn, so the reference is the one it was asked about.
  const reply = await ask(page, chat, `Where is the retry rule implemented? Check ${FILE}:${LINE}`);
  expect(reply).toContain(`${FILE}:${LINE}`);
  expect(reply).not.toMatch(/permission|not allowed|blocked/i);
  const answer = chat.getByTestId("element-chat-assistant").last();
  const reference = answer.getByTestId("code-location").filter({ hasText: `${FILE}:${LINE}` });
  await expect(reference).toHaveCount(1);
  await reference.click();
  const viewer = await expectFileView(page, chat, calls);
  await expect(errorUi(page)).toHaveCount(0);
  expect(consoleErrors).toEqual([]);
  await testInfo.attach("discuss-reads-code", { body: await chat.screenshot(), contentType: "image/png" });
  await viewer.getByTestId("code-viewer-close").click();
});

test("a Discuss question leaves the element unchanged @mcp-write-delete", { tag: "@discuss-element-unchanged" }, async ({ page }, testInfo) => {
  const { mcpPort } = readPorts();
  const loadCard = async () => JSON.parse(await mcpCallTool(mcpPort, "load_card", { element_id: ELEMENT })) as {
    last_change?: { ts?: string; agent?: string } | null; content?: string;
  };
  const before = await loadCard();
  const { card, chat } = await openChat(page);
  const headerBefore = await card.getByTestId("design-header-last-change").textContent();
  await ask(page, chat, "What does this element do?");
  const after = await loadCard();
  expect(after.last_change).toEqual(before.last_change);
  expect(after.last_change?.agent ?? "").not.toBe("discuss");
  expect(after.content).toBe(before.content);
  // A fresh card reads the same author and time.
  const reloaded = await openCard(page);
  await expect(reloaded.getByTestId("design-header-last-change")).toHaveText(headerBefore ?? "");
  if (before.last_change?.ts) {
    await expect(reloaded.getByTestId("design-header-last-change").locator("time")).toHaveAttribute("datetime", before.last_change.ts);
  }
  await testInfo.attach("discuss-element-unchanged", { body: await reloaded.getByTestId("design-header").screenshot(), contentType: "image/png" });
});

test("a waiting-questions list in a Discuss answer holds only questions open now @mcp-write-delete", { tag: "@discuss-waiting-questions" }, async ({ page }, testInfo) => {
  const { mcpPort } = readPorts();
  const marker = `e2e-waiting-${Date.now()}`;
  const asked = JSON.parse(await mcpCallTool(mcpPort, "request_clarification", {
    agent: "analytic-1", question: `[${ELEMENT}] Which retry limit applies? ${marker}`, options: ["3", "5"],
  })) as { question_id?: string; id?: string };
  const questionId = asked.question_id ?? asked.id ?? "";
  expect(questionId, JSON.stringify(asked)).toMatch(/^Q-/);
  let answered = false;
  try {
    const { chat } = await openChat(page);
    const open = await ask(page, chat, "Which questions are still waiting?");
    expect(open).toContain("Open questions on this element:");
    expect(open).toContain(`${questionId}: [${ELEMENT}] Which retry limit applies? ${marker}`);
    await testInfo.attach("discuss-waiting-questions-open", { body: await chat.screenshot(), contentType: "image/png" });

    await mcpCallTool(mcpPort, "answer_question", { question_id: questionId, answer: "3", actor: "operator" });
    answered = true;
    const closed = await ask(page, chat, "Which questions are still waiting now?");
    expect(closed).not.toContain(questionId);
    expect(closed).not.toContain(marker);
    // Nothing else about the element is open, so the list is left out.
    const others = JSON.parse(await mcpCallTool(mcpPort, "list_questions", {})) as { questions?: Array<{ question?: string; source?: string }> };
    const stillOpen = (others.questions ?? []).filter(q => q.source === ELEMENT || (q.question ?? "").includes(ELEMENT));
    if (stillOpen.length === 0) expect(closed).not.toContain("Open questions on this element:");
    await testInfo.attach("discuss-waiting-questions-closed", { body: await chat.screenshot(), contentType: "image/png" });
  } finally {
    if (!answered) await mcpCallTool(mcpPort, "answer_question", { question_id: questionId, answer: "3", actor: "operator" }).catch(() => "");
  }
});
