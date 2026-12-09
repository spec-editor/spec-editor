import { expect } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, step } from "./helpers.js";

/**
 * Atlas on the live stand (frontend 3080 + MCP 8089): design × image shows live
 * elements on the canvas, the card opens on click, writes carry the revision
 * check, an external write arrives through the subscription, and create /
 * relationship add+remove / rename / delete round-trip. No plugin-loader
 * warning or console error (console-guard) and a screenshot is attached.
 *
 * @implements REQ-164
 */
type Json = Record<string, unknown>;
type Ack = { basedOnRevision: string; patch: Json };
type Atlas = {
  loadSnapshot(): Promise<{ snapshot: { revision: string; relationships?: Json[] }; elements: Json[] }>;
  subscribe(l: (u: unknown) => void): () => void;
  overlays?: unknown[];
  editing: {
    allocateId(r: Json): Promise<string>;
    writeElement(r: Json): Promise<Ack>;
    deleteElement(r: Json): Promise<Ack>;
    addRelationship(r: Json): Promise<Ack>;
    removeRelationship(r: Json): Promise<Ack>;
  };
};
declare global {
  interface Window {
    __specEditor: { atlas: Atlas };
    __probe: { events: number };
  }
}

test("atlas on the live stand: canvas, card, edits, subscription, overlays @atlas-live-stand", async ({ page }) => {
  test.setTimeout(120_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { time: "design", media: "image" });

  await page.getByRole("tablist", { name: "Media axis" }).getByRole("tab", { name: "Graph" }).click();
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 30_000 });
  const tile = page.locator('[data-testid^="aspect-"], [data-testid^="element-"]').first();
  await expect(tile).toBeVisible();
  // An aspect tile only previews at the overview; an element is selected through the omnibox.
  const input = page.locator("input[data-atlas-omnibox]");
  await input.pressSequentially("MOD-1");
  await page.locator(".search-results button").filter({ hasText: "Checkout module" }).click();
  await expect(page.getByRole("button", { name: "Edit element", exact: true }).or(page.getByRole("region", { name: "All element connections" })).first()).toBeVisible({ timeout: 15_000 });
  await step(page, null, "Canvas shows live elements and the card opens");
  await page.screenshot({ path: test.info().outputPath("atlas-live-stand.png"), fullPage: true });
  await test.info().attach("atlas-live-stand", { path: test.info().outputPath("atlas-live-stand.png"), contentType: "image/png" });

  // Writes are gated by the Edit switch (COM-1532).
  await page.getByRole("switch", { name: "Edit", exact: true }).check();

  // Subscribe, then write: the event arrives without a reload.
  await page.evaluate(() => {
    window.__probe = { events: 0 };
    window.__specEditor.atlas.subscribe(() => void window.__probe.events++);
  });

  const result = await page.evaluate(async () => {
    const a = window.__specEditor.atlas;
    const rev = async () => (await a.loadSnapshot()).snapshot.revision;
    // The probe pair must be legal under the stand's methodology: modules depends_on modules.
    const base = {
      aspect: "modules", elementType: "module", status: "draft", parent: null, tags: [], attributes: {},
    };
    const ids: string[] = [];
    for (let i = 0; i < 2; i++) {
      const id = await a.editing.allocateId({ aspect: "modules", elementType: "module" });
      ids.push(id);
      await a.editing.writeElement({ ...base, id, intent: "create", title: `e2e probe ${i}`, expectedRevision: await rev() });
    }
    await a.editing.writeElement({ ...base, id: ids[0], intent: "update", title: "e2e probe renamed", expectedRevision: await rev() });
    const renamed = (await a.loadSnapshot()).snapshot.elements.some((e) => e.id === ids[0] && e.title === "e2e probe renamed");
    await a.editing.addRelationship({ source: ids[0], target: ids[1], relationshipType: "depends_on", role: "outgoing", expectedRevision: await rev() });
    const rels = (await a.loadSnapshot()).snapshot.relationships ?? [];
    const rec = rels.find((r) => r.source === ids[0] && r.target === ids[1]);
    if (rec) await a.editing.removeRelationship({ recordId: rec.id, expectedRevision: await rev() });
    const relsAfter = (await a.loadSnapshot()).snapshot.relationships ?? [];
    for (const id of ids) await a.editing.deleteElement({ id, expectedRevision: await rev() });
    const left = (await a.loadSnapshot()).elements.filter((e) => ids.includes(e.id as string)).length;
    return { renamed, linked: !!rec, unlinked: !relsAfter.some((r) => r.source === ids[0] && r.target === ids[1]), left, overlays: Array.isArray(a.overlays) };
  });
  expect(result).toEqual({ renamed: true, linked: true, unlinked: true, left: 0, overlays: true });
  await expect.poll(() => page.evaluate(() => window.__probe.events), { timeout: 10_000 }).toBeGreaterThan(0);
  await step(page, null, "Create, rename, relationship and delete round-trip");
});
