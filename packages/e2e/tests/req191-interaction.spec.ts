import { expect, type ConsoleMessage, type Locator, type Page, type TestInfo } from "@playwright/test";
import { test as guardedTest } from "./console-guard.js";
import { openElementViewByUrl, selectFromElementTree } from "./helpers.js";

// The shared guard catches uncaught exceptions and plugin failures. REQ-191
// also requires every console.error from these user flows to fail the test.
const test = guardedTest.extend<{ interactionConsoleGuard: void }>({
  interactionConsoleGuard: [async ({ page }, use) => {
    const errors: string[] = [];
    const recordError = (message: ConsoleMessage) => {
      if (message.type() === "error") errors.push(message.text());
    };
    page.on("console", recordError);
    await use();
    page.off("console", recordError);
    expect(errors, "Interaction has no console errors").toEqual([]);
  }, { auto: true }],
});

/** @implements REQ-191 — uses the shared model and its seeded operation events. */
async function openInteraction(page: Page, run: boolean, runId: string | null = "run-interaction-fixture") {
  await openElementViewByUrl(page, {
    time: run ? "run" : "design",
    media: run ? "image" : "dynamic",
    view: run ? "run-interaction" : "interaction",
    window: "24h",
    viewTestId: run ? "run-interaction-view" : "interaction-view",
  });
  // Incidental events can make another run the newest; pin the seeded scenario run.
  if (run && runId) await page.getByTestId("run-interaction-run").selectOption(runId);
}

async function readableValue(select: Locator) {
  await select.scrollIntoViewIfNeeded();
  await expect(select).toBeVisible();
  await expect(select).toBeInViewport({ ratio: 0.99 });
  const sizes = await select.evaluate((node: HTMLSelectElement) => {
    const css = getComputedStyle(node);
    const context = document.createElement("canvas").getContext("2d")!;
    context.font = css.font;
    context.letterSpacing = css.letterSpacing;
    context.wordSpacing = css.wordSpacing;
    return {
      available: node.clientWidth - parseFloat(css.paddingLeft) - parseFloat(css.paddingRight) - 24,
      label: node.selectedOptions[0]?.label ?? "",
      text: context.measureText(node.selectedOptions[0]?.label ?? "").width,
    };
  });
  expect(sizes.label.trim(), "select has a readable selected value").not.toBe("");
  expect(sizes.available, "selected text fits beside the dropdown arrow").toBeGreaterThanOrEqual(sizes.text);
}

async function readableSelects(page: Page, run: boolean) {
  const selects = page.getByTestId(run ? "run-interaction-view" : "interaction-view").locator("select");
  expect(await selects.count()).toBeGreaterThanOrEqual(run ? 2 : 1);
  for (const select of await selects.all()) await readableValue(select);
}

async function cleanDiagram(page: Page) {
  const svg = page.getByTestId("interaction-diagram").locator("svg");
  await expect(svg).toBeVisible();
  // Run labels wrap a timestamp onto a second line, so count arrows and match each label text once.
  await expect(svg.locator(".messageLine0, .messageLine1")).toHaveCount(2);
  // The hover <title> repeats each label for the tooltip, so read the drawn text without it.
  const text = (await svg.locator(".messageText, .noteText").evaluateAll((nodes) =>
    nodes.map((node) => {
      const copy = node.cloneNode(true) as Element;
      copy.querySelectorAll("title").forEach((title) => title.remove());
      return copy.textContent ?? "";
    }),
  )).join(" ");
  for (const label of [/1\. STP-4 Request refund/g, /2\. STP-5 Confirm refund/g]) {
    expect(text.match(label)?.length, `${label} drawn once`).toBe(1);
  }
  expect(await svg.locator("[data-interaction-lifeline]").count()).toBeGreaterThanOrEqual(2);
  const crossings = await svg.evaluate((node) => {
    const texts = [...node.querySelectorAll("text")].filter((text) => text.textContent?.trim());
    return [...node.querySelectorAll("[data-interaction-lifeline]")].flatMap((line) => {
      const l = line.getBoundingClientRect();
      return texts.filter((text) => {
        const t = text.getBoundingClientRect();
        return l.x > t.left + 0.5 && l.x < t.right - 0.5 && l.top < t.bottom - 0.5 && l.bottom > t.top + 0.5;
      }).map((text) => text.textContent);
    });
  });
  expect(crossings, "no visible lifeline segment crosses a label").toEqual([]);
}

async function screenshot(page: Page, info: TestInfo, name: string) {
  const path = info.outputPath(`${name}.png`);
  await page.screenshot({ path });
  await info.attach(name, { path, contentType: "image/png" });
}

// COM-1870: the scenario is chosen in the left tree, with no dropdown; the tab remembers the one it shows.
const shownScenario = (page: Page) => page.evaluate(() => localStorage.getItem("interaction.lastScenario"));

/** @implements REQ-191 — AC-4: open, read, choose an empty scenario, and search lanes in both modes. */
for (const run of [false, true]) {
  const mode = run ? "Run" : "Design";
  test(`${mode} opens a drawable scenario, ignores a remembered empty scenario, and draws each message once @req191-interaction`, async ({ page }, info) => {
    await test.step("Open Interaction and read its default scenario without changing the run", async () => {
      // The seeded run is pinned: incidental events can make another run the newest (CON-042).
      await openInteraction(page, run);
      await expect.poll(() => shownScenario(page)).toBe("DSC-029");
      await cleanDiagram(page);
      await readableSelects(page, run);
      await screenshot(page, info, `${mode}-default`);
    });

    // An explicit empty choice remains available, but reopening starts usefully.
    await test.step("Pick a scenario without steps and read the complete guidance and selects", async () => {
      await selectFromElementTree(page, "DSC-032");
      const empty = page.getByTestId("interaction-no-steps");
      await expect(empty).toBeVisible();
      await expect(empty).toHaveText(
        "DSC-032 has no ordered steps. Add next_step links to it or pick another scenario.",
      );
      await expect(page.getByTestId("interaction-diagram")).toHaveCount(0);
      await readableSelects(page, run);
      await screenshot(page, info, `${mode}-empty`);
    });
    await test.step("Type in Add lane and read the filtered options", async () => {
      const search = page.getByTestId("interaction-lane-filter");
      const add = page.getByTestId("interaction-add-lane");
      const unfilteredCount = await add.locator("option").count();
      await search.fill("payment screen");
      await expect(add.locator("option")).toHaveCount(2);
      await expect(add.locator('option[value="UI-2"]')).toHaveText("UI-2 Payment screen");
      expect(unfilteredCount, "typing filters the lane options").toBeGreaterThan(2);
      await readableSelects(page, run);
      await screenshot(page, info, `${mode}-empty-lane-search`);
    });
    await expect.poll(() => shownScenario(page)).toBe("DSC-032");
    await openInteraction(page, run);
    await expect.poll(() => shownScenario(page)).toBe("DSC-029");
    await cleanDiagram(page);

    // An intervening, unrelated lane forces the arrows across a third lifeline.
    for (const lane of ["UI-1", "MOD-1", "UI-2"]) {
      await page.getByTestId("interaction-add-lane").selectOption(lane);
    }
    await expect(page.getByTestId("interaction-diagram").locator("rect.actor-top")).toHaveCount(3);
    await cleanDiagram(page);
    await page.getByTestId("interaction-fit").click();
    await screenshot(page, info, `${mode}-three-lanes`);
  });

  test(`${mode} Add lane searches by title and id and keeps the choice in the address @req191-interaction`, async ({ page }, info) => {
    await openInteraction(page, run);
    const search = page.getByTestId("interaction-lane-filter");
    const add = page.getByTestId("interaction-add-lane");
    const count = await add.locator("option").count();
    expect(count).toBeGreaterThan(10);
    await search.fill("payment screen");
    await expect(add.locator("option")).toHaveCount(2);
    await expect(add.locator('option[value="UI-2"]')).toHaveText("UI-2 Payment screen");
    await search.fill("no matching lane");
    await expect(add.locator("option")).toHaveCount(1);
    await search.fill("ui-2");
    await expect(add.locator("option")).toHaveCount(2);
    await readableValue(add);
    await screenshot(page, info, `${mode}-lane-search`);
    await add.selectOption("UI-2");
    await expect(page.getByTestId("interaction-lanes")).toContainText("UI-2 Payment screen");
    await expect(search).toHaveValue("");
    expect(new URL(page.url()).searchParams.get("lanes")).toBe("UI-2");
    await expect(add.locator('option[value="UI-2"]')).toHaveCount(0);
    await page.reload();
    await expect(page.getByTestId("interaction-lanes")).toContainText("UI-2 Payment screen");
  });
}

for (const run of [false, true]) {
  test(`${run ? "Run" : "Design"} Add lane searches thousands of options @req191-interaction`, async ({ page }, info) => {
    // Augment the shared fixture response for this page only; the model and
    // the scenario still come from the real fixture server.
    await page.route("**/mcp", async (route) => {
      const request = route.request().postDataJSON();
      if (request?.method !== "tools/call" || request.params?.name !== "list_all_elements") {
        return route.continue();
      }
      const response = await route.fetch();
      const envelope = await response.json();
      const content = envelope.result.content[0];
      const payload = JSON.parse(content.text);
      payload.elements.push(...Array.from({ length: 2500 }, (_, i) => ({
        id: `UI-${10000 + i}`, title: `Searchable lane ${i}`,
        aspect: "user_interface", element_type: "component", status: "confirmed", children: [],
      })));
      content.text = JSON.stringify(payload);
      await route.fulfill({ response, json: envelope });
    });
    await openInteraction(page, run);
    const add = page.getByTestId("interaction-add-lane");
    const unfilteredCount = await add.locator("option").count();
    expect(unfilteredCount).toBeGreaterThan(2500);
    const search = page.getByTestId("interaction-lane-filter");
    await search.fill("SEARCHABLE LANE 2499");
    await expect(add.locator("option")).toHaveCount(2);
    await expect(add.locator('option[value="UI-12499"]')).toHaveText("UI-12499 Searchable lane 2499");
    await readableSelects(page, run);
    await screenshot(page, info, `${run ? "Run" : "Design"}-thousands-of-lanes-search`);
    await search.clear();
    await expect(add.locator("option")).toHaveCount(unfilteredCount);
    await search.fill("ui-12499");
    await expect(add.locator("option")).toHaveCount(2);
    await expect(add.locator('option[value="UI-12499"]')).toHaveText("UI-12499 Searchable lane 2499");
    await add.selectOption("UI-12499");
    await expect(page.getByTestId("interaction-lanes")).toContainText("UI-12499 Searchable lane 2499");
    await expect(search).toHaveValue("");
    await expect(add.locator("option")).toHaveCount(unfilteredCount - 1);
  });
}

/** @implements REQ-191 — AC-5: full selected values, including a long run id and changed selections. */
for (const run of [false, true]) {
  test(`${run ? "Run" : "Design"} Interaction shows every selected select value in full @req191-widths`, async ({ page }, info) => {
    const longRunId = "run-interaction-refund-verification-production-europe-2026-10-25-transaction-confirmation";
    if (run) {
      // Keep the real fixture's events and give its scenario run a long value.
      await page.route("**/mcp", async (route) => {
        const request = route.request().postDataJSON();
        if (request?.method !== "tools/call" || request.params?.name !== "query_runtime") {
          return route.continue();
        }
        const response = await route.fetch();
        const envelope = await response.json();
        const content = envelope.result.content[0];
        const payload = JSON.parse(content.text);
        for (const event of payload.events) {
          if (event.run_id === "run-interaction-fixture") event.run_id = longRunId;
        }
        content.text = JSON.stringify(payload);
        await route.fulfill({ response, json: envelope });
      });
    }
    await openInteraction(page, run, null);
    await expect(page.getByTestId("interaction-diagram").locator("svg")).toBeVisible();
    if (run) {
      // Other fixture events may be newer; pick the long-named scenario run explicitly.
      await page.getByTestId("run-interaction-run").selectOption(longRunId);
      await expect(page.getByTestId("run-interaction-run")).toHaveValue(longRunId);
      await expect(page.getByTestId("interaction-diagram").locator("svg")).toBeVisible();
    }
    await readableSelects(page, run);
    await screenshot(page, info, `${run ? "Run" : "Design"}-select-widths`);

    if (run) {
      const select = page.getByTestId("run-interaction-run");
      // Selected text must still fit when the panel's typography adds spacing.
      await page.addStyleTag({ content: '[data-testid="run-interaction-run"] { letter-spacing: 1px; }' });
      await select.selectOption("__all");
      await expect(select).toHaveValue("__all");
      await readableValue(select);
      await select.selectOption(longRunId);
      await expect(select).toHaveValue(longRunId);
      await readableValue(select);
      await screenshot(page, info, "Run-long-selected-value");
    }
  });
}
