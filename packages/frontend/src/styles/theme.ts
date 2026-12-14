/**
 * Shared design tokens and constants for the Spec Editor frontend.
 *
 * Single source of truth for colors, spacing, typography, and
 * status/aspect mappings used across all components.
 */

// ── Color palette ───────────────────────────────────────────────────────

export const colors = {
  bg: {
    page: "var(--bg)",
    panel: "var(--bg-panel)",
    input: "var(--bg-input)",
  },
  border: {
    default: "var(--border)",
    subtle: "var(--border-subtle)",
    accent: "var(--accent)",
    separator: "var(--border-subtle)",
  },
  text: {
    primary: "var(--text)",
    secondary: "var(--text-secondary)",
    tertiary: "var(--text-tertiary)",
    muted: "var(--text-muted)",
    dim: "var(--text-dim)",
    subtle: "var(--text-dim)",
    placeholder: "var(--text-dim)",
    error: "var(--error-text)",
  },
  accent: {
    primary: "var(--accent)",
    success: "var(--success)",
    warning: "var(--warning)",
    error: "var(--error)",
    aborted: "var(--run-aborted)",
    lost: "var(--run-lost)",
  },
  interactive: {
    hover: "rgba(74, 144, 217, 0.08)",
    selected: "rgba(74, 144, 217, 0.15)",
    errorBg: "var(--error-bg)",
  },
} as const;

// ── Spacing / Radii / Typography ─────────────────────────────────────────

export const spacing = {
  xs: 4,
  sm: 6,
  md: 8,
  lg: 12,
  xl: 16,
  xxl: 20,
} as const;

export const radii = { sm: 3, md: 4, lg: 6, xl: 8, pill: 16 } as const;

export const font = {
  sans: "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
  mono: "monospace",
  size: { xs: 10, sm: 11, md: 12, lg: 13, xl: 14, xxl: 18, title: 24 },
} as const;

// ── Status mappings ──────────────────────────────────────────────────────

export const STATUS_COLORS: Record<string, string> = {
  draft: colors.text.muted,
  reviewed: colors.accent.primary,
  // @implements COM-2397
  tested: colors.accent.warning,
  confirmed: colors.accent.success,
  deprecated: colors.accent.error,
};

// ── Agent color palette (swarm overlay, org graph) ───────────────────────

/** Small, deterministic palette for coloring things by agent key (the
 * swarm overlay's per-agent ring, the org graph). Order matters for
 * `colorForAgent`'s hashing but not otherwise. */
export const AGENT_COLOR_PALETTE: readonly string[] = [
  "var(--agent-0)",
  "var(--agent-1)",
  "var(--agent-2)",
  "var(--agent-3)",
  "var(--agent-4)",
  "var(--agent-5)",
  "var(--agent-6)",
  "var(--agent-7)",
];

/** Deterministic (same key -> same color, across renders/sessions) color
 * for an agent key, picked from `AGENT_COLOR_PALETTE` by a simple string
 * hash — good enough for a small number of distinct agents; not intended
 * to guarantee no collisions. */
export function colorForAgent(key: string): string {
  let hash = 0;
  for (let i = 0; i < key.length; i++) {
    hash = (hash * 31 + key.charCodeAt(i)) | 0;
  }
  const index = Math.abs(hash) % AGENT_COLOR_PALETTE.length;
  return AGENT_COLOR_PALETTE[index];
}

// @implements WID-086 — aspect labels use the methodology display name
export const ASPECT_LABELS: Record<string, string> = {
  sources: "📄 Sources",
  modules: "🧩 Modules",
  user_scenarios: "👤 User Scenarios",
  user_interface: "🖥️ User Interface",
  data_entities: "🗄️ Data Entities",
  nfr: "⚡ Non-Functional",
  non_functional: "⚡ Non-Functional",
  implementation: "🔧 Implementation",
  metrics: "📊 Metrics",
};

/** Resolve a `var(--name)` reference (or a plain colour) to its computed
 * value on the document root, for consumers that cannot take CSS variables
 * (Mermaid theme variables, luminance maths). Returns "" when unresolvable. */
export function resolveColor(value: string): string {
  const m = /^var\((--[\w-]+)\)$/.exec(value.trim());
  if (!m) return value;
  if (typeof document === "undefined") return "";
  return getComputedStyle(document.documentElement).getPropertyValue(m[1]).trim();
}

function luminance(hex: string): number {
  const c = [1, 3, 5].map((i) => {
    const v = parseInt(hex.slice(i, i + 2), 16) / 255;
    return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
}

/** Black or white, whichever has the higher contrast against the fill (>= 4.5:1 for every health fill).
 * @implements WID-086 */
export function textOn(fill: string): string {
  const l = luminance(resolveColor(fill));
  return (l + 0.05) / 0.05 >= 1.05 / (l + 0.05) ? "var(--on-health-dark)" : "var(--on-health-light)";
}
