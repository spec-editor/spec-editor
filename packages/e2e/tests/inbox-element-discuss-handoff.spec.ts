import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, openView, readPorts, step } from "./helpers.js";

/**
 * An Inbox question starts the card's shared Discuss chat with the project's
 * product manager, independently of an earlier analyst conversation.
 * Storage, registry resolution and the fake LLM use the real fixture server.
 * @implements CON-043
 * @implements CON-044
 * @implements CON-045
 */
test("inbox question opens element chat after an analyst discussion @inbox-question-element-chat", async ({ page }) => {
  const ports = readPorts();
  const registryPath = path.join(ports.projectDir, "agents.yaml");
  const originalRegistry = fs.readFileSync(registryPath, "utf8");
  const managerKey = "fixture-checkout-product-lead";
  const question = "Should checkout keep its retry policy?\n\n  Compare SRC-BUG-1 before changing it.\n";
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
    page.on("request", request => {
      if (request.method() !== "POST" || !request.url().endsWith("/mcp")) return;
      const body = request.postDataJSON();
      if (body?.params?.name === "spec_editor_system" && body.params.arguments.command === "chat") {
        chatCalls.push(body.params.arguments);
      }
    });

    await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "text", viewTestId: "element-design-text" });
    await page.getByTestId("element-discuss-button").click();
    // The shared stand may already keep a MOD-1 thread from an earlier test.
    await page.getByRole("button", { name: "New thread" }).click();
    await expect(page.getByTestId("element-chat-user")).toHaveCount(0);
    await page.getByTestId("element-chat-input").fill("Explain the checkout element.");
    await page.getByTestId("element-chat-send").click();
    await expect(page.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");

    await openView(page, "inbox");
    await page.locator(`[data-question-id="${questionId}"]`).getByRole("button", { name: "Discuss", exact: true }).click();
    const card = page.getByTestId("element-design-text");
    await expect(card.getByTestId("design-header-id")).toHaveText("MOD-1");
    await expect(card.getByTestId("element-discuss-button")).toHaveAttribute("aria-expanded", "true");
    const chat = card.getByTestId("element-chat");
    await expect(chat).toBeVisible();
    await expect(chat.getByTestId("element-chat-user")).toHaveCount(1);
    expect(await chat.locator("li").first().textContent()).toBe(question);
    await expect(chat.getByTestId("element-chat-assistant")).toContainText("echo: Element MOD-1:");
    await expect(chat.getByTestId("element-chat-assistant")).toContainText(question);
    expect(chatCalls).toEqual([
      expect.objectContaining({ agent: "analytic-1", element_id: "MOD-1", history: [] }),
      expect.objectContaining({ agent: managerKey, element_id: "MOD-1", message: question, history: [] }),
    ]);
    const errors = page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error');
    await expect(errors).toHaveCount(0);
    await step(page, null, "inbox-element-discuss-handoff", {
      description: "The element's shared Discuss chat starts with the complete Inbox question and a reply from the registry's product manager",
    });
    await test.info().attach("inbox-element-discuss-handoff-card", {
      body: await card.getByTestId("design-header").screenshot({ animations: "disabled" }),
      contentType: "image/png",
    });

    const reply = await chat.getByTestId("element-chat-assistant").textContent();
    await chat.getByTestId("element-chat-input").fill("Why?");
    await chat.getByTestId("element-chat-send").click();
    await expect(chat.getByTestId("element-chat-assistant")).toHaveCount(2);
    expect(chatCalls[2]).toMatchObject({
      agent: managerKey, element_id: "MOD-1", message: "Why?", history: [
        { role: "user", content: question },
        { role: "assistant", content: reply },
      ],
    });
    await expect(errors).toHaveCount(0);
  } finally {
    fs.writeFileSync(registryPath, originalRegistry);
  }
});
