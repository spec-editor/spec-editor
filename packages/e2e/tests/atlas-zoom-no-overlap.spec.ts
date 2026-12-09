import { expect } from "@playwright/test";
import { test } from "./atlas-frames.js";
import { openElementViewByUrl } from "./helpers.js";

// 254 persisted children of MOD-1, like MOD-001's 254 components: over the
// 200-member limit, so the zoomed module shows «spec::view» package cards.
test.use({ perfElements: 254 });

interface Overlap { card: string; target: string; by: string; element: string; shape: string }

/**
 * Zoom the Modules diagram into MOD-1 and check that every package card is
 * drawn whole and readable: no opaque background, outline or highlight ring of
 * a node painted at or above a card covers its title, no node hides an edge
 * label, and the title, count and Explore package link are visible.
 * Outlines are not hit-testable, so painted extents are measured instead.
 *
 * @implements REQ-375
 */
test("zoomed module draws package cards and edge labels above every background or highlight shape @atlas-zoom-no-overlap", async ({ page }, testInfo) => {
  test.setTimeout(240_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await openElementViewByUrl(page, { elementId: "MOD-1", time: "design", media: "image", view: "atlas" });
  const canvas = page.getByTestId("canvas");
  await expect(canvas).toBeVisible({ timeout: 60_000 });
  await expect(canvas).toHaveAttribute("data-layout-state", "ready", { timeout: 60_000 });
  await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 60_000 });

  const module = canvas.getByTestId("element-MOD-1");
  await expect(module).toBeVisible({ timeout: 30_000 });
  if (await module.getAttribute("data-expanded") !== "true") {
    await module.getByRole("button", { name: "Open MOD-1", exact: true }).click();
  }
  await expect(module).toHaveAttribute("data-expanded", "true", { timeout: 30_000 });
  await expect(canvas).toHaveAttribute("data-camera-state", "ready", { timeout: 30_000 });
  await page.evaluate(() => document.fonts.ready);

  const cards = canvas.locator('[data-testid^="group-@view:MOD-1:"][data-expanded="false"]');
  await expect.poll(() => cards.count(), { timeout: 30_000 }).toBeGreaterThan(1);
  let inView = 0;
  for (const card of await cards.all()) {
    if (!await card.isVisible()) continue;
    await expect(card).toHaveAttribute("data-uml-kind", "package");
    await expect(card.locator(".uml-stereotype")).toHaveText("«spec::view»");
    await expect(card.locator(".uml-name")).toBeVisible();
    await expect(card.locator(".uml-count")).toHaveText(/^\d+\s+referenced elements$/);
    await expect(card.getByRole("button", { name: /^Open / })).toHaveText(/Explore package/);
    if (await card.evaluate(el => {
      const r = el.getBoundingClientRect(), box = el.closest('[data-testid="canvas"]')!.getBoundingClientRect();
      return r.left >= box.left && r.top >= box.top && r.right <= box.right && r.bottom <= box.bottom;
    })) inView++;
  }
  expect(inView, "the zoomed module shows several whole package cards").toBeGreaterThan(1);

  const report = await canvas.evaluate((surface, prefix) => {
    const px = (v: string) => parseFloat(v) || 0;
    const alpha = (color: string) => {
      const m = color.match(/[\d.]+/g);
      if (!m) return 0;
      return color.startsWith("color(") ? (m.length > 4 ? Number(m[4]) : 1) : (m.length > 3 ? Number(m[3]) : 1);
    };
    const nodes = [...surface.querySelectorAll<HTMLElement>(".react-flow__node")];
    const order = new Map(nodes.map((n, i) => [n, [px(getComputedStyle(n).zIndex), i] as const]));
    const paintsAbove = (a: HTMLElement, b: HTMLElement) => {
      const [za, ia] = order.get(a)!, [zb, ib] = order.get(b)!;
      return za > zb || (za === zb && ia > ib);
    };
    const painted = (el: Element, node: Element) => {
      for (let at: Element | null = el; at && at !== node.parentElement; at = at.parentElement) {
        const cs = getComputedStyle(at);
        if (px(cs.opacity) === 0 || cs.visibility === "hidden" || cs.display === "none") return false;
      }
      return true;
    };
    type Shape = { kind: string; x: number; y: number; w: number; h: number; ring: number };
    const shapes = (el: HTMLElement): Shape[] => {
      const cs = getComputedStyle(el), r = el.getBoundingClientRect(), out: Shape[] = [];
      if (alpha(cs.backgroundColor) >= .5 && r.width && r.height) out.push({ kind: "background", x: r.x, y: r.y, w: r.width, h: r.height, ring: 0 });
      if (cs.outlineStyle !== "none" && px(cs.outlineWidth) > 0 && alpha(cs.outlineColor) >= .5) {
        // The camera transform scales outlines; offsetWidth is the untransformed size.
        const scale = r.width / (el.offsetWidth || r.width || 1), ring = px(cs.outlineWidth) * scale;
        const grow = px(cs.outlineOffset) * scale + ring;
        out.push({ kind: "outline", x: r.x - grow, y: r.y - grow, w: r.width + 2 * grow, h: r.height + 2 * grow, ring });
      }
      return out;
    };
    const covers = (s: Shape, t: DOMRect) => {
      if (s.x + s.w <= t.x || t.right <= s.x || s.y + s.h <= t.y || t.bottom <= s.y) return false;
      if (s.kind !== "outline") return true;
      // A ring covers the title unless the title lies wholly inside its hole.
      return !(t.x >= s.x + s.ring && t.y >= s.y + s.ring && t.right <= s.x + s.w - s.ring && t.bottom <= s.y + s.h - s.ring);
    };
    const overlaps: Overlap[] = [];
    for (const card of surface.querySelectorAll<HTMLElement>(`[data-testid^="${prefix}"][data-expanded="false"]`)) {
      const own = card.closest<HTMLElement>(".react-flow__node")!;
      const title = card.querySelector(".uml-name")!.getBoundingClientRect();
      for (const node of nodes) {
        const mine = node === own;
        if (!mine && !paintsAbove(node, own)) continue;
        // The card's own glyph is the card; only its node's ring could cover it.
        for (const el of mine ? [node] : [node, ...node.querySelectorAll<HTMLElement>("*")]) {
          if (!painted(el, node)) continue;
          for (const shape of shapes(el)) if (covers(shape, title)) overlaps.push({
            card: card.dataset.testid!, target: "title", by: node.dataset.id ?? "", element: String(el.className), shape: shape.kind,
          });
        }
      }
    }
    const box = surface.getBoundingClientRect();
    const labels = [...document.querySelectorAll<HTMLElement>(".react-flow__edgelabel-renderer .uml-edge-label")].filter(label => {
      const r = label.getBoundingClientRect();
      return r.width > 0 && r.height > 0 && r.left >= box.left && r.top >= box.top && r.right <= box.right && r.bottom <= box.bottom;
    });
    const hiddenLabels = labels.flatMap(label => {
      const r = label.getBoundingClientRect(), top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
      return top && label.contains(top) ? [] : [{ label: label.textContent ?? "", top: top ? String(top.className) : null }];
    });
    return { overlaps, labels: labels.length, hiddenLabels };
  }, "group-@view:MOD-1:");
  await testInfo.attach("atlas-zoom-overlaps", { body: JSON.stringify(report, null, 2), contentType: "application/json" });
  expect(report.overlaps, "no opaque shape is painted over a package card title").toEqual([]);
  expect(report.hiddenLabels, "every edge label in view is drawn on top").toEqual([]);
  await expect(page.locator('.atlas-update-error, .atlas-validation-errors, .toast-error, [data-testid="error-toast"]')).toHaveCount(0);

  const screenshot = testInfo.outputPath("atlas-zoom-no-overlap.png");
  await page.screenshot({ path: screenshot });
  await testInfo.attach("atlas-zoom-no-overlap", { path: screenshot, contentType: "image/png" });
});
