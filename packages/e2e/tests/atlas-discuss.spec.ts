import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, selectFromElementTree, step } from "./helpers.js";

// The stand is shared by the worker; each scenario owns its initial thread.
// MOD-1 is the fixture's requirement (modules.module); SRC-BUG-1 violates it.
test.beforeEach(async () => {
  for (const element_id of ["MOD-1", "SRC-BUG-1"]) {
    const result = JSON.parse(await mcpCallTool(readPorts().mcpPort, "spec_editor_system", {
      command: "chat_new_thread", element_id,
    }));
    expect(result.status).toBe("ok");
  }
});

/** @implements CON-135 @implements CON-136 @implements CON-044 */
test("Model asks, follows selection, pins, and restores the journal thread @atlas-discuss @atlas-discuss-turn2", async ({ page, context }) => {
  test.setTimeout(180_000);
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  const calls: Record<string, unknown>[] = [];
  page.on("request", request => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") calls.push(body.params.arguments);
  });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  const top = page.locator("[data-atlas-omnibox]");
  await expect(inspector).toContainText("MOD-1");
  await expect(page.getByTestId("atlas-ask-context")).toBeVisible();
  // SRC-BUG-937: the toolbar microphone remains discoverable before permission.
  await expect(page.getByTestId("push-to-talk")).toBeVisible();
  await top.fill("Why does SRC-BUG-1 violate this requirement?");
  await expect(page.getByTestId("atlas-ask")).toContainText("Ask the analyst about MOD-1");
  expect(calls).toHaveLength(0);
  await top.press("Enter");
  const chat = page.getByTestId("atlas-discuss");
  await expect(inspector.getByRole("tab", { name: /^Discuss/ })).toHaveAttribute("aria-selected", "true");
  await expect(chat.getByTestId("element-chat-user")).toHaveText("Why does SRC-BUG-1 violate this requirement?");
  await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
  await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
  await expect(chat.getByRole("combobox", { name: "Discussion agent" })).toHaveValue("analytic-1");
  await expect(chat).toContainText("Analyst · AI");
  await expect(chat.getByRole("button", { name: "Ask owner", exact: true })).toHaveCount(0);
  await expect(page.getByTestId("discuss-turn-count")).toHaveText("(1)");

  // The modules package draws MOD-1 only; SRC-BUG-1 has no node to highlight there.
  const answer = chat.getByTestId("element-chat-assistant");
  await answer.getByRole("button", { name: "MOD-1", exact: true }).first().hover();
  await expect(page.locator(".discussion-highlight").first()).toBeVisible();
  const reference = answer.getByRole("button", { name: "SRC-BUG-1", exact: true }).first();
  await reference.click();
  await expect(page.getByTestId("atlas-ask-context")).toContainText("MOD-1");
  await reference.click({ modifiers: ["Meta"] });
  await expect(page.getByTestId("atlas-ask-context")).toContainText("SRC-BUG-1");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);
  await selectFromElementTree(page, "MOD-1");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
  await chat.getByRole("button", { name: "Pin discussion", exact: true }).click();
  await selectFromElementTree(page, "SRC-BUG-1");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
  await expect(chat.getByRole("button", { name: "Pin discussion" })).toHaveAttribute("aria-pressed", "true");
  await chat.getByRole("button", { name: "Pin discussion" }).click();
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);
  await expect(chat.getByRole("button", { name: "Summarize this source", exact: true })).toBeVisible();
  await selectFromElementTree(page, "MOD-1");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);

  const composer = chat.getByTestId("element-chat-input");
  const singleLineHeight = await composer.evaluate(node => node.getBoundingClientRect().height);
  await composer.fill("Explain the implementation");
  await composer.press("Shift+Enter");
  await composer.type("and the tests");
  await expect(composer).toHaveValue("Explain the implementation\nand the tests");
  await expect.poll(() => composer.evaluate(node => node.getBoundingClientRect().height)).toBeGreaterThan(singleLineHeight);
  await composer.press("Enter");
  await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
  await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
  expect(calls).toHaveLength(2);
  expect(calls[1]).toMatchObject({ element_id: "MOD-1", history: expect.any(Array) });
  expect(calls[1].history).toHaveLength(2);
  await chat.getByRole("button", { name: "Copy", exact: true }).last().click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain("and the tests");
  await chat.getByRole("button", { name: "Thumbs up" }).last().click();
  await expect(chat.getByRole("button", { name: "Thumbs up" }).last()).toHaveAttribute("aria-pressed", "true");

  await chat.getByRole("button", { name: "Make a source", exact: true }).last().click();
  const preview = page.getByRole("dialog", { name: "Source preview" });
  await expect(preview.getByRole("textbox", { name: "Source content" })).toHaveValue(/and the tests/);
  const sourceWrites: string[] = [];
  page.on("request", request => {
    if (request.method() === "POST" && request.url().endsWith("/mcp")) {
      const name = request.postDataJSON()?.params?.name;
      if (name === "allocate_id" || name === "write_element") sourceWrites.push(name);
    }
  });
  expect(sourceWrites).toEqual([]);
  await preview.getByRole("button", { name: "Create source", exact: true }).click();
  await expect(preview).toHaveCount(0);
  await expect(chat).toContainText(/Source SRC-\d+ created/);
  expect(sourceWrites).toEqual(["allocate_id", "write_element"]);

  await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
  await page.reload();
  await inspector.getByRole("tab", { name: /^Discuss/ }).click();
  await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
  for (const width of [1440, 1100]) for (const theme of ["light", "dark"] as const) {
    await page.setViewportSize({ width, height: width === 1440 ? 900 : 800 });
    await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
    await step(page, null, `atlas-discuss-${width}-${theme}`, { description: "Journal-backed Atlas Discuss thread" });
  }
  await chat.getByRole("button", { name: "Discussion menu" }).click();
  await chat.getByRole("menuitem", { name: "Copy all", exact: true }).click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain("Why does SRC-BUG-1 violate this requirement?");
  expect(await page.evaluate(() => navigator.clipboard.readText())).toContain("and the tests");
  await chat.getByRole("button", { name: "Discussion menu" }).click();
  const download = page.waitForEvent("download");
  await chat.getByRole("menuitem", { name: "Export", exact: true }).click();
  expect((await download).suggestedFilename()).toBe("MOD-1-discussion.md");
  await chat.getByRole("button", { name: "New thread", exact: true }).click();
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);
  await page.reload();
  await inspector.getByRole("tab", { name: /^Discuss/ }).click();
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);
  await expect(chat.getByRole("button", { name: "What does this element do?" })).toBeVisible();
  await page.getByRole("button", { name: "Remove question context" }).click();
  await top.fill("?Explain the current scope");
  await top.press("Control+Enter");
  await expect(chat.getByTestId("element-chat-assistant")).toContainText("Current Atlas scope and lens");
  expect(calls.at(-1)?.element_id).toBeNull();
});

/** @implements CON-136 */
test("Discuss marks background answers as new and keeps a reader's scroll position @atlas-discuss", async ({ page }) => {
  test.setTimeout(120_000);
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  const top = page.locator("[data-atlas-omnibox]");
  await expect(page.getByTestId("atlas-ask-context")).toContainText("MOD-1");
  await top.fill("?Explain this requirement. " + "Describe its dependencies. ".repeat(60));
  await top.press("Enter");
  const chat = page.getByTestId("atlas-discuss");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
  await inspector.getByRole("tab", { name: "Content", exact: true }).click();
  await expect(page.getByTestId("discuss-new")).toBeVisible();
  await expect(page.getByTestId("discuss-turn-count")).toHaveText("(1)");
  await inspector.getByRole("tab", { name: /^Discuss/ }).click();
  await expect(page.getByTestId("discuss-new")).toHaveCount(0);

  await chat.getByTestId("element-chat-input").fill("Explain the tests. " + "Include the implementation details. ".repeat(100));
  await chat.getByTestId("element-chat-input").press("Enter");
  await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
  await expect(chat.getByTestId("element-chat-stop")).toBeVisible();
  const transcript = chat.locator("ul");
  expect(await transcript.evaluate(node => node.scrollHeight > node.clientHeight)).toBe(true);
  await transcript.evaluate(node => { node.scrollTop = 0; node.dispatchEvent(new Event("scroll")); });
  await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
  expect(await transcript.evaluate(node => node.scrollTop)).toBe(0);
  await expect(page.getByTestId("discuss-turn-count")).toHaveText("(2)");
});

/** @implements CON-135 @implements CON-136 */
test("model discussion remains reachable after switching inspector tabs @atlas-discuss", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "image", view: "atlas" });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  const top = page.locator("[data-atlas-omnibox]");
  await top.fill("?Explain the current model scope");
  await top.press("Enter");
  const chat = page.getByTestId("atlas-discuss");
  await expect(chat.getByTestId("element-chat-assistant").last()).toContainText("Current Atlas scope and lens");
  await inspector.getByRole("tab", { name: "Content", exact: true }).click();
  await inspector.getByRole("tab", { name: /^Discuss/ }).click();
  await expect(chat.getByTestId("element-chat-assistant").last()).toContainText("Current Atlas scope and lens");
});

/** @implements CON-135 @implements CON-136 */
test("voice transcript asks in Discuss and Stop cancels the provider @atlas-discuss @atlas-discuss-voice", async ({ page, context }) => {
  test.setTimeout(120_000);
  await context.grantPermissions(["microphone"]);
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
  const question = "Why is this requirement important? " + "Explain its dependencies. ".repeat(70);
  await expect(page.getByTestId("atlas-ask-context")).toContainText("MOD-1");
  await page.getByRole("button", { name: "Conversation", exact: true }).click();
  await page.getByRole("combobox", { name: "Speech input" }).selectOption("demo");
  await page.locator("[data-atlas-omnibox]").fill(question);
  const mic = page.getByTestId("push-to-talk");
  await mic.press("Space", { noWaitAfter: true });
  const chat = page.getByTestId("atlas-discuss");
  await expect(chat.getByTestId("element-chat-user")).toHaveText(question);
  await expect(page.locator("[data-atlas-omnibox]")).toHaveValue(question);
  await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1");
  await expect(chat.getByTestId("element-chat-stop")).toBeVisible();
  await chat.getByTestId("element-chat-stop").click();
  await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
  await expect(chat).toContainText("Stopped");
  const saved = JSON.parse(await mcpCallTool(readPorts().mcpPort, "spec_editor_system", { command: "chat_thread", element_id: "MOD-1" }));
  expect(saved.turns.at(-1)).toMatchObject({ question, status: "stopped" });
  await step(page, null, "atlas-discuss-voice-stopped", { description: "Push-to-talk transcript and a stopped streaming answer" });
});
