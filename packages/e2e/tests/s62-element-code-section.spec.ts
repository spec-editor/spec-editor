import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * S62 — the design × text element card has a Code section between Links and
 * Acceptance criteria: one row per `@implements` binding (path:line, symbol,
 * language, last change, drift mark) linking to `vscode://file/<abs>:<line>`,
 * a «Search markers» action, a MOD aggregate with counts, and an empty state
 * that offers verify_traceability. The rows are what the `code_bindings` tool
 * answers; the card never scans the repository.
 *
 * @implements CON-090
 */
const card = (title: string) => ({
  title,
  status: "reviewed",
  content: "Fixture element.",
  attributes: {},
  acceptance: [{ id: "AC-1", text: "Fixture criterion" }],
  relationships: { depends_on: [{ target: "COM-2" }] },
  own: {},
});

const row = (element_id: string, path: string, line: number, symbol: string, language: string, drift: string) => ({
  element_id,
  path,
  abs_path: `/work/shop/${path}`,
  line,
  symbol,
  language,
  revision: "4f2a9c1",
  drift,
});

const BINDINGS: Record<string, unknown> = {
  "COM-1": {
    element_id: "COM-1",
    bindings: [
      row("COM-1", "src/orders/service.py", 42, "place_order", "python", "marker_present"),
      row("COM-1", "web/OrderCard.tsx", 17, "OrderCard", "tsx", "code_changed_after_confirmed"),
    ],
  },
  "MOD-1": {
    element_id: "MOD-1",
    bindings: [
      row("COM-1", "src/orders/service.py", 42, "place_order", "python", "marker_present"),
      row("COM-1", "web/OrderCard.tsx", 17, "OrderCard", "tsx", "marker_present"),
      row("COM-2", "src/orders/stock.py", 8, "reserve", "python", "element_changed_after_code"),
    ],
    counts: { "MOD-1": 0, "COM-1": 2, "COM-2": 1 },
  },
  "COM-3": { element_id: "COM-3", bindings: [] },
};

async function mockCard(page: Page, calls: Array<{ name: string; args: unknown }>): Promise<void> {
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: Record<string, unknown> } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const name = body?.params?.name;
    const args = body?.params?.arguments ?? {};
    const answer =
      name === "load_card"
        ? card("Code section fixture")
        : name === "code_bindings"
          ? BINDINGS[String(args.element_id)]
          : name === "search_code" || name === "verify_traceability"
            ? { ok: true }
            : undefined;
    if (!answer) return route.continue();
    calls.push({ name: name!, args });
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        jsonrpc: "2.0",
        id: body!.id,
        result: { content: [{ type: "text", text: JSON.stringify(answer) }] },
      }),
    });
  });
}

const open = (page: Page, elementId: string) =>
  openElementViewByUrl(page, { elementId, time: "design", media: "text", viewTestId: "element-design-text" });

test("S62 element card Code section @element-code-section", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const calls: Array<{ name: string; args: unknown }> = [];
  await mockCard(page, calls);

  // An element with two @implements markers: one row per binding.
  await open(page, "COM-1");
  const code = page.getByTestId("design-code");
  await expect(code.locator("h4")).toHaveText("Code");
  const order = await page
    .locator('[data-testid="design-links"], [data-testid="design-code"], [data-testid="design-acceptance"]')
    .evaluateAll((nodes) => nodes.map((n) => n.getAttribute("data-testid")));
  // CON-093 moved Acceptance above Relationships; Code stays right after the links.
  expect(order).toEqual(["design-acceptance", "design-links", "design-code"]);

  const rows = code.getByTestId("code-row");
  await expect(rows).toHaveCount(2);
  await expect(rows.nth(0)).toContainText("src/orders/service.py:42");
  await expect(rows.nth(0)).toContainText("place_order");
  await expect(rows.nth(0)).toContainText("python");
  await expect(rows.nth(0)).toContainText("4f2a9c1");
  await expect(rows.nth(0)).toContainText("marker present");
  await expect(rows.nth(1)).toContainText("web/OrderCard.tsx:17");
  await expect(rows.nth(1)).toContainText("code changed after the element confirmed");
  await expect(rows.nth(0).locator("a")).toHaveAttribute("href", "vscode://file//work/shop/src/orders/service.py:42");
  await expect(rows.nth(1).locator("a")).toHaveAttribute("href", "vscode://file//work/shop/web/OrderCard.tsx:17");

  const search = code.getByTestId("code-search-markers");
  await expect(search).toHaveText("Search markers");
  await search.click();
  await expect.poll(() => calls.filter((c) => c.name === "search_code").length).toBe(1);
  expect(JSON.stringify(calls.find((c) => c.name === "search_code")!.args)).toContain("COM-1");

  await code.scrollIntoViewIfNeeded();
  await step(page, null, "element-code-section", { description: "Code section with two bindings" });

  // A MOD-* element aggregates its children's bindings with counts.
  await open(page, "MOD-1");
  await expect(code.getByTestId("code-row")).toHaveCount(3);
  await expect(code.getByTestId("code-counts")).toContainText("COM-1: 2");
  await expect(code.getByTestId("code-counts")).toContainText("COM-2: 1");
  await expect(code.getByTestId("code-row").nth(2)).toContainText("element changed after the code");
  await step(page, null, "element-code-section-mod", { description: "MOD aggregate with counts" });

  // An element without markers: the empty state offers verify_traceability.
  await open(page, "COM-3");
  await expect(code.getByTestId("code-empty")).toContainText("No code implements this element yet");
  await expect(code.getByTestId("code-row")).toHaveCount(0);
  const verify = code.getByTestId("code-verify-traceability");
  await expect(verify).toContainText("verify_traceability");
  await verify.click();
  await expect.poll(() => calls.filter((c) => c.name === "verify_traceability").length).toBe(1);

  // The rows came from the code_bindings tool, once per opened element.
  expect(calls.filter((c) => c.name === "code_bindings").map((c) => (c.args as { element_id: string }).element_id)).toEqual(
    expect.arrayContaining(["COM-1", "MOD-1", "COM-3"]),
  );
});
