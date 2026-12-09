import { expect, type Response } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, selectFromElementTree, step } from "./helpers.js";

/**
 * Use the real fixture server and FakeEchoProvider: neither chat requests nor
 * element reads are intercepted, so both turns exercise server context assembly.
 * @implements CON-044
 */
test("discuss sends element id on every turn @mcp-write-delete", { tag: "@element-discuss-every-turn" }, async ({ page }, testInfo) => {
  const elementId = "SRC-BUG-1";
  const { mcpPort } = readPorts();
  const readElement = async () => JSON.parse(await mcpCallTool(mcpPort, "read_element", {
    element_id: elementId,
  })) as { title: string; content: string };
  const original = await readElement();
  expect(original.content.trim()).not.toBe("");

  const chatCalls: Record<string, unknown>[] = [];
  const llmInputs: string[] = [];
  const consoleErrors: string[] = [];
  page.on("console", message => { if (message.type() === "error") consoleErrors.push(message.text()); });
  page.on("request", request => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") {
      chatCalls.push(body.params.arguments);
    }
  });
  const isChatResponse = (response: Response) => {
    const request = response.request();
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return false;
    const body = request.postDataJSON();
    return body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat";
  };

  await page.emulateMedia({ colorScheme: "light" });
  await openElementViewByUrl(page, {
    time: "design", media: "dynamic", view: "interaction", viewTestId: "interaction-view",
  });
  await selectFromElementTree(page, elementId);
  const card = page.getByTestId("right-detail-panel-host").getByTestId("element-design-text");
  await expect(card).toHaveAttribute("data-element-card", "panel");
  await expect(card.getByTestId("design-header-id")).toHaveText(elementId);
  await expect(card.getByTestId("design-header-title")).toHaveText(original.title);
  const discuss = card.getByTestId("element-discuss-button");
  await expect(card.getByTestId("element-chat")).toHaveCount(0);
  await discuss.click();
  await expect(discuss).toHaveAttribute("aria-expanded", "true");
  const chat = card.getByTestId("element-chat");
  await expect(chat).toBeVisible();

  const sendTurn = async (message: string, currentContent: string, turn: number) => {
    expect((await readElement()).content).toBe(currentContent);
    await chat.getByTestId("element-chat-input").fill(message);
    const responsePromise = page.waitForResponse(isChatResponse);
    await chat.getByTestId("element-chat-send").click();
    const response = await responsePromise;
    expect(response.ok()).toBe(true);
    const rpc = await response.json();
    expect(rpc.error).toBeUndefined();
    expect(rpc.result.isError).not.toBe(true);
    const result = JSON.parse(rpc.result.content[0].text) as { status: string; model: string; reply: string };
    expect(result.status).toBe("ok");
    expect(result.model).toBe("fake/echo");
    // FakeEchoProvider echoes only the LAST user message received by the LLM.
    // Context found here cannot have come from an earlier turn's history.
    expect(result.reply).toMatch(/^echo: /);
    const llmInput = result.reply.slice("echo: ".length).replace(/ \(system_prompt: \d+ chars\)$/, "");
    llmInputs.push(llmInput);
    expect(llmInput.startsWith(`Element ${elementId}: ${original.title}\n\n`)).toBe(true);
    expect(llmInput).toContain(`Current content:\n${currentContent.trim()}`);
    expect(llmInput.endsWith(`\n\n${message}`)).toBe(true);
    expect(chatCalls).toHaveLength(turn);
    expect(chatCalls[turn - 1]).toMatchObject({ agent: "analytic-1", element_id: elementId, message });
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(turn);
    await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(turn);
    await expect(chat.getByTestId("element-chat-assistant").last()).toHaveText(result.reply);
    await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
    return result.reply;
  };

  const writeContent = async (content: string) => {
    const result = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
      intent: "update", id: elementId, content,
    }));
    expect(result.status, JSON.stringify(result)).not.toBe("error");
  };
  let contentChanged = false;
  try {
    const firstReply = await sendTurn("What does this element do?", original.content, 1);
    expect(chatCalls[0].history).toEqual([]);

    // Change storage while keeping the same chat open: turn two must rebuild
    // the context from its id rather than reuse the initial content or history.
    const updatedContent = "Checkout now waits for a free connection before retrying.";
    contentChanged = true;
    await writeContent(updatedContent);
    await sendTurn("edit this", updatedContent, 2);
    expect(llmInputs[1]).not.toContain(original.content.trim());
    expect(chatCalls[1].history).toEqual([
      { role: "user", content: "What does this element do?" },
      { role: "assistant", content: firstReply },
    ]);
    await expect(chat.getByTestId("element-chat-user")).toHaveText(["What does this element do?", "edit this"]);
    await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    expect(consoleErrors).toEqual([]);

    await testInfo.attach("element-discuss-llm-inputs", {
      body: Buffer.from(JSON.stringify({ requests: chatCalls, llmInputs }, null, 2)),
      contentType: "application/json",
    });
    // Include the element identity, Discuss entry, both turns and composer.
    const header = card.getByTestId("design-header");
    const screenshotPath = testInfo.outputPath("element-discuss-two-turns.png");
    await header.screenshot({
      path: screenshotPath, animations: "disabled",
      mask: [header.getByTestId("design-header-last-change")],
      // Reveal the whole scrollable transcript for the vision check.
      style: '[data-testid="element-chat"] ul { max-height: none; }',
    });
    await testInfo.attach("element-discuss-two-turns", { path: screenshotPath, contentType: "image/png" });
    await step(page, null, "element-discuss-two-turns-page", { description: "Discuss after two turns with fresh element context" });
  } finally {
    if (contentChanged) await writeContent(original.content);
  }
});
