import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, openElementViewByUrl, readPorts } from "./helpers.js";

/**
 * Traces: level columns with counts, gap marks and suspect badges, a trace score with a gap
 * filter, a requirement × code/test matrix, gap actions and plain wording.
 *
 * @implements WID-130
 * @implements WID-131
 * @implements WID-132
 * @implements WID-133
 * @implements WID-134
 */
const LEVELS = ["source", "requirement", "component", "code", "test"] as const;
test.use({ traceScore: true });

// MOD-1 is in the OSS e2e fixture and SRC-BUG-1 leaves gaps in its scope.
const consoleErrors = new WeakMap<Page, string[]>();

async function openTraces(page: Page, theme: string, elementId = "MOD-1") {
  const errors: string[] = [];
  consoleErrors.set(page, errors);
  page.on("console", (msg) => { if (msg.type() === "error") errors.push(msg.text()); });
  await page.addInitScript((value) => localStorage.setItem("theme", value), theme);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId, time: "design", media: "image", view: "trace" });
  await expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 30_000 });
  await expect(page.getByTestId("trace-column-source")).toBeVisible();
}

async function expectClean(page: Page) {
  await expect(page.locator('.toast-error, [data-testid="error-toast"], [role="alert"]:not(#__next-route-announcer__)')).toHaveCount(0);
  expect(consoleErrors.get(page), "no console error").toEqual([]);
}

async function shot(page: Page, name: string) {
  const file = test.info().outputPath(`${name}.png`);
  await page.screenshot({ path: file });
  await test.info().attach(name, { path: file, contentType: "image/png" });
}

const count = async (page: Page, level: string) => Number(await page.getByTestId(`trace-count-${level}`).innerText());

for (const theme of ["light", "dark"]) {
  test(`Traces shows five readable level columns with counts and gaps on top at 1440×900 in ${theme} @traces-columns-readable`, async ({ page }) => {
    test.setTimeout(120_000);
    await openTraces(page, theme, "HLS-008");
    await expect(page.getByTestId("trace-count")).toHaveText("60");
    await expect(page.getByTestId("trace-suspect-SRC-8300")).toHaveText("suspect link");
    await expect(page.locator(".trace-column > header h3")).toHaveText(["Source", "Requirement", "Component", "Code", "Test"]);
    // The header count equals the cards in the columns, and each column header its own cards.
    let cardsShown = 0;
    for (const level of LEVELS) {
      const cards = page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]');
      expect(await count(page, level)).toBe(await cards.count());
      cardsShown += await cards.count();
      const column = (await page.getByTestId(`trace-column-${level}`).boundingBox())!;
      expect(column.x >= 0 && column.x + column.width <= 1440, `${level} column inside 1440 px`).toBe(true);
    }
    await expect(page.getByTestId("trace-count")).toHaveText(String(cardsShown));
    // Gaps first: no card without a gap precedes a card with one.
    for (const level of LEVELS) {
      const flags = await page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-gap")));
      expect(flags.join(",")).not.toMatch(/false,.*true/);
    }
    // Column order, and every card shows id, title and status and fits the 1440 px viewport.
    const order = await page.locator('[data-testid^="trace-column-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!.replace("trace-column-", "")));
    expect(order).toEqual([...LEVELS]);
    for (const level of LEVELS) {
      const cards = page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]');
      for (let i = 0; i < await cards.count(); i++) {
        const card = cards.nth(i);
        await expect(card.locator("code")).not.toHaveText("");
        await expect(card.locator("strong")).not.toHaveText("");
        await expect(card.locator(".trace-status")).not.toHaveText("");
        const box = (await card.boundingBox())!;
        expect(box.x + box.width, "card inside 1440 px").toBeLessThanOrEqual(1440);
      }
      // Id, title and status are neither cut off by the card nor too small to read unzoomed.
      const clipped = await cards.evaluateAll((els) => els.flatMap((e) => {
        const card = e.getBoundingClientRect();
        return ["code", "strong", ".trace-status"].flatMap((selector) => {
          const part = e.querySelector<HTMLElement>(selector)!, box = part.getBoundingClientRect();
          const cut = part.scrollWidth > part.clientWidth + 1 || box.left < card.left - 1 || box.right > card.right + 1;
          return cut || parseFloat(getComputedStyle(part).fontSize) < 10 ? [`${e.getAttribute("data-testid")} ${selector}`] : [];
        });
      }));
      expect(clipped, `${level} cards readable`).toEqual([]);
      // Gap cards carry a gap mark; suspect cards carry the suspect badge.
      const marks = await cards.evaluateAll((els) => els.map((e) => ({
        gap: e.getAttribute("data-gap") === "true", gapMark: !!e.querySelector('[data-testid^="trace-gap-mark-"]'),
        suspect: e.getAttribute("data-suspect") === "true", badge: !!e.querySelector('[data-testid^="trace-suspect-"]'),
      })));
      for (const m of marks) { expect(m.gapMark).toBe(m.gap); expect(m.badge).toBe(m.suspect); }
    }
    await shot(page, `traces-columns-${theme}`);
    await expectClean(page);
  });

  test(`The trace score equals the counted links and the gap filter toggles in ${theme} @traces-score-gap-filter`, async ({ page }) => {
    test.setTimeout(120_000);
    await openTraces(page, theme, "HLS-008");
    // The fixture has exactly 60 active elements. Eight components have real
    // @implements bindings; four have model code/test links. No score is
    // inferred from the DOM attributes being tested.
    const expected = {
      source: { present: 15, required: 15, gaps: 0, count: 15 },
      requirement: { present: 3, required: 3, gaps: 0, count: 1 },
      component: { present: 28, required: 40, gaps: 12, count: 20 },
      code: { present: 12, required: 12, gaps: 0, count: 12 },
      test: { present: 12, required: 12, gaps: 0, count: 12 },
    };
    await expect(page.getByTestId("trace-count")).toHaveText("60");
    const total = page.getByTestId("trace-score");
    for (const level of LEVELS) {
      const score = page.getByTestId(`trace-score-${level}`);
      const cards = page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]');
      const value = expected[level];
      await expect(cards).toHaveCount(value.count);
      await expect(page.getByTestId(`trace-count-${level}`)).toHaveText(String(value.count));
      await expect(score).toHaveAttribute("data-present", String(value.present));
      await expect(score).toHaveAttribute("data-required", String(value.required));
      await expect(score).toHaveAttribute("data-gaps", String(value.gaps));
      await expect(score.locator("strong")).toHaveText(`${Math.round(100 * value.present / value.required)}%`);
      await expect(score.locator("small")).toHaveText(`${value.present} / ${value.required} · ${value.gaps} ${value.gaps === 1 ? "gap" : "gaps"}`);
    }
    await expect(total).toHaveAttribute("data-present", "70");
    await expect(total).toHaveAttribute("data-required", "82");
    await expect(page.getByTestId("trace-score-total")).toHaveText("85%");
    await expect(page.getByTestId("trace-score-links")).toHaveText("70 / 82 required links");
    for (const id of ["MOD-8399", "IMP-8399", "TC-8399", "HLS-8399"]) {
      await expect(page.getByTestId(`trace-card-${id}`)).toHaveCount(0);
    }
    await expect(page.getByTestId("trace-card-MOD-8300")).toHaveAttribute("data-gap", "false");
    await expect(page.getByTestId("trace-gap-mark-MOD-8304")).toHaveText("Gap: no test");
    await expect(page.getByTestId("trace-card-MOD-8308")).toHaveAttribute("data-gap", "false");
    // Every level navigates to its own column, including from matrix mode.
    for (const level of LEVELS) {
      await page.getByTestId("trace-mode-matrix").click();
      await page.getByTestId(`trace-jump-${level}`).click();
      const column = page.getByTestId(`trace-column-${level}`);
      await expect(column).toBeFocused();
      await expect.poll(() => column.evaluate((el) => {
        const box = el.getBoundingClientRect(), parent = el.parentElement!.getBoundingClientRect();
        return box.left >= parent.left - 1 && box.right <= parent.right + 1;
      })).toBe(true);
    }
    await page.getByTestId("trace-jump-source").click();
    await shot(page, `traces-score-before-${theme}`);

    await expect(page.getByRole("button", { name: "Only gaps", exact: true })).toHaveCount(1);
    const button = page.getByTestId("trace-only-gaps");
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByTestId("trace-count")).toHaveText("12");
    for (const l of LEVELS) {
      const cards = page.getByTestId(`trace-column-${l}`).locator('[data-testid^="trace-card-"]');
      await expect(cards).toHaveCount(expected[l].gaps);
      await expect(page.getByTestId(`trace-count-${l}`)).toHaveText(String(expected[l].gaps));
      const flags = await cards.evaluateAll((els) => els.map((e) => e.getAttribute("data-gap")));
      expect(flags.every((f) => f === "true")).toBe(true);
    }
    await expect(page.getByTestId("trace-score-links")).toHaveText("70 / 82 required links");
    await expect(page.getByTestId("trace-score-total")).toHaveText("85%");
    await shot(page, `traces-score-after-${theme}`);
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByTestId("trace-count")).toHaveText("60");
    for (const level of LEVELS) {
      await expect(page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]')).toHaveCount(expected[level].count);
    }
    await expectClean(page);
  });

  test(`Matrix mode keeps the scope and shows requirement rows against code and tests in ${theme} @traces-matrix`, async ({ page }) => {
    test.setTimeout(120_000);
    await openTraces(page, theme);
    const requirements = await count(page, "requirement");
    await page.getByTestId("trace-mode-matrix").click();
    await expect(page.getByTestId("trace-matrix")).toBeVisible();
    await expect(page.locator('[data-testid^="trace-matrix-row-"]')).toHaveCount(requirements);
    await shot(page, `traces-matrix-${theme}`);
    await page.getByTestId("trace-mode-columns").click();
    expect(await count(page, "requirement")).toBe(requirements);
    await expectClean(page);
  });
}

for (const theme of ["light", "dark"]) {
test(`Traces uses plain wording and the shared inspector in ${theme} @traces-plain-wording`, async ({ page }) => {
  test.setTimeout(120_000);
  await openTraces(page, theme);
  await page.locator('[data-testid^="trace-card-"] button').first().click();
  await expect(page.locator("aside.inspector")).toBeVisible();
  const text = (await page.getByTestId("view-trace").innerText()).toLowerCase();
  for (const term of ["supplied walk", "captured arrow", "traversal", "exact records"]) expect(text).not.toContain(term);
  await expect(page.getByTestId("trace-workspace").locator('[data-testid^="trace-hop-"]')).toHaveCount(0);
  await shot(page, `traces-plain-wording-${theme}`);
  await expectClean(page);
});
}

for (const theme of ["light", "dark"]) {
test(`A gap action creates the link in place, the gap mark goes and the score rises in ${theme} @traces-gap-action`, async ({ page }) => {
  test.setTimeout(120_000);
  const { mcpPort } = readPorts();
  const added: Array<{ source: string; recordId: string }> = [];
  // Each theme must leave the worker's model as it found it. Otherwise the
  // first action fills the only gap and the second theme has nothing to test.
  try {
    await openTraces(page, theme);
    await page.getByTestId("atlas-edit-toggle").getByRole("switch", { name: "Edit", exact: true }).check();
    const gapCard = page.locator('[data-testid^="trace-card-"][data-gap="true"]', { has: page.locator('[data-testid^="trace-link-"]') }).first();
    await expect(gapCard).toBeVisible();
    const id = (await gapCard.getAttribute("data-testid"))!.replace("trace-card-", "");
    const before = Number(await page.getByTestId("trace-score").getAttribute("data-present"));
    const markBefore = await page.getByTestId(`trace-gap-mark-${id}`).innerText();
    await shot(page, `traces-gap-before-${theme}`);
    await gapCard.getByTestId(`trace-link-${id}`).click();
    const chooser = gapCard.getByTestId(`trace-link-target-${id}`);
    await expect(chooser).toBeVisible();
    const written = page.waitForResponse((response) => response.request().method() === "POST" && response.url().endsWith("/mcp") && response.request().postDataJSON()?.params?.name === "atlas_add_relationship");
    await chooser.selectOption({ index: 1 });
    const body = await (await written).json();
    const ack = JSON.parse(body.result.content[0].text);
    added.push(...(ack.delta?.relationshipsAdded ?? []));
    expect(ack.status).toBe("ok");
    await expect.poll(async () => Number(await page.getByTestId("trace-score").getAttribute("data-present")), { timeout: 30_000 }).toBeGreaterThan(before);
    // The filled slot leaves the mark: the card has no gap mark, or the mark names fewer missing links.
    await expect.poll(async () => (await page.getByTestId(`trace-gap-mark-${id}`).count()) === 0 || (await page.getByTestId(`trace-gap-mark-${id}`).innerText()) !== markBefore).toBe(true);
    await shot(page, `traces-gap-after-${theme}`);
    await expectClean(page);
  } finally {
    for (const { source, recordId } of added) {
      const snapshot = await fetch(`http://127.0.0.1:${mcpPort}/api/model/snapshot`, { headers: mcpHeaders() }).then((r) => r.json());
      const ack = JSON.parse(await mcpCallTool(mcpPort, "atlas_remove_relationship", { source_id: source, record_id: recordId, expected_revision: snapshot.revision }));
      expect(ack.status, "gap action cleanup").toBe("ok");
    }
  }
});
}

for (const theme of ["light", "dark"]) {
  test(`Gap filter leaves only gap items, the shown score equals the counted links and nothing errors in ${theme} @traces-gap-filter-judged`, async ({ page }) => {
    test.setTimeout(180_000);
    const consoleErrors: string[] = [];
    page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
    await openTraces(page, theme);
    const gaps = async (l: string) => Number(await page.getByTestId(`trace-score-${l}`).getAttribute("data-gaps"));
    let level: (typeof LEVELS)[number] | undefined;
    for (const l of LEVELS) if (!level && (await gaps(l)) > 0) level = l;
    expect(level, "the scope has at least one gap").toBeTruthy();

    await page.getByTestId("trace-only-gaps").click();
    for (const l of LEVELS) {
      const cards = page.getByTestId(`trace-column-${l}`).locator('[data-testid^="trace-card-"]');
      const flags = await cards.evaluateAll((els) => els.map((e) => e.getAttribute("data-gap")));
      expect(flags.every((f) => f === "true"), `column ${l} holds only gap items`).toBe(true);
    }
    // The displayed score text equals the counted links of the scope.
    let present = 0, required = 0;
    for (const l of LEVELS) {
      const score = page.getByTestId(`trace-score-${l}`);
      present += Number(await score.getAttribute("data-present"));
      required += Number(await score.getAttribute("data-required"));
    }
    await expect(page.getByTestId("trace-score-links")).toHaveText(`${present} / ${required} required links`);
    const percent = required === 0 ? "—" : `${Math.round((present / required) * 100)}%`;
    const shown = (await page.getByTestId("trace-score-total").innerText()).trim();
    expect(Math.abs(Number.parseInt(shown, 10) - Number.parseInt(percent, 10)) <= 1 || shown === percent).toBe(true);

    await shot(page, `traces-gap-filter-${theme}`);
    await page.getByTestId("trace-columns").screenshot({ path: test.info().outputPath(`traces-columns-only-${theme}.png`) });
    await page.getByTestId("trace-score").screenshot({ path: test.info().outputPath(`traces-score-only-${theme}.png`) });
    await page.locator('[data-testid^="trace-card-"] button').first().click();
    await expect(page.locator("aside.inspector")).toBeVisible();
    await page.locator("aside.inspector").screenshot({ path: test.info().outputPath(`traces-inspector-${theme}.png`) });
    await page.getByTestId("trace-mode-matrix").click();
    await expect(page.getByTestId("trace-matrix")).toBeVisible();
    await page.getByTestId("trace-matrix").screenshot({ path: test.info().outputPath(`traces-matrix-only-${theme}.png`) });
    await page.getByTestId("trace-mode-columns").click();
    await page.getByTestId("trace-only-gaps").click();

    await expect(page.locator('.toast-error, [data-testid="error-toast"], [role="alert"]:not(#__next-route-announcer__)')).toHaveCount(0);
    expect(consoleErrors, "no console error").toEqual([]);
  });
}

for (const theme of ["light", "dark"]) {
  test(`Traces columns hold the header scope, Only gaps filters and restores, a level click scrolls in ${theme} @traces-scope-gaps-scroll`, async ({ page }) => {
    test.setTimeout(180_000);
    await openTraces(page, theme);
    const cardIds = async (level: string) => page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-testid")!));
    const before: Record<string, string[]> = {};
    let shown = 0;
    for (const level of LEVELS) {
      before[level] = await cardIds(level);
      expect(await count(page, level), `header count of ${level}`).toBe(before[level].length);
      shown += before[level].length;
    }
    expect(shown, "the scope is not empty").toBeGreaterThan(0);
    expect(new Set(LEVELS.flatMap((l) => before[l])).size, "no element repeats across columns").toBe(shown);
    await shot(page, `traces-scope-${theme}`);

    const button = page.getByTestId("trace-only-gaps");
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "true");
    for (const level of LEVELS) {
      const flags = await page.getByTestId(`trace-column-${level}`).locator('[data-testid^="trace-card-"]').evaluateAll((els) => els.map((e) => e.getAttribute("data-gap")));
      expect(flags.every((f) => f === "true"), `column ${level} holds only gaps`).toBe(true);
    }
    await shot(page, `traces-only-gaps-${theme}`);
    await button.click();
    await expect(button).toHaveAttribute("aria-pressed", "false");
    for (const level of LEVELS) expect(await cardIds(level), `column ${level} restored`).toEqual(before[level]);

    // A click on a level brings its column into view.
    await page.getByTestId("trace-jump-test").click();
    await expect(page.getByTestId("trace-column-test")).toBeInViewport();
    await page.getByTestId("trace-jump-source").click();
    await expect(page.getByTestId("trace-column-source")).toBeInViewport();
    await shot(page, `traces-level-scroll-${theme}`);
    await expectClean(page);
  });
}
