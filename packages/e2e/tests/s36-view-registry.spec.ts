import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, openView, step } from "./helpers.js";

/**
 * S36 — view registry (COM-669): each view id registered once; no error toast.
 *
 * Next.js always renders an empty, visually hidden route announcer
 * (`#__next-route-announcer__`, `role="alert"`) for screen readers. It is
 * not an error toast, so it is excluded.
 *
 * @implements COM-669
 */
test("S36 the page loads without an error toast @view-registry", async ({ page }) => {
  await openView(page, "trace");
  await expect(
    page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]'),
  ).toHaveCount(0);
});

/**
 * @implements COM-669
 */
test("S36 timeline is registered exactly once @view-registry", async ({ page }) => {
  await openView(page, "trace");
  const ids = await page.evaluate(() =>
    [...(window as unknown as { __specEditor: { api: { getRegisteredViewIds(): string[] } } }).__specEditor.api.getRegisteredViewIds()],
  );
  expect(ids.filter((id) => id === "timeline")).toHaveLength(1);
});

/**
 * @implements COM-669
 */
test("S36 a conflicting registration logs one console error and no toast @view-registry", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await openView(page, "trace");
  errors.length = 0;
  await page.evaluate(() => {
    const api = (window as unknown as { __specEditor: { api: { registerSection(s: unknown): void; getRegisteredViewIds(): string[] } } }).__specEditor.api;
    api.registerSection({ id: "e2e-conflict", label: "X", order: 99, views: [{ id: "trace", label: "X", tip: "", component: () => null, timeAxis: "design", mediaAxis: "image" }] });
  });
  expect(errors.filter((e) => e.includes('"trace"'))).toHaveLength(1);
  await expect(
    page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]'),
  ).toHaveCount(0);
});

/** @implements COM-2226 */
test("S36 both registration paths refuse views missing either axis @axis-required", async ({ page }) => {
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });
  errors.length = 0;
  const { rejected, registered } = await page.evaluate(() => {
    const api = (window as unknown as { __specEditor: { api: {
      registerSection(section: unknown): void;
      registerView(args: unknown): void;
      getRegisteredViewIds(): string[];
    } } }).__specEditor.api;
    const rejected: string[] = [];
    api.registerSection({ id: "e2e-axes", label: "Axes", order: 99, views: [] });
    for (const [i, axes] of [{}, { timeAxis: "run" }, { mediaAxis: "image" }].entries()) {
      for (const entry of ["section", "view"]) {
        const id = `e2e-axisless-${entry}-${i}`;
        rejected.push(id);
        const view = { id, label: "Refused axisless", tip: "", component: () => null, ...axes };
        if (entry === "section") api.registerSection({ id, label: "Axes", order: 100, views: [view] });
        else api.registerView({ sectionId: "e2e-axes", view, replace: ["report"] });
      }
    }
    return { rejected, registered: api.getRegisteredViewIds() };
  });
  expect(errors).toHaveLength(6);
  for (const id of rejected) {
    expect(errors.filter((message) => message.includes(`"${id}"`))).toHaveLength(1);
    expect(registered).not.toContain(id);
  }
  expect(registered).toContain("report");
  await expect(page.getByTestId("trace-report")).toBeVisible();
  // Check every reachable cell on the same page, retaining these registrations.
  for (const time of ["design", "run"]) {
    await page.getByTestId(`axis-time-${time}`).click();
    for (const media of ["text", "image", "dynamic"]) {
      const tab = page.getByTestId(`axis-media-${media}`);
      if (await tab.count()) await tab.click();
      await expect(page.getByRole("tablist", { name: "View" })).not.toContainText("Refused axisless");
    }
  }
});

/** @implements COM-2229 */
test("S36 a registration beyond the menu capacity of a cell is refused @view-registry", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const errors: string[] = [];
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  await openView(page, "board");
  expect(errors).toEqual([]);
  errors.length = 0;
  const count = await page.getByTestId("axis-switcher-view").getByRole("tab").count();
  expect(count).toBeLessThanOrEqual(3);
  const registered = await page.evaluate((count) => {
    const api = (window as unknown as { __specEditor: { api: {
      registerSection(s: unknown): void;
      registerView(args: unknown): void;
      getRegisteredViewIds(): string[];
    } } }).__specEditor.api;
    const view = (id: string) => ({ id, label: id, tip: "", component: () => null, timeAxis: "design", mediaAxis: "dynamic" });
    const fill = Array.from({ length: 3 - count }, (_, i) => view(`e2e-cap-${i}`));
    api.registerSection({ id: "e2e-capacity", label: "Cap", order: 99, views: [...fill, view("e2e-cap-overflow-section")] });
    api.registerView({ sectionId: "e2e-capacity", view: view("e2e-cap-overflow-view") });
    return api.getRegisteredViewIds();
  }, count);
  expect(registered).not.toContain("benchmark");
  for (const id of ["e2e-cap-overflow-section", "e2e-cap-overflow-view"]) {
    expect(registered).not.toContain(id);
    expect(errors.filter((e) => e.includes(`"${id}"`))).toHaveLength(1);
  }
  expect(errors).toHaveLength(2);
  errors.length = 0;

  // Keep these registrations while opening every real cell and selecting its views.
  const reachable = new Set<string>();
  for (const time of ["design", "run"]) {
    const timeTab = page.getByTestId(`axis-time-${time}`);
    if (!(await timeTab.count())) continue;
    await timeTab.click();
    for (const media of ["text", "image", "dynamic"]) {
      const mediaTab = page.getByTestId(`axis-media-${media}`);
      if (!(await mediaTab.count())) continue;
      await mediaTab.click();
      const tabs = page.getByTestId("axis-switcher-view").getByRole("tab");
      const ids = await tabs.evaluateAll((elements) => elements.map((el) => el.getAttribute("data-axis-id")!));
      expect(ids.length).toBeLessThanOrEqual(3);
      for (const id of ids) {
        const tab = page.getByTestId(`axis-view-${id}`);
        await tab.click();
        await expect(tab).toHaveAttribute("aria-selected", "true");
        reachable.add(id);
      }
      await expect(page.getByTestId("axis-switcher-view")).not.toContainText("e2e-cap-overflow");
    }
  }
  if (registered.includes("inbox")) {
    await page.getByTestId("axis-inbox-tile").click();
    await expect(page.getByTestId("axis-inbox-tile")).toHaveAttribute("aria-selected", "true");
    reachable.add("inbox");
  }
  expect([...reachable].sort()).toEqual([...registered].sort());
  await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  expect(errors).toEqual([]);
  await step(page, null, "view-registry-reachable");
});
