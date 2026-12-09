import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts, step } from "./helpers.js";

/**
 * A question can reference other elements while belonging to its stored source.
 * Open it through Inbox details, using real storage, registry and fake LLM.
 * @implements CON-045
 */
test("inbox question opens element chat for its source with multiline text @inbox-question-element-chat", async ({ page }) => {
  const ports = readPorts();
  const registryPath = path.join(ports.projectDir, "agents.yaml");
  const originalRegistry = fs.readFileSync(registryPath, "utf8");
  const managerKey = "fixture-product-owner";
  const question = "Should checkout follow SRC-BUG-1?\n\n  Keep the current policy until the review finishes.\n";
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

  expect(originalRegistry).toContain("product-mgr");
  fs.writeFileSync(registryPath, originalRegistry.replaceAll("product-mgr", managerKey));
  try {
    const registry = JSON.parse(await mcpCallTool(ports.mcpPort, "spec_editor_system", { command: "list_agents" })) as {
      agents: { key: string; role: string }[];
    };
    expect(registry.agents.find((agent) => agent.role === "analysis-coordinator")?.key).toBe(managerKey);
    const chatCalls: Record<string, unknown>[] = [];
    page.on("request", (request) => {
      if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
      const body = request.postDataJSON();
      if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") {
        chatCalls.push(body.params.arguments);
      }
    });

    await openView(page, "inbox");
    await page.locator(`[data-question-id="${questionId}"]`).click();
    const details = page.locator(".inbox-details-panel");
    await expect(details).toContainText("Keep the current policy until the review finishes.");
    await details.getByRole("button", { name: "Discuss", exact: true }).click();

    // Inbox uses the same Discuss entry and chat root as the element card.
    const card = page.getByTestId("element-design-text");
    await expect(card.getByTestId("design-header-id")).toHaveText("MOD-1");
    await expect(card.getByTestId("element-discuss-button")).toHaveAttribute("aria-expanded", "true");
    const chat = card.getByTestId("element-chat");
    const firstMessage = chat.locator("li").first();
    await expect(firstMessage.getByTestId("element-chat-user")).toBeVisible();
    expect(await firstMessage.getByTestId("element-chat-user").textContent()).toBe(question);
    await expect(firstMessage).toHaveCSS("white-space", "pre-wrap");
    await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    await expect(chat.getByTestId("element-chat-assistant")).toContainText(question);
    expect(chatCalls).toEqual([expect.objectContaining({
      agent: managerKey, element_id: "MOD-1", message: question, history: [],
    })]);
    await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error')).toHaveCount(0);
    await step(page, null, "inbox-question-source-discuss", {
      description: "The source element's shared Discuss chat shows the full multiline question and a product manager reply",
    });
    await test.info().attach("inbox-question-source-discuss-card", {
      body: await card.getByTestId("design-header").screenshot({ animations: "disabled" }),
      contentType: "image/png",
    });
  } finally {
    fs.writeFileSync(registryPath, originalRegistry);
  }
});
