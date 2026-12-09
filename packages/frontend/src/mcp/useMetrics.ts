/**
 * useMetrics — the single shared source of `run_metrics` data.
 *
 * @implements SCR-008 — metrics are fetched by exactly one `run_metrics`
 * call per specification load, cached per `McpClient` instance and shared
 * by every consumer (the Metrics tab, summary banner, cards, heatmap).
 * A component that mounts after the first caller reuses the in-flight
 * promise or the resolved data instead of firing its own request, so
 * remounts (e.g. switching tabs) never repeat the call.
 *
 * @implements STE-017 — the dashboard's metrics load: one `run_metrics`
 * call (no arguments) per specification load, cached per `McpClient` and
 * started by its first enabled consumer. The design × text dashboard
 * enables it only while it is shown, so other views make no call.
 *
 * @implements REQ-039 — the call is lazy: a consumer passes `enabled` and
 * only an enabled consumer triggers the request. Mounting the metrics
 * dashboard with another tab in front (a diagram or pipeline page load)
 * creates no cache entry and issues no `run_metrics` call; the first render
 * with `enabled` true starts the one call, and the cache keeps later tab
 * switches free.
 */
"use client";

import { useEffect, useState } from "react";
import type { McpClient } from "@/mcp/McpClient";

/** One aspect's coverage row (WID-060) — the share of its elements that
 * have at least one relationship, plus the raw counts a tooltip needs. */
export interface AspectCoverage {
  aspect_id: string;
  aspect_name: string;
  total_elements: number;
  covered_elements: number;
  uncovered_count: number;
  /** `null` for an aspect with no elements yet — the heat map's empty cell. */
  coverage_ratio: number | null;
  /** CON-058 */
  avg_inner_links?: number;
  avg_outer_links?: number;
  /** CON-032 — the aspect dashboard's columns, computed by `run_metrics`. */
  requirements?: number;
  reviewed_ratio?: number | null;
  verified_design_ratio?: number | null;
  /** WID-086 — elements with an @implements marker; `code_ratio` null = no marker (no data). */
  code_elements?: number;
  code_ratio?: number | null;
  /** WID-086 — elements whose acceptance criteria passed, over the aspect's elements. */
  completeness_elements?: number;
  completeness_ratio?: number | null;
  /** CON-060 — no element of the aspect has a verify record. */
  no_verify_records?: boolean;
  verified_run_ratio?: number | null;
  /** True when no element of the aspect has an @implements operation. */
  verified_run_na?: boolean;
  verified_run_unverified_since?: { revision: string; element_ids: string[] } | null;
}

export interface MetricsResult {
  total_elements: number;
  coverage_ratio: number;
  orphan_elements: number;
  cross_aspect_relationships: number;
  /** CON-058 — whole-model averages per element. */
  avg_inner_links?: number;
  avg_outer_links?: number;
  aspects: Record<string, number>;
  coverage_by_aspect?: AspectCoverage[];
  /** CON-032 — the same figures over the whole model. */
  all_aspects?: AspectCoverage;
  host?: string | null;
}

interface MetricsCacheEntry {
  data: MetricsResult | null;
  error: string | null;
  listeners: Set<() => void>;
}

const cache = new WeakMap<McpClient, Map<string, MetricsCacheEntry>>();
const cacheListeners = new WeakMap<McpClient, Set<() => void>>();

function notify(entry: MetricsCacheEntry, mcp: McpClient) {
  entry.listeners.forEach((listener) => listener());
  cacheListeners.get(mcp)?.forEach((listener) => listener());
}

function getEntry(mcp: McpClient, host: string | null): MetricsCacheEntry | undefined {
  return cache.get(mcp)?.get(host ?? "");
}

function getOrCreateEntry(mcp: McpClient, host: string | null): MetricsCacheEntry {
  const existing = getEntry(mcp, host);
  if (existing) return existing;

  const entry: MetricsCacheEntry = {
    data: null,
    error: null,
    listeners: new Set(),
  };
  const perHost = cache.get(mcp) ?? new Map<string, MetricsCacheEntry>();
  perHost.set(host ?? "", entry);
  cache.set(mcp, perHost);

  mcp
    .callToolJson<MetricsResult>("run_metrics", host ? { host } : {})
    .then((m) => {
      entry.data = m;
      notify(entry, mcp);
    })
    .catch((err: unknown) => {
      entry.error = err instanceof Error ? err.message : "Failed to load metrics";
      notify(entry, mcp);
    });

  return entry;
}

export interface UseMetricsResult {
  metrics: MetricsResult | null;
  loading: boolean;
  error: string | null;
}

/** Read already requested metrics without starting a request from a diagram.
 * @implements REQ-039
 * @implements REQ-376
 */
export function useCachedMetrics(mcp: McpClient, host: string | null = null): UseMetricsResult {
  const [, setTick] = useState(0);
  useEffect(() => {
    const listeners = cacheListeners.get(mcp) ?? new Set<() => void>();
    cacheListeners.set(mcp, listeners);
    const listener = () => setTick((n) => n + 1);
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, [mcp]);
  const entry = getEntry(mcp, host);
  return { metrics: entry?.data ?? null, loading: false, error: entry?.error ?? null };
}

/** Read the shared metrics result, triggering the one `run_metrics` call
 * for this `mcp` client the first time an *enabled* consumer asks for it.
 *
 * `enabled` is REQ-039's lazy switch — pass `false` while the metrics are
 * not on screen (e.g. the dashboard is showing another tab) and no request
 * is made at all. */
export function useMetrics(mcp: McpClient, enabled: boolean, host: string | null = null): UseMetricsResult {
  const [, setTick] = useState(0);

  useEffect(() => {
    if (!enabled) return;
    const entry = getOrCreateEntry(mcp, host);
    const listener = () => setTick((n) => n + 1);
    entry.listeners.add(listener);
    return () => {
      entry.listeners.delete(listener);
    };
  }, [mcp, enabled, host]);

  if (!enabled) return { metrics: null, loading: false, error: null };

  const entry = getEntry(mcp, host);
  return {
    metrics: entry?.data ?? null,
    loading: !entry || (entry.data === null && entry.error === null),
    error: entry?.error ?? null,
  };
}
