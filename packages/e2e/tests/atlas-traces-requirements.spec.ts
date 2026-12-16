import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, openElementViewByUrl, readPorts, selectFromElementTree } from "./helpers.js";

/**
 * Design × Graph × Traces shows the requirements traceability of the model
 * (sources, requirements, components, code, tests with links and coverage),
 * follows the URL selection, draws readable level columns, docks no extra shell column,
 * draws duplication groups with conflict marks and creates consolidation sources.
 *
 * @implements REQ-233
 * @implements REQ-255
 * @implements REQ-256
 * @implements REQ-257
 * @implements WID-166
 * @implements WID-167
 */

function collectConsoleErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  page.on("pageerror", (err) => errors.push(String(err)));
  return errors;
}

async function openTraces(page: Page, elementId?: string) {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId, time: "design", media: "image", view: "trace" });
  const view = page.getByTestId("view-trace");
  await expect(view.getByTestId("canvas")).toHaveAttribute("data-layout-state", "ready", { timeout: 30_000 });
  const workspace = view.getByTestId("trace-workspace");
  await expect(workspace).toBeVisible({ timeout: 30_000 });
  return workspace;
}

async function shot(page: Page, name: string) {
  const path = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path });
  await test.info().attach(name, { path, contentType: "image/png" });
}

test("traces tile draws requirements traceability with coverage @atlas-traces-requirements", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const workspace = await openTraces(page, "MOD-1");

  const tile = page.getByTestId("axis-view-trace");
  await tile.click();
  await expect(tile).toHaveAttribute("aria-selected", "true");
  await expect(workspace.getByRole("heading", { name: "Traces", exact: true })).toBeVisible();
  await expect(workspace.locator(".trace-column > header h3")).toHaveText(["Source", "Requirement", "Component", "Code", "Test"]);
  await expect(workspace.getByTestId("trace-score-links")).toHaveText("4 / 5 required links");

  // MOD-1's trace links its source bug, its code artifact and its test case.
  for (const id of ["MOD-1", "SRC-BUG-1", "IMP-1", "TC-1"]) {
    await expect(workspace.getByTestId(`trace-card-${id}`)).toBeVisible({ timeout: 15_000 });
  }
  await workspace.getByTestId("trace-card-MOD-1").locator(".trace-card-main").click();
  const inspector = page.getByRole("complementary", { name: "Selection inspector" });
  await expect(inspector).toContainText("MOD-1");
  await expect(inspector).toContainText("Checkout module");

  // Run-time operation events stay on the Run axis.
  await expect(workspace).not.toContainText(/operation event/i);
  await shot(page, "atlas-traces-requirements");
  expect(consoleErrors).toEqual([]);
});

test("traces view follows the element or aspect in the URL @atlas-traces-selection", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);

  const source = await openTraces(page, "SRC-BUG-1");
  await expect(source.locator(".investigation-title")).toContainText("SRC-BUG-1");
  await expect(source.getByTestId("trace-card-SRC-BUG-1")).toBeVisible();
  await expect(page).toHaveURL(/[?&]element=SRC-BUG-1(&|$)/);
  await shot(page, "atlas-traces-selection-source");

  const modules = await openTraces(page, "modules");
  await expect(modules.locator(".investigation-title")).toContainText("modules");
  await expect(modules.getByTestId("trace-card-MOD-1")).toBeVisible();
  await expect(modules.getByTestId("trace-card-TC-2")).toHaveCount(0);
  await expect(page).toHaveURL(/[?&]element=modules(&|$)/);
  await shot(page, "atlas-traces-selection-modules");
  expect(consoleErrors).toEqual([]);
});

test("traces columns draw readable labelled cards @atlas-traces-readable", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const workspace = await openTraces(page, "MOD-1");

  const nodes = workspace.locator('[data-testid^="trace-card-"]');
  await expect(nodes.first()).toBeVisible({ timeout: 15_000 });
  const flow = await workspace.getByTestId("trace-columns").boundingBox();
  expect(flow).not.toBeNull();
  const boxes = await nodes.evaluateAll((els) => els.map((e) => {
    const r = e.getBoundingClientRect();
    const id = (e.getAttribute("data-testid") ?? "").replace("trace-card-", "");
    return { id, top: r.top, left: r.left, right: r.right, bottom: r.bottom, width: r.width, text: (e.textContent ?? "").trim() };
  }));
  expect(boxes.length).toBeGreaterThan(2);
  for (const b of boxes) {
    expect(b.text, `label of ${b.id}`).toContain(b.id);
    expect(b.width, `width of ${b.id}`).toBeGreaterThan(60);
    expect(b.left, `${b.id} clipped left`).toBeGreaterThanOrEqual(flow!.x - 1);
    expect(b.right, `${b.id} clipped right`).toBeLessThanOrEqual(flow!.x + flow!.width + 1);
    expect(b.top, `${b.id} clipped top`).toBeGreaterThanOrEqual(flow!.y - 1);
    expect(b.bottom, `${b.id} clipped bottom`).toBeLessThanOrEqual(flow!.y + flow!.height + 1);
  }
  expect(new Set(boxes.map((b) => Math.round(b.left))).size, "cards laid out in level columns").toBeGreaterThan(2);
  await shot(page, "atlas-traces-readable");
  expect(consoleErrors).toEqual([]);
});

test("traces view with its own inspector gets no extra shell column @atlas-no-extra-column", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  await openTraces(page, "MOD-1");

  await expect(page.getByRole("complementary", { name: "Selection inspector" })).toBeVisible();
  await expect(page.locator(".view-card-slot")).toHaveCount(0);
  await expect(page.getByTestId("element-view-quiet-line")).toHaveCount(0);
  await expect(page.getByText("No image view for this element")).toHaveCount(0);
  await expect(page.getByText("Element Detail", { exact: true })).toHaveCount(0);
  await shot(page, "atlas-no-extra-column");
  expect(consoleErrors).toEqual([]);
});

function writeDuplicationFindings(projectDir: string, findings: Array<Record<string, unknown>>): () => void {
  const dir = path.join(projectDir, ".spec-editor", "duplication");
  const file = path.join(dir, "findings.json");
  const hadPrevious = fs.existsSync(file);
  const previous = hadPrevious ? fs.readFileSync(file, "utf8") : "";
  fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(file, JSON.stringify(findings, null, 2), "utf8");
  return () => {
    if (hadPrevious) fs.writeFileSync(file, previous, "utf8");
    else fs.rmSync(file, { force: true });
  };
}

test("traces duplication mode draws each group as one rule joined to its places with conflict marks and follows tree selection and filter @traces-duplication-mode", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const { projectDir } = readPorts();
  const cleanupFindings = writeDuplicationFindings(projectDir, [
    {
      id: "DUP-CHECKOUT",
      finding_id: "DUP-CHECKOUT",
      group_id: "DUP-CHECKOUT",
      kind: "model_rule",
      title: "Checkout total rounding rule",
      conflict: true,
      conflict_reason: "Half-up vs floor truncation",
      elements: ["IMP-1"],
      places: [
        { file: "src/checkout.py", start_line: 10, end_line: 22 },
        { file: "src/checkout_legacy.py", start_line: 14, end_line: 26 },
      ],
    },
    {
      id: "DUP-RETRY",
      finding_id: "DUP-RETRY",
      group_id: "DUP-RETRY",
      kind: "code_block",
      title: "Retry backoff loop",
      conflict: false,
      elements: ["TC-1"],
      places: [
        { file: "src/retry_a.py", start_line: 1, end_line: 12 },
        { file: "src/retry_b.py", start_line: 5, end_line: 16 },
      ],
    },
  ]);

  try {
    const workspace = await openTraces(page, "MOD-1");
    await workspace.getByTestId("trace-mode-duplication").click();
    await expect(workspace.getByTestId("trace-mode-duplication")).toHaveAttribute("aria-pressed", "true");
    const dup = workspace.getByTestId("trace-duplication");
    await expect(dup).toBeVisible({ timeout: 15_000 });
    await expect(dup).toHaveAttribute("data-spec-id", "WID-166");

    // MOD-1 scope reaches both IMP-1 and TC-1, so both duplication groups appear.
    await expect(workspace.getByTestId("trace-duplication-group-DUP-CHECKOUT")).toBeVisible({ timeout: 15_000 });
    await expect(workspace.getByTestId("trace-duplication-group-DUP-RETRY")).toBeVisible({ timeout: 15_000 });

    // DUP-CHECKOUT is drawn as one rule joined to its model element and code places with a conflict mark.
    await expect(workspace.getByTestId("trace-duplication-rule-DUP-CHECKOUT")).toContainText("Checkout total rounding rule");
    await expect(workspace.getByTestId("trace-duplication-conflict-DUP-CHECKOUT")).toContainText("Conflict: Half-up vs floor truncation");
    await expect(workspace.getByTestId("trace-duplication-element-DUP-CHECKOUT-IMP-1")).toBeVisible();
    await expect(workspace.getByTestId("trace-duplication-place-DUP-CHECKOUT-0")).toContainText("src/checkout.py:10-22");
    await expect(workspace.getByTestId("trace-duplication-place-DUP-CHECKOUT-1")).toContainText("src/checkout_legacy.py:14-26");

    // DUP-RETRY has no conflict mark and joins its rule to its element and two code places.
    await expect(workspace.getByTestId("trace-duplication-conflict-DUP-RETRY")).toHaveCount(0);
    await expect(workspace.getByTestId("trace-duplication-element-DUP-RETRY-TC-1")).toBeVisible();
    await expect(workspace.getByTestId("trace-duplication-place-DUP-RETRY-0")).toContainText("src/retry_a.py:1-12");
    await expect(workspace.getByTestId("trace-duplication-place-DUP-RETRY-1")).toContainText("src/retry_b.py:5-16");
    await shot(page, "traces-duplication-mode-all");

    // Narrowing tree selection + filter to IMP-1 keeps DUP-CHECKOUT and hides DUP-RETRY.
    await selectFromElementTree(page, "IMP-1");
    await expect(workspace.getByTestId("trace-duplication-group-DUP-CHECKOUT")).toBeVisible({ timeout: 15_000 });
    await expect(workspace.getByTestId("trace-duplication-group-DUP-RETRY")).toHaveCount(0);
    await shot(page, "traces-duplication-mode-narrowed");

    // Switching tree selection + filter to TC-1 flips the visible group to DUP-RETRY.
    await selectFromElementTree(page, "TC-1");
    await expect(workspace.getByTestId("trace-duplication-group-DUP-RETRY")).toBeVisible({ timeout: 15_000 });
    await expect(workspace.getByTestId("trace-duplication-group-DUP-CHECKOUT")).toHaveCount(0);
    await page.locator(".tree-search input").fill("");
    expect(consoleErrors).toEqual([]);
  } finally {
    cleanupFindings();
  }
});

test("traces duplication group consolidation creates one draft source with acceptance checks for every copy before merge @traces-duplication-consolidate", async ({ page }) => {
  test.setTimeout(120_000);
  const consoleErrors = collectConsoleErrors(page);
  const { mcpPort, projectDir } = readPorts();
  const cleanupFindings = writeDuplicationFindings(projectDir, [
    {
      id: "DUP-CHECKOUT",
      finding_id: "DUP-CHECKOUT",
      group_id: "DUP-CHECKOUT",
      kind: "model_rule",
      title: "Checkout total rounding rule",
      conflict: true,
      conflict_reason: "Half-up vs floor truncation",
      elements: ["MOD-1", "IMP-1"],
      places: [
        { file: "src/checkout.py", start_line: 10, end_line: 22 },
        { file: "src/checkout_legacy.py", start_line: 14, end_line: 26 },
      ],
    },
  ]);
  let createdSourceId: string | null = null;

  try {
    const workspace = await openTraces(page, "MOD-1");
    await page.getByTestId("atlas-edit-toggle").getByRole("switch", { name: "Edit", exact: true }).check();
    await workspace.getByTestId("trace-mode-duplication").click();
    await expect(workspace.getByTestId("trace-duplication-group-DUP-CHECKOUT")).toBeVisible({ timeout: 15_000 });

    const consolidateBtn = workspace.getByTestId("trace-consolidate-DUP-CHECKOUT");
    await expect(consolidateBtn).toBeVisible();
    await shot(page, "traces-duplication-consolidate-before");

    const written = page.waitForResponse(
      (response) =>
        response.request().method() === "POST" &&
        response.url().endsWith("/mcp") &&
        response.request().postDataJSON()?.params?.name === "atlas_write_element",
    );
    await consolidateBtn.click();
    const writeBody = await (await written).json();
    const ack = JSON.parse(writeBody.result.content[0].text) as { status?: string; delta?: { created?: string[] } };
    expect(ack.status).toBe("ok");
    createdSourceId = ack.delta?.created?.[0] ?? null;
    expect(createdSourceId).toBeTruthy();

    await expect(workspace.getByTestId("trace-consolidated-source-DUP-CHECKOUT")).toContainText(createdSourceId!, { timeout: 15_000 });

    const inspector = page.getByRole("complementary", { name: "Selection inspector" });
    await expect(inspector).toContainText(createdSourceId!, { timeout: 15_000 });
    await expect(inspector.getByTestId("inspector-status")).toHaveText("draft");
    await inspector.getByRole("tab", { name: "Content" }).click();
    await expect(inspector).toContainText("Step 1: Acceptance checks for every copy", { timeout: 15_000 });
    await expect(inspector).toContainText("Step 2: Merge copies");
    await expect(page.locator('.canvas-notice[role="alert"], .trace-notice-line[role="alert"]')).toHaveCount(0);
    await shot(page, "traces-duplication-consolidate-after");

    const created = JSON.parse(await mcpCallTool(mcpPort, "read_element", { element_id: createdSourceId! })) as {
      aspect?: string;
      status?: string;
      title?: string;
      content?: string;
      attributes?: { consolidation?: Record<string, unknown> };
      relationships?: Record<string, Array<{ target: string }>>;
    };
    expect(created.aspect).toBe("sources");
    expect(created.status).toBe("draft");
    expect(created.title).toContain("DUP-CHECKOUT");
    expect(created.attributes?.consolidation?.group_id).toBe("DUP-CHECKOUT");

    const content = created.content ?? "";
    const step1Idx = content.indexOf("Step 1: Acceptance checks for every copy");
    const step2Idx = content.indexOf("Step 2: Merge copies");
    expect(step1Idx).toBeGreaterThan(-1);
    expect(step2Idx).toBeGreaterThan(step1Idx);
    expect(content).toContain("src/checkout.py:10-22");
    expect(content).toContain("src/checkout_legacy.py:14-26");
    expect(content).toContain("MOD-1");
    expect(content).toContain("IMP-1");

    const relTargets = Object.values(created.relationships ?? {}).flatMap((list) => list.map((r) => r.target));
    expect(relTargets.some((t) => t === "MOD-1" || t === "IMP-1")).toBe(true);
    expect(consoleErrors).toEqual([]);
  } finally {
    if (createdSourceId) {
      const snapshot = await fetch(`http://127.0.0.1:${mcpPort}/api/model/snapshot`, { headers: mcpHeaders() }).then((r) => r.json());
      const ack = JSON.parse(
        await mcpCallTool(mcpPort, "atlas_delete_element", {
          element_id: createdSourceId,
          expected_revision: snapshot.revision,
        }),
      );
      expect(ack.status, "consolidation source cleanup").toBe("ok");
    }
    cleanupFindings();
  }
});
