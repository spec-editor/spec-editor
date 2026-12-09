/**
 * @implements CON-023 — every state, reason key and next step the Delivery
 * board can emit has a catalog entry, and no rendered cell shows a machine value.
 * @implements WID-084
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it, expect } from "vitest";
import { nextStepLabel, whereNowLabel } from "../DeliveryBoard";
import { uiText } from "@/config/uiPresentation";

const SRC = readFileSync(resolve(__dirname, "../../../../../../src/mcp/journal_tools.py"), "utf8");
const START = SRC.indexOf("    rows: dict[str, tuple[str, dict[str, Any]]] = {}");
const BODY = SRC.slice(SRC.lastIndexOf("def ", START), SRC.indexOf("def _release_holds"));
const LANES = new Set(["analysis", "manager", "coding", "testing", "devops", "owner", "closed_unconfirmed", "legacy"]);

const matches = (re: RegExp) => [...BODY.matchAll(re)];
/** States and next steps parsed from the backend emitter, so a new one cannot slip by. */
const STATES = new Set(matches(/"state":\s*"(\w+)"/g).map((m) => m[1]));
const STEPS = new Set([
  ...matches(/^\s+"(\w+)",\s*$/gm).map((m) => m[1]),
  ...matches(/"next_step":\s*"(\w+)"/g).map((m) => m[1]),
  ...matches(/"(\w+)" if [^\n]* else "(\w+)"/g).flatMap((m) => [m[1], m[2]]),
  ...matches(/get\("action",\s*"(\w+)"\)/g).map((m) => m[1]),
].filter((v) => !LANES.has(v) && !STATES.has(v) || v === "deploy"));
const REASONS = ["cross_validation_blocked", "verification_pending"];
const MACHINE = /[a-z]+_[a-z]+/;

describe("delivery board labels", () => {
  it("parses the emitter", () => {
    expect(STATES.size).toBeGreaterThan(5);
    expect(STEPS.size).toBeGreaterThan(8);
  });
  it.each([...STATES])("state %s has a catalog entry", (s) => {
    expect(uiText(`boardWhereNow_${s}`)).not.toBe(`boardWhereNow_${s}`);
  });
  it.each(REASONS)("reason %s has a catalog entry", (r) => {
    expect(uiText(`boardReason_${r}`)).not.toBe(`boardReason_${r}`);
  });
  it.each([...STEPS])("next step %s has a catalog entry", (n) => {
    expect(uiText(`boardNextStep_${n}`)).not.toBe(`boardNextStep_${n}`);
    expect(nextStepLabel(n)).toContain(" ");
  });
  it("no rendered cell text looks like a machine value", () => {
    const cells = [
      ...[...STATES].map((state) => whereNowLabel({ state })),
      ...REASONS.map((reason) => whereNowLabel({ state: "parked", reason })),
      ...[...STEPS].map(nextStepLabel),
    ];
    for (const c of cells) expect(c).not.toMatch(MACHINE);
  });
});

describe("reason lookup", () => {
  it("reason with spaces renders mapped text", () => {
    const t = whereNowLabel({ state: "parked", reason: "Acceptance keeps failing ", rounds: 3 });
    expect(t).toBe("Parked: Acceptance keeps failing after 3 rounds");
    expect(t).not.toMatch(/boardReason_|boardWhereNow_/);
  });
  it("unmapped reason shows the received text", () => {
    const t = whereNowLabel({ state: "parked", reason: "Disk is full" });
    expect(t).toBe("Parked: Disk is full");
  });
});

describe("analysis lane", () => {
  it("host element is absent from Analysis", async () => {
    const { visibleLane } = await import("../DeliveryBoard");
    const row = (element: string, source: string | null) => ({
      element, source, plan: null, where_now: { state: "phase", phase: "incoming" },
      last_plan_event: null, next_step: "analyse", question_id: null,
    });
    const lane = visibleLane({
      lane: "analysis", count: 3,
      rows: [row("SRC-1", "SRC-1"), row("HOST-control", null), row("HOST-stand", "SRC-1")],
    });
    expect(lane.rows.map((r) => r.element)).toEqual(["SRC-1"]);
    expect(lane.count).toBe(1);
  });
});
