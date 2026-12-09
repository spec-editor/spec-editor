/**
 * Session-wide shared methodology store — one `get_methodology` per session.
 *
 * @implements CON-021 — the methodology is fetched at most once per browser
 * session and shared by every opening of `ElementForm`: the in-flight
 * promise while pending, the resolved value afterwards. A failed fetch is
 * not remembered, so `fetchMethodology` called again (the form's retry
 * control) re-issues the shared request.
 */
import type { MethodologyResult } from "@/edit/types";

/** Minimal MCP client shape used here — `McpClient` or a test double. */
export interface MethodologyClient {
  callToolJson<T = unknown>(tool: string, args: Record<string, unknown>): Promise<T>;
}

let cached: Promise<MethodologyResult> | null = null;

export function fetchMethodology(mcp: MethodologyClient): Promise<MethodologyResult> {
  if (cached) return cached;
  const pending: Promise<MethodologyResult> = mcp
    .callToolJson<MethodologyResult>("get_methodology", {})
    .catch((e) => {
      if (cached === pending) cached = null;
      throw e;
    });
  cached = pending;
  return pending;
}

/** Drop the shared methodology (test isolation / project switch). */
export function resetMethodology(): void {
  cached = null;
}
