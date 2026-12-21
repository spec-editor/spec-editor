/** @implements COM-2077, COM-2078 — real native VS Code tree, MCP writes and journal evidence. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const RELOAD_INTERVAL_MS = 6000;
// Under load the native macOS watcher delivers a change up to ~11 s late.
const WATCHER_LATENCY_MS = 15_000;

async function tool(port, project, name, args) {
  // The write handler validates identity in its arguments as well as the
  // HTTP guard. Read tools use the header and do not accept project_key.
  const identity = name === "write_element" ? { project_key: "se" } : {};
  const response = await fetch(`http://127.0.0.1:${port}/mcp`, {
    method: "POST", headers: { "Content-Type": "application/json", "X-Project-Key": "se" },
    body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: { ...identity, project_path: project, ...args } } }),
    signal: AbortSignal.timeout(15_000),
  });
  assert.ok(response.ok, `${name}: HTTP ${response.status}`);
  const message = await response.json();
  assert.ok(!message.error && !message.result?.isError, JSON.stringify(message));
  const result = JSON.parse(message.result.content[0].text);
  assert.ok(!result.error && result.status !== "error", JSON.stringify(result));
  return result;
}

async function treeCalls(port, project) {
  const journal = await tool(port, project, "journal_query", {
    kinds: ["mcp/tool_called"], limit: 2000, order: "asc",
  });
  assert.equal(journal.truncated, false, "journal evidence must be complete");
  return journal.events;
}

async function treeLoads(port, project) {
  return (await treeCalls(port, project)).filter((event) => event.payload.tool === "list_all_elements");
}

async function until(check, description, timeout = 10_000, pollMs = 100) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    if (await check()) return;
    await pause(pollMs);
  }
  throw new Error(`Timed out: ${description}`);
}

// Leave a quiet window after each touch so the production watcher's debounce
// can expire. Touching on every journal poll prevents a refresh indefinitely.
// REQ-239: alongside a concurrent full e2e run the watcher stayed silent for
// over 20 s after a write and took 30 s to go live, so every wait gets 60 s.
async function waitForTreeReload(loads, count, touch, description, {
  timeout = 60_000,
  touchIntervalMs = 3000,
  pollMs = 500,
} = {}) {
  let lastTouch = -Infinity;
  await until(async () => {
    if ((await loads()).length > count) return true;
    if (Date.now() - lastTouch >= touchIntervalMs) {
      touch();
      lastTouch = Date.now();
    }
    return false;
  }, description, timeout, pollMs);
}

async function seedIncrementalTree(port, project) {
  for (const element of [
    { id: "MOD-88001", element_type: "module", title: "Incremental parent" },
    { id: "COM-88001", element_type: "component", title: "Incremental child", parent: "MOD-88001" },
    { id: "COM-88002", element_type: "component", title: "Incremental grandchild", parent: "COM-88001" },
  ]) await tool(port, project, "write_element", { intent: "create", aspect: "modules", ...element });
}

function elementFile(dir, id) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const file = path.join(dir, entry.name);
    if (entry.isDirectory()) { const found = elementFile(file, id); if (found) return found; }
    else if (entry.name === `${id}.md`) return file;
  }
}

async function smokeIncrementalTree(window, { port, project, runDir, report }) {
  // Opening the container and expanding its native tree is a user action.
  // VS Code puts the container title on the tab or, in newer builds, on its inner action label.
  await window.locator('.activitybar [role="tab"][aria-label^="Spec Editor"], ' +
    '.activitybar [role="tab"]:has(> .action-label[aria-label^="Spec Editor"])').first().click();
  const rows = window.locator('.sidebar [role="treeitem"]');
  const aspect = rows.filter({ hasText: /modules \(/ }).first();
  await aspect.waitFor();
  const expand = async (row) => {
    if (await row.getAttribute("aria-expanded") !== "true") {
      await row.locator(".monaco-tl-twistie").click();
    }
    await until(async () => await row.getAttribute("aria-expanded") === "true", "native node expands");
  };
  const loads = () => treeLoads(port, project);
  await until(async () => (await loads()).length > 0, "initial full load recorded");
  await pause(RELOAD_INTERVAL_MS + 1500);
  const baseline = await loads();
  await expand(aspect);
  const parent = rows.filter({ hasText: "MOD-88001:" }).first();
  await parent.waitFor();
  await expand(parent);
  const child = rows.filter({ hasText: "COM-88001:" }).first();
  await expand(child);
  const grandchild = rows.filter({ hasText: "COM-88002:" }).first();
  await grandchild.waitFor();
  await pause(300);
  assert.equal((await loads()).length, baseline.length, "expansion starts no full fetch");

  for (let i = 1; i <= 6; i++) {
    await tool(port, project, "write_element", { intent: "update", id: "COM-88001", aspect: "modules",
      element_type: "component", parent: "MOD-88001", title: `Incremental revision ${i}` });
  }
  await until(async () => (await child.textContent()).includes("Incremental revision 6"), "SSE updates the expanded child", 5000);
  assert.equal(await parent.getAttribute("aria-expanded"), "true");
  assert.equal(await child.getAttribute("aria-expanded"), "true");
  assert.ok(await grandchild.isVisible());

  await pause(RELOAD_INTERVAL_MS + 1500);
  // Copies lie within the workspace, outside its own aspects folder.
  const afterWrites = await loads();
  for (const copy of ["packages/e2e/runs/copy", ".verify/copy"]) {
    const dir = path.join(project, copy, "aspects/modules");
    fs.mkdirSync(dir, { recursive: true });
    fs.writeFileSync(path.join(dir, "MOD-99999.md"), "---\nid: MOD-99999\n---\nCopy\n");
  }
  await pause(WATCHER_LATENCY_MS + 1500);
  assert.equal((await loads()).length, afterWrites.length, "run and verify copies trigger no full reload");

  // @implements COM-2077 — a model file rewritten on disk updates only that element.
  const ownFile = elementFile(path.join(project, "aspects"), "COM-88001");
  assert.ok(ownFile, "the real project element has a markdown file");
  const beforeFile = (await loads()).length;
  const beforeReads = (await treeCalls(port, project)).filter((event) => event.payload.tool === "read_element").length;
  const rewrite = () => {
    const text = fs.readFileSync(ownFile, "utf8");
    fs.writeFileSync(ownFile, /^title:.*$/m.test(text)
      ? text.replace(/^title:.*$/m, "title: Incremental from disk")
      : text + "\nIncremental from disk\n");
  };
  // The native watcher may drop a single change; repeat it until observed.
  let lastRewrite = -Infinity;
  await until(async () => {
    if ((await child.textContent()).includes("Incremental from disk")) return true;
    if (Date.now() - lastRewrite >= 3000) { rewrite(); lastRewrite = Date.now(); }
    return false;
  }, "the rewritten file updates the element in the tree", 60_000, 500);
  // Let a late watcher event or a deferred full load run and reach the journal.
  await pause(RELOAD_INTERVAL_MS + 1500);
  assert.equal((await loads()).length, beforeFile, "a file change starts no list_all_elements call");
  assert.ok((await treeCalls(port, project)).filter((event) => event.payload.tool === "read_element").length > beforeReads,
    "the disk rewrite causes an incremental read_element call");
  const final = await loads();
  for (let i = 1; i < final.length; i++) {
    // Journal timestamps record completion, so allow a small request-duration
    // difference when checking the minimum interval between starts.
    const gap = Date.parse(final[i].ts) - Date.parse(final[i - 1].ts);
    assert.ok(gap >= RELOAD_INTERVAL_MS - 250, `full reloads are too close: ${gap}ms`);
  }
  assert.equal(await aspect.getAttribute("aria-expanded"), "true");
  assert.equal(await parent.getAttribute("aria-expanded"), "true");
  assert.equal(await child.getAttribute("aria-expanded"), "true");
  assert.ok(await grandchild.isVisible());
  const screenshotPath = path.join(runDir, "tree-incremental-update.png");
  await window.screenshot({ path: screenshotPath });
  report.screenshots = { ...(report.screenshots || {}), "tree-incremental-update": path.relative(path.dirname(runDir), screenshotPath) };
  report.treeJournal = final;
  report.treeIncrementalUpdate = "passed";
  console.log("apply_tree_update @tree-incremental-update passed");
}

module.exports = { RELOAD_INTERVAL_MS, seedIncrementalTree, smokeIncrementalTree, treeLoads, waitForTreeReload };
