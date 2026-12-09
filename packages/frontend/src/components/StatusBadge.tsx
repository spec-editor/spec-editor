/**
 * components/StatusBadge.tsx — text badge of an element status: the status
 * word in its STATUS_COLORS colour, the status name as tooltip.
 *
 * @implements CON-112
 * @implements CON-160 — the state label comes from selectElementState.
 */
import type { CSSProperties } from "react";
import { selectElementState } from "@/graph/elementState";
import { STATUS_COLORS } from "@/styles/theme";

export function StatusBadge({ status, style, ...rest }: { status: string; style?: CSSProperties; "data-testid"?: string }) {
  return (
    <span
      className="status-badge"
      data-spec-id="CON-112"
      data-status={status}
      data-state-label={selectElementState({ status }).label}
      title={status}
      style={{ color: STATUS_COLORS[status] || STATUS_COLORS.draft, fontSize: 11, fontWeight: 600, ...style }}
      {...rest}
    >
      {status}
    </span>
  );
}
