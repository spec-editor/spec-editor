// @vitest-environment jsdom
/**
 * @implements CON-088
 * @implements CON-219
 * @implements CON-220
 * @implements CON-221
 * @implements WID-143 — delivery cards show the element id, title and lane state.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

const callToolJson = vi.fn();
const mcpClient = { callToolJson };
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mcpClient }));

import { journalReloadChannel } from "@/mcp/journalReloadChannel";
import { CardColumns, cardFreshnessTier } from "../DeliveryColumns";
import { DeliveryBoard, formatStageTime, stageLabel } from "../DeliveryBoard";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function renderCard(title?: string) {
  return renderToStaticMarkup(
    <CardColumns
      columns={[
        {
          id: "dev",
          title: "Dev",
          count: 1,
          cards: [{ id: "REQ-1", title, whereNow: "coding now" }],
        },
      ]}
    />,
  );
}

function readGlobalsCss(): string {
  return readFileSync(join(__dirname, "../../../styles/globals.css"), "utf8");
}

function extractCssBlock(css: string, pattern: RegExp): string {
  const m = pattern.exec(css);
  expect(m, `missing CSS block for ${pattern}`).not.toBeNull();
  const openIdx = (m!.index ?? 0) + m![0].lastIndexOf("{");
  let depth = 0;
  for (let i = openIdx; i < css.length; i++) {
    if (css[i] === "{") depth++;
    else if (css[i] === "}") {
      depth--;
      if (depth === 0) return css.slice(openIdx + 1, i);
    }
  }
  throw new Error(`unclosed CSS block for ${pattern}`);
}

function readCssToken(block: string, name: string): string {
  const m = new RegExp(`${name}\\s*:\\s*([^;]+);`).exec(block);
  expect(m, `missing token ${name}`).not.toBeNull();
  return m![1].trim();
}

describe("delivery card content", () => {
  it("shows the element ticker and title in the header and lane state in the body", () => {
    const html = renderCard("Login form");
    const head = html.match(/<header[^>]*>.*?<\/header>/)![0];
    expect(head).toContain('data-testid="element-link"');
    expect(head).toContain(">REQ-1<");
    expect(head).toContain("Login form");
    expect(head).not.toContain("coding now");
    expect(html).toContain('data-testid="delivery-lane-state">coding now</div>');
    expect(html).not.toContain('data-testid="delivery-where-now"');
  });

  it("renders cards without a title", () => {
    const html = renderCard();
    expect(html).toContain(">REQ-1<");
    expect(html).not.toContain('class="card-title"');
    expect(html).toContain("coding now");
  });

  /** @implements REQ-403 */
  it("never clips the card", () => {
    const card = renderCard("Login form").match(/<article[^>]*>/)![0];
    expect(card).not.toContain("max-height");
    expect(card).not.toContain("overflow:hidden");
  });

  /** @implements WID-084.render_delivery_board */
  it("renders flow stage and time in stage when provided", () => {
    const html = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "MOD-1",
                title: "Payment module",
                whereNow: "Running",
                stage: stageLabel("waiting_for_verification"),
                timeInStage: formatStageTime(500),
              },
            ],
          },
        ]}
      />,
    );
    expect(html).toContain('data-testid="delivery-stage">Waiting for verification</span>');
    expect(html).toContain('data-testid="delivery-time-in-stage">8 min 20 s</span>');
  });

  /** @implements WID-084 */
  it("renders source ticker, last event and card menu actions when provided", () => {
    const html = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "MOD-1",
                source: "SRC-BUG-1",
                title: "Payment module",
                whereNow: "Running",
                lastEvent: "task/started",
                actions: <button type="button" data-testid="delivery-action-replan">Re-plan</button>,
              },
            ],
          },
        ]}
      />,
    );
    expect(html).toContain(">MOD-1<");
    expect(html).toContain(">SRC-BUG-1<");
    expect(html).toContain('data-testid="delivery-last-event">task/started</span>');
    expect(html).toContain('class="card-menu"');
    expect(html).toContain('data-testid="delivery-action-replan">Re-plan</button>');
  });

  /**
   * @implements CON-219
   * @implements CON-219.render_delivery_reduced_motion
   */
  it("prefers-reduced-motion", () => {
    const css = readFileSync(join(__dirname, "../../../styles/globals.css"), "utf8");
    const blocks: string[] = [];
    const headerRe = /@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{/g;
    for (const match of css.matchAll(headerRe)) {
      const openIdx = (match.index ?? 0) + match[0].length - 1;
      let depth = 0;
      for (let i = openIdx; i < css.length; i++) {
        if (css[i] === "{") depth++;
        else if (css[i] === "}") {
          depth--;
          if (depth === 0) {
            blocks.push(css.slice(openIdx + 1, i));
            break;
          }
        }
      }
    }
    expect(blocks.length).toBeGreaterThan(0);
    const reducedMotionCss = blocks.join("\n");

    // Covers Delivery Board, CardColumns, and Delivery Features freshness/time-in-lane/spotlight visuals.
    expect(reducedMotionCss).toContain(".delivery-board");
    expect(reducedMotionCss).toContain(".card-columns");
    expect(reducedMotionCss).toContain('[data-testid="delivery-features"]');
    expect(reducedMotionCss).toContain(".card-freshness-dot");
    expect(reducedMotionCss).toContain(".card--lane-moved");
    expect(reducedMotionCss).toContain(".card-time-in-lane");
    expect(reducedMotionCss).toContain(".features-freshness-dot");
    expect(reducedMotionCss).toContain(".features-mover-pill");
    expect(reducedMotionCss).toContain(".features-progress-bar");
    expect(reducedMotionCss).toContain(".features-stage-minibar");
    expect(reducedMotionCss).toContain(".features-stage-minibar-tip");
    expect(reducedMotionCss).toContain(".features-stage-minibar-segment--active::after");

    // Disables keyframe animations and CSS transitions.
    expect(reducedMotionCss).toMatch(/animation\s*:\s*none\b/);
    expect(reducedMotionCss).toMatch(/transition\s*:\s*none\b/);

    // Preserves static indicator legibility without hiding elements.
    expect(reducedMotionCss).not.toMatch(/display\s*:\s*none\b/);
    expect(reducedMotionCss).not.toMatch(/visibility\s*:\s*hidden\b/);
    expect(reducedMotionCss).not.toMatch(/opacity\s*:\s*0\s*[;!]/);

    const html = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 1,
            cards: [
              {
                id: "MOD-1",
                title: "Payment module",
                whereNow: "Running",
                stage: stageLabel("coding"),
                timeInStage: formatStageTime(120),
                timeInStageSec: 120,
                isOverBudget: true,
              },
            ],
          },
        ]}
      />,
    );
    expect(html).toContain('data-testid="delivery-flow-stage"');
    expect(html).toContain('data-over-budget="true"');
    expect(html).toContain('data-freshness="fresh"');
    expect(html).toContain('data-testid="delivery-freshness-dot"');
    expect(html).toContain('data-testid="delivery-stage">Coding</span>');
    expect(html).toContain('data-testid="delivery-time-in-stage">2 min</span>');
  });

  afterEach(() => {
    journalReloadChannel.reset();
    vi.useRealTimers();
    callToolJson.mockReset();
  });

  /**
   * @implements CON-220
   * @implements CON-220.render_card_freshness
   */
  it("card freshness", async () => {
    // 1. Freshness tier boundary classification: < 15m (E7), 15m – 2h (E8), 2h – 12h (E9), > 12h (E10).
    expect(cardFreshnessTier(0)).toBe("fresh");
    expect(cardFreshnessTier(45)).toBe("fresh");
    expect(cardFreshnessTier(15 * 60 - 1)).toBe("fresh");
    expect(cardFreshnessTier(15 * 60)).toBe("neutral");
    expect(cardFreshnessTier(2 * 3600 - 1)).toBe("neutral");
    expect(cardFreshnessTier(2 * 3600)).toBe("warm");
    expect(cardFreshnessTier(12 * 3600)).toBe("warm");
    expect(cardFreshnessTier(12 * 3600 + 1)).toBe("stale");

    // 2. CardColumns renders all four tiers, breathing dot ('• <age>') only for < 15m, and lane-move marker.
    const staticHtml = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 4,
            cards: [
              {
                id: "MOD-FRESH",
                title: "Fresh card",
                whereNow: "Running",
                stage: stageLabel("coding"),
                timeInStage: formatStageTime(45),
                timeInStageSec: 45,
              },
              {
                id: "MOD-NEUTRAL",
                title: "Neutral card",
                whereNow: "Running",
                stage: stageLabel("coding"),
                timeInStage: formatStageTime(1800),
                timeInStageSec: 1800,
              },
              {
                id: "MOD-WARM",
                title: "Warm card",
                whereNow: "Running",
                stage: stageLabel("coding"),
                timeInStage: formatStageTime(14400),
                timeInStageSec: 14400,
              },
              {
                id: "MOD-STALE",
                title: "Stale card",
                whereNow: "Waiting",
                stage: stageLabel("coding"),
                timeInStage: formatStageTime(50000),
                timeInStageSec: 50000,
                laneMoved: true,
              },
            ],
          },
        ]}
      />,
    );

    const container = document.createElement("div");
    container.innerHTML = staticHtml;

    const freshArticle = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find((el) =>
      el.textContent?.includes("MOD-FRESH"),
    )!;
    expect(freshArticle.classList.contains("card--freshness-fresh")).toBe(true);
    expect(freshArticle.getAttribute("data-freshness")).toBe("fresh");
    const dot = freshArticle.querySelector('[data-testid="delivery-freshness-dot"]');
    expect(dot).not.toBeNull();
    expect(dot?.classList.contains("card-freshness-dot")).toBe(true);
    expect(dot?.textContent).toBe("• 45 s");
    expect(freshArticle.classList.contains("card--lane-moved")).toBe(false);

    const neutralArticle = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find((el) =>
      el.textContent?.includes("MOD-NEUTRAL"),
    )!;
    expect(neutralArticle.classList.contains("card--freshness-neutral")).toBe(true);
    expect(neutralArticle.getAttribute("data-freshness")).toBe("neutral");
    expect(neutralArticle.querySelector('[data-testid="delivery-freshness-dot"]')).toBeNull();

    const warmArticle = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find((el) =>
      el.textContent?.includes("MOD-WARM"),
    )!;
    expect(warmArticle.classList.contains("card--freshness-warm")).toBe(true);
    expect(warmArticle.getAttribute("data-freshness")).toBe("warm");
    expect(warmArticle.querySelector('[data-testid="delivery-freshness-dot"]')).toBeNull();

    const staleArticle = [...container.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find((el) =>
      el.textContent?.includes("MOD-STALE"),
    )!;
    expect(staleArticle.classList.contains("card--freshness-stale")).toBe(true);
    expect(staleArticle.getAttribute("data-freshness")).toBe("stale");
    expect(staleArticle.querySelector('[data-testid="delivery-freshness-dot"]')).toBeNull();
    expect(staleArticle.classList.contains("card--lane-moved")).toBe(true);
    expect(staleArticle.getAttribute("data-lane-moved")).toBe("true");

    // 3. DeliveryBoard subscribes to journalReloadChannel SSE refreshes and flags cards moved to a different lane (E11).
    vi.useFakeTimers();
    let payloadVersion = 0;
    const payloads = [
      {
        available: true,
        window: "24h",
        lanes: [
          {
            lane: "analysis",
            count: 1,
            rows: [
              {
                element: "SRC-1",
                source: "SRC-1",
                plan: null,
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "analysis", time_in_stage_s: 120 },
              },
            ],
          },
          {
            lane: "coding",
            count: 1,
            rows: [
              {
                element: "MOD-1",
                source: "SRC-1",
                plan: "PLAN-1",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "coding", time_in_stage_s: 3600 },
              },
            ],
          },
        ],
      },
      {
        available: true,
        window: "24h",
        lanes: [
          {
            lane: "analysis",
            count: 1,
            rows: [
              {
                element: "SRC-1",
                source: "SRC-1",
                plan: null,
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "analysis", time_in_stage_s: 180 },
              },
            ],
          },
          {
            lane: "testing",
            count: 1,
            rows: [
              {
                element: "MOD-1",
                source: "SRC-1",
                plan: "PLAN-1",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "testing", time_in_stage_s: 10 },
              },
            ],
          },
        ],
      },
      {
        available: true,
        window: "24h",
        lanes: [
          {
            lane: "analysis",
            count: 1,
            rows: [
              {
                element: "SRC-1",
                source: "SRC-1",
                plan: null,
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "analysis", time_in_stage_s: 240 },
              },
            ],
          },
          {
            lane: "testing",
            count: 1,
            rows: [
              {
                element: "MOD-1",
                source: "SRC-1",
                plan: "PLAN-1",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "testing", time_in_stage_s: 35 },
              },
            ],
          },
        ],
      },
    ];

    callToolJson.mockImplementation(async (tool: string) => {
      if (tool === "delivery_board") {
        const current = payloads[Math.min(payloadVersion, payloads.length - 1)];
        payloadVersion += 1;
        return current;
      }
      return {};
    });

    const mountNode = document.createElement("div");
    document.body.appendChild(mountNode);
    const root = createRoot(mountNode);
    try {
      await act(async () => {
        root.render(<DeliveryBoard window="24h" />);
        await Promise.resolve();
      });
      await act(async () => {
        await Promise.resolve();
      });

      const findCard = (lane: string, id: string) =>
        [...mountNode.querySelectorAll<HTMLElement>(`[data-testid="delivery-lane-${lane}"] [data-testid="delivery-row"]`)].find(
          (el) => el.querySelector("strong")?.textContent === id,
        );

      // Initial render: no card is marked as lane-moved; freshness tiers and < 15m breathing dot are applied.
      const initialSrc = findCard("analysis", "SRC-1")!;
      const initialMod = findCard("coding", "MOD-1")!;
      expect(initialSrc).toBeDefined();
      expect(initialMod).toBeDefined();
      expect(initialSrc.classList.contains("card--freshness-fresh")).toBe(true);
      expect(initialSrc.querySelector('[data-testid="delivery-freshness-dot"]')?.textContent).toBe("• 2 min");
      expect(initialSrc.classList.contains("card--lane-moved")).toBe(false);
      expect(initialMod.classList.contains("card--freshness-neutral")).toBe(true);
      expect(initialMod.classList.contains("card--lane-moved")).toBe(false);

      // First SSE refresh: MOD-1 moves from coding -> testing (flagged), SRC-1 stays in analysis (not flagged).
      await act(async () => {
        journalReloadChannel.notify({ kind: "delivery/updated" });
        await vi.advanceTimersByTimeAsync(2500);
        await Promise.resolve();
      });

      expect(findCard("coding", "MOD-1")).toBeUndefined();
      const movedMod = findCard("testing", "MOD-1")!;
      const stayedSrc = findCard("analysis", "SRC-1")!;
      expect(movedMod).toBeDefined();
      expect(movedMod.classList.contains("card--lane-moved")).toBe(true);
      expect(movedMod.getAttribute("data-lane-moved")).toBe("true");
      expect(movedMod.classList.contains("card--freshness-fresh")).toBe(true);
      expect(movedMod.querySelector('[data-testid="delivery-freshness-dot"]')?.textContent).toBe("• 10 s");
      expect(stayedSrc.classList.contains("card--lane-moved")).toBe(false);

      // Second SSE refresh with no lane changes clears the single lane-move flash marker.
      await act(async () => {
        journalReloadChannel.notify({ kind: "delivery/updated" });
        await vi.advanceTimersByTimeAsync(2500);
        await Promise.resolve();
      });

      const settledMod = findCard("testing", "MOD-1")!;
      expect(settledMod.classList.contains("card--lane-moved")).toBe(false);
      expect(settledMod.getAttribute("data-lane-moved")).toBeNull();
    } finally {
      act(() => root.unmount());
      mountNode.remove();
    }
  });

  // @implements CON-221
  // @implements CON-221.style_card_freshness
  it("freshness tier borders and breathing dot", () => {
    // @implements CON-221.style_card_freshness — border tokens/rules (E7-E10) and < 15m breathing dot (E7)
    const css = readGlobalsCss();
    const parseHexRgb = (hex: string): [number, number, number] => {
      const h = hex.trim().replace(/^#/, "");
      const full = h.length === 3 ? h.split("").map((c) => c + c).join("") : h;
      return [
        Number.parseInt(full.slice(0, 2), 16),
        Number.parseInt(full.slice(2, 4), 16),
        Number.parseInt(full.slice(4, 6), 16),
      ];
    };

    const themes = [
      extractCssBlock(css, /(?:^|\n):root\s*\{/),
      extractCssBlock(css, /@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{/),
      extractCssBlock(css, /\[data-theme="dark"\]\s*\{/),
      extractCssBlock(css, /\[data-theme="light"\]\s*\{/),
    ];
    for (const block of themes) {
      const fresh = readCssToken(block, "--freshness-fresh");
      const neutral = readCssToken(block, "--freshness-neutral");
      const warm = readCssToken(block, "--freshness-warm");
      const stale = readCssToken(block, "--freshness-stale");
      expect(new Set([fresh, neutral, warm, stale]).size).toBe(4);

      const [fr, fg, fb] = parseHexRgb(fresh);
      expect(Math.max(fg, fb)).toBeGreaterThan(fr + 40); // E7: < 15m emerald/cyan
      const [nr, ng, nb] = parseHexRgb(neutral);
      expect(Math.max(nr, ng, nb) - Math.min(nr, ng, nb)).toBeLessThan(60); // E8: 15m-2h neutral subtle
      const [wr, wg, wb] = parseHexRgb(warm);
      expect(wr).toBeGreaterThan(wg);
      expect(wg).toBeGreaterThan(wb); // E9: 2h-12h warm amber
      const [sr, sg, sb] = parseHexRgb(stale);
      expect(sr).toBeGreaterThan(sg + 60);
      expect(sr).toBeGreaterThan(sb + 60); // E10: > 12h coral/red
    }

    const freshRule = extractCssBlock(css, /\.card--freshness-fresh\s*\{/);
    const neutralRule = extractCssBlock(css, /\.card--freshness-neutral\s*\{/);
    const warmRule = extractCssBlock(css, /\.card--freshness-warm\s*\{/);
    const staleRule = extractCssBlock(css, /\.card--freshness-stale\s*\{/);
    expect(freshRule).toMatch(/border-left\s*:\s*3px\s+solid\s+var\(--freshness-fresh\)/);
    expect(neutralRule).toMatch(/border-color\s*:\s*var\(--border-subtle\)/);
    expect(neutralRule).toMatch(/border-left\s*:\s*3px\s+solid\s+var\(--freshness-neutral\)/);
    expect(warmRule).toMatch(/border-left\s*:\s*3px\s+solid\s+var\(--freshness-warm\)/);
    expect(staleRule).toMatch(/border-left\s*:\s*3px\s+solid\s+var\(--freshness-stale\)/);
    for (const rule of [freshRule, neutralRule, warmRule, staleRule]) {
      expect(rule).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    }

    const dotRule = extractCssBlock(css, /\.card-freshness-dot[^{]*\{/);
    expect(dotRule).toContain("var(--freshness-fresh)");
    const dotAnim = /animation\s*:\s*([\w-]+)\s+([\d.]+)s\b[^;]*\binfinite\b/.exec(dotRule);
    expect(dotAnim).not.toBeNull();
    const breatheKf = extractCssBlock(css, new RegExp(`@keyframes\\s+${dotAnim![1]}\\s*\\{`));
    expect(breatheKf).toMatch(/\bopacity\s*:/);
    expect(breatheKf).not.toMatch(/opacity\s*:\s*0\s*[;}]/);
    expect(breatheKf).not.toMatch(/\b(?:width|height|padding|margin|border-width|top|left|right|bottom)\s*:/);

    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "coding",
            title: "Coding",
            count: 4,
            cards: [
              { id: "MOD-1", title: "Fresh", whereNow: "Running", timeInStageSec: 60 },
              { id: "MOD-2", title: "Neutral", whereNow: "Running", timeInStageSec: 1800 },
              { id: "MOD-3", title: "Warm", whereNow: "Running", timeInStageSec: 10800 },
              { id: "MOD-4", title: "Stale", whereNow: "Waiting", timeInStageSec: 50000 },
            ],
          },
        ]}
      />,
    );
    const rows = [...host.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')];
    expect(rows.map((r) => r.getAttribute("data-freshness"))).toEqual(["fresh", "neutral", "warm", "stale"]);
    expect(rows[0].matches(".card.card--freshness-fresh")).toBe(true);
    expect(rows[1].matches(".card.card--freshness-neutral")).toBe(true);
    expect(rows[2].matches(".card.card--freshness-warm")).toBe(true);
    expect(rows[3].matches(".card.card--freshness-stale")).toBe(true);
    expect(rows[0].querySelector('[data-testid="delivery-freshness-dot"]')?.matches(".card-freshness-dot")).toBe(true);
    expect(rows.slice(1).every((r) => r.querySelector('[data-testid="delivery-freshness-dot"]') === null)).toBe(true);
  });

  // @implements CON-221
  // @implements CON-221.style_card_freshness
  it("lane-move highlight flash and reduced motion", () => {
    // @implements CON-221.style_card_freshness — single ~1.2s zero-layout-thrash flash and reduced motion (E11)
    const css = readGlobalsCss();
    const themes = [
      extractCssBlock(css, /(?:^|\n):root\s*\{/),
      extractCssBlock(css, /@media\s*\(\s*prefers-color-scheme\s*:\s*dark\s*\)\s*\{/),
      extractCssBlock(css, /\[data-theme="dark"\]\s*\{/),
      extractCssBlock(css, /\[data-theme="light"\]\s*\{/),
    ];
    for (const block of themes) {
      expect(readCssToken(block, "--freshness-flash-bg")).toBeTruthy();
      expect(readCssToken(block, "--freshness-flash-ring")).toBeTruthy();
    }

    const laneMovedRule = extractCssBlock(css, /\.card--lane-moved\s*\{/);
    const flashAnim = /animation\s*:\s*([\w-]+)\s+([\d.]+)(ms|s)\b([^;]*)/.exec(laneMovedRule);
    expect(flashAnim).not.toBeNull();
    const flashName = flashAnim![1];
    const durationSec =
      flashAnim![3] === "ms" ? Number.parseFloat(flashAnim![2]) / 1000 : Number.parseFloat(flashAnim![2]);
    expect(durationSec).toBeGreaterThanOrEqual(1.0);
    expect(durationSec).toBeLessThanOrEqual(1.4);
    expect(flashAnim![4]).not.toMatch(/\binfinite\b/);
    expect(flashAnim![4]).toMatch(/\b1\b/);

    const flashKf = extractCssBlock(css, new RegExp(`@keyframes\\s+${flashName}\\s*\\{`));
    expect(flashKf).toContain("var(--freshness-flash-bg)");
    expect(flashKf).toContain("var(--freshness-flash-ring)");
    expect(flashKf).not.toMatch(/#[0-9a-fA-F]{3,8}\b/);
    // Zero layout thrash: paint/compositor properties only, no geometry or reflow properties.
    expect(flashKf).not.toMatch(
      /\b(?:width|height|min-width|min-height|max-width|max-height|padding|margin|border-width|border-left-width|top|left|right|bottom|font-size)\s*:/,
    );
    const animatedProps = [...flashKf.matchAll(/^\s*([a-z-]+)\s*:/gm)].map((m) => m[1]);
    expect(animatedProps.length).toBeGreaterThan(0);
    for (const prop of animatedProps) {
      expect(["background-color", "box-shadow", "opacity", "transform", "outline-color", "filter"]).toContain(prop);
    }

    const reducedMotionCss = [...css.matchAll(/@media\s*\(\s*prefers-reduced-motion\s*:\s*reduce\s*\)\s*\{/g)]
      .map((m) => extractCssBlock(css.slice(m.index ?? 0), /^@media[^{]*\{/))
      .join("\n");
    for (const sel of [
      ".card--freshness-fresh",
      ".card--freshness-neutral",
      ".card--freshness-warm",
      ".card--freshness-stale",
      ".card-freshness-dot",
      ".card--lane-moved",
    ]) {
      expect(reducedMotionCss).toContain(sel);
    }
    expect(reducedMotionCss).toMatch(/animation\s*:\s*none\b/);
    expect(reducedMotionCss).toMatch(/transition\s*:\s*none\b/);
    expect(reducedMotionCss).not.toMatch(/(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0\s*[;!])/);

    const host = document.createElement("div");
    host.innerHTML = renderToStaticMarkup(
      <CardColumns
        columns={[
          {
            id: "testing",
            title: "Testing",
            count: 2,
            cards: [
              { id: "MOD-MOVED", title: "Moved", whereNow: "Running", timeInStageSec: 30, laneMoved: true },
              { id: "MOD-STAYED", title: "Stayed", whereNow: "Running", timeInStageSec: 30, laneMoved: false },
            ],
          },
        ]}
      />,
    );
    const [movedCard, stayedCard] = [...host.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')];
    expect(movedCard.matches(".card.card--lane-moved")).toBe(true);
    expect(movedCard.getAttribute("data-lane-moved")).toBe("true");
    expect(stayedCard.matches(".card--lane-moved")).toBe(false);
    expect(stayedCard.getAttribute("data-lane-moved")).toBeNull();
  });
});
