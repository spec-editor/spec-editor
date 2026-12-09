import { expect, type Response } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, selectFromElementTree } from "./helpers.js";

/** @implements CON-044 */
test("discuss sends element id on every turn @mcp-write-delete", { tag: "@element-discuss-every-turn" }, async ({ page }, testInfo) => {
  const elementId = "SRC-BUG-1";
  const { mcpPort } = readPorts();
  const readElement = async () => JSON.parse(await mcpCallTool(mcpPort, "read_element", {
    element_id: elementId,
  })) as { title: string; content: string };
  const writeContent = async (content: string) => {
    const result = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
      intent: "update", id: elementId, content,
    }));
    expect(result.status, JSON.stringify(result)).not.toBe("error");
  };
  const original = await readElement();
  expect(original.content.trim()).not.toBe("");
  // Workers share a fixture across specs, so this scenario owns a fresh thread.
  const thread = JSON.parse(await mcpCallTool(mcpPort, "spec_editor_system", {
    command: "chat_new_thread", element_id: elementId,
  }));
  expect(thread.status).toBe("ok");
  const requests: Record<string, unknown>[] = [];
  const evidence: Array<{ request: Record<string, unknown>; currentContent: string; llmInput: string }> = [];
  const consoleErrors: string[] = [];
  page.on("console", message => {
    if (message.type() === "error") consoleErrors.push(message.text());
  });
  const isChatResponse = (response: Response) => {
    const request = response.request();
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/mcp") return false;
    const body = request.postDataJSON();
    return body?.params?.name === "spec_editor_system" && body.params.arguments?.command === "chat";
  };
  page.on("request", request => {
    if (request.method() !== "POST" || new URL(request.url()).pathname !== "/mcp") return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments?.command === "chat") {
      requests.push(body.params.arguments);
    }
  });

  await page.emulateMedia({ colorScheme: "light" });
  await page.setViewportSize({ width: 1440, height: 1600 });
  await openElementViewByUrl(page, {
    time: "design", media: "dynamic", view: "interaction", viewTestId: "interaction-view",
  });
  await selectFromElementTree(page, elementId);
  const card = page.getByTestId("right-detail-panel-host").getByTestId("element-design-text");
  await expect(card.getByTestId("design-header-id")).toHaveText(elementId);
  await expect(card.getByTestId("design-header-title")).toHaveText(original.title);
  const discuss = card.getByRole("button", { name: "Discuss", exact: true });
  await discuss.click();
  await expect(discuss).toHaveAttribute("aria-expanded", "true");
  const chat = card.getByTestId("element-chat");
  await expect(chat).toBeVisible();
  await expect(chat.getByRole("button", { name: "New thread", exact: true })).toBeEnabled();
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(0);

  const sendTurn = async (message: string, turn: number) => {
    const current = await readElement();
    await chat.getByTestId("element-chat-input").fill(message);
    const responsePromise = page.waitForResponse(isChatResponse);
    await chat.getByTestId("element-chat-send").click();
    const response = await responsePromise;
    expect(response.ok()).toBe(true);
    const rpc = await response.json();
    expect(rpc.error).toBeUndefined();
    expect(rpc.result.isError).not.toBe(true);
    const result = JSON.parse(rpc.result.content[0].text);
    expect(result).toMatchObject({ status: "ok", model: "fake/echo" });
    expect(requests).toHaveLength(turn);
    const request = requests[turn - 1];
    expect(request).toMatchObject({ element_id: elementId, agent: "analytic-1", message, thread: thread.thread });
    // The real fixture's FakeEchoProvider returns only its latest user input.
    // Earlier history cannot satisfy these checks for the current turn.
    expect(result.reply).toMatch(/^echo: /);
    const llmInput = result.reply.slice("echo: ".length).replace(/ \(system_prompt: \d+ chars\)$/, "");
    expect(llmInput.startsWith(`Element ${elementId}: ${current.title}\n\nCurrent content:\n${current.content.trim()}`)).toBe(true);
    expect(llmInput.endsWith(`\n\n${message}`)).toBe(true);
    evidence.push({ request, currentContent: current.content, llmInput });
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(turn);
    await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(turn);
    await expect(chat.getByTestId("element-chat-assistant").last()).toHaveText(result.reply);
    await expect(chat.getByTestId("element-chat-send")).toBeDisabled();
    await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
    return result.reply as string;
  };

  try {
    const firstReply = await sendTurn("What does this element do?", 1);
    expect(requests[0].history).toEqual([]);
    const updatedContent = "Checkout waits for an available connection before retrying.";
    expect(updatedContent).not.toBe(original.content.trim());
    // Keep the same chat mounted while storage changes between the two turns.
    await writeContent(updatedContent);
    expect((await readElement()).content).toBe(updatedContent);
    await sendTurn("edit this", 2);
    expect(evidence[1].currentContent).toBe(updatedContent);
    expect(evidence[1].llmInput).not.toContain(original.content.trim());
    expect(requests[1].thread).toEqual(expect.any(String));
    expect(requests[1].thread).toBe(requests[0].thread);
    expect(requests[1].history).toEqual([
      { role: "user", content: "What does this element do?" },
      { role: "assistant", content: firstReply },
    ]);
    await expect(chat.getByTestId("element-chat-user")).toHaveText(["What does this element do?", "edit this"]);
    await expect(page.locator('.error-state, [role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    expect(consoleErrors).toEqual([]);
    await testInfo.attach("element-discuss-every-turn-llm-requests", {
      body: Buffer.from(JSON.stringify(evidence, null, 2)), contentType: "application/json",
    });
    const header = card.getByTestId("design-header");
    const screenshot = testInfo.outputPath("element-discuss-two-turn-chat.png");
    await header.screenshot({
      path: screenshot, animations: "disabled",
      mask: [header.getByTestId("design-header-last-change")],
      // Unroll the scrollable transcript for the vision check of both turns.
      style: '[data-testid="element-chat"], [data-testid="element-chat"] ul { height: auto !important; max-height: none !important; }',
    });
    await testInfo.attach("element-discuss-two-turn-chat", { path: screenshot, contentType: "image/png" });
  } finally {
    await writeContent(original.content);
    await mcpCallTool(mcpPort, "spec_editor_system", { command: "chat_new_thread", element_id: elementId });
  }
});
