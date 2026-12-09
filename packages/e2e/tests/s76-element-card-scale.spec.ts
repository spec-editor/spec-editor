import { expect, type Page, type Route } from "@playwright/test";
import { test } from "./console-guard.js";
import { openElementViewByUrl, readPorts, step } from "./helpers.js";

/**
 * S76 — the element card is one component with one scale: the same card root in
 * the main column, the right panel and the Delivery inspector; base text 13 px,
 * line height 1.5, 16 px between sections; no emoji; text contrast at least
 * 4.5:1; a two-column body from 960 px of the card's width. Screenshots of a
 * requirement, a host and a source in both themes at 1280 and 960 px are
 * compared with their baselines (refresh: `--update-snapshots`, SRC-163).
 *
 * @implements WID-115
 */
const TS = "2026-10-12T10:00:00Z";
const base = {
  available: true,
  status: "reviewed",
  tags: ["ui"],
  derived_from: ["SRC-900"],
  titles: { "SRC-900": "Owner review of the element card", "MOD-900": "Frontend", "COM-900": "Card component" },
  last_change: { ts: TS, agent: "analyst" },
  changes: [{ ts: TS, agent: "analyst" }],
  analysis: { source: "SRC-900", analyst: "analyst", ts: TS },
  kernel_attributes: [],
  attribute_fields: [],
  attributes: {},
  acceptance: [],
  relationships: {},
  relationship_labels: {},
  own: { plan: null, tasks: [], verify: [], deploy: null, open_questions: 0 },
};

const CARDS: Record<string, Record<string, unknown>> = {
  "REQ-900": {
    ...base,
    title: "The element card keeps one typography scale",
    aspect: "non_functional",
    element_type: "requirement",
    parent: "MOD-900",
    content: "The card uses one scale.\n\n- base text 13 px\n- titles 20/15/13 px\n\n**AS-IS.** Sections were bare headings.\n\n**TO-BE.** Sections are panels with a count.",
    attributes: { metric: "contrast", target_value: 4.5 },
    attribute_fields: [
      { name: "metric", label: "Metric", type: "string" },
      { name: "target_value", label: "Target value", type: "number" },
    ],
    acceptance: [
      { id: "AC-1", kind: "deterministic", expected: "The scale test exits 0", command: "run.sh" },
      { id: "AC-2", kind: "judge", expected: "The card reads the same in both themes" },
    ],
    relationships: { implemented_by: [{ target: "COM-900", suspect: true }] },
    relationship_labels: { implemented_by: "Implemented by" },
    own: {
      plan: { plan_id: "PLAN-REQ-900-0a1b2c3d", status: "in_progress" },
      tasks: [
        { task_id: "PLAN-REQ-900-0a1b2c3d::T1", status: "done", number: "T1", goal: "Restyle the header" },
        { task_id: "PLAN-REQ-900-0a1b2c3d::T2", status: "running", number: "T2", goal: "Restyle the sections", fix_rounds: 1 },
      ],
      verify: [{ criterion: "AC-1", result: "passed", ts: TS, run_id: "run-900" }],
      deploy: { state: "pending", host: "HOST-900", revision: 7 },
      open_questions: 2,
    },
  },
  "HOST-900": {
    ...base,
    title: "Local stand",
    aspect: "implementation",
    element_type: "host",
    content: "The stand the owner runs on the workstation.",
    attributes: { kind: "local", mcp_port: 3081 },
    attribute_fields: [
      { name: "kind", label: "Kind", type: "string" },
      { name: "mcp_port", label: "MCP port of the stand", type: "number" },
      { name: "base_url", label: "Base URL", type: "string" },
    ],
  },
  "SRC-900": {
    ...base,
    title: "Owner review of the element card",
    aspect: "sources",
    element_type: "source",
    derived_from: [],
    analysis: null,
    content: "Owner review.\n\n| Item | Today |\n| --- | --- |\n| Title | 16 px |\n| Status | colour only |",
  },
};

async function mockCards(page: Page) { await mockCycleCapability(page);
  await page.route("**/mcp", async (route: Route) => {
    let body: { id?: number; params?: { name?: string; arguments?: { element_id?: string } } } | undefined;
    try {
      body = route.request().postDataJSON();
    } catch {
      body = undefined;
    }
    const card = CARDS[body?.params?.arguments?.element_id ?? ""];
    const name = body?.params?.name;
    if (!card || (name !== "load_card" && name !== "code_bindings")) return route.continue();
    const result = name === "load_card" ? card : { bindings: [] };
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ jsonrpc: "2.0", id: body?.id, result: { content: [{ type: "text", text: JSON.stringify(result) }] } }),
    });
  });
}

/** Text of the card whose contrast against its effective background is below `min`. */
async function lowContrast(page: Page, min: number): Promise<string[]> {
  return page.evaluate((min) => {
    type Rgba = [number, number, number, number];
    const parse = (c: string): Rgba => {
      const m = c.match(/rgba?\(([^)]+)\)/);
      if (!m) return [0, 0, 0, 0];
      const p = m[1].split(/[ ,/]+/).filter(Boolean).map(Number);
      return [p[0], p[1], p[2], p.length > 3 ? p[3] : 1];
    };
    const lum = ([r, g, b]: Rgba) => {
      const f = (v: number) => {
        const s = v / 255;
        return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
      };
      return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
    };
    const over = (top: Rgba, under: Rgba): Rgba => [0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])).concat(1) as Rgba;
    const background = (el: Element): Rgba => {
      const layers: Rgba[] = [];
      for (let n: Element | null = el; n; n = n.parentElement) {
        const c = parse(getComputedStyle(n).backgroundColor);
        if (c[3] > 0) layers.push(c);
        if (c[3] === 1) break;
      }
      return layers.reduceRight((under, l) => over(l, under), [255, 255, 255, 1] as Rgba);
    };
    const bad: string[] = [];
    const card = document.querySelector('[data-element-card="main"]')!;
    const walker = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const el = node.parentElement;
      if (!node.textContent?.trim() || !el || el.closest(":disabled") || el.getClientRects().length === 0) continue;
      const bg = background(el);
      const [a, b] = [lum(over(parse(getComputedStyle(el).color), bg)), lum(bg)];
      const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
      if (ratio < min) bad.push(`${node.textContent.trim().slice(0, 40)} (${ratio.toFixed(2)})`);
    }
    return bad;
  }, min);
}

test("S76 one card root in the main column, the right panel and the Delivery inspector @element-card-scale", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockCards(page);
  const ports = readPorts();

  // `?element=` alone keeps the stored view (design × text here; a fresh profile starts on
  // the Inbox): the card in the main column. CON-131: one card per address, so the right
  // panel is not mounted next to it.
  await openElementViewByUrl(page, { elementId: "REQ-900", time: "design", media: "text", viewTestId: "element-design-text" });
  await page.goto(`${ports.baseUrl}?element=REQ-900`, { waitUntil: "load", timeout: 90_000 });
  const main = page.locator('[data-element-card="main"]');
  const panel = page.locator('.panel-right [data-element-card="panel"]');
  await expect(main.getByTestId("design-header-status")).toBeVisible({ timeout: 20_000 });
  await expect(main).toHaveCount(1);
  await expect(panel).toHaveCount(0);
  const sections = ["description", "attributes", "acceptance", "delivery", "relationships", "provenance"];
  await expect(main).toHaveAttribute("data-testid", "element-design-text");
  expect(await main.locator("[data-card-section]").evaluateAll((els) => els.map((e) => e.getAttribute("data-card-section")))).toEqual(sections);
  // No second element-detail component renders the element.
  await expect(page.locator(".detail-header, .detail-section")).toHaveCount(0);
  // REQ-239: every card root is the element card WID-079 (SCR-007 is deprecated).
  expect(await page.locator('[data-element-card][data-spec-id="WID-079"]').count()).toBe(await page.locator("[data-element-card]").count());
  await step(page, null, "element-card-main");

  // On another address (design × dynamic) the same card opens in the right panel; Esc closes it.
  await page.getByRole("tab", { name: "Dynamic" }).click();
  await expect(panel.getByTestId("design-header-status")).toBeVisible({ timeout: 20_000 });
  await expect(panel).toHaveCount(1);
  await expect(panel).toHaveAttribute("data-testid", "element-design-text");
  expect(await panel.locator("[data-card-section]").evaluateAll((els) => els.map((e) => e.getAttribute("data-card-section")))).toEqual(sections);
  await step(page, null, "element-card-panel");
  await page.keyboard.press("Escape");
  await expect(page.locator(".panel-right")).toHaveCount(0);

  // The Delivery inspector shows an element with the same card, Delivery expanded.
  await page.goto(`${ports.baseUrl}?time=design&media=dynamic&window=24h`, { waitUntil: "load", timeout: 90_000 });
  await page.getByRole("tab", { name: "Delivery" }).or(page.getByRole("button", { name: "Delivery" })).first().click();
  const tab = page.locator('[data-spec-id="WID-084"][data-testid="view-delivery"]');
  await expect(tab.locator("article.card").first()).toBeVisible({ timeout: 15_000 });
  await tab.locator("article.card").first().getByTestId("element-link").first().click();
  const inspector = page.locator('.panel-right [data-element-card="inspector"]');
  await expect(inspector.getByTestId("design-header-status")).toBeVisible({ timeout: 15_000 });
  await expect(inspector).toHaveCount(1);
  await expect(inspector.locator('[data-card-section="delivery"]')).toHaveAttribute("data-collapsed", "false");
  await expect(page.locator(".detail-header, .detail-section")).toHaveCount(0);
  await step(page, null, "element-card-delivery-inspector");
});

for (const scheme of ["light", "dark"] as const) {
  for (const width of [1280, 960]) {
    for (const id of Object.keys(CARDS)) {
      test(`S76 element card scale ${id} ${scheme} ${width} @element-card-scale`, async ({ page }) => {
        await page.setViewportSize({ width, height: 900 });
        await page.emulateMedia({ colorScheme: scheme });
        await mockCards(page);
        await openElementViewByUrl(page, { elementId: id, time: "design", media: "text", viewTestId: "element-design-text" });
        const card = page.locator('[data-element-card="main"]');
        await expect(card.getByTestId("design-header-status")).toBeVisible();
        await expect(card.getByTestId("code-empty")).toBeVisible();
        // A plugin section still reading its own data would change the card's height.
        await expect(card.locator(".loading-state")).toHaveCount(0);

        // One scale: base text 13 px, line height 1.5, 16 px between sections.
        const scale = await card.evaluate((el) => {
          const px = (e: Element | null, prop: string) => (e ? getComputedStyle(e).getPropertyValue(prop) : "");
          const body = el.querySelector(".element-design-text-body");
          return {
            font: px(el, "font-size"),
            line: px(el, "line-height"),
            gap: px(body, "row-gap"),
            title: `${px(el.querySelector(".element-design-text-title"), "font-size")}/${px(el.querySelector(".element-design-text-title"), "font-weight")}`,
            section: `${px(el.querySelector(".element-design-text-panel h4"), "font-size")}/${px(el.querySelector(".element-design-text-panel h4"), "font-weight")}`,
            columns: px(body, "grid-template-columns").trim().split(/\s+/).length,
            width: el.getBoundingClientRect().width,
          };
        });
        expect(scale.font).toBe("13px");
        expect(scale.line).toBe("19.5px");
        expect(scale.gap).toBe("16px");
        expect(scale.title).toBe("20px/600");
        expect(scale.section).toBe("13px/600");
        // Two columns from 960 px of the card's width, one below.
        expect(scale.columns).toBe(scale.width >= 960 ? 2 : 1);

        // No emoji is used as an icon; every chip carries a text label.
        expect(await card.innerText()).not.toMatch(/\p{Extended_Pictographic}/u);
        for (const text of await card.locator(".element-design-text-chip").allInnerTexts()) expect(text.trim()).not.toBe("");
        expect(await lowContrast(page, 4.5), "text below 4.5:1").toEqual([]);

        await step(page, null, `element-card-scale-${id}-${scheme}-${width}`);
        // Follows CON-157: a source card also shows its checklist under the header,
        // so the SRC-900 references include the checklist block.
        await expect(card).toHaveScreenshot(`element-card-${id}-${scheme}-${width}.png`, {
          mask: [card.locator("time")],
          maxDiffPixelRatio: 0.02,
          animations: "disabled",
        });
      });
    }
  }
}

/** The cycle plugin as `/capabilities` reports it: a manifest and an entry with a no-op register (CON-147). */
const CYCLE_ENTRY = `data:text/javascript,${encodeURIComponent("export default function register() {}")}`;
const CYCLE_MANIFEST = `data:application/json,${encodeURIComponent(JSON.stringify({ name: "cycle", version: "1.0.0", entry: CYCLE_ENTRY }))}`;

/** @implements CON-147 — the Delivery section is shown with the cycle plugin capability. */
async function mockCycleCapability(page: Page) {
  await page.route("**/capabilities", (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: { "access-control-allow-origin": "*" },
      body: JSON.stringify({ core: { version: "1.4.0" }, plugins: [{ name: "cycle", version: "1.0.0", features: ["delivery"], ui: { manifest_url: CYCLE_MANIFEST } }] }),
    }),
  );
}

/** The OSS profile as `/capabilities` reports it: the core alone, no cycle plugin (CON-147). */
async function mockOssCapabilities(page: Page) {
  await page.route("**/capabilities", (route: Route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      headers: { "access-control-allow-origin": "*" },
      body: JSON.stringify({ core: { version: "1.4.0" }, plugins: [] }),
    }),
  );
}

/** @implements CON-147 — in the OSS profile the card has no Delivery section; the others keep their order. */
test("S76 OSS profile: no Delivery section on the card @element-card-no-delivery-oss", async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await mockCards(page);
  await mockOssCapabilities(page); // registered last, so it wins over the cycle mock
  const ports = readPorts();
  const sections = ["description", "attributes", "acceptance", "relationships", "provenance"];
  const order = (loc: ReturnType<Page["locator"]>) => loc.locator("[data-card-section]").evaluateAll((els) => els.map((e) => e.getAttribute("data-card-section")));

  // Main column.
  await openElementViewByUrl(page, { elementId: "REQ-900", time: "design", media: "text", viewTestId: "element-design-text" });
  const main = page.locator('[data-element-card="main"]');
  await expect(main.getByTestId("design-header-status")).toBeVisible({ timeout: 20_000 });
  await expect(main.locator('[data-card-section="delivery"], [data-testid="design-delivery"]')).toHaveCount(0);
  expect(await order(main)).toEqual(sections);

  // Right panel (design × dynamic).
  await page.getByRole("tab", { name: "Dynamic" }).click();
  const panel = page.locator('.panel-right [data-element-card="panel"]');
  // The OSS Interaction view may bring its own inspector instead of the card panel.
  await expect(page.getByRole("tab", { name: "Dynamic" })).toHaveAttribute("aria-selected", "true");
  if (await panel.getByTestId("design-header-status").waitFor({ timeout: 5_000 }).then(() => true, () => false)) {
    expect(await order(panel)).toEqual(sections);
  }
  await expect(page.locator('[data-card-section="delivery"], [data-testid="design-delivery"]')).toHaveCount(0);
  await page.keyboard.press("Escape");

  // Delivery inspector: the Delivery view is the plugin's, so without it no card anywhere has the section.
  await page.goto(`${ports.baseUrl}?element=REQ-900&time=design&media=dynamic&view=delivery&window=24h`, { waitUntil: "load", timeout: 90_000 });
  const inspector = page.locator('[data-element-card="inspector"]');
  if (await inspector.count()) expect(await order(inspector)).toEqual(sections);
  await expect(page.locator('[data-card-section="delivery"], [data-testid="design-delivery"]')).toHaveCount(0);
  await step(page, null, "element-card-no-delivery-oss");
});
