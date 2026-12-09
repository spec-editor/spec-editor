// @vitest-environment jsdom
/**
 * CON-014's history plumbing: opening a detail report pushes exactly one
 * entry marked as ours, which is what makes the plain browser/webview back
 * gesture return to the dashboard — and what tells `BackToDashboard` it may
 * route through `history.back()` instead of calling its explicit
 * "navigate to SCR-006" callback (and walking out of the app when there is
 * nothing of ours to pop).
 *
 * @implements CON-014
 */
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  REPORT_HISTORY_STATE_KEY,
  hasReportHistoryEntry,
  pushReportHistoryEntry,
} from "../reportHistory";

/** jsdom keeps one history stack per test file, so every test starts by
 * clearing the marker off the current entry rather than assuming a fresh
 * document. */
beforeEach(() => {
  window.history.replaceState(null, "");
});

afterEach(() => {
  window.history.replaceState(null, "");
});

describe("reportHistory (CON-014)", () => {
  it("reports no entry on a plain dashboard history entry", () => {
    expect(hasReportHistoryEntry()).toBe(false);
  });

  it("pushes one entry marked as ours, naming the report, without changing the URL", () => {
    const urlBefore = window.location.href;

    pushReportHistoryEntry("coverage-report");

    expect(hasReportHistoryEntry()).toBe(true);
    expect((window.history.state as Record<string, string>)[REPORT_HISTORY_STATE_KEY]).toBe(
      "coverage-report",
    );
    // The drill-down is panel state, not a route.
    expect(window.location.href).toBe(urlBefore);
  });

  it("does not mark a Next.js-owned entry, so the router leaves the pop to us", () => {
    pushReportHistoryEntry("orphan-elements-report");

    expect(Object.keys(window.history.state as object)).toEqual([REPORT_HISTORY_STATE_KEY]);
  });

  it("stops reporting an entry once it has been popped — the dashboard entry is not ours", async () => {
    pushReportHistoryEntry("aspect-breakdown-report");
    expect(hasReportHistoryEntry()).toBe(true);

    const popped = new Promise<void>((resolve) => {
      window.addEventListener("popstate", () => resolve(), { once: true });
    });
    window.history.back();
    await popped;

    expect(hasReportHistoryEntry()).toBe(false);
  });
});
