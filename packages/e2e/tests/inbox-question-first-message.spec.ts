import { execFileSync } from "node:child_process";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/**
 * A stored, multiline Inbox question starts the shared element chat, even
 * when the product manager already has a saved conversation for that element.
 * The actual fixture server and fake LLM handle the whole conversation.
 * @implements CON-045
 */
test("inbox question opens element chat with the exact full text as its first message @inbox-question-element-chat", async ({ page }) => {
  const ports = readPorts();
  const firstLine = "Should checkout retain its current policy?";
  const question = `${firstLine}\n\n  Compare it with SRC-BUG-1 before deciding.\n`;
  // Seed through the real question store, so Inbox supplies a truncated feed
  // row and Discuss must fetch the full question through get_question.
  const questionId = execFileSync(pythonBin(), ["-c", [
    "import sys",
    "from pathlib import Path",
    "from src.tracing import bind_process_project",
    "from src.agents.questions import QuestionList",
    "project = Path(sys.argv[1])",
    "bind_process_project(project)",
    "question = QuestionList(project).ask('analyst', sys.argv[2], ['keep', 'change'], source='MOD-1', audience='owner', category='product')",
    "print(question.id)",
  ].join("\n"), ports.projectDir, question], {
    cwd: REPO_ROOT,
    env: { ...process.env, SPEC_EDITOR_HOME: path.join(path.dirname(ports.projectDir), "home") },
    encoding: "utf8",
    timeout: 15_000,
  }).trim().split("\n").at(-1)!;

  const registry = JSON.parse(await mcpCallTool(ports.mcpPort, "spec_editor_system", { command: "list_agents" })) as {
    agents: { key: string; role: string }[];
  };
  const manager = registry.agents.find((agent) => agent.role === "analysis-coordinator");
  expect(manager).toBeDefined();
  const inbox = JSON.parse(await mcpCallTool(ports.mcpPort, "inbox", {})) as {
    questions: { id: string; source?: string; question: string; truncated?: boolean }[];
  };
  expect(inbox.questions.find((item) => item.id === questionId)).toMatchObject({
    source: "MOD-1", question: firstLine, truncated: true,
  });
  const earlier = inbox.questions.find((item) => item.source === "MOD-1" && item.id !== questionId)!;
  expect(earlier).toBeDefined();
  const chatCalls: Record<string, unknown>[] = [];
  page.on("request", (request) => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") {
      chatCalls.push(body.params.arguments);
    }
  });

  await openView(page, "inbox");
  await page.locator(`[data-question-id="${earlier.id}"]`).getByRole("button", { name: "Discuss", exact: true }).click();
  // The shared stand may already show a saved MOD-1 thread; wait for the handoff's own request.
  await expect.poll(() => chatCalls.length).toBe(1);
  await expect(page.getByTestId("element-chat-assistant")).toContainText(earlier.question);

  // Return to Inbox with a saved manager thread for MOD-1.
  await openView(page, "inbox");
  await page.locator(`[data-question-id="${questionId}"]`).getByRole("button", { name: "Discuss", exact: true }).click();
  const card = page.getByTestId("element-design-text");
  const chat = card.getByTestId("element-chat");
  await expect(chat).toBeVisible();
  await expect(page).toHaveURL(/element=MOD-1/);
  await expect(card.getByTestId("element-discuss-button")).toHaveAttribute("aria-expanded", "true");
  await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
  await expect.poll(() => chatCalls.length).toBe(2);
  await expect(chat.getByTestId("element-chat-user")).toHaveText(question);
  await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
  expect(chatCalls).toHaveLength(2);
  expect(chatCalls[1]).toMatchObject({
    agent: manager!.key, element_id: "MOD-1", message: question, history: [],
  });
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
  await step(page, null, "inbox-question-first-message", {
    description: "The element card's shared Discuss chat starts with the full Inbox question and a product-manager reply",
  });

  await chat.getByTestId("element-chat-input").fill("Why?");
  await chat.getByTestId("element-chat-send").click();
  await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
  expect(chatCalls[2]).toMatchObject({ agent: manager!.key, element_id: "MOD-1", message: "Why?" });
  expect(chatCalls[2].history).toEqual([
    { role: "user", content: question },
    { role: "assistant", content: await chat.getByTestId("element-chat-assistant").first().textContent() },
  ]);
});
