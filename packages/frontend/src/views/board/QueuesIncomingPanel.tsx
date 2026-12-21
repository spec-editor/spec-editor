"use client";

/**
 * Compact Queues & Incoming summary panel (`?view=queues-incoming`, Run × Dynamic
 * «Queues»): renders the live per-role queues and slot status table (`CON-217`)
 * alongside the categorized incoming draft-source backlog breakdown (`CON-218`)
 * side by side on one compact screen, reachable from Run, Agents, and Delivery
 * navigation.
 *
 * @implements WID-171
 * @implements WID-171.render_queues_incoming_panel
 */
import { useCallback } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { colors, font, radii, spacing } from "@/styles/theme";
import { RoleQueuesTable } from "./RoleQueuesTable";
import { IncomingBacklogBreakdown } from "./IncomingBacklogBreakdown";

export const QUEUES_INCOMING_VIEW_ID = "queues-incoming";

// @implements WID-171
// @implements WID-171.render_queues_incoming_panel
export function renderQueuesIncomingPanel(props: ViewComponentProps) {
  return <QueuesIncomingPanel {...props} />;
}

// @implements WID-171
// @implements WID-171.render_queues_incoming_panel
export function QueuesIncomingPanel(props: ViewComponentProps) {
  const { onSelect, setViewMode } = props;

  const handleSelectSource = useCallback(
    (sourceId: string) => {
      onSelect(sourceId);
    },
    [onSelect],
  );

  return (
    <div
      data-spec-id="WID-171"
      data-testid="view-queues-incoming"
      className="queues-incoming-panel"
      style={{
        boxSizing: "border-box",
        width: "100%",
        minWidth: 0,
        display: "flex",
        flexDirection: "column",
        gap: spacing.md,
        padding: spacing.sm,
      }}
    >
      <div
        data-testid="queues-incoming-header"
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: spacing.sm,
          padding: `${spacing.xs}px ${spacing.sm}px`,
          background: colors.bg.panel,
          border: `1px solid ${colors.border.subtle}`,
          borderRadius: radii.md,
        }}
      >
        <h2
          style={{
            margin: 0,
            fontSize: font.size.lg,
            fontWeight: 600,
            color: colors.text.primary,
          }}
        >
          Queues &amp; Incoming
        </h2>

        <nav
          aria-label="Queues & Incoming quick navigation"
          data-testid="queues-incoming-nav"
          style={{
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            gap: spacing.xs,
          }}
        >
          <button
            type="button"
            className="toolbar-btn"
            title="Switch to Run Events."
            onClick={() => setViewMode("run-events")}
            data-testid="queues-nav-run"
          >
            Run Events
          </button>
          <button
            type="button"
            className="toolbar-btn"
            title="Switch to Agents timeline."
            onClick={() => setViewMode("timeline")}
            data-testid="queues-nav-agents"
          >
            Agents
          </button>
          <button
            type="button"
            className="toolbar-btn"
            title="Switch to Delivery board."
            onClick={() => setViewMode("delivery")}
            data-testid="queues-nav-delivery"
          >
            Delivery
          </button>
        </nav>
      </div>

      <div
        data-testid="queues-incoming-columns"
        style={{
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
          gap: spacing.lg,
          alignItems: "start",
          minWidth: 0,
          width: "100%",
        }}
      >
        <div
          data-testid="queues-incoming-left"
          style={{ minWidth: 0, width: "100%" }}
        >
          <RoleQueuesTable />
        </div>
        <div
          data-testid="queues-incoming-right"
          style={{ minWidth: 0, width: "100%" }}
        >
          <IncomingBacklogBreakdown onSelectSource={handleSelectSource} />
        </div>
      </div>
    </div>
  );
}
