/**
 * ReportElementList — the list of underlying elements that make up a
 * metric detail report's value (CON-013's report content).
 *
 * @implements CON-013
 */
"use client";

import { colors, font, radii, spacing } from "@/styles/theme";

export interface ReportElement {
  id: string;
  title?: string;
  aspect?: string;
  element_type?: string;
  status?: string;
}

interface Props {
  elements: ReportElement[];
  emptyMessage: string;
  /** Row click selects the element in the tree/diagram — same contract as
   * `ElementDetail`'s `onNavigate`. Omit to render plain, non-clickable rows. */
  onNavigate?: (id: string) => void;
}

export function ReportElementList({ elements, emptyMessage, onNavigate }: Props) {
  if (elements.length === 0) {
    return <div style={S.empty}>{emptyMessage}</div>;
  }

  return (
    <div style={S.list} data-testid="report-element-list">
      {elements.map((el) => {
        const Row = onNavigate ? "button" : "div";
        return (
          <Row
            key={el.id}
            type={onNavigate ? "button" : undefined}
            style={{ ...S.row, ...(onNavigate ? S.rowClickable : {}) }}
            onClick={onNavigate ? () => onNavigate(el.id) : undefined}
            data-testid={`report-row-${el.id}`}
          >
            <span style={S.id}>{el.id}</span>
            <span style={S.title}>{el.title || ""}</span>
            {el.aspect && <span style={S.tag}>{el.aspect}</span>}
            {el.status && <span style={S.tag}>{el.status}</span>}
          </Row>
        );
      })}
    </div>
  );
}

const S = {
  list: { display: "flex", flexDirection: "column" as const, gap: spacing.xs },
  row: {
    display: "flex",
    alignItems: "center",
    gap: spacing.md,
    padding: `${spacing.sm}px ${spacing.md}px`,
    background: "rgba(255,255,255,0.03)",
    borderRadius: radii.md,
    border: "none",
    textAlign: "left" as const,
    fontFamily: "inherit",
    color: colors.text.primary,
  },
  rowClickable: { cursor: "pointer" },
  id: { fontFamily: font.mono, fontSize: font.size.md, color: colors.accent.primary, minWidth: 90 },
  title: { flex: 1, fontSize: font.size.md, color: colors.text.secondary },
  tag: {
    fontSize: font.size.sm,
    color: colors.text.muted,
    padding: `2px ${spacing.sm}px`,
    background: colors.bg.input,
    borderRadius: radii.sm,
  },
  empty: {
    padding: spacing.xl,
    textAlign: "center" as const,
    color: colors.text.muted,
  },
} satisfies Record<string, React.CSSProperties>;
