import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * Atlas host bridge, editing port and plugin-view error state in the browser.
 *
 * @implements REQ-164
 * @implements REQ-165
 */
type Json = Record<string, unknown>;
type Atlas = {
  loadSnapshot(): Promise<{ snapshot: { revision: string }; elements: Json[] }>;
  loadElement(id: string): Promise<Json>;
  subscribe?: unknown;
  editing?: {
    allocateId: unknown;
    deleteElement: unknown;
    addRelationship: unknown;
    removeRelationship: unknown;
    loadPins: unknown;
    savePins: unknown;
    writeElement(r: Json): Promise<unknown>;
  };
  loadCoverage?: unknown;
  reportMetrics?: unknown;
};
type ShellGlobal = {
  React: { createElement(type: unknown, props: Record<string, unknown>, ...children: unknown[]): unknown };
  api: { registerView(args: { sectionId: string; view: Record<string, unknown>; replace?: string[] }): void };
  atlas: Atlas;
};

test("window.__specEditor.atlas provides the mandatory members and loads real data @atlas-host-bridge", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });

  const kinds = await page.evaluate(() => {
    const a = (window as unknown as { __specEditor: ShellGlobal }).__specEditor.atlas;
    return {
      loadSnapshot: typeof a.loadSnapshot,
      loadElement: typeof a.loadElement,
      subscribe: typeof a.subscribe,
      loadCoverage: typeof a.loadCoverage,
      reportMetrics: typeof a.reportMetrics,
      editing: typeof a.editing,
    };
  });
  expect(kinds.loadSnapshot).toBe("function");
  expect(kinds.loadElement).toBe("function");
  expect(kinds.subscribe).toBe("function");
  expect(kinds.loadCoverage).toBe("function");
  expect(kinds.editing).toBe("object");

  const loaded = await page.evaluate(async () => {
    const a = (window as unknown as { __specEditor: ShellGlobal }).__specEditor.atlas;
    const snap = await a.loadSnapshot();
    const first = snap.elements[0] as { id?: string } | undefined;
    const detail = first?.id ? await a.loadElement(first.id) : null;
    return { revision: snap.snapshot.revision, count: snap.elements.length, id: first?.id ?? null, detail: !!detail };
  });
  expect(typeof loaded.revision).toBe("string");
  expect(loaded.revision.length).toBeGreaterThan(0);
  expect(loaded.count).toBeGreaterThan(0);
  expect(loaded.detail).toBe(true);
  await step(page, null, "Bridge loads snapshot and element");
});

test("atlas editing port exposes every member and refuses a stale revision @atlas-host-editing", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });

  await page.getByRole("switch", { name: "Edit", exact: true }).check();
  const members = await page.evaluate(() => {
    const e = (window as unknown as { __specEditor: ShellGlobal }).__specEditor.atlas.editing as Json;
    return ["allocateId", "writeElement", "deleteElement", "addRelationship", "removeRelationship", "loadPins", "savePins"].map(
      (k) => [k, typeof e[k]],
    );
  });
  for (const [, t] of members) expect(t).toBe("function");

  // A write against a revision that never existed must be refused, leaving the model untouched.
  const outcome = await page.evaluate(async () => {
    const a = (window as unknown as { __specEditor: ShellGlobal }).__specEditor.atlas;
    const before = (await a.loadSnapshot()).snapshot.revision;
    let refused = false;
    try {
      await a.editing!.writeElement({
        expectedRevision: "stale-revision-that-never-existed",
        intent: "update",
        id: "ATLAS-HOST-EDITING-PROBE",
        aspect: "requirements",
        elementType: "requirement",
        title: "probe",
        status: "draft",
        parent: null,
        tags: [],
        attributes: {},
      });
    } catch {
      refused = true;
    }
    const after = (await a.loadSnapshot()).snapshot.revision;
    return { refused, unchanged: before === after };
  });
  expect(outcome.refused).toBe(true);
  expect(outcome.unchanged).toBe(true);
  await step(page, null, "Stale write refused");
});

test("a throwing plugin view shows an error naming the failing method and the page survives @plugin-view-error", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "text", view: "report", viewTestId: "view-text-report" });

  await page.evaluate(() => {
    const shell = (window as unknown as { __specEditor: ShellGlobal }).__specEditor;
    const Broken = () => {
      (shell.atlas as unknown as { loadMissing: () => void }).loadMissing();
      return null;
    };
    shell.api.registerView({
      sectionId: "spec",
      view: { id: "broken-atlas", label: "Broken", tip: "Broken", component: Broken, timeAxis: "design", mediaAxis: "image" },
      replace: ["trace", "editor"],
    });
  });

  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  // The real atlas view shares design × image and stays the default; pick the broken one.
  await page.getByRole("tablist", { name: "View" }).getByRole("tab", { name: "Broken" }).click();
  const err = page.locator('[data-testid="plugin-view-error"]');
  await expect(err).toBeVisible();
  await expect(page.locator('[data-testid="plugin-view-error-method"]')).toHaveText("loadMissing");
  await step(page, null, "Error state names the failing method");

  // The rest of the page keeps working: another axis still renders.
  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Text" }).click();
  await expect(err).toHaveCount(0);
  await expect(page.getByRole("tablist", { name: "Time axis" })).toBeVisible();
});
