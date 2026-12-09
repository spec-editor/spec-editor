import { expect, type Locator, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { openView } from "./helpers.js";

/**
 * Waiting filters — «What's waiting for me» filters: type + source (WID-046 AC-9).
 *
 * The stand gets rows from a plugin-shaped source (the shell's public
 * `registerOwnerInboxSource`): six rows (question/run, question/agent, gate/delivery,
 * blocked/delivery, failed/run, answered-closed/run). Blocked and failed rows go to the
 * Ops feed (WID-044), so the default shows 3; selecting
 * type «question» and source «run» leaves exactly one row; the counter says so, the choice
 * survives a reload (it lives in the page address), and a screenshot is saved.
 *
 * @implements WID-046
 * @implements REQ-435
 */

/** Empties the server's question feed and the cycle plugin's gate and delivery
 * feeds (gates the stand's delivery engine opens mid-test), so only the injected rows count.
 * `teamCount` is the server's open_count_team, the N of the team chip (CON-086). */
async function emptyQuestionFeed(page: Page, teamCount = 0): Promise<void> {
  await page.addInitScript(() => localStorage.setItem("theme", "light"));
  const empty: Record<string, unknown> = {
    '"inbox"': { questions: [], open_count: teamCount, open_count_owner: 0, open_count_team: teamCount },
    '"gate_status"': { pending: [] },
    '"delivery_state"': { state: {} },
  };
  await page.route("**/mcp", async (route) => {
    const post = route.request().postData() ?? "";
    const key = Object.keys(empty).find((name) => post.includes(name));
    if (!key) return route.continue();
    const response = await route.fetch();
    const body = await response.json();
    body.result.content[0].text = JSON.stringify(empty[key]);
    await route.fulfill({ response, json: body });
  });
}

/** WID-046: the filter bar of the screenshot references — the reference width,
 * starting on a whole pixel. CON-071's sidebar sets the bar's width and a
 * sub-pixel left edge, which moves every glyph's raster and an element's clip. */
async function pinFilterBar(bar: Locator): Promise<void> {
  await bar.evaluate((element) => {
    element.style.width = "1059px";
    const box = element.getBoundingClientRect();
    element.style.position = "relative";
    element.style.left = `${Math.round(box.left) - box.left}px`;
    element.style.top = `${Math.round(box.top) - box.top}px`;
  });
}

const seed = (rowsSrc: string) => `
    const at = (minute) => "2026-01-01T10:" + String(minute).padStart(2, "0") + ":00.000Z";
    const row = (id, kind, sourceKind, minute, extra = {}) => ({
      id, kind, title: id, text: id,
      status: kind === "gate" ? "pending" : "open",
      ...(kind === "question" ? { audience: "owner" } : {}),
      timestamp: at(minute), sourceLabel: sourceKind, sourceKind, ...extra,
    });
    const items = ${rowsSrc};
    let shell;
    Object.defineProperty(window, "__specEditor", {
      configurable: true,
      get: () => shell,
      set: (value) => { shell = value; value.api.registerOwnerInboxSource(async () => items); },
    });`;

const SIX_ROWS = `[
      row("Q-E2E-WF-RUN", "question", "run", 6),
      row("Q-E2E-WF-AGENT", "question", "agent", 5),
      row("GATE-E2E-WF-DELIVERY", "gate", "delivery-element", 4, { audience: "owner" }),
      row("BLK-E2E-WF-DELIVERY", "blocked", "delivery-element", 3),
      row("FAIL-E2E-WF-RUN", "failed", "run", 2),
      row("DONE-E2E-WF-RUN", "failed", "run", 1, { obsolete: true }),
    ]`;

const TEAM_ROWS = `[
      row("Q-E2E-OWNER-1", "question", "run", 5),
      row("Q-E2E-OWNER-2", "question", "run", 4),
      ...[3, 2, 1].map((m) => row("Q-E2E-TEAM-" + m, "question", "run", m, { audience: "team" })),
    ]`;

/**
 * @implements WID-046
 */
test("S68 Waiting filters by type and source persist across reload @waiting-filters", async ({ page }, testInfo) => {
  await emptyQuestionFeed(page);
  await page.addInitScript(seed(SIX_ROWS));

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const bar = view.locator('.inbox-filter-bar');
  const count = view.locator('.inbox-filter-bar-count');
  const rows = view.locator(".owner-inbox-screen-row");

  await expect(bar).toBeVisible();
  await expect(count).toHaveText(/^3 of /);
  await expect(rows.filter({ hasText: "DONE-E2E-WF-RUN" })).toHaveCount(0);

  const kind = (name: string) => bar.getByRole("checkbox", { name, exact: true });
  await kind("Gate").uncheck();
  await kind("Blocked").uncheck();
  await kind("Failed").uncheck();
  await bar.locator("fieldset", { hasText: "Source" }).locator("label", { hasText: "Run" }).locator("input").check();

  const assertFiltered = async () => {
    await expect(rows.filter({ hasText: "Q-E2E-WF-RUN" })).toBeVisible();
    await expect(rows).toHaveCount(1);
    await expect(count).toHaveText(/^1 of /);
  };
  await assertFiltered();

  await page.reload({ waitUntil: "load" });
  await page.locator('[data-spec-id="CON-103"]').first().click();
  await expect(bar).toBeVisible();
  await assertFiltered();
  await expect(kind("Question")).toBeChecked();
  await expect(kind("Gate")).not.toBeChecked();

  await view.screenshot({ path: testInfo.outputPath("waiting-filters-question-run.png") });
});

/**
 * Team questions chip (WID-046, CON-086): 2 owner + 3 team questions; the Owner
 * Inbox list shows no team row (WID-044) until the WID-046 chip «Team and technical (3)»
 * is selected, which lists the 3 team questions.
 *
 * @implements WID-046
 * @implements WID-044
 */
test("S68b Team questions chip lists the team questions @waiting-team-chip", async ({ page }) => {
  await emptyQuestionFeed(page, 3);
  await page.addInitScript(seed(TEAM_ROWS));

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const rows = view.locator(".owner-inbox-screen-row");
  const chip = view.locator('.inbox-filter-bar [data-testid="inbox-team-chip"]');

  await expect(rows.filter({ hasText: "Q-E2E-OWNER-" })).toHaveCount(2);
  await expect(rows.filter({ hasText: "Q-E2E-TEAM-" })).toHaveCount(0);
  await expect(chip).toHaveText("Team and technical (3)");

  // WID-046 / CON-071: keep the reference component width and pixel grid when
  // axis labels change the sidebar width and the filter bar's wrapping.
  await pinFilterBar(view.locator(".inbox-filter-bar"));

  // A few text-edge pixels vary with the chip's fractional position in the
  // wrapped bar. Keep geometry and the checkbox state in the comparison.
  await expect(chip).toHaveScreenshot("waiting-team-chip.png", { maxDiffPixels: 40 });

  await chip.locator("input").check();
  await expect(rows.filter({ hasText: "Q-E2E-TEAM-" })).toHaveCount(3);
  for (const m of [3, 2, 1]) await expect(rows.filter({ hasText: `Q-E2E-TEAM-${m}` })).toBeVisible();
  await expect(chip).toHaveScreenshot("waiting-team-chip-selected.png", { maxDiffPixels: 40 });
});

/**
 * Waiting filters screenshot reference — the filter bar and the default list (WID-046).
 *
 * @implements WID-046
 */
test("S68c Waiting filters bar matches the screenshot reference @waiting-filters-shot", async ({ page }) => {
  await emptyQuestionFeed(page);
  await page.addInitScript(seed(SIX_ROWS));

  await openView(page, "inbox");
  const view = page.locator('[data-testid="view-inbox"]');
  const bar = view.locator('.inbox-filter-bar');
  await expect(bar).toBeVisible();
  await expect(view.locator(".owner-inbox-screen-row")).toHaveCount(3);

  // WID-046: the same component width and pixel grid as the reference, independent of CON-071's sidebar.
  await pinFilterBar(bar);
  await expect(bar).toHaveScreenshot("waiting-filters-bar.png");
});
