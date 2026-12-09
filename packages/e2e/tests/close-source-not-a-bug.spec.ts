import { spawnSync } from "node:child_process";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT } from "../stand.js";
import { FIXTURE_PROJECT_KEY } from "../fixture-project.js";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, openView } from "./helpers.js";

/** @implements COM-1850 -- only the answering human can close a needs_decision source. */
test("needs_decision not_a_bug records the human and refuses agents @close-source-not-a-bug @mcp-write-delete", async ({ page, stand }) => {
  const sourceId = "SRC-9850";
  const call = async (name: string, args: Record<string, unknown>) =>
    JSON.parse(await mcpCallTool(stand.mcpPort, name, args));
  const projectPython = (code: string) => {
    const result = spawnSync(pythonBin(), ["-c", code, stand.projectDir, sourceId], {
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
    expect(result.status, result.error?.message ?? result.stderr).toBe(0);
    const line = result.stdout.split("\n").find((value) => value.startsWith("E2E_RESULT="));
    expect(line, result.stdout).toBeTruthy();
    return JSON.parse(line!.slice("E2E_RESULT=".length));
  };
  expect(await call("write_element", {
    intent: "create", id: sourceId, aspect: "sources", element_type: "source",
    title: "Needs decision human answer", content: "Human decision fixture", derived_from: [],
    attributes: { owner_approved: false },
    project_key: FIXTURE_PROJECT_KEY, project_path: stand.projectDir,
  })).toMatchObject({ status: "ok" });

  // Raise the question the source sweep raises (same text, options and context). The sweep's own
  // emitter is covered by its unit test; the public e2e suite names no plugin module (public-tree audit).
  const questionId = projectPython(`
import json, sys
from pathlib import Path
from src.tracing import bind_process_project, drain_op_events
from src.agents.questions import QuestionList
project, source_id = Path(sys.argv[1]), sys.argv[2]
bind_process_project(project)
reason, revision = "no_elements_no_targets", "e2e"
QuestionList(project).ask(
    agent="analysis-coordinator",
    question=f"[team:analysis][{source_id}] Please decide how to proceed: {reason} (revision {revision}).",
    options=["analyze", "not_a_bug"],
    source=source_id,
    context={"kind": "source_needs_decision", "source_id": source_id, "element_ids": [source_id],
             "reason": reason, "revision": revision},
    audience="owner",
)
drain_op_events()
print("E2E_RESULT=" + json.dumps(QuestionList(project).list_open_about(source_id)[0].id))
`);

  const agentResponse = await fetch(`http://127.0.0.1:${stand.mcpPort}/mcp`, {
    method: "POST",
    headers: { ...mcpHeaders(), "X-Agent-Role": "agent:coding" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: {
      name: "answer_question", arguments: { question_id: questionId, answer: "not_a_bug", actor: "human:operator" },
    } }),
  });
  expect(agentResponse.ok).toBe(true);
  const agentResult = await agentResponse.json();
  expect(JSON.parse(agentResult.result.content[0].text)).toMatchObject({ status: "error", question_status: "open" });
  expect(await call("read_element", { element_id: sourceId })).toMatchObject({ status: "draft" });
  expect(await call("get_question", { question_id: questionId })).toMatchObject({ question: { status: "open" } });

  await openView(page, "inbox");
  // A question about an unapproved (backlog) source is listed as handled (COM-1828).
  await page.getByTestId("inbox-show-handled").locator("input").check();
  await page.locator('[data-testid="inbox-team-chip"] input').check();
  const row = page.locator(`.owner-inbox-screen-row[data-question-id="${questionId}"]`);
  await expect(row).toBeVisible();
  await row.locator(".owner-inbox-screen-row-title").click();
  const panel = page.locator(".inbox-details-panel");
  await panel.getByRole("button", { name: "Not a bug", exact: true }).click();
  expect(await call("read_element", { element_id: sourceId })).toMatchObject({ status: "draft" });
  await panel.getByRole("button", { name: "Confirm not a bug", exact: true }).click();
  await expect(row).toHaveCount(0);
  expect(await call("read_element", { element_id: sourceId })).toMatchObject({ status: "deprecated", content: "Human decision fixture" });
  expect(await call("get_question", { question_id: questionId })).toMatchObject({ question: { status: "answered", answer: "not_a_bug" } });

  const transitions = projectPython(`
import json, sys
from src.journal.reader import JournalReader
events = JournalReader(sys.argv[1]).iter_events(kinds=["status/transition"], element=sys.argv[2])
print("E2E_RESULT=" + json.dumps([event.payload for event in events]))
`);
  expect(transitions).toEqual([expect.objectContaining({ new_status: "deprecated", by: "human:operator" })]);
});
