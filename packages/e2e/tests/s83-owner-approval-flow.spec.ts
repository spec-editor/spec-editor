import { spawnSync } from "node:child_process";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, openView, readPorts } from "./helpers.js";

test("new source form sends create intent and persists the element @owner-approval-create @mcp-write-delete", async ({ page }, testInfo) => {
  await openView(page, "diagram");
  await page.getByRole("button", { name: "＋ New element", exact: true }).click();
  const dialog = page.getByRole("dialog", { name: "New element", exact: true });
  const create = dialog.getByTestId("edit-form-submit");
  await expect(create).toBeEnabled();
  await dialog.getByTestId("edit-form-id").fill("SRC-902");
  await dialog.getByTestId("edit-form-title").fill("Source created through the owner approval UI regression");
  await create.click();
  await expect(dialog).toHaveCount(0);
  const result = JSON.parse(await mcpCallTool(readPorts().mcpPort, "read_element", { element_id: "SRC-902" }));
  expect(result).toMatchObject({ id: "SRC-902", aspect: "sources" });
  await page.screenshot({ path: testInfo.outputPath("source-created.png"), fullPage: true });
});

/** Real MCP round trip for the source edit -> approval -> Inbox Analyze flow.
 * @implements CON-021
 * @implements COM-177
 */
test("source approval survives Save and Analyze answers the Inbox question @owner-approval-flow @mcp-write-delete", async ({ page, stand }, testInfo) => {
  const call = async (name: string, args: Record<string, unknown>) =>
    JSON.parse(await mcpCallTool(readPorts().mcpPort, name, args));
  const sourceId = "SRC-901";
  const seeded = await call("write_element", {
    intent: "create", aspect: "sources", element_type: "source", id: sourceId,
    title: "Owner approval UI regression source", content: "Approval must persist before analysis.",
    derived_from: [], attributes: { owner_approved: false, signature: "preserve-approval-signature" },
  });
  expect(seeded, JSON.stringify(seeded)).toMatchObject({ status: "ok", element_id: sourceId });
  // The Inbox lists owner-addressed questions only (SRC-779) and MCP request_clarification stores a team
  // question, so the coordinator's owner question is raised in the stand's project directly.
  const asked = spawnSync(pythonBin(), ["-c", `
import sys
from pathlib import Path
from src.tracing import bind_process_project, drain_op_events
from src.agents.questions import QuestionList
project, source_id = Path(sys.argv[1]), sys.argv[2]
bind_process_project(project)
q = QuestionList(project).ask(
    agent="analysis-coordinator",
    question=f"[team:analysis][{source_id}] Has the owner approved intake?",
    options=["analyze", "not_a_bug", "duplicate"],
    audience="owner",
)
drain_op_events()
print("E2E_RESULT=" + q.id)
`, stand.projectDir, sourceId], {
    cwd: REPO_ROOT,
    encoding: "utf8",
    timeout: 15_000,
    env: {
      ...process.env,
      SPEC_EDITOR_PROJECT: stand.projectDir,
      SPEC_EDITOR_HOME: path.join(stand.runDir, "home"),
      SPEC_EDITOR_PLUGINS_PATH: path.join(REPO_ROOT, "plugins"),
      PYTHONDONTWRITEBYTECODE: "1",
    },
  });
  expect(asked.status, asked.error?.message ?? asked.stderr).toBe(0);
  const questionId = asked.stdout.split("\n").find((line) => line.startsWith("E2E_RESULT="))?.slice("E2E_RESULT=".length) ?? "";
  expect(questionId, asked.stdout).toBeTruthy();

  let releaseMethod!: () => void;
  const methodHeld = new Promise<void>((resolve) => { releaseMethod = resolve; });
  await page.route("**/mcp", async (route) => {
    if (route.request().postDataJSON()?.params?.name === "get_methodology") await methodHeld;
    await route.continue();
  });
  await openElementViewByUrl(page, {
    elementId: sourceId, time: "design", media: "text", viewTestId: "element-design-text",
  });
  await page.locator("button").filter({ hasText: /^⋯$/ }).click();
  await page.getByTestId("edit-detail-edit-btn").click();
  const save = page.getByTestId("edit-form-submit");
  await expect(save).toBeDisabled();
  releaseMethod();
  const approvalLabel = /The owner ordered this work|^owner_approved$/;
  const approval = page.getByRole("checkbox", { name: approvalLabel });
  await expect(approval).not.toBeChecked();
  await approval.scrollIntoViewIfNeeded();
  await page.screenshot({ path: testInfo.outputPath("01-unapproved.png"), fullPage: true });
  // Click the visible caption, exercising the input's accessible label.
  await page.getByText(approvalLabel).click();
  await expect(approval).toBeChecked();
  await save.click();
  await expect(page.getByTestId("edit-form")).toHaveCount(0);
  expect(await call("read_element", { element_id: sourceId })).toMatchObject({
    attributes: { owner_approved: true, signature: "preserve-approval-signature" },
  });
  await page.screenshot({ path: testInfo.outputPath("02-approved.png"), fullPage: true });
  await openView(page, "inbox");
  // The question is a team question (WID-046): the chip is off by default.
  await page.locator('[data-testid="inbox-team-chip"] input').check();
  const row = page.locator(".owner-inbox-screen-row").filter({
    has: page.locator(".owner-inbox-screen-row-id", { hasText: questionId }),
  });
  await expect(row).toBeInViewport();
  await row.locator(".owner-inbox-screen-row-title").click();
  await page.locator(".inbox-details-panel").getByRole("button", { name: "Analyze", exact: true }).click();
  await expect(row).toHaveCount(0);
  await expect(page.locator(".inbox-details-panel-status")).toHaveText("answered");
  expect(await call("get_question", { question_id: questionId })).toMatchObject({
    question: { answer: "analyze", status: "answered" },
  });
  await page.screenshot({ path: testInfo.outputPath("03-analysis-requested.png"), fullPage: true });
});

test("Inbox keeps questions above optional system panels @owner-approval-diagnostics @mcp-write-delete", async ({ page }, testInfo) => {
  await openView(page, "inbox");
  await expect(page.getByRole("heading", { name: "Account pool", exact: true })).toHaveCount(0);
  const disclosure = page.getByText("System status and usage", { exact: true });
  await expect(disclosure).toBeInViewport();
  await disclosure.click();
  await expect(page.getByRole("heading", { name: "Account pool", exact: true })).toBeVisible();
  await disclosure.click();
  await expect(page.getByRole("heading", { name: "Account pool", exact: true })).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath("questions-first.png"), fullPage: true });
});
