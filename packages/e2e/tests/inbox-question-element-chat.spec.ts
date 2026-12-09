import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, openView, readPorts, step } from "./helpers.js";

/**
 * Exercise the fixture's stored Inbox question, registry and fake LLM through
 * the real server. A project-specific manager key catches hard-coded names.
 * @implements CON-045
 */
test("inbox question opens element chat", { tag: "@inbox-question-element-chat" }, async ({ page }) => {
  await page.emulateMedia({ colorScheme: "light" });
  const { mcpPort, projectDir } = readPorts();
  const registryPath = path.join(projectDir, "agents.yaml");
  const originalRegistry = fs.readFileSync(registryPath, "utf8");
  const listAgents = async () => JSON.parse(await mcpCallTool(mcpPort, "spec_editor_system", {
    command: "list_agents",
  })) as { agents: { key: string; role: string }[] };
  const { agents } = await listAgents();
  const manager = agents.find(agent => agent.role === "analysis-coordinator");
  expect(manager, "the fixture has a product manager in its registry").toBeDefined();
  const managerKey = "fixture-inbox-product-lead";
  expect(originalRegistry).toContain(manager!.key);
  fs.writeFileSync(registryPath, originalRegistry.replaceAll(manager!.key, managerKey));

  try {
    const updatedRegistry = await listAgents();
    expect(updatedRegistry.agents.find(agent => agent.role === "analysis-coordinator")?.key).toBe(managerKey);
    const inbox = JSON.parse(await mcpCallTool(mcpPort, "inbox", {})) as {
      questions: { id: string; source?: string }[];
    };
    const questionRow = inbox.questions.find(question => question.source === "MOD-1");
    expect(questionRow, "the fixture has an Inbox question concerning MOD-1").toBeDefined();
    const { question: { question } } = JSON.parse(await mcpCallTool(mcpPort, "get_question", {
      question_id: questionRow!.id,
    })) as { question: { question: string } };
    expect(question).not.toBe("");
    // Element identity must come from the question's source, not a text match.
    expect(question).not.toContain("MOD-1");

    const elementResponse = await page.request.get(`http://127.0.0.1:${mcpPort}/api/model/element/MOD-1`, {
      headers: mcpHeaders(),
    });
    expect(elementResponse.ok()).toBe(true);
    const { frontMatter: { title: elementTitle }, text: elementContent } = await elementResponse.json() as {
      frontMatter: { title: string }; text: string;
    };
    expect(elementTitle).not.toBe("");

    const chatCalls: Record<string, unknown>[] = [];
    page.on("request", request => {
      if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
      const body = request.postDataJSON();
      if (body?.params?.name === "spec_editor_system" && body.params.arguments?.command === "chat") {
        chatCalls.push(body.params.arguments);
      }
    });

    await openView(page, "inbox");
    const row = page.locator(`[data-question-id="${questionRow!.id}"]`);
    await expect(row).toContainText(question.split("\n")[0]);
    await step(page, null, "inbox-question-before-discuss", {
      description: "The fixture Inbox question concerns MOD-1 through its stored source",
    });
    const chatResponse = page.waitForResponse(response => {
      const request = response.request();
      if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return false;
      const body = request.postDataJSON();
      return body?.params?.name === "spec_editor_system" && body.params.arguments?.command === "chat";
    });
    await row.getByRole("button", { name: "Discuss", exact: true }).click();
    const response = await chatResponse;
    expect(response.ok()).toBe(true);
    const requestArguments = response.request().postDataJSON().params.arguments;
    expect(requestArguments).toMatchObject({
      command: "chat", element_id: "MOD-1", agent: managerKey, message: question, history: [],
      thread: expect.any(String), turn_id: expect.any(String),
    });
    const rpc = await response.json();
    expect(rpc.error).toBeUndefined();
    expect(rpc.result.isError).not.toBe(true);
    const result = JSON.parse(rpc.result.content[0].text) as {
      status: string; model: string; reply: string; turn_id: string;
    };
    expect(result).toMatchObject({ status: "ok", model: "fake/echo" });
    // Inspect the provider's echoed input, so a correct browser payload alone
    // cannot pass if the server drops the element context or the question.
    expect(result.reply).toMatch(/^echo: /);
    const llmInput = result.reply.slice("echo: ".length).replace(/ \(system_prompt: \d+ chars\)$/, "");
    expect(llmInput.startsWith(`Element MOD-1: ${elementTitle}\n\nCurrent content:\n${elementContent.trim()}`)).toBe(true);
    expect(llmInput.endsWith(`\n\n${question}`)).toBe(true);

    // Read this exact turn back from the element's persisted thread to verify
    // the server actually used the renamed registry agent for the fake call.
    // The journal stores registry model ids only (ENT-008); fake/echo has none.
    expect(result.turn_id).toBe(requestArguments.turn_id);
    const savedThread = JSON.parse(await mcpCallTool(mcpPort, "spec_editor_system", {
      command: "chat_thread", element_id: "MOD-1", thread: requestArguments.thread,
    }));
    expect(savedThread).toMatchObject({
      status: "ok", thread: requestArguments.thread,
      turns: [{
        turn_id: result.turn_id, agent: managerKey, question, reply: result.reply,
        status: "ok",
      }],
    });
    await test.info().attach("inbox-question-chat-request", {
      body: JSON.stringify(requestArguments, null, 2), contentType: "application/json",
    });
    await test.info().attach("inbox-question-fake-llm-result", {
      body: JSON.stringify(result, null, 2), contentType: "application/json",
    });
    await test.info().attach("inbox-question-saved-thread", {
      body: JSON.stringify(savedThread, null, 2), contentType: "application/json",
    });

    // These are the same core card and Discuss component used from an element.
    const card = page.getByTestId("element-design-text");
    await expect(page).toHaveURL(/element=MOD-1(?:&|$)/);
    await expect(card.getByTestId("design-header-id")).toHaveText("MOD-1");
    const discuss = card.getByTestId("element-discuss-button");
    await expect(discuss).toHaveAttribute("aria-expanded", "true");
    const chat = card.getByTestId("element-chat");
    await expect(chat).toBeVisible();
    const firstMessage = chat.locator("li").first();
    await expect(firstMessage.getByTestId("element-chat-user")).toBeVisible();
    expect(await firstMessage.getByTestId("element-chat-user").textContent()).toBe(question);
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
    await expect(chat.getByRole("combobox", { name: "Discussion agent" })).toHaveValue(managerKey);
    const reply = chat.getByTestId("element-chat-assistant");
    // FakeEchoProvider echoes the actual LLM input, including server context.
    await expect(reply).toContainText("echo: Element MOD-1:");
    await expect(reply).toContainText(elementTitle);
    // The fixture MOD-1 may have no body; the server still sends its current content.
    if (elementContent.trim()) await expect(reply).toContainText(elementContent.trim());
    await expect(reply).toContainText("Current content:");
    await expect(reply).toContainText(question);
    await expect(reply).toHaveText(result.reply);
    await expect(chat.locator('ul[aria-live="polite"]')).toHaveAttribute("aria-busy", "false");
    await expect(chat.getByTestId("element-chat-stop")).toHaveCount(0);
    await expect(chat.getByRole("status")).toHaveCount(0);

    // Reopen through the card's own Discuss entry: it must show the same
    // question and reply, without resubmitting the Inbox question to the LLM.
    await discuss.click();
    await expect(discuss).toHaveAttribute("aria-expanded", "false");
    await expect(chat).toHaveCount(0);
    await discuss.click();
    await expect(discuss).toHaveAttribute("aria-expanded", "true");
    expect(await firstMessage.getByTestId("element-chat-user").textContent()).toBe(question);
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
    await expect(reply).toHaveText(result.reply);
    await expect(chat.getByRole("combobox", { name: "Discussion agent" })).toHaveValue(managerKey);
    await expect(chat.getByRole("status")).toHaveCount(0);
    expect(chatCalls, "Discuss submits the Inbox question exactly once").toEqual([requestArguments]);
    await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);

    // The fake reply includes the whole context and can scroll the question
    // out of view. Keep the first message fully visible in the vision evidence.
    await firstMessage.scrollIntoViewIfNeeded();
    await expect(firstMessage).toBeInViewport({ ratio: 1 });
    const header = card.getByTestId("design-header");
    const screenshotOptions = {
      animations: "disabled" as const, mask: [header.getByTestId("design-header-last-change")],
    };
    const pageScreenshot = test.info().outputPath("inbox-question-element-chat.png");
    await page.screenshot({ path: pageScreenshot, ...screenshotOptions });
    await test.info().attach("inbox-question-element-chat", { path: pageScreenshot, contentType: "image/png" });
    const screenshot = test.info().outputPath("inbox-question-element-chat-card.png");
    await header.screenshot({ path: screenshot, ...screenshotOptions });
    await test.info().attach("inbox-question-element-chat-card", { path: screenshot, contentType: "image/png" });
  } finally {
    fs.writeFileSync(registryPath, originalRegistry);
  }
});
