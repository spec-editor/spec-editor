import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/**
 * Resolve the current product manager for each Inbox handoff, even after
 * the project's registry changes. Use real question storage and the fake LLM.
 * @implements CON-045
 */
test("inbox question opens element chat after the product manager registry key changes @inbox-question-element-chat", async ({ page }) => {
  const ports = readPorts();
  const registryPath = path.join(ports.projectDir, "agents.yaml");
  const originalRegistry = fs.readFileSync(registryPath, "utf8");
  const registry = JSON.parse(await mcpCallTool(ports.mcpPort, "spec_editor_system", { command: "list_agents" })) as {
    agents: { key: string; role: string }[];
  };
  const manager = registry.agents.find(agent => agent.role === "analysis-coordinator");
  expect(manager).toBeDefined();
  const inbox = JSON.parse(await mcpCallTool(ports.mcpPort, "inbox", {})) as {
    questions: { id: string; source?: string; question: string }[];
  };
  const earlier = inbox.questions.find(question => question.source === "MOD-1");
  expect(earlier).toBeDefined();

  const question = "Should checkout change its retry policy?\n\n  Compare SRC-BUG-1 before deciding.\n";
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

  const chatCalls: Record<string, unknown>[] = [];
  page.on("request", request => {
    if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
    const body = request.postDataJSON();
    if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") {
      chatCalls.push(body.params.arguments);
    }
  });

  try {
    await openView(page, "inbox");
    await page.locator(`[data-question-id="${earlier!.id}"]`).getByRole("button", { name: "Discuss", exact: true }).click();
    // The shared stand may already show a saved MOD-1 thread; wait for the handoff's own request.
    await expect.poll(() => chatCalls.length).toBe(1);
    await expect(page.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    expect(chatCalls[0]).toMatchObject({ agent: manager!.key, element_id: "MOD-1", history: [] });

    const managerKey = "fixture-reassigned-product-lead";
    expect(originalRegistry).toContain(manager!.key);
    fs.writeFileSync(registryPath, originalRegistry.replaceAll(manager!.key, managerKey));

    await openView(page, "inbox");
    await page.locator(`[data-question-id="${questionId}"]`).click();
    const details = page.locator(".inbox-details-panel");
    await expect(details).toContainText("Compare SRC-BUG-1 before deciding.");
    await details.getByRole("button", { name: "Discuss", exact: true }).click();

    const card = page.getByTestId("element-design-text");
    await expect(card.getByTestId("design-header-id")).toHaveText("MOD-1");
    await expect(card.getByTestId("element-discuss-button")).toHaveAttribute("aria-expanded", "true");
    const chat = card.getByTestId("element-chat");
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
    await expect.poll(() => chatCalls.length).toBe(2);
    await expect(chat.locator("li").first()).toHaveText(question);
    await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    await expect(chat.getByTestId("element-chat-assistant")).toContainText(question);
    expect(chatCalls).toHaveLength(2);
    expect(chatCalls[1]).toMatchObject({ agent: managerKey, element_id: "MOD-1", message: question, history: [] });
    await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    await step(page, null, "inbox-discuss-registry-change", {
      description: "The shared element Discuss chat starts with the full Inbox question and uses the current registry's product manager",
    });
    await test.info().attach("inbox-discuss-registry-change-card", {
      body: await card.getByTestId("design-header").screenshot({ animations: "disabled" }),
      contentType: "image/png",
    });
  } finally {
    fs.writeFileSync(registryPath, originalRegistry);
  }
});
