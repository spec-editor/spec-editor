"use client";

/**
 * @implements CON-017
 *
 * Per-agent "trajectory / details" view mode for the Agents inspector's
 * activity feed (WID-050). Kept as its own module-level store — same
 * `useSyncExternalStore` shape as `shell/selection.ts` — rather than local
 * component state, so the toggle (above the feed) and the feed itself (which
 * renders differently per mode) can each read/set it without a prop threaded
 * between them.
 *
 * Persistence is session-scoped and per-agent: `sessionStorage`, keyed by
 * agentId, so reopening the same agent later in the same browser session
 * restores its last mode, a different agent gets its own default, and a new
 * session (new tab restore, next day) starts every agent back at the
 * `"trajectory"` default. Switching modes never touches the network — it
 * only changes how already-loaded feed entries render.
 */
import { useCallback, useSyncExternalStore } from "react";

export type ActivityViewMode = "trajectory" | "details";

export const DEFAULT_ACTIVITY_VIEW_MODE: ActivityViewMode = "trajectory";

const STORAGE_KEY_PREFIX = "specEditor.activityViewMode.";

/** In-memory cache, also the fallback when `sessionStorage` is unavailable
 * (private mode, embeddings that block storage access). */
const modes = new Map<string, ActivityViewMode>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const l of listeners) l();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function isActivityViewMode(value: unknown): value is ActivityViewMode {
  return value === "trajectory" || value === "details";
}

function readStoredMode(agentId: string): ActivityViewMode | null {
  if (typeof window === "undefined") return null;
  try {
    const value = window.sessionStorage.getItem(STORAGE_KEY_PREFIX + agentId);
    return isActivityViewMode(value) ? value : null;
  } catch {
    return null;
  }
}

function writeStoredMode(agentId: string, mode: ActivityViewMode): void {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.setItem(STORAGE_KEY_PREFIX + agentId, mode);
  } catch {
    // sessionStorage unavailable — the in-memory `modes` cache still covers
    // the rest of this tab's lifetime, which is what CON-017 asks for.
  }
}

/** Selector: the current mode for `agentId`, defaulting to `"trajectory"`
 * and restoring a mode saved earlier this session on first read. */
export function getActivityViewMode(agentId: string): ActivityViewMode {
  const cached = modes.get(agentId);
  if (cached) return cached;
  const mode = readStoredMode(agentId) ?? DEFAULT_ACTIVITY_VIEW_MODE;
  modes.set(agentId, mode);
  return mode;
}

/** Action: set `agentId`'s mode and persist it for the rest of the session. */
export function setActivityViewMode(agentId: string, mode: ActivityViewMode): void {
  if (modes.get(agentId) === mode) return;
  modes.set(agentId, mode);
  writeStoredMode(agentId, mode);
  notify();
}

export interface UseActivityViewModeResult {
  mode: ActivityViewMode;
  setActivityViewMode: (mode: ActivityViewMode) => void;
}

/** React binding for a given agent's activity feed view mode. */
export function useActivityViewMode(agentId: string): UseActivityViewModeResult {
  const mode = useSyncExternalStore(
    subscribe,
    () => getActivityViewMode(agentId),
    () => DEFAULT_ACTIVITY_VIEW_MODE,
  );
  const set = useCallback((next: ActivityViewMode) => setActivityViewMode(agentId, next), [agentId]);
  return { mode, setActivityViewMode: set };
}
