import fs from "node:fs";
import path from "node:path";
import { expect, type Page } from "@playwright/test";
import { test } from "./console-guard.js";
import { mcpCallTool, openElementViewByUrl, openView, readPorts, step, uiLabel } from "./helpers.js";

/**
 * S43 — aspect overview drawn rendering (WID-085) and legibility (WID-086) on
 * the fixture stand: sized, coloured blocks joined by weighted, labelled edges
 * with a legend; methodology display names, no page scrollbar at 1440x900 and
 * text contrast >= 4.5:1.
 *
 * @implements WID-085
 * @implements WID-086
 * @implements WID-128
 * @implements WID-142
 */
const ROOT = '[data-spec-id="WID-081"]';
const NODE = '[data-testid="aspect-overview-node"]';

// WID-142 seeds: COM-546 carries an @implements("<ID>") binding in the fixture's `.code-repo` (the shared index reads the call form only)
// (so it reaches code and is no hole, WID-128) but has no test; its child has neither.
const BOUND_ID = "COM-546";
const HOLE_ID = "AOCT-HOLE-1";
const TESTED_ID = "AOCT-TESTED-1";
const COMPLETE_ID = "AOCT-COMPLETE-1";
const CODE_FILE = path.join(".code-repo", "aoct_seed_impl.py");
const call = async (name: string, args: Record<string, unknown>) =>
  JSON.parse(await mcpCallTool(readPorts().mcpPort, name, args)) as Record<string, unknown>;

test.beforeAll(async () => {
  const { projectDir } = readPorts();
  for (const id of [HOLE_ID, TESTED_ID, COMPLETE_ID, BOUND_ID]) await call("delete_element", { element_id: id, force: true }).catch(() => {});
  fs.writeFileSync(path.join(projectDir, CODE_FILE), `# @implements("${BOUND_ID}")\n# @implements("${COMPLETE_ID}")\ndef aoct_seed():\n    return True\n`);
  for (const args of [
    // A component hangs under a module (methodology hierarchy); MOD-1 is the fixture's module.
    { id: BOUND_ID, title: "Coverage tooltip seed: bound component", parent: "MOD-1" },
    { id: HOLE_ID, title: "Coverage tooltip seed: neither code nor test", parent: BOUND_ID },
    { id: TESTED_ID, title: "Coverage tooltip seed: test only", parent: BOUND_ID },
    { id: COMPLETE_ID, title: "Coverage tooltip seed: code and test", parent: BOUND_ID },
  ]) {
    const result = await call("write_element", {
      project_key: "se", project_path: projectDir, intent: "create", status: "confirmed", derived_from: [],
      aspect: "modules", element_type: "component", ...args,
    });
    expect(result.status, `seed ${args.id}: ${JSON.stringify(result)}`).not.toBe("error");
  }
  for (const id of [TESTED_ID, COMPLETE_ID]) {
    const result = await call("add_relationship", { source_id: id, rel_type: "tested_by", target_id: "TC-1" });
    expect(result.status).not.toBe("error");
  }
  // The held index follows code/changed events, not file writes; the coverage scan rebuilds it,
  // throttled by implements_refresh_min_s, and the tool memoizes a report per (model, code, aspect),
  // so a rescan that hit the throttle is never retried under the same key: vary the aspect per attempt.
  let attempt = 0;
  await expect(async () => {
    await call("coverage_divergence", { aspect: `aoct-rescan-${attempt++}` });
    const answer = await call("code_bindings", { element_id: BOUND_ID });
    const bindings = answer.bindings as unknown[] | undefined;
    expect(bindings?.length ?? 0, JSON.stringify(answer)).toBeGreaterThan(0);
  }).toPass({ timeout: 30_000, intervals: [1_000] });
});

test.afterAll(async () => {
  fs.rmSync(path.join(readPorts().projectDir, CODE_FILE), { force: true });
  for (const id of [HOLE_ID, TESTED_ID, COMPLETE_ID, BOUND_ID]) await call("delete_element", { element_id: id, force: true }).catch(() => {});
});

interface NodeInfo {
  label: string;
  size: number;
  area: number;
  health: string;
  fill: string;
  textFill: string;
}

async function nodeInfos(page: Page): Promise<NodeInfo[]> {
  return page.locator(ROOT).locator(NODE).evaluateAll((els) =>
    els.map((el) => {
      const rect = el.querySelector("rect") as SVGRectElement;
      const text = el.querySelector("text") as SVGTextElement;
      const box = rect.getBoundingClientRect();
      const full = text.textContent ?? "";
      const m = full.match(/\((\d+)\)\s*$/);
      return {
        label: full.replace(/\(\d+\)\s*$/, "").trim(),
        size: m ? Number(m[1]) : -1,
        area: box.width * box.height,
        health: (el.getAttribute("class") ?? "").match(/health-(\w+)/)?.[1] ?? "",
        fill: getComputedStyle(rect).fill,
        textFill: getComputedStyle(text).fill,
      };
    }),
  );
}

function lum(rgb: string): number {
  const [r, g, b] = (rgb.match(/[\d.]+/g) ?? []).slice(0, 3).map((v) => {
    const c = Number(v) / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

test.describe("aspect overview drawn and legible", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page }) => {
    // REQ-206: exercise the overview, not Atlas's Traces representation.
    await openView(page, "overview");
    await expect(page.locator(ROOT)).toBeVisible();
    await expect(page.locator(ROOT).locator(NODE).first()).toBeVisible();
  });

  test("WID-085 node area grows with descendant count @aspect-overview", async ({ page }) => {
    const sized = (await nodeInfos(page)).filter((n) => n.size >= 0);
    const small = sized.reduce((a, b) => (b.size < a.size ? b : a));
    const large = sized.reduce((a, b) => (b.size > a.size ? b : a));
    expect(large.size, "fixture needs nodes with different descendant counts").toBeGreaterThan(small.size);
    expect(large.area).toBeGreaterThan(small.area);
    await step(page, null, "aspect-overview-drawn", { description: "aspect overview drawn as blocks and edges" });
  });

  test("WID-085 fill follows health and a legend is visible @aspect-overview", async ({ page }) => {
    const nodes = await nodeInfos(page);
    const byHealth = new Map(nodes.map((n) => [n.health, n.fill]));
    for (const [health, fill] of byHealth) {
      expect(fill, `${health} fill is not the default button colour`).not.toBe("rgb(239, 239, 239)");
      expect(fill).not.toBe("rgba(0, 0, 0, 0)");
    }
    if (byHealth.has("violated") && byHealth.has("ok")) {
      expect(byHealth.get("violated")).not.toBe(byHealth.get("ok"));
    } else {
      expect(new Set(byHealth.values()).size, "different health states get different fills").toBe(byHealth.size);
    }
    const legend = page.locator('[data-testid="aspect-overview-legend"]');
    await expect(legend).toBeVisible();
    for (const health of byHealth.keys()) {
      await expect(legend).toContainText(health);
    }
  });

  test("WID-085 links are drawn edges labelled with counts, not text rows @aspect-overview", async ({ page }) => {
    const root = page.locator(ROOT);
    const edges = root.locator('[data-testid="aspect-overview-edge"]');
    expect(await edges.count(), "fixture has cross-aspect links").toBeGreaterThan(0);
    const drawn = await edges.evaluateAll((els) =>
      els.map((el) => ({
        hasShape: !!el.querySelector("path, line"),
        label: "",
        width: Number(getComputedStyle(el.querySelector("path, line") as Element).strokeWidth.replace("px", "")),
      })),
    );
    for (const e of drawn) expect(e.hasShape).toBe(true);
    // Labels name the link type with its count and never overlap each other or a node.
    const labels = await root.locator('[data-testid="aspect-overview-edge-label"]').evaluateAll((els) =>
      els.map((el) => {
        const r = el.getBoundingClientRect();
        return { text: (el.textContent ?? "").trim(), l: r.left, r: r.right, t: r.top, b: r.bottom };
      }),
    );
    expect(labels.length).toBeGreaterThan(0);
    for (const l of labels) expect(l.text).toMatch(/^[a-z_]+ ×\d+$/);
    const overlap = (a: { l: number; r: number; t: number; b: number }, c: typeof a) =>
      a.l < c.r && c.l < a.r && a.t < c.b && c.t < a.b;
    labels.forEach((a, i) => labels.slice(i + 1).forEach((c) => expect(overlap(a, c)).toBe(false)));
    const rects = await root.locator(NODE).locator("rect").evaluateAll((els) =>
      els.map((el) => {
        const r = el.getBoundingClientRect();
        return { l: r.left, r: r.right, t: r.top, b: r.bottom };
      }),
    );
    for (const l of labels) for (const n of rects) expect(overlap(l, n)).toBe(false);
    const widths = drawn.map((e) => e.width);
    if (new Set(widths).size > 1) expect(Math.max(...widths)).toBeGreaterThan(Math.min(...widths));
    expect(await root.locator("li").evaluateAll((els) => els.filter((e) => !e.closest('[data-testid="aspect-overview-legend"]')).length)).toBe(0);
  });

  test("WID-128 each aspect shows count, health bar, coverage and the list behind a segment @aspect-overview", async ({ page }) => {
    const rows = page.locator('[data-testid="aspect-health-row"]');
    expect(await rows.count()).toBeGreaterThan(0);
    await expect(rows.first().locator('[data-testid="aspect-health-count"]')).toHaveText(/^\(\d+\)$/);
    await expect(rows.first().locator('[data-testid="aspect-health-code"]')).toContainText("code");
    const seg = page.locator('[data-testid="aspect-health-segment"]').first();
    const n = Number((await seg.textContent())?.trim());
    await seg.click();
    const list = page.locator('[data-testid="aspect-health-list"]');
    await expect(list).toBeVisible();
    await expect(list.locator('[data-testid="aspect-health-list-row"]')).toHaveCount(n);
    await step(page, null, "aspect-overview-segment-list", { description: "element list behind a health bar segment" });
  });

  test("WID-086 labels use display names @aspect-overview", async ({ page }) => {
    for (const n of await nodeInfos(page)) {
      expect(n.label, "node label must not be a machine id").not.toContain("_");
    }
  });

  test("WID-086 aspect label user interface in the tree, overview and chips @aspect-user-interface", async ({ page }, testInfo) => {
    expect(uiLabel("aspect_user_interface")).toBe("🖥️ User Interface");
    const treeLabel = page.locator('[data-aspect-header="user_interface"] .aspect-label');
    await expect(treeLabel).toHaveText("🖥️ User Interface");
    await treeLabel.screenshot({ path: testInfo.outputPath("user-interface-tree.png") });

    const overviewLabel = page.locator(ROOT).locator(`${NODE}[data-aspect="user_interface"]`);
    await expect(overviewLabel).toContainText("User Interface");
    await overviewLabel.screenshot({ path: testInfo.outputPath("user-interface-overview.png") });
    await expect(page.locator("body")).not.toContainText("UI States");

    await openElementViewByUrl(page, { elementId: "UI-1", time: "run", media: "image", view: "lifecycle" });
    const chip = page.locator('.graph-toolbar-chips button').filter({ hasText: "User Interface" });
    await expect(chip).toHaveCount(1);
    await expect(chip).toHaveText("🖥️ User Interface");
    await chip.screenshot({ path: testInfo.outputPath("user-interface-chip.png") });
    await expect(page.locator("body")).not.toContainText("UI States");
  });

  test("WID-086 fits 1440x900 without a page scrollbar @aspect-overview", async ({ page }) => {
    const overflow = await page.evaluate(() => {
      const d = document.documentElement;
      return d.scrollHeight - d.clientHeight;
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });

  test("WID-086 node text contrast is at least 4.5:1 @aspect-overview", async ({ page }) => {
    for (const n of await nodeInfos(page)) {
      expect(contrast(n.fill, n.textFill), `${n.label} on ${n.fill}`).toBeGreaterThanOrEqual(4.5);
    }
  });

  test("WID-142 coverage tile tooltip names the missing part @overview-coverage-tooltip", async ({ page }) => {
    // Keep TC-1 in the model while drilling the modules treemap.
    await openView(page, "overview", { element: "modules" });
    const tile = (id: string) => page.locator(`[data-spec-id="WID-083"] [data-element-id="${id}"]`);
    await tile("MOD-1").click();
    await expect(tile(BOUND_ID)).toHaveAttribute("data-missing", "test");
    await tile(BOUND_ID).click();
    for (const [id, missing] of [[HOLE_ID, "both"], [TESTED_ID, "code"], [COMPLETE_ID, "none"]]) {
      await expect(tile(id)).toHaveAttribute("data-missing", missing);
      await expect(tile(id)).toHaveAttribute("title", new RegExp(`Missing: ${missing === "both" ? "code and test" : missing}$`));
    }
    const cells = page.locator('[data-spec-id="WID-083"] [data-testid="aspect-treemap-cell"]');
    await expect(cells.first()).toBeVisible();
    const seen = await cells.evaluateAll((els) =>
      els.map((el) => ({ title: el.getAttribute("title") ?? "", missing: el.getAttribute("data-missing") })),
    );
    const gaps = seen.filter((c) => c.missing);
    expect(gaps.length, "fixture has tiles missing code or a test").toBeGreaterThan(0);
    for (const c of gaps) {
      const named = c.missing === "both" ? "code and test" : c.missing;
      expect(c.title).toContain(`Missing: ${named}`);
    }
    for (const c of seen.filter((s) => !s.missing)) expect(c.title).not.toContain("Missing:");
    await step(page, null, "overview-coverage-tooltip", { description: "coverage tiles with the missing part in the tooltip" });
  });

  test("WID-142 COM-546 tile is not a hole and a hole tile names both parts @overview-coverage-tooltip", async ({ page }) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => { if (msg.type() === "error") consoleErrors.push(msg.text()); });
    await openView(page, "overview", { element: BOUND_ID });
    const cells = page.locator('[data-spec-id="WID-083"] [data-testid="aspect-treemap-cell"]');
    await expect(cells.first()).toBeVisible();
    // Coverage is the default colouring.
    await expect(page.locator('[data-testid="aspect-treemap-color-by"] button[aria-pressed="true"]')).toHaveText(/coverage/i);

    // The bound element reaches code via its @implements binding: only a test is missing.
    const tile = page.locator(`[data-spec-id="WID-083"] [data-element-id="${BOUND_ID}"]`);
    await expect(tile).toHaveAttribute("data-missing", "test");
    await tile.hover();
    await expect(tile).toHaveAttribute("title", /Missing: test$/);
    await step(page, null, "overview-coverage-com-546", { description: "COM-546 tile hovered in Coverage mode" });

    // Its child has neither code nor test; the tooltip names both.
    await tile.click();
    const hole = page.locator(`[data-spec-id="WID-083"] [data-element-id="${HOLE_ID}"]`);
    await expect(hole).toHaveAttribute("data-missing", "both");
    await hole.hover();
    await expect(hole).toHaveAttribute("title", /Missing: code and test$/);
    await step(page, null, "overview-coverage-hole", { description: "tile with neither code nor test hovered" });
    expect(consoleErrors, "no console error").toEqual([]);
    await expect(page.locator('[role="alert"]:not(#__next-route-announcer__), .toast-error, [data-testid="error-toast"]')).toHaveCount(0);
  });
});
