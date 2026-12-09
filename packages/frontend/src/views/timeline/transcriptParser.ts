/**
 * Transcript parser: turns `run_transcript_get` records into ordered Full log rows.
 *
 * @implements CON-113
 */

export interface TranscriptRecord {
  ts?: string | null;
  attempt?: number | null;
  role?: string | null;
  response?: unknown;
  tool_calls?: Array<{ name?: string; purpose?: string | null; result?: string | null }> | null;
  truncated?: boolean;
  original_length?: Record<string, number> | null;
}

export interface TruncationMarker {
  field: string;
  originalBytes: number | null;
}

export interface FullLogRow {
  kind: "tool_call" | "response";
  ts: string | null;
  attempt: number;
  text: string;
  truncation: TruncationMarker | null;
}

function timeKey(ts: string | null | undefined): number {
  const t = ts ? Date.parse(ts) : NaN;
  return Number.isNaN(t) ? Number.POSITIVE_INFINITY : t;
}

function marker(rec: TranscriptRecord, field: string): TruncationMarker | null {
  if (!rec.truncated) return null;
  const sizes = rec.original_length ?? {};
  if (!(field in sizes)) return null;
  return { field, originalBytes: sizes[field] ?? null };
}

export function parseTranscript(records: readonly TranscriptRecord[]): FullLogRow[] {
  const ordered = records
    .map((rec, index) => ({ rec, index }))
    .sort((a, b) => timeKey(a.rec.ts) - timeKey(b.rec.ts) || a.index - b.index);
  const rows: FullLogRow[] = [];
  for (const { rec } of ordered) {
    const ts = rec.ts ?? null;
    const attempt = rec.attempt ?? 1;
    for (const call of rec.tool_calls ?? []) {
      const parts = [call.name ?? "", call.purpose ?? "", call.result ?? ""].filter(Boolean);
      rows.push({ kind: "tool_call", ts, attempt, text: parts.join(" · "), truncation: null });
    }
    if (typeof rec.response === "string" && rec.response !== "") {
      rows.push({ kind: "response", ts, attempt, text: rec.response, truncation: marker(rec, "response") });
    }
  }
  return rows;
}
