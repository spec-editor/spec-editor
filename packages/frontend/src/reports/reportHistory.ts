/**
 * Browser-history plumbing for the metric-card drill-down.
 *
 * @implements CON-014 — "The browser/webview back gesture (history back)
 * returns to the dashboard as well." Opening a detail report pushes one
 * history entry marked as ours; the plain back gesture then pops it and the
 * shell page's `popstate` handler (`pages/index.tsx`) runs the very same
 * return path the "Back" control uses (`BackToDashboard` → history back →
 * popstate → `handleCloseReport`). The
 * pushed state deliberately carries no Next.js `__N` marker, so Next's own
 * router ignores the entry and leaves the pop to us.
 *
 * The marker is also what tells `BackToDashboard` whether a history entry
 * for this report actually exists: when it does not (report rendered
 * without the shell's history wiring, or the entry was already consumed),
 * the control falls back to an explicit "navigate to SCR-006" callback
 * instead of calling `history.back()` and walking out of the app.
 */

export const REPORT_HISTORY_STATE_KEY = "specEditorDetailReport";

type ReportHistoryState = { [REPORT_HISTORY_STATE_KEY]?: string };

/** Push the one history entry that the back gesture (or the "Back" control)
 * pops to return to the Metrics Dashboard. The URL is left untouched — the
 * drill-down is panel state, not a route. */
export function pushReportHistoryEntry(reportId: string): void {
  if (typeof window === "undefined") return;
  const state: ReportHistoryState = { [REPORT_HISTORY_STATE_KEY]: reportId };
  window.history.pushState(state, "");
}

/** True when the current history entry is the one `pushReportHistoryEntry`
 * added, i.e. `history.back()` is guaranteed to land on the dashboard. */
export function hasReportHistoryEntry(): boolean {
  if (typeof window === "undefined") return false;
  const state = window.history.state as ReportHistoryState | null;
  return typeof state?.[REPORT_HISTORY_STATE_KEY] === "string";
}
