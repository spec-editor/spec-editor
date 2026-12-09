/**
 * BackToDashboard — the one "Back" control every metric detail report
 * renders in its header, shared through `DetailReportShell` so Coverage,
 * Orphan Elements, Cross-Aspect Relationships and Aspect Breakdown all get
 * the identical affordance and the identical return path.
 *
 * @implements CON-014 — a visible, keyboard reachable (native `<button>`,
 * so it is in the tab order and carries an accessible name) affordance that
 * activates on click, Enter and Space. Activation performs history back
 * when the shell pushed a history entry for this report
 * (`hasReportHistoryEntry`), which makes the control and the plain
 * browser/webview back gesture take exactly the same path: pop → the shell
 * page's `popstate` handler (`pages/index.tsx`) → dashboard restored, via
 * the very same `handleCloseReport`. With no matching entry
 * it falls back to `onBack`, the explicit navigation back to the Metrics
 * Dashboard on SCR-006 that restores the snapshot (metrics panel open,
 * prior aspect filter and diagram type, focus on the activated card).
 */
"use client";

import { hasReportHistoryEntry } from "@/reports/reportHistory";
import { colors, font, radii, spacing } from "@/styles/theme";

interface Props {
  /** Explicit return to the Metrics Dashboard on SCR-006 restoring the
   * pre-drill-down snapshot — used when there is no history entry to pop. */
  onBack: () => void;
}

export function BackToDashboard({ onBack }: Props) {
  const activate = () => {
    if (hasReportHistoryEntry()) {
      // Same path as the browser/webview back gesture: the pop is what
      // closes the report, so neither route can drift from the other.
      window.history.back();
      return;
    }
    onBack();
  };

  return (
    <button
      type="button"
      style={S.backBtn}
      onClick={activate}
      // Enter/Space activation is handled here rather than left to the
      // browser's implicit button behaviour so the control behaves the same
      // in the webview and is directly observable in tests; `preventDefault`
      // stops the browser from also synthesising a click (and stops Space
      // from scrolling the report).
      onKeyDown={(e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        activate();
      }}
      aria-label="Back to Metrics Dashboard"
      data-spec-id="CON-014"
      data-testid="detail-report-back"
      data-tip="Return to the Metrics Dashboard."
    >
      ← Back
    </button>
  );
}

const S = {
  backBtn: {
    padding: `${spacing.xs}px ${spacing.md}px`,
    background: colors.bg.input,
    border: `1px solid ${colors.border.default}`,
    borderRadius: radii.sm,
    color: colors.text.secondary,
    fontSize: font.size.sm,
    fontFamily: "inherit",
    cursor: "pointer",
    whiteSpace: "nowrap" as const,
  },
} satisfies Record<string, React.CSSProperties>;
