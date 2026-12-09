import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts, step } from "./helpers.js";

/** @implements REQ-192#AC-1 — exercise real fixture reads, filters and report rows. */
const PARENT = "REQ-192-E2E-P";
const CHILD = "REQ-192-E2E-C";
const SOURCE = "SRC-REQ-192-E2E";
const IDS = [PARENT, CHILD, SOURCE];

// The fixture server requires both identities before accepting a write.
const identity = () => ({ project_key: "se", project_path: readPorts().projectDir });

// The shared transport names the fixture project in headers for deletes too.
async function remove(id: string): Promise<void> {
  // A missing element is already clean: the first run has nothing to delete.
  await mcpCallTool(readPorts().mcpPort, "delete_element", { element_id: id, force: true }).catch((e: Error) => {
    if (!/Element not found/.test(e.message)) throw e;
  });
}

test.beforeAll(async () => {
  const { mcpPort } = readPorts();
  for (const id of [...IDS].reverse()) await remove(id);
  for (const [id, args] of [
    // Without a delivery plugin the Delivery column falls back to the lifecycle status.
    [PARENT, { aspect: "non_functional", element_type: "requirement", status: "confirmed", attributes: {
      acceptance: [{ id: "AC-1", kind: "code", command: "true", expected: "Exits successfully." }],
    } }],
    [CHILD, { aspect: "non_functional", element_type: "requirement", status: "confirmed", parent: PARENT }],
    [SOURCE, { aspect: "sources", element_type: "source", status: "draft" }],
  ] as const) {
    const result = JSON.parse(await mcpCallTool(mcpPort, "write_element", {
      ...identity(), intent: "create", id, title: id, derived_from: [], ...args,
    }));
    expect(result.status, `seed ${id}: ${JSON.stringify(result)}`).not.toBe("error");
  }
});

test.afterAll(async () => {
  for (const id of [...IDS].reverse()) await remove(id);
});

test("Spec and treemap explain scope; Report totals, percentages, Tested and Age agree @req192-counts-report @req192-counts @mcp-write-delete", async ({ page }) => {
  const { elements } = JSON.parse(await mcpCallTool(readPorts().mcpPort, "list_all_elements", {})) as {
    elements: Array<{ id: string; aspect: string; status: string; archived?: boolean }>;
  };
  const traceElements = elements;
  // The treemap lives in the design × image Overview (WID-081).
  await openElementViewByUrl(page, { time: "design", media: "image", view: "overview", viewTestId: "view-overview" });
  const treemap = page.getByTestId("treemap-count");
  await expect(treemap).toHaveAttribute("data-count", String(traceElements.length));
  await expect(treemap).toContainText("all sources included; archived elements included");
  const spec = page.getByTestId("spec-count");
  await expect(spec).toHaveAttribute("aria-label", new RegExp(`of ${elements.length} elements`));
  await expect(spec).toHaveAttribute("aria-label", /archive hidden/);
  await page.getByTestId("tree-archive-toggle").click();
  await expect(spec).toHaveAttribute("data-count", String(elements.length));
  await expect(spec).toHaveAttribute("aria-label", /archive included/);
  await page.getByTestId("tree-status-filter").selectOption("confirmed");
  await expect(spec).toHaveAttribute("data-count", String(elements.filter((e) => e.status === "confirmed").length));
  await expect(spec).toHaveAttribute("aria-label", /status: confirmed/);
  await step(page, null, "Spec and treemap name their different filters");

  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  const report = page.getByTestId("trace-report");
  const rows = report.getByTestId("trace-report-row");
  await expect(rows).toHaveCount(traceElements.length);
  await expect(report.getByTestId("report-count")).toHaveAttribute("data-count", String(traceElements.length));
  await expect(report.locator(`[data-group-key="${PARENT}"]`)).toContainText("2 elements · 100% released");
  const parent = report.locator(`[data-element-id="${PARENT}"]`);
  const child = report.locator(`[data-element-id="${CHILD}"]`);
  await expect(parent.locator("td").nth(2)).toHaveText("confirmed");
  await expect(parent.locator("td").nth(5)).toHaveText("1/1");
  await expect(child.locator("td").nth(5)).toHaveText("No acceptance criteria");
  await expect(parent.locator("td").nth(8)).toHaveText(/^(<1m|\d+[mhd])$/);
  await expect(parent.locator("td").nth(8)).toHaveAttribute("title", /Last element change: \d{4}-/);
  await report.getByRole("combobox", { name: "Status", exact: true }).selectOption("confirmed");
  await expect(rows).toHaveCount(traceElements.filter((e) => e.status === "confirmed").length);
  await expect(report.getByTestId("report-chip")).toContainText("status: confirmed");
  for (const group of await report.getByTestId("trace-report-group").all()) {
    await expect(group).toContainText("100% released");
  }
  await step(page, null, "Report confirmed rows with Tested and Age");
});

/** @implements REQ-192#AC-4 — an all-confirmed group is not 0% released and matches its listed rows. */
test("Report shows an all-confirmed group as 100% released @req192-percent @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  const report = page.getByTestId("trace-report");
  const group = report.locator(`[data-group-key="${PARENT}"]`);
  await expect(group).toContainText("2 elements · 100% released");
  await expect(group).not.toContainText(/(^|\D)0% released/);
  await expect(report.locator(`[data-element-id="${PARENT}"] td`).nth(2)).toHaveText("confirmed");
  await expect(report.locator(`[data-element-id="${CHILD}"] td`).nth(2)).toHaveText("confirmed");
  await step(page, null, "All-confirmed group shows 100% released");
});

/** @implements CON-138 — the tree count names every active filter in its tooltip and accessible name. */
test("Spec count names archive hidden and status confirmed together @req192-counts-report @req192-counts @mcp-write-delete", async ({ page }) => {
  await openElementViewByUrl(page, { time: "run", media: "image", viewTestId: "view-run-image" });
  const spec = page.getByTestId("spec-count");
  await page.getByTestId("tree-status-filter").selectOption("confirmed");
  await expect(spec).toHaveAttribute("aria-label", /archive hidden/);
  await expect(spec).toHaveAttribute("aria-label", /status: confirmed/);
  await expect(spec).toHaveAttribute("data-tip", /archive hidden/);
  await expect(spec).toHaveAttribute("data-tip", /status: confirmed/);
});

test("Report explains missing history and failed reads and retries @req192-counts-report @req192-counts @mcp-write-delete", async ({ page }) => {
  let fail = false;
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    const name = body?.params?.name;
    const args = body?.params?.arguments;
    const isAttributes = name === "element_attributes" && args?.element_ids?.includes(PARENT);
    if (name === "list_all_elements") {
      // Age reads file_modified (CON-119); drop it for the parent to show the missing-time text.
      const response = await route.fetch();
      const json = await response.json();
      const content = json.result.content.find((item: { type: string }) => item.type === "text");
      const data = JSON.parse(content.text);
      for (const e of data.elements) if (e.id === PARENT) delete e.file_modified;
      content.text = JSON.stringify(data);
      return route.fulfill({ response, json });
    }
    if (!(fail && isAttributes)) return route.continue();
    await route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: {
      isError: true,
      content: [{ type: "text", text: "Fixture read unavailable" }],
    } } });
  });
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  const report = page.getByTestId("trace-report");
  const parent = report.locator(`[data-element-id="${PARENT}"]`);
  await expect(parent.locator("td").nth(8)).toHaveText("No recorded change time");
  fail = true;
  await report.getByRole("button", { name: "Retry report data" }).click();
  await expect(parent.locator("td").nth(5)).toContainText("Cannot load criteria: Fixture read unavailable");
  await expect(report.getByRole("checkbox", { name: "Uncovered", exact: true })).toBeDisabled();
  await step(page, null, "Report explains unreadable values and offers retry");
  fail = false;
  await report.getByRole("button", { name: "Retry report data" }).click();
  await expect(parent.locator("td").nth(5)).toHaveText("1/1");
  await expect(parent.locator("td").nth(8)).toHaveText("No recorded change time");
});

test("Report explains partial attributes and preserves a delivery filter across failed reads @req192-counts-report @req192-counts @mcp-write-delete", async ({ page }) => {
  let mode: "partial" | "ok" | "error" = "partial";
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON();
    if (body?.params?.name !== "element_attributes" || !body.params.arguments?.element_ids?.includes(PARENT)) {
      return route.continue();
    }
    if (mode === "ok") return route.continue();
    if (mode === "error") return route.fulfill({ json: { jsonrpc: "2.0", id: body.id, result: {
      isError: true, content: [{ type: "text", text: "Fixture attributes unavailable" }],
    } } });
    const response = await route.fetch();
    const json = await response.json();
    const content = json.result.content.find((item: { type: string }) => item.type === "text");
    const data = JSON.parse(content.text);
    delete data.attributes[CHILD];
    content.text = JSON.stringify(data);
    await route.fulfill({ response, json });
  });
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  const report = page.getByTestId("trace-report");
  const child = report.locator(`[data-element-id="${CHILD}"]`);
  const group = report.locator(`[data-group-key="${PARENT}"]`);
  await expect(child.locator("td").nth(2)).toContainText("Element attributes missing. Retry report data.");
  await expect(child.locator("td").nth(5)).toContainText("Element attributes missing. Retry report data.");
  await expect(group).toContainText("Cannot load release state: Element attributes missing.");
  const delivery = report.getByRole("combobox", { name: "Delivery", exact: true });
  await expect(delivery).toBeDisabled();
  await step(page, null, "Partial attributes explain delivery, criteria and release state");

  mode = "ok";
  await report.getByRole("button", { name: "Retry report data" }).click();
  await expect(group).toContainText("100% released");
  await expect(delivery).toBeEnabled();
  await delivery.selectOption("confirmed");
  const count = report.getByTestId("report-count");
  const before = await count.getAttribute("data-count");
  expect(Number(before)).toBeGreaterThan(0);
  mode = "error";
  await report.getByRole("button", { name: "Retry report data" }).click();
  await expect(count).toContainText("Cannot apply delivery filter: Fixture attributes unavailable. Retry report data.");
  await expect(count).not.toHaveAttribute("data-count");
  await expect(report.getByTestId("trace-report-row")).toHaveCount(0);
  await expect(delivery).toBeDisabled();
  await expect(delivery).toHaveValue("confirmed");
  await expect(delivery.locator("option:checked")).toHaveText("confirmed");
  await step(page, null, "Failed filter data explains why its count cannot be computed");

  mode = "ok";
  await report.getByRole("button", { name: "Retry report data" }).click();
  await expect(count).toHaveAttribute("data-count", before!);
  await expect(delivery).toHaveValue("confirmed");
});
