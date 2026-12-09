/**
 * views/board/usage.ts — formats the server's usage values (tokens, equivalent
 * cost, time). Nothing is computed here; a missing value (null) is the
 * explicit no-data mark, distinct from 0.
 *
 * @implements COM-2340
 */
export interface Usage {
  tokens: number | null;
  cost_usd: number | null;
  time_s: number | null;
}

export const NO_DATA = "—";

export const fmtCost = (v: number | null | undefined): string => (v == null ? NO_DATA : `$${v.toFixed(2)}`);
export const fmtTokens = (v: number | null | undefined): string => (v == null ? NO_DATA : `${v} tok`);
export const fmtTime = (s: number | null | undefined): string => {
  if (s == null) return NO_DATA;
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
};
