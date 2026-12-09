import { expect } from "@playwright/test";
import { test } from "../tests/console-guard.js";
import { mcpCallTool, openElementViewByUrl, readPorts } from "../tests/helpers.js";
import { prepareScreencastPage, recordScreencast, type Present } from "./demo-helpers.js";

/** @implements REQ-285 */
test.use({ colorScheme: "light", ownModel: true });

test("demo: reading traceability gaps @release-demo-traces", async ({ page }) => {
  test.setTimeout(300_000);
  await mcpCallTool(readPorts().mcpPort, "list_all_elements", {});
  const prepare = async () => {
    await openElementViewByUrl(page, { time: "design", media: "image", view: "trace" });
    await prepareScreencastPage(page);
    await expect(page.getByTestId("traces-aspect-diagram")).toBeVisible({ timeout: 60_000 });
  };
  let gapId: string | undefined;
  const walk = async (present: Present) => {
    const diagram = page.getByTestId("traces-aspect-diagram");
    await present("Traces: find missing links, code and tests", diagram);
    const edge = diagram.locator('[data-testid^="traces-segment-"][data-type="missing"]').first();
    await present("Stacked bars: open the missing-link segment to list its elements", edge, () => edge.click(),
      () => expect(page.getByTestId("traces-segment-table")).toBeVisible());
    await present("Elements that lack a link in this aspect", page.getByTestId("traces-segment-table"));
    const search = page.locator(".tree-search input");
    await present("Inspect the core requirements in Traces", search, () => search.fill("REQ-00"),
      () => expect(page.getByTestId("trace-workspace")).toBeVisible({ timeout: 60_000 }));
    const requirements = page.getByTestId("trace-column-requirement");
    const gaps = requirements.locator('[data-gap="true"]').filter({ hasText: /Gap:.*no (component or code|tests?)/i });
    await expect(gaps.first()).toBeVisible({ timeout: 60_000 });
    // Freeze the chosen gap during warm-up, so filming opens the same element.
    gapId ??= (await gaps.first().getAttribute("data-testid"))!.replace("trace-card-", "");
    await present("Requirements missing implementation or tests", requirements);
    const score = page.getByTestId("trace-score");
    expect(Number(await score.getAttribute("data-required"))).toBeGreaterThan(Number(await score.getAttribute("data-present")));
    await present("The trace score counts the uncovered links and points", score);
    const onlyGaps = page.getByTestId("trace-only-gaps");
    await expect(onlyGaps).toHaveAttribute("aria-pressed", "false");
    await present("Only gaps: show the elements that need work", onlyGaps, () => onlyGaps.click(), async () => {
      await expect(onlyGaps).toHaveAttribute("aria-pressed", "true");
      await expect(page.locator('[data-testid^="trace-card-"][data-gap="false"]')).toHaveCount(0);
    });
    const gap = page.getByTestId(`trace-card-${gapId}`).locator(".trace-card-main");
    await present(`Open gap ${gapId} to inspect the element needing work`, gap, () => gap.click(),
      () => expect(page.locator(".selected-id").first()).toHaveText(gapId!, { timeout: 30_000 }));
    await present(`Element ${gapId}: the requirement to carry through to code and tests`, page.getByRole("complementary", { name: "Selection inspector" }));
  };
  await recordScreencast(page, "traceability", "Traces: find missing links, code and tests", prepare, walk);
});
