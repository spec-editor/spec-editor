// @vitest-environment jsdom
/**
 * @implements CON-088
 * @implements CON-224
 * @implements CON-224.render_board_time_in_lane_and_spotlight
 * @implements WID-143
 */
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

const { mockCallToolJson, mockMcpClient } = vi.hoisted(() => {
  const mockCallToolJson = vi.fn();
  return { mockCallToolJson, mockMcpClient: { callToolJson: mockCallToolJson } };
});
vi.mock("@/mcp/McpContext", () => ({ useMcp: () => mockMcpClient }));

import {
  CardColumns,
  classifyFreshnessTier,
  computeLogSlaFillPct,
  formatCompactAge,
  formatWhen,
  FRESHNESS_BAR_COLOR,
  isSpotlightDimmed,
  LANE_SLA_SECONDS,
  whenTitle,
} from "../DeliveryColumns";
import { DeliveryBoard } from "../DeliveryBoard";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ISO = "2026-10-12T00:13:00Z";
const NOW = Date.parse(ISO) + 37 * 60000;

describe("delivery plain card @implements WID-143", () => {
  const html = renderToStaticMarkup(
    <CardColumns
      columns={[{ id: "dev", title: "Dev", count: 1, cards: [{ id: "REQ-1", title: "Auth", whereNow: "coding", waiting: "waiting on DEP-1" }] }]}
    />,
  );
  const head = html.match(/<header[^>]*>.*?<\/header>/)![0];
  const body = html.replace(head, "");

  it("shows id and title in the header and lane state plus waiting badge in the body", () => {
    expect(head).toContain("REQ-1");
    expect(head).toContain("Auth");
    expect(body).toContain('data-testid="delivery-lane-state">coding</div>');
    expect(body).toContain('data-testid="delivery-waiting-badge">waiting on DEP-1</span>');
  });

  it("keeps the card free of status badges and extra clutter", () => {
    expect(html).not.toContain("delivery-status-badge");
  });
});

describe("delivery card timestamp formatting", () => {
  it("formats ISO text with formatWhen and hides raw ISO", () => {
    const formatted = formatWhen(ISO);
    expect(formatted).toMatch(/^\d{2}\.\d{2} \d{2}:\d{2}$/);
    expect(formatted).not.toMatch(/\d{4}-\d{2}-\d{2}T/);
  });

  it("whenTitle holds the ISO value and relative age", () => {
    expect(whenTitle(ISO, NOW)).toBe(`${ISO} (37 min ago)`);
  });
});

// @implements CON-224
// @implements CON-224.render_board_time_in_lane_and_spotlight
it("board time-in-lane SLA bar and recently changed spotlight", async () => {
  // 1. Expected lane SLAs (coding: 4h, testing: 1h, devops: 2h, analysis: 2h, manager: 2h, owner: 24h) and logarithmic fill (E13).
  expect(LANE_SLA_SECONDS).toEqual({
    coding: 4 * 3600,
    testing: 1 * 3600,
    devops: 2 * 3600,
    analysis: 2 * 3600,
    manager: 2 * 3600,
    owner: 24 * 3600,
  });

  expect(computeLogSlaFillPct(0, "coding")).toBe(0);
  expect(computeLogSlaFillPct(4 * 3600, "coding")).toBe(100);
  expect(computeLogSlaFillPct(6 * 3600, "coding")).toBe(100);

  // Logarithmic curve rises quickly early and monotonically orders shorter SLAs higher at the same elapsed time.
  const at30mTesting = computeLogSlaFillPct(1800, "testing");
  const at30mDevops = computeLogSlaFillPct(1800, "devops");
  const at30mAnalysis = computeLogSlaFillPct(1800, "analysis");
  const at30mManager = computeLogSlaFillPct(1800, "manager");
  const at30mCoding = computeLogSlaFillPct(1800, "coding");
  const at30mOwner = computeLogSlaFillPct(1800, "owner");

  expect(at30mTesting).toBeGreaterThan(90); // log1p(1800)/log1p(3600) > 50% linear
  expect(at30mTesting).toBeGreaterThan(at30mDevops);
  expect(at30mDevops).toBeCloseTo(at30mAnalysis, 6);
  expect(at30mAnalysis).toBeCloseTo(at30mManager, 6);
  expect(at30mManager).toBeGreaterThan(at30mCoding);
  expect(at30mCoding).toBeGreaterThan(at30mOwner);
  expect(at30mOwner).toBeGreaterThan(0);

  // Freshness helpers & spotlight window boundary checks.
  expect(classifyFreshnessTier(300)).toBe("fresh");
  expect(classifyFreshnessTier(1800)).toBe("neutral");
  expect(classifyFreshnessTier(14400)).toBe("warm");
  expect(classifyFreshnessTier(50000)).toBe("stale");
  expect(formatCompactAge(45)).toBe("45s");
  expect(formatCompactAge(300)).toBe("5m");
  expect(formatCompactAge(2400)).toBe("40m");
  expect(formatCompactAge(14400)).toBe("4h");
  expect(isSpotlightDimmed(300, "off")).toBe(false);
  expect(isSpotlightDimmed(300, "15m")).toBe(false);
  expect(isSpotlightDimmed(1800, "15m")).toBe(true);
  expect(isSpotlightDimmed(1800, "1h")).toBe(false);

  // 2. CardColumns renders a 2px bottom bar filled logarithmically per lane SLA and shifts color across freshness tiers (E13).
  const staticContainer = document.createElement("div");
  staticContainer.innerHTML = renderToStaticMarkup(
    <CardColumns
      columns={[
        {
          id: "testing",
          title: "Testing",
          count: 1,
          cards: [{ id: "MOD-FRESH", title: "Fresh test", whereNow: "Running", timeInStageSec: 300 }],
        },
        {
          id: "devops",
          title: "DevOps",
          count: 1,
          cards: [{ id: "MOD-NEUTRAL", title: "Neutral deploy", whereNow: "Running", timeInStageSec: 1800 }],
        },
        {
          id: "coding",
          title: "Coding",
          count: 1,
          cards: [{ id: "MOD-WARM", title: "Warm code", whereNow: "Running", timeInStageSec: 10800 }],
        },
        {
          id: "owner",
          title: "Owner",
          count: 1,
          cards: [{ id: "MOD-STALE", title: "Stale review", whereNow: "Waiting", timeInStageSec: 50000 }],
        },
      ]}
    />,
  );

  const checkStaticCardBar = (id: string, lane: string, sec: number, expectedTier: "fresh" | "neutral" | "warm" | "stale") => {
    const card = [...staticContainer.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find((el) =>
      el.textContent?.includes(id),
    )!;
    expect(card).toBeDefined();
    const bar = card.querySelector<HTMLElement>('[data-testid="delivery-time-in-lane-bar"]')!;
    expect(bar).not.toBeNull();
    expect(bar.style.height).toBe("2px");
    expect(bar.getAttribute("data-lane")).toBe(lane);
    expect(bar.getAttribute("data-sla-seconds")).toBe(String(LANE_SLA_SECONDS[lane]));
    expect(bar.getAttribute("data-freshness")).toBe(expectedTier);
    expect(card.lastElementChild).toBe(bar);

    const fill = bar.querySelector<HTMLElement>('[data-testid="delivery-time-in-lane-fill"]')!;
    expect(fill).not.toBeNull();
    expect(fill.getAttribute("data-freshness")).toBe(expectedTier);
    expect(Number.parseFloat(fill.style.width)).toBeCloseTo(computeLogSlaFillPct(sec, lane), 4);
    expect(fill.style.backgroundColor).toBe(FRESHNESS_BAR_COLOR[expectedTier]);
  };

  checkStaticCardBar("MOD-FRESH", "testing", 300, "fresh");
  checkStaticCardBar("MOD-NEUTRAL", "devops", 1800, "neutral");
  checkStaticCardBar("MOD-WARM", "coding", 10800, "warm");
  checkStaticCardBar("MOD-STALE", "owner", 50000, "stale");

  // 3. DeliveryBoard Recently changed spotlight toolbar toggle (Off | 15m | 1h | 24h, E14)
  // dims older cards (opacity: 0.35) and renders compact "from <prev_stage> · <age>" mover pill when known (E15).
  mockCallToolJson.mockReset();
  mockCallToolJson.mockImplementation(async (tool: string) => {
    if (tool === "show_task_holder") return { holders: [] };
    if (tool === "delivery_board") {
      return {
        available: true,
        window: "24h",
        lanes: [
          {
            lane: "coding",
            count: 1,
            rows: [
              {
                element: "MOD-5M-KNOWN",
                source: "SRC-1",
                plan: "PLAN-1",
                title: "Recent mover with prev stage",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "coding", time_in_stage_s: 300, prev_stage: "Analysis" },
              },
            ],
          },
          {
            lane: "testing",
            count: 1,
            rows: [
              {
                element: "MOD-10M-NOPREV",
                source: "SRC-1",
                plan: "PLAN-1",
                title: "Recent mover without prev stage",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "testing", time_in_stage_s: 600 },
              },
            ],
          },
          {
            lane: "devops",
            count: 1,
            rows: [
              {
                element: "MOD-40M",
                source: "SRC-2",
                plan: "PLAN-2",
                title: "40m deploy mover",
                where_now: { state: "running" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "devops", time_in_stage_s: 2400, prev_stage: "Testing" },
              },
            ],
          },
          {
            lane: "manager",
            count: 1,
            rows: [
              {
                element: "MOD-4H",
                source: "SRC-3",
                plan: "PLAN-3",
                title: "4h manager mover",
                where_now: { state: "waiting" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "manager", time_in_stage_s: 14400, prev_stage: "Analysis" },
              },
            ],
          },
          {
            lane: "owner",
            count: 1,
            rows: [
              {
                element: "MOD-30H",
                source: "SRC-4",
                plan: "PLAN-4",
                title: "30h owner review",
                where_now: { state: "waiting" },
                last_plan_event: null,
                next_step: null,
                question_id: null,
                flow_budget: { stage: "owner", time_in_stage_s: 108000, prev_stage: "DevOps" },
              },
            ],
          },
        ],
      };
    }
    return {};
  });

  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);

  try {
    await act(async () => {
      root.render(<DeliveryBoard window="24h" />);
    });
    await act(async () => {
      await Promise.resolve();
    });

    const toggle = host.querySelector<HTMLElement>('[data-testid="delivery-spotlight"]')!;
    expect(toggle).not.toBeNull();
    const buttons = [...toggle.querySelectorAll("button")];
    expect(buttons.map((b) => b.textContent)).toEqual(["Off", "15m", "1h", "24h"]);
    expect(toggle.querySelector('[data-testid="delivery-spotlight-off"]')?.getAttribute("aria-pressed")).toBe("true");

    const findBoardCard = (id: string) =>
      [...host.querySelectorAll<HTMLElement>('[data-testid="delivery-row"]')].find(
        (el) => el.querySelector("strong")?.textContent === id,
      )!;

    const card5mKnown = findBoardCard("MOD-5M-KNOWN");
    const card10mNoPrev = findBoardCard("MOD-10M-NOPREV");
    const card40m = findBoardCard("MOD-40M");
    const card4h = findBoardCard("MOD-4H");
    const card30h = findBoardCard("MOD-30H");

    // Verify 2px SLA bars also render on mounted DeliveryBoard cards.
    expect(card5mKnown.querySelector<HTMLElement>('[data-testid="delivery-time-in-lane-bar"]')?.style.height).toBe("2px");
    expect(card30h.querySelector<HTMLElement>('[data-testid="delivery-time-in-lane-fill"]')?.style.width).toBe("100%");

    // Default Off: no dimming and no mover pills.
    for (const c of [card5mKnown, card10mNoPrev, card40m, card4h, card30h]) {
      expect(c.style.opacity).toBe("");
      expect(c.querySelector('[data-testid="delivery-mover-pill"]')).toBeNull();
    }

    // Select 15m: <= 15m stay full contrast; older dim to 0.35; mover pill appears only when prev_stage is known.
    await act(async () => {
      (toggle.querySelector('[data-testid="delivery-spotlight-15m"]') as HTMLButtonElement).click();
    });
    expect(card5mKnown.style.opacity).toBe("");
    expect(card5mKnown.querySelector('[data-testid="delivery-mover-pill"]')?.textContent).toBe("from Analysis · 5m");
    expect(card10mNoPrev.style.opacity).toBe("");
    expect(card10mNoPrev.querySelector('[data-testid="delivery-mover-pill"]')).toBeNull();
    expect(card40m.style.opacity).toBe("0.35");
    expect(card40m.querySelector('[data-testid="delivery-mover-pill"]')).toBeNull();
    expect(card4h.style.opacity).toBe("0.35");
    expect(card30h.style.opacity).toBe("0.35");

    // Select 1h: <= 1h (5m, 10m, 40m) at full contrast; 4h and 30h dim to 0.35.
    await act(async () => {
      (toggle.querySelector('[data-testid="delivery-spotlight-1h"]') as HTMLButtonElement).click();
    });
    expect(card5mKnown.style.opacity).toBe("");
    expect(card10mNoPrev.style.opacity).toBe("");
    expect(card40m.style.opacity).toBe("");
    expect(card40m.querySelector('[data-testid="delivery-mover-pill"]')?.textContent).toBe("from Testing · 40m");
    expect(card4h.style.opacity).toBe("0.35");
    expect(card30h.style.opacity).toBe("0.35");

    // Select 24h: <= 24h (5m, 10m, 40m, 4h) at full contrast; 30h dims to 0.35.
    await act(async () => {
      (toggle.querySelector('[data-testid="delivery-spotlight-24h"]') as HTMLButtonElement).click();
    });
    expect(card4h.style.opacity).toBe("");
    expect(card4h.querySelector('[data-testid="delivery-mover-pill"]')?.textContent).toBe("from Analysis · 4h");
    expect(card30h.style.opacity).toBe("0.35");
    expect(card30h.querySelector('[data-testid="delivery-mover-pill"]')).toBeNull();

    // Select Off: restores full contrast everywhere and hides mover pills.
    await act(async () => {
      (toggle.querySelector('[data-testid="delivery-spotlight-off"]') as HTMLButtonElement).click();
    });
    for (const c of [card5mKnown, card10mNoPrev, card40m, card4h, card30h]) {
      expect(c.style.opacity).toBe("");
      expect(c.querySelector('[data-testid="delivery-mover-pill"]')).toBeNull();
    }
  } finally {
    act(() => root.unmount());
    host.remove();
  }
});
