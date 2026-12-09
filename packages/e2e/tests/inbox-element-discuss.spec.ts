import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/**
 * The Inbox's element source opens the shared core Discuss component with
 * the full question and the product manager's actual project registry key.
 * Chat, element loading and the fake LLM all run through the fixture server.
 * @implements CON-045
 */
test("inbox question opens element chat with its registry agent and full text @inbox-question-element-chat", async ({ page }) => {
  const ports = readPorts();
  const registryPath = path.join(ports.projectDir, "agents.yaml");
  const originalRegistry = fs.readFileSync(registryPath, "utf8");
  const managerKey = "fixture-product-lead";
  expect(originalRegistry).toContain("product-mgr");
  // A project is free to name its agent differently from the shipped defaults.
  fs.writeFileSync(registryPath, originalRegistry.replaceAll("product-mgr", managerKey));
  try {
    const registry = JSON.parse(await mcpCallTool(ports.mcpPort, "spec_editor_system", { command: "list_agents" })) as {
      agents: { key: string; role: string }[];
    };
    expect(registry.agents.find((agent) => agent.role === "analysis-coordinator")?.key).toBe(managerKey);

    const inbox = JSON.parse(await mcpCallTool(ports.mcpPort, "inbox", {})) as {
      questions: { id: string; source?: string; question: string }[];
    };
    const inboxQuestion = inbox.questions.find((item) => item.source === "MOD-1");
    expect(inboxQuestion).toBeDefined();
    const detail = JSON.parse(await mcpCallTool(ports.mcpPort, "get_question", { question_id: inboxQuestion!.id })) as {
      question: { question: string };
    };
    const question = detail.question.question;
    // The real fixture question identifies its element through source, not its text.
    expect(question).not.toContain("MOD-1");
    const chatCalls: Record<string, unknown>[] = [];
    page.on("request", (request) => {
      if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
      const body = request.postDataJSON();
      const name = body?.params?.name;
      const args = body?.params?.arguments ?? {};
      if (name === "spec_editor_system" && args.command === "chat") chatCalls.push(args);
    });

    await openView(page, "inbox");
    const row = page.locator(".owner-inbox-screen-row").filter({ hasText: inboxQuestion!.question });
    await row.getByRole("button", { name: "Discuss", exact: true }).click();
    const card = page.getByTestId("element-design-text");
    const chat = card.getByTestId("element-chat");
    await expect(chat).toBeVisible();
    await expect(page).toHaveURL(/element=MOD-1/);
    await expect(chat.getByTestId("element-chat-user")).toHaveText(question);
    await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    await expect(chat.getByTestId("element-chat-assistant")).toContainText(question);
    expect(chatCalls).toHaveLength(1);
    expect(chatCalls[0]).toMatchObject({ agent: managerKey, element_id: "MOD-1", message: question, history: [] });
    await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    await step(page, null, "inbox-question-element-chat", {
      description: "The full Inbox question is the first message of the element's Discuss chat, answered by the registry's product manager",
    });

    await chat.getByTestId("element-chat-input").fill("Why?");
    await chat.getByTestId("element-chat-send").click();
    await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
    expect(chatCalls).toHaveLength(2);
    expect(chatCalls[1]).toMatchObject({ agent: managerKey, element_id: "MOD-1", message: "Why?" });
    expect(chatCalls[1].history).toHaveLength(2);
  } finally {
    fs.writeFileSync(registryPath, originalRegistry);
  }
});
