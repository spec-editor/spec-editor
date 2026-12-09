import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, openElementViewByUrl, readPorts, selectFromElementTree, step } from "./helpers.js";

async function openFixtureDiscuss(page: Page) {
  await page.emulateMedia({ colorScheme: "light" });
  const errors: string[] = [];
  page.on("console", message => { if (message.type() === "error") errors.push(message.text()); });
  const chatCalls: Record<string, unknown>[] = [];
  page.on("request", request => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") chatCalls.push(body.params.arguments);
  });
  // Workers share their fixture across specs; this scenario owns its thread.
  const thread = JSON.parse(await mcpCallTool(readPorts().mcpPort, "spec_editor_system", { command: "chat_new_thread", element_id: "SRC-BUG-1" }));
  expect(thread.status).toBe("ok");
  // Use the real fixture storage and fake provider, without intercepting chat.
  const detail = await page.request.get(`http://127.0.0.1:${readPorts().mcpPort}/api/model/element/SRC-BUG-1`, { headers: mcpHeaders() });
  expect(detail.ok()).toBe(true);
  const { text: content } = await detail.json() as { text: string };
  expect(content.trim()).not.toBe("");

  // Interaction is a core view whose selection opens the shell's right panel.
  await openElementViewByUrl(page, { time: "design", media: "dynamic", view: "interaction", viewTestId: "interaction-view" });
  await selectFromElementTree(page, "SRC-BUG-1");
  const panel = page.getByTestId("right-detail-panel-host").locator(".panel-right");
  const card = panel.getByTestId("element-design-text");
  await expect(card).toHaveAttribute("data-element-card", "panel");
  await expect(card.getByTestId("design-header-id")).toHaveText("SRC-BUG-1");
  await expect(card.getByTestId("element-chat")).toHaveCount(0);
  const discuss = card.getByTestId("element-discuss-button");
  await expect(discuss).toHaveText("Discuss");
  await discuss.click();
  await expect(discuss).toHaveAttribute("aria-expanded", "true");
  const chat = card.getByTestId("element-chat");
  await expect(chat).toBeVisible();
  await chat.getByTestId("element-chat-input").fill("What does this element do?");
  await chat.getByTestId("element-chat-send").click();
  await expect(chat.getByTestId("element-chat-user")).toHaveText("What does this element do?");
  const first = chat.getByTestId("element-chat-assistant");
  // FakeEchoProvider echoes the actual LLM input, proving server context assembly.
  await expect(first).toContainText("echo: Element SRC-BUG-1:");
  await expect(first).toContainText(content.trim());
  await expect(first).toContainText("What does this element do?");
  expect(chatCalls).toHaveLength(1);
  expect(chatCalls[0]).toMatchObject({ agent: "analytic-1", element_id: "SRC-BUG-1", message: "What does this element do?", history: [] });
  const errorNotices = page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid*="toast"]');
  await expect(errorNotices).toHaveCount(0);
  expect(errors, "console errors during Discuss").toEqual([]);
  await step(page, null, "element-discuss-real-provider", { description: "Discuss with real element context and the fake provider" });
  return { card, content, chatCalls, errorNotices, errors };
}

/**
 * Discuss on the element card opens a core chat with the analyst; the first
 * request carries the element id and its current content (fake LLM). The
 * screenshot is attached for the vision check, not compared pixel-wise.
 *
 * @implements CON-043
 * @implements CON-044
 */
test("discuss opens chat with element context @element-discuss-chat", async ({ page }) => {
  // CON-157: a source card carries its checklist above Discuss, so the header is
  // taller than the right panel at 900 px; a taller page keeps it whole in the panel.
  await page.setViewportSize({ width: 1440, height: 1280 });
  const { card, errors, errorNotices } = await openFixtureDiscuss(page);

  // Keep the element identity, Discuss entry and both messages in the screenshot.
  const header = card.getByTestId("design-header");
  await test.info().attach("element-discuss-context", {
    body: await header.screenshot({ animations: "disabled" }),
    contentType: "image/png",
  });
  await expect(errorNotices).toHaveCount(0);
  expect(errors).toEqual([]);
});

/** @implements CON-043 @implements CON-044 */
test("Model reopens the element Discuss thread across turns and reload @atlas-discuss @atlas-discuss-turn2", async ({ page }) => {
  test.setTimeout(120_000);
  const { content, chatCalls, errors, errorNotices } = await openFixtureDiscuss(page);
  // The Atlas host mounts the same core chat and reads the element's thread.
  await openElementViewByUrl(page, { elementId: "SRC-BUG-1", time: "design", media: "image", view: "atlas" });
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText("SRC-BUG-1");
  await inspector.getByRole("tab", { name: "Discuss" }).click();
  await expect(page.getByTestId("atlas-discuss").getByTestId("element-chat-user")).toHaveText("What does this element do?");
  await page.getByTestId("element-chat-input").fill("Explain it again");
  await page.getByTestId("element-chat-send").click();
  await expect(page.getByTestId("element-chat-assistant")).toHaveCount(2);
  await expect(page.getByTestId("element-chat-assistant").last()).toContainText(content.trim());
  expect(chatCalls[1]).toMatchObject({ agent: "analytic-1", element_id: "SRC-BUG-1" });
  expect(chatCalls[1].history).toHaveLength(2);
  await page.reload();
  await inspector.getByRole("tab", { name: "Discuss" }).click();
  await expect(page.getByTestId("element-chat-assistant")).toHaveCount(2);
  await step(page, null, "atlas-shared-discuss", { description: "Atlas reopens the same element thread after reload" });
  await expect(errorNotices).toHaveCount(0);
  expect(errors).toEqual([]);
});
