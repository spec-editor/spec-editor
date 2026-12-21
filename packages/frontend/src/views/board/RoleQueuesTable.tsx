"use client";

/**
 * Role Queues table control within the Queues & Incoming summary panel:
 * queries `spec_editor_system` (`command: "agents_status_read"`) and renders
 * per-role live state, Busy / Total slots, queued count, waiting-for-plan
 * count, paused/dead count, and active task IDs.
 *
 * @implements CON-217
 * @implements CON-217.render_role_queues_table
 * @implements WID-171
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { ErrorBanner, LoadingState } from "@/components/ui";

export const ROLE_QUEUE_ROLES = [
  "analysis-coordinator",
  "delivery-coordinator",
  "coding",
  "devops",
  "tester",
  "reengineer",
] as const;

export type CanonicalQueueRole = (typeof ROLE_QUEUE_ROLES)[number];

export interface RoleQueueRow {
  role: string;
  state: string;
  slotsBusy: number;
  slotsTotal: number;
  queuedCount: number;
  waitingForPlanCount: number;
  pausedCount: number;
  deadCount: number;
  pausedDeadCount: number;
  activeTaskIds: string[];
}

interface AgentsStatusPayload {
  status?: string;
  message?: string;
  error?: string;
  agents?: {
    roles?: unknown;
  };
  roles?: unknown;
}

type UnknownRecord = Record<string, unknown>;

function isRecord(value: unknown): value is UnknownRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function toNonNegativeInt(value: unknown): number {
  if (typeof value === "number" && Number.isFinite(value) && value >= 0) {
    return Math.trunc(value);
  }
  return 0;
}

function countItems(value: unknown): number {
  if (Array.isArray(value)) return value.length;
  return toNonNegativeInt(value);
}

function extractTaskIds(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const out: string[] = [];
  for (const entry of value) {
    let id = "";
    if (typeof entry === "string") {
      id = entry.trim();
    } else if (isRecord(entry)) {
      const rawId = entry.task_id ?? entry.id;
      if (typeof rawId === "string" || typeof rawId === "number") {
        id = String(rawId).trim();
      }
    }
    if (id && !seen.has(id)) {
      seen.add(id);
      out.push(id);
    }
  }
  return out;
}

function buildRow(role: string, raw?: UnknownRecord): RoleQueueRow {
  if (!raw) {
    return {
      role,
      state: "stopped",
      slotsBusy: 0,
      slotsTotal: 0,
      queuedCount: 0,
      waitingForPlanCount: 0,
      pausedCount: 0,
      deadCount: 0,
      pausedDeadCount: 0,
      activeTaskIds: [],
    };
  }
  const slotsObj = isRecord(raw.slots) ? raw.slots : undefined;
  const state =
    typeof raw.state === "string" && raw.state.trim() ? raw.state.trim() : "stopped";
  const slotsBusy = toNonNegativeInt(raw.slots_busy ?? slotsObj?.busy);
  const slotsTotal = toNonNegativeInt(raw.slots_total ?? slotsObj?.total);
  const queuedCount = countItems(raw.queued ?? raw.queued_count);
  const waitingForPlanCount = countItems(
    raw.waits_for_plan ?? raw.waiting_for_plan ?? raw.waiting_for_plan_count,
  );
  const pausedCount = countItems(raw.paused ?? raw.paused_count);
  const deadCount = countItems(raw.dead_runs ?? raw.dead ?? raw.dead_count);
  const activeTaskIds = extractTaskIds(raw.in_progress ?? raw.active_task_ids);

  return {
    role,
    state,
    slotsBusy,
    slotsTotal,
    queuedCount,
    waitingForPlanCount,
    pausedCount,
    deadCount,
    pausedDeadCount: pausedCount + deadCount,
    activeTaskIds,
  };
}

// @implements CON-217
// @implements CON-217.render_role_queues_table
export function normalizeRoleQueueRows(payload: unknown): RoleQueueRow[] {
  const root = isRecord(payload) ? payload : {};
  const agentsContainer = isRecord(root.agents) ? root.agents : root;
  const rawRoles = agentsContainer.roles;

  const byRole = new Map<string, UnknownRecord>();
  if (Array.isArray(rawRoles)) {
    for (const entry of rawRoles) {
      if (!isRecord(entry)) continue;
      const roleName = typeof entry.role === "string" ? entry.role.trim() : "";
      if (roleName) byRole.set(roleName, entry);
    }
  } else if (isRecord(rawRoles)) {
    for (const [key, entry] of Object.entries(rawRoles)) {
      const roleName = key.trim();
      if (roleName && isRecord(entry)) {
        byRole.set(roleName, { role: roleName, ...entry });
      }
    }
  }

  const ordered: RoleQueueRow[] = ROLE_QUEUE_ROLES.map((role) =>
    buildRow(role, byRole.get(role)),
  );
  const canonicalSet = new Set<string>(ROLE_QUEUE_ROLES);
  for (const [role, entry] of byRole.entries()) {
    if (!canonicalSet.has(role)) {
      ordered.push(buildRow(role, entry));
    }
  }
  return ordered;
}

export function formatPausedDeadCount(pausedCount: number, deadCount: number): string {
  const total = pausedCount + deadCount;
  if (total === 0) return "0";
  const parts: string[] = [];
  if (pausedCount > 0) parts.push(`${pausedCount} paused`);
  if (deadCount > 0) parts.push(`${deadCount} dead`);
  return `${total} (${parts.join(", ")})`;
}

function stateBadgeColor(state: string): string {
  switch (state.toLowerCase()) {
    case "running":
      return "var(--success)";
    case "draining":
      return "var(--warning)";
    case "error":
    case "dead":
      return "var(--error)";
    default:
      return "var(--text-muted)";
  }
}

// @implements CON-217
// @implements CON-217.render_role_queues_table
export function renderRoleQueuesTable() {
  return <RoleQueuesTable />;
}

// @implements CON-217
// @implements CON-217.render_role_queues_table
export function RoleQueuesTable() {
  const mcp = useMcp();
  const [payload, setPayload] = useState<AgentsStatusPayload | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const reqIdRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const load = useCallback(async () => {
    const reqId = ++reqIdRef.current;
    setLoading(true);
    setError(null);
    try {
      const res = await mcp.callToolJson<AgentsStatusPayload>("spec_editor_system", {
        command: "agents_status_read",
      });
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      if (!res || typeof res !== "object") {
        throw new Error("Invalid response from agents_status_read");
      }
      if (res.status === "error" || (typeof res.error === "string" && res.error.trim())) {
        throw new Error(res.message || res.error || "Failed to load role queues");
      }
      setPayload(res);
    } catch (e: unknown) {
      if (!mountedRef.current || reqId !== reqIdRef.current) return;
      setError(e instanceof Error && e.message ? e.message : String(e));
    } finally {
      if (mountedRef.current && reqId === reqIdRef.current) {
        setLoading(false);
      }
    }
  }, [mcp]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleRefresh = useCallback(() => {
    void load();
  }, [load]);

  const rows = useMemo(() => normalizeRoleQueueRows(payload), [payload]);

  return (
    <section
      data-spec-id="CON-217"
      data-testid="role-queues-table"
      className="role-queues-panel"
      aria-label="Role Queues"
      style={{
        background: "var(--bg-panel)",
        border: "1px solid var(--border)",
        borderRadius: 6,
        padding: 10,
        minWidth: 0,
        width: "100%",
        boxSizing: "border-box",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          marginBottom: 8,
        }}
      >
        <h3 style={{ margin: 0, fontSize: 13, fontWeight: 600 }}>Role Queues</h3>
        <button
          type="button"
          className="toolbar-btn"
          onClick={handleRefresh}
          data-testid="role-queues-refresh"
        >
          Refresh
        </button>
      </div>

      {error ? (
        <ErrorBanner message={error} onRetry={handleRefresh} />
      ) : loading && !payload ? (
        <LoadingState
          message="Loading role queues…"
          source="agents_status_read"
          onRetry={handleRefresh}
        />
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table
            aria-label="Role Queues"
            data-testid="role-queues-grid"
            style={{
              width: "100%",
              borderCollapse: "collapse",
              fontSize: 12,
              textAlign: "left",
            }}
          >
            <thead>
              <tr style={{ borderBottom: "1px solid var(--border)" }}>
                <th
                  scope="col"
                  data-testid="col-role"
                  style={{ padding: "5px 8px", color: "var(--text-secondary)", fontWeight: 600 }}
                >
                  Role
                </th>
                <th
                  scope="col"
                  data-testid="col-state"
                  style={{ padding: "5px 8px", color: "var(--text-secondary)", fontWeight: 600 }}
                >
                  State
                </th>
                <th
                  scope="col"
                  data-testid="col-slots"
                  style={{
                    padding: "5px 8px",
                    color: "var(--text-secondary)",
                    fontWeight: 600,
                    whiteSpace: "nowrap",
                  }}
                >
                  Busy / Total
                </th>
                <th
                  scope="col"
                  data-testid="col-queued"
                  style={{ padding: "5px 8px", color: "var(--text-secondary)", fontWeight: 600 }}
                >
                  Queued
                </th>
                <th
                  scope="col"
                  data-testid="col-waiting-for-plan"
                  style={{
                    padding: "5px 8px",
                    color: "var(--text-secondary)",
                    fontWeight: 600,
                    whiteSpace: "nowrap",
                  }}
                >
                  Waiting for Plan
                </th>
                <th
                  scope="col"
                  data-testid="col-paused-dead"
                  style={{
                    padding: "5px 8px",
                    color: "var(--text-secondary)",
                    fontWeight: 600,
                    whiteSpace: "nowrap",
                  }}
                >
                  Paused / Dead
                </th>
                <th
                  scope="col"
                  data-testid="col-active-tasks"
                  style={{ padding: "5px 8px", color: "var(--text-secondary)", fontWeight: 600 }}
                >
                  Active Tasks
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr
                  key={row.role}
                  data-testid={`role-queue-row-${row.role}`}
                  data-role={row.role}
                  data-state={row.state}
                  style={{ borderBottom: "1px solid var(--border-subtle)" }}
                >
                  <th
                    scope="row"
                    data-testid="role-cell-name"
                    style={{
                      padding: "6px 8px",
                      fontWeight: 500,
                      fontFamily: "monospace",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {row.role}
                  </th>
                  <td
                    data-testid="role-cell-state"
                    data-state={row.state}
                    style={{ padding: "6px 8px", whiteSpace: "nowrap" }}
                  >
                    <span
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: 5,
                        color: stateBadgeColor(row.state),
                        fontWeight: 500,
                      }}
                    >
                      <span
                        aria-hidden="true"
                        style={{
                          width: 6,
                          height: 6,
                          borderRadius: "50%",
                          background: stateBadgeColor(row.state),
                          display: "inline-block",
                        }}
                      />
                      {row.state}
                    </span>
                  </td>
                  <td
                    data-testid="role-cell-slots"
                    style={{ padding: "6px 8px", fontVariantNumeric: "tabular-nums", whiteSpace: "nowrap" }}
                  >
                    {row.slotsBusy} / {row.slotsTotal}
                  </td>
                  <td
                    data-testid="role-cell-queued"
                    style={{ padding: "6px 8px", fontVariantNumeric: "tabular-nums" }}
                  >
                    {row.queuedCount}
                  </td>
                  <td
                    data-testid="role-cell-waiting-for-plan"
                    style={{ padding: "6px 8px", fontVariantNumeric: "tabular-nums" }}
                  >
                    {row.waitingForPlanCount}
                  </td>
                  <td
                    data-testid="role-cell-paused-dead"
                    data-paused-count={row.pausedCount}
                    data-dead-count={row.deadCount}
                    data-paused-dead-count={row.pausedDeadCount}
                    style={{
                      padding: "6px 8px",
                      fontVariantNumeric: "tabular-nums",
                      color: row.pausedDeadCount > 0 ? "var(--warning)" : undefined,
                      whiteSpace: "nowrap",
                    }}
                  >
                    {formatPausedDeadCount(row.pausedCount, row.deadCount)}
                  </td>
                  <td data-testid="role-cell-active-tasks" style={{ padding: "6px 8px" }}>
                    {row.activeTaskIds.length === 0 ? (
                      <span style={{ color: "var(--text-muted)" }}>—</span>
                    ) : (
                      <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                        {row.activeTaskIds.map((taskId) => (
                          <code
                            key={taskId}
                            data-testid="role-active-task-id"
                            style={{
                              fontSize: 11,
                              padding: "1px 5px",
                              borderRadius: 3,
                              background: "var(--bg-input)",
                              border: "1px solid var(--border-subtle)",
                              whiteSpace: "nowrap",
                            }}
                          >
                            {taskId}
                          </code>
                        ))}
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
