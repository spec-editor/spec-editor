// @implements WID-170
// @implements WID-170.render_inbox_streams
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { expect } from "@playwright/test";
import { pythonBin, REPO_ROOT, standPluginsPath } from "../stand.js";
import { test } from "./console-guard.js";
import { mcpCallTool, openView, readPorts } from "./helpers.js";

const SEEDED_IDS = [
  "MOD-810",
  "COM-810",
  "SRC-810",
  "SRC-811",
  "SRC-812",
  "SRC-813",
  "SRC-814",
  "SRC-815",
] as const;

test(
  "Inbox renders Decisions and Incoming streams, counters, metadata, model-relation hint and triage updates @inbox-incoming-stream @mcp-write-delete",
  async ({ page, stand }, testInfo) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });
    page.on("pageerror", (err) => consoleErrors.push(`uncaught: ${err.message}`));
    await page.route("**/api/funnel/ui-view", (route) => route.fulfill({ status: 204 }));

    const { mcpPort } = readPorts();
    const call = async (name: string, args: Record<string, unknown>) =>
      JSON.parse(await mcpCallTool(mcpPort, name, args));

    const localYamlPath = path.join(stand.projectDir, "local.yaml");
    const questionsPath = path.join(stand.projectDir, "questions.jsonl");
    const origLocalYaml = fs.existsSync(localYamlPath) ? fs.readFileSync(localYamlPath, "utf8") : null;
    const origQuestions = fs.existsSync(questionsPath) ? fs.readFileSync(questionsPath, "utf8") : null;
    const outboxDir = path.join(stand.runDir, "inbox-incoming-email-outbox");
    fs.rmSync(outboxDir, { recursive: true, force: true });
    fs.mkdirSync(outboxDir, { recursive: true });

    try {
      const channelBlock = [
        "",
        "channels:",
        "  - type: email",
        "    name: project-inbox",
        "    kind: chat",
        "    enabled: true",
        "    config:",
        "      project_address: inbox@project.example.com",
        `      outbox_dir: ${JSON.stringify(outboxDir)}`,
        "",
      ].join("\n");
      fs.writeFileSync(localYamlPath, `${(origLocalYaml ?? "").trimEnd()}\n${channelBlock}`, "utf8");

      const createElement = async (args: Record<string, unknown>) => {
        const res = await call("write_element", { intent: "create", derived_from: [], ...args });
        expect(res, JSON.stringify(res)).toMatchObject({ status: "ok", element_id: args.id });
      };

      await createElement({
        id: "MOD-810",
        aspect: "modules",
        element_type: "module",
        status: "reviewed",
        title: "Invoice export module",
      });
      await createElement({
        id: "COM-810",
        aspect: "modules",
        element_type: "component",
        parent: "MOD-810",
        status: "reviewed",
        title: "Render ledger tax footer",
      });
      await createElement({
        id: "SRC-810",
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: "Multi-currency VAT rounding mismatch",
        attributes: { kind: "bug", owner_paused: true },
        relationships: { violates: [{ target: "MOD-810", role: "violates" }] },
      });
      await createElement({
        id: "SRC-811",
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: "Exported ledger sheet shows blank tax footer",
        attributes: { kind: "bug", owner_paused: true },
        relationships: { violates: [{ target: "MOD-810", role: "violates" }] },
      });
      await createElement({
        id: "SRC-812",
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: "PDF receipt link fails on mobile Safari",
        attributes: { kind: "bug", owner_paused: true },
        relationships: { violates: [{ target: "MOD-810", role: "violates" }] },
      });
      await createElement({
        id: "SRC-813",
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: "Transient staging healthcheck 502 spike",
        attributes: { kind: "bug", owner_paused: true },
      });
      await createElement({
        id: "SRC-814",
        aspect: "sources",
        element_type: "source",
        status: "reviewed",
        title: "Tax footer specification update",
        attributes: { kind: "bug" },
      });
      await createElement({
        id: "SRC-815",
        aspect: "sources",
        element_type: "source",
        status: "draft",
        title: "Checkout button remark from desktop screen",
        attributes: { kind: "bug", owner_paused: true },
        relationships: { violates: [{ target: "MOD-810", role: "violates" }] },
      });

      const seeded = spawnSync(
        pythonBin(),
        [
          "-c",
          `
import sys
from pathlib import Path
from src.agents.questions import QuestionList
from src.storage.filesystem import shared_storage
from src.tracing import bind_process_project, drain_op_events

project = Path(sys.argv[1])
bind_process_project(project)
storage = shared_storage(project)

incoming_by_id = {
    "SRC-815": {
        "channel": "screen",
        "sender": "owner",
        "time": "2026-12-16T09:16:00Z",
        "attachments": [{"name": "screen-remark.png", "url": "/files/screen-remark.png", "content_type": "image/png"}],
    },
    "SRC-811": {
        "channel": "email",
        "sender": "finance@client.example",
        "time": "2026-12-16T09:15:00Z",
        "attachments": [{"name": "ledger-sample.pdf", "url": "/files/ledger-sample.pdf", "content_type": "application/pdf"}],
    },
    "SRC-812": {
        "channel": "slack",
        "sender": "@alice",
        "time": "2026-12-16T09:14:00Z",
        "attachments": ["safari-console.log"],
    },
    "SRC-813": {
        "channel": "log_detector",
        "sender": "signature-detector",
        "time": "2026-12-16T09:13:00Z",
    },
    "SRC-814": {
        "channel": "document",
        "sender": "architect",
        "time": "2026-12-16T09:12:00Z",
    },
    "SRC-810": {
        "channel": "jira",
        "sender": "billing-pm",
        "time": "2026-12-16T09:11:00Z",
        "incoming_state": "in_analysis",
    },
}

triage_by_id = {
    "SRC-814": {
        "changed_elements": ["COM-810"],
    },
}

for sid, incoming in incoming_by_id.items():
    el = storage.read_element(sid)
    attrs = dict(el.attributes or {})
    attrs["incoming_signal"] = incoming
    if sid in triage_by_id:
        attrs["incoming_triage"] = triage_by_id[sid]
    el.attributes = attrs
    storage.write_element(el, intent="update", actor="e2e-seed")

q = QuestionList(project).ask(
    agent="analyst",
    question="Approve invoice tax footer rollout for [MOD-810]?",
    options=["approve", "revise"],
    audience="owner",
)
drain_op_events()
print("E2E_QUESTION_ID=" + q.id)
`,
          stand.projectDir,
        ],
        {
          cwd: REPO_ROOT,
          encoding: "utf8",
          timeout: 15_000,
          env: {
            ...process.env,
            SPEC_EDITOR_PROJECT: stand.projectDir,
            SPEC_EDITOR_HOME: path.join(stand.runDir, "home"),
            SPEC_EDITOR_PLUGINS_PATH: standPluginsPath(stand.runDir),
            PYTHONDONTWRITEBYTECODE: "1",
          },
        },
      );
      expect(seeded.status, seeded.error?.message ?? seeded.stderr).toBe(0);
      const questionId =
        seeded.stdout
          .split("\n")
          .find((line) => line.startsWith("E2E_QUESTION_ID="))
          ?.slice("E2E_QUESTION_ID=".length)
          .trim() ?? "";
      expect(questionId, seeded.stdout).toBeTruthy();

      const feedBefore = (await call("inbox", {
        answered_since: new Date(Date.now() - 86_400_000).toISOString(),
        include_handled: true,
      })) as {
        open_count_owner: number;
        incoming_count: number;
      };
      expect(feedBefore.open_count_owner).toBeGreaterThanOrEqual(1);
      expect(feedBefore.incoming_count).toBeGreaterThanOrEqual(4);

      await openView(page, "inbox");
      const view = page.locator('[data-testid="view-inbox"]');
      const streamsBar = view.locator('[data-spec-id="WID-170"][data-testid="inbox-streams"]');
      await expect(streamsBar).toBeVisible();

      const decisionsTab = streamsBar.getByTestId("inbox-stream-tab-decisions");
      const incomingTab = streamsBar.getByTestId("inbox-stream-tab-incoming");
      const decisionsCountBadge = streamsBar.getByTestId("inbox-stream-count-decisions");
      const incomingCountBadge = streamsBar.getByTestId("inbox-stream-count-incoming");

      await expect(decisionsTab).toHaveAttribute("aria-selected", "true");
      await expect(incomingTab).toHaveAttribute("aria-selected", "false");
      await expect(incomingCountBadge).toHaveText(String(feedBefore.incoming_count));

      const initialDecisionsCount = Number((await decisionsCountBadge.textContent()) ?? "0");
      expect(initialDecisionsCount).toBeGreaterThanOrEqual(feedBefore.open_count_owner);
      await expect(view.locator(`.owner-inbox-screen-row[data-question-id="${questionId}"]`)).toContainText(
        "Approve invoice tax footer rollout",
      );

      // Switch to the Incoming stream and verify metadata, states and «Looks like SRC-…» hint.
      await incomingTab.click();
      await expect(incomingTab).toHaveAttribute("aria-selected", "true");
      await expect(decisionsTab).toHaveAttribute("aria-selected", "false");

      const rowById = (id: string) =>
        view.locator(`[data-testid="inbox-incoming-row"][data-signal-id="${id}"]`);

      const row811 = rowById("SRC-811");
      await expect(row811).toBeVisible();
      await expect(row811.getByTestId("incoming-signal-channel")).toHaveText("email");
      await expect(row811.getByTestId("incoming-signal-sender")).toHaveText("finance@client.example");
      await expect(row811.getByTestId("incoming-signal-text")).toContainText(
        "Exported ledger sheet shows blank tax footer",
      );
      await expect(row811.getByTestId("incoming-signal-attachments")).toContainText("ledger-sample.pdf");
      await expect(row811.getByTestId("incoming-signal-state")).toHaveText("New");
      await expect(row811.getByTestId("incoming-signal-looks-like")).toHaveText("Looks like SRC-810");
      await expect(row811.getByTestId("incoming-signal-time")).not.toHaveText("—");

      const row814 = rowById("SRC-814");
      await expect(row814.getByTestId("incoming-signal-state")).toHaveText("Turned into changes");
      await expect(row814.getByTestId("incoming-signal-changed-elements")).toContainText("COM-810");

      const row810 = rowById("SRC-810");
      await expect(row810.getByTestId("incoming-signal-state")).toHaveText("In analysis");

      // Triage action 1: Decline SRC-813 inline with a reason.
      const row813 = rowById("SRC-813");
      await row813.getByRole("button", { name: "Decline", exact: true }).click();
      await row813.getByTestId("incoming-triage-decline-input").fill("Transient staging probe noise");
      await row813.getByTestId("incoming-triage-submit").click();
      await expect(row813.getByTestId("incoming-signal-state")).toHaveText("Declined");
      await expect(row813.getByTestId("incoming-signal-decline-reason")).toHaveText(
        "Declined: Transient staging probe noise",
      );
      await expect(incomingCountBadge).toHaveText(String(feedBefore.incoming_count - 1));

      // Triage action 2: Merge SRC-812 inline (prefilled from the model-relation «Looks like SRC-810» hint).
      const row812 = rowById("SRC-812");
      await row812.getByRole("button", { name: "Merge", exact: true }).click();
      await expect(row812.getByTestId("incoming-triage-merge-input")).toHaveValue("SRC-810");
      await row812.getByTestId("incoming-triage-submit").click();
      await expect(row812.getByTestId("incoming-signal-state")).toHaveText("Merged");
      await expect(row812.getByTestId("incoming-signal-merged-into")).toHaveText("Merged into SRC-810");
      await expect(incomingCountBadge).toHaveText(String(feedBefore.incoming_count - 2));

      // Triage action 3: Open SRC-811 in the detail panel, accept as source, and ask sender via email.
      await row811.getByTestId("incoming-signal-text").click();
      const panel = page.getByTestId("incoming-details-panel");
      await expect(panel).toBeVisible();
      await expect(panel.getByTestId("incoming-detail-channel")).toHaveText("email");
      await expect(panel.getByTestId("incoming-detail-sender")).toHaveText("finance@client.example");
      await expect(panel.getByTestId("incoming-detail-state")).toHaveText("New");
      await expect(panel.getByTestId("incoming-detail-looks-like")).toContainText("Looks like SRC-810");
      await expect(panel.getByTestId("incoming-detail-attachments")).toContainText("ledger-sample.pdf");

      await panel.getByRole("button", { name: "Accept as source", exact: true }).click();
      await expect(row811.getByTestId("incoming-signal-state")).toHaveText("In analysis");
      await expect(panel.getByTestId("incoming-detail-state")).toHaveText("In analysis");
      await expect(incomingCountBadge).toHaveText(String(feedBefore.incoming_count - 3));
      await expect(decisionsCountBadge).toHaveText(String(initialDecisionsCount));

      await panel.getByRole("button", { name: "Ask sender", exact: true }).click();
      await panel.getByTestId("incoming-triage-ask-input").fill("Could you share the affected invoice ID?");
      await panel.getByTestId("incoming-triage-submit").click();
      await expect(panel.getByTestId("incoming-signal-notice")).toContainText("via email");
      expect(fs.readdirSync(outboxDir).filter((f) => f.endsWith(".eml")).length).toBe(1);

      // Keep SRC-815 visible in New state alongside the triaged rows and open detail panel.
      await expect(rowById("SRC-815").getByTestId("incoming-signal-state")).toHaveText("New");
      await expect(rowById("SRC-815").getByTestId("incoming-signal-looks-like")).toHaveText("Looks like SRC-810");

      await expect(page.getByTestId("inbox-load-error")).toHaveCount(0);
      await expect(page.locator(".owner-inbox-screen-row-error")).toHaveCount(0);
      await expect(
        page.locator('[role="alert"], [data-testid*="toast" i]').filter({ hasText: /error|failed/i }),
      ).toHaveCount(0);
      expect(consoleErrors, "console errors during Inbox Decisions and Incoming flow").toEqual([]);

      await view.getByTestId("duty-summary-since").fill("2026-12-15T09:00");
      const untilInput = view.getByTestId("duty-summary-until");
      await untilInput.fill("2026-12-16T09:00");
      await untilInput.blur();
      await page.evaluate(async () => {
        await document.fonts.ready;
        await new Promise<void>((r) => requestAnimationFrame(() => requestAnimationFrame(() => r())));
      });
      await page.mouse.move(0, 0);

      const shot = path.join(REPO_ROOT, "packages", "e2e", "test-results", "inbox-incoming-stream.png");
      fs.mkdirSync(path.dirname(shot), { recursive: true });
      await page.screenshot({ path: shot, animations: "disabled" });
      await testInfo.attach("inbox-incoming-stream", { path: shot, contentType: "image/png" });
      await expect(page).toHaveScreenshot("inbox-incoming-stream.png", {
        animations: "disabled",
        maxDiffPixelRatio: 0.05,
        mask: [
          page.locator('[data-testid="pipeline-indicator"]'),
          page.locator(".toolbar-update-reason, .toolbar-btn-action"),
          page.locator('input[type="datetime-local"]'),
          page.getByTestId("incoming-signal-time"),
          page.getByTestId("incoming-detail-time"),
          page.getByRole("button", { name: /^Breakpoint/ }),
        ],
      });
    } finally {
      if (origLocalYaml === null) {
        fs.rmSync(localYamlPath, { force: true });
      } else {
        fs.writeFileSync(localYamlPath, origLocalYaml, "utf8");
      }
      if (origQuestions === null) {
        fs.rmSync(questionsPath, { force: true });
      } else {
        fs.writeFileSync(questionsPath, origQuestions, "utf8");
      }
      for (const id of [...SEEDED_IDS].reverse()) {
        await mcpCallTool(mcpPort, "delete_element", { element_id: id, force: true }).catch(() => {});
      }
    }
  },
);
