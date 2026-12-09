/**
 * DetailReportShell — common frame for every metric detail report opened
 * from a Metrics Dashboard card (CON-013): a title identifying which
 * report is open, and a "Back" affordance to return to the dashboard.
 *
 * @implements CON-013
 * @implements SRC-1256 — report titles and Back share the shell header;
 * the report body reserves no separate title row.
 * @implements CON-014 — every report goes through this frame, so the shared
 * `BackToDashboard` control is present in all four of them (Coverage,
 * Orphan Elements, Cross-Aspect Relationships, Aspect Breakdown);
 * `pages/index.tsx` supplies the return path it triggers
 * (`handleCloseReport`, reached either by popping the report's history
 * entry — which is also what the plain browser/webview back gesture does —
 * or directly when there is no entry to pop), which restores the
 * dashboard with the Metrics tab open, the aspect chip filter and diagram
 * type as they were before the report opened
 * (`dashboardFilterBeforeReport`), and focus back on the activated card.
 */
"use client";

import { createContext, useContext, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { BackToDashboard } from "./BackToDashboard";
import { spacing } from "@/styles/theme";

export const DetailReportHeaderHost = createContext<HTMLElement | null>(null);

interface Props {
  title: string;
  onBack: () => void;
  children: ReactNode;
}

export function DetailReportShell({ title, onBack, children }: Props) {
  const headerHost = useContext(DetailReportHeaderHost);
  return (
    <div style={S.container} data-spec-id="CON-013" data-testid="detail-report">
      {headerHost && createPortal(<>
        <BackToDashboard onBack={onBack} />
        <h3 style={S.title} data-testid="detail-report-title">
          {title}
        </h3>
      </>, headerHost)}
      <div style={S.body}>{children}</div>
    </div>
  );
}

const S = {
  container: {
    display: "flex",
    flexDirection: "column" as const,
    height: "100%",
  },
  title: {
    margin: 0,
    fontSize: "inherit",
    fontWeight: "inherit",
  },
  body: {
    flex: 1,
    overflowY: "auto" as const,
    padding: spacing.xl,
  },
} satisfies Record<string, React.CSSProperties>;
