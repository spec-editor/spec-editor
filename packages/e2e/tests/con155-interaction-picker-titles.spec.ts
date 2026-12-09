import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl } from "./helpers.js";

/**
 * CON-155 — the Interaction scenario field reads «title id», never a bare id;
 * the Run × Image Interaction run picker lists each run by its element title
 * and its formatWhen start time, never by the internal run id alone. The model
 * and the operation events are stubbed so the runs are deterministic.
 *
 * @implements CON-155
 * @implements WID-097
 * @implements WID-099
 */
const WHEN = /^\d{2}\.\d{2} \d{2}:\d{2}$/;

const el = (id: string, title: string, element_type: string, aspect: string, extra: Record<string, unknown> = {}) => ({
  id,
  title,
  aspect,
  element_type,
  children: [],
  ...extra,
});
const link = (...targets: string[]) => ({ interacts_with: targets.map((target) => ({ target })) });

const ELEMENTS = [
  el("DSC-029", "Checkout a cart", "scenario", "user_scenarios", { children: ["STP-A", "STP-B"] }),
  el("STP-A", "Open the cart", "step", "user_scenarios", { relationships: { ...link("UI-A", "UI-B"), next_step: [{ target: "STP-B" }] } }),
  el("STP-B", "Pay", "step", "user_scenarios", { relationships: link("UI-A", "UI-B") }),
  el("UI-A", "Cart panel", "component", "design"),
  el("UI-B", "Payment form", "component", "design"),
];

async function stubModel(page: Page): Promise<void> {
  const now = Date.now();
  const events = [
    { element_id: "UI-A", ts: new Date(now - 5 * 3600e3).toISOString(), run_id: "RUN-old" },
    { element_id: "UI-B", ts: new Date(now - 1 * 3600e3).toISOString(), run_id: "RUN-new" },
  ];
  await page.route("**/mcp", async (route) => {
    const body = route.request().postDataJSON() as { id?: number; method?: string; params?: { name?: string } };
    const tool = body?.method === "tools/call" ? body.params?.name : undefined;
    let payload: unknown;
    if (tool === "list_all_elements") payload = { elements: ELEMENTS };
    else if (tool === "query_runtime") payload = { events, next_cursor: null };
    else return route.continue();
    await route.fulfill({
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body.id, result: { content: [{ type: "text", text: JSON.stringify(payload) }] } }),
    });
  });
}

test("Interaction scenario shows title and id; run picker shows title and time @interaction-picker-titles", async ({ page }) => {
  await stubModel(page);

  // Design × Dynamic Interaction: the scenario reads «title id».
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "design", media: "dynamic", window: "7d" });
  const scenario = page.locator('[data-testid="interaction-scenario"]');
  await expect(scenario).toHaveValue("Checkout a cart DSC-029", { timeout: 15_000 });

  // Run × Image Interaction: every run option is «title (element) · DD.MM HH:MM», never a bare run id.
  await openElementViewByUrl(page, { elementId: "DSC-029", time: "run", media: "image", view: "run-interaction", window: "24h" });
  const picker = page.locator('[data-testid="run-interaction-run"]');
  await expect(picker).toBeVisible({ timeout: 15_000 });
  const runs = picker.locator('option:not([value="__all"])');
  await expect(runs).toHaveCount(2);
  const labels = await runs.allTextContents();
  expect(labels.map((l) => l.split(" · ")[0].trim()).sort()).toEqual(["Cart panel (UI-A)", "Payment form (UI-B)"]);
  for (const l of labels) {
    expect(l).not.toMatch(/RUN-/);
    expect(l.split(" · ").pop()!.trim()).toMatch(WHEN);
  }
  expect(await runs.evaluateAll((os) => os.map((o) => o.getAttribute("title") ?? ""))).toEqual(
    expect.arrayContaining([expect.stringMatching(/^\d{4}-\d{2}-\d{2}T/)]),
  );
});
