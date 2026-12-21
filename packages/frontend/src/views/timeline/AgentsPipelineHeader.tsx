"use client";

/**
 * @implements WID-092
 * @implements WID-112 — groups active agents by team and marks composed roles with their base role
 * @implements WID-161 — header role rows show the role and its slots, no model name
 * @implements REQ-190
 * @implements CON-082 — collapsible pool accounts table and stand block beside the lanes
 * @implements WID-102
 * @implements WID-071 — active account per provider with running tasks, parked countdown, inoperable state
 * @implements COM-1025 — the memory backend in use beside the state line
 * @implements REQ-507 — registry_get shares one read and re-reads only on registry-changing events
 *
 * Pipeline content of Timeline → Agents: a header strip (state line first,
 * then busy/total slots per role) and an explicitly opened side
 * panel with the pool accounts table and the stand block. The state comes from
 * the same `usePipelineState` as the app-bar chip. Loading shows skeleton rows,
 * a failed read the standard error banner.
 */
import { useEffect, useState, type ReactNode } from "react";
import { uiText } from "@/config/uiPresentation";
import { ErrorBanner } from "@/components/ui";
import { groupAgentsByTeam, useAgentTeams } from "./agentTeams";
import { REGISTRY_JOURNAL_KINDS, unavailable, agentRows, pct, rows, text, useTool, usePipelineState, pipelineLabel, when, type Block } from "@/components/AppBar/pipelineData";

type Rec = Record<string, unknown>;

function Skeleton() {
  return <div className="pipeline-skeleton" data-testid="pipeline-skeleton" aria-busy="true" />;
}

function Gate({ id, block, children }: { id: string; block: Block<unknown>; children: ReactNode }) {
  if (block.state === "loading") return <><Skeleton /><Skeleton /></>;
  if (block.state === "error") return <div data-testid={`pipeline-${id}-error`}><ErrorBanner message={unavailable(`The ${id} data`, block)} /></div>;
  return <>{children}</>;
}

function nonEmptyText(v: unknown): string | undefined {
  return typeof v === "string" && v.trim() ? v.trim() : undefined;
}

function agentId(a: Rec): string {
  return nonEmptyText(a.key) ?? nonEmptyText(a.role) ?? nonEmptyText(a.id) ?? "—";
}

function composedSourceRole(a: Rec): string | undefined {
  if (a.composed !== true) return undefined;
  return nonEmptyText(a.source_role) ?? nonEmptyText(a.role);
}

/** @implements REQ-214 — compact metadata, no account-name line or health probes.
 *  @implements WID-171 — quick navigation to the Queues & Incoming summary panel. */
export function AgentsPipelineHeader({
  onShowPool,
  poolOpen = false,
  onOpenQueues,
}: {
  onShowPool?: () => void;
  poolOpen?: boolean;
  onOpenQueues?: () => void;
}) {
  const { state, reason } = usePipelineState();
  const health = useTool("registry_get", { fields: "timeline" }, true, 0, REGISTRY_JOURNAL_KINDS);
  const agents = health.state === "ok" ? agentRows(health.data.agents) : [];
  const teamOf = useAgentTeams();
  const byId = new Map<string, Rec>();
  const ids: string[] = [];
  for (const a of agents) {
    const id = agentId(a);
    if (!byId.has(id)) {
      byId.set(id, a);
      ids.push(id);
    }
  }
  const groups = groupAgentsByTeam(ids, teamOf);
  return (
    <div className="agents-pipeline-header" data-spec-id="WID-092" data-testid="agents-pipeline-header">
      <div className="agents-pipeline-state" data-testid="agents-pipeline-state" data-state={state} title={reason} data-tip={reason}>
        {pipelineLabel(state)}{reason ? ` — ${reason}` : ""}
      </div>
      <div className="agents-pipeline-memory" data-testid="pipeline-memory-backend">
        Memory backend: {health.state === "ok" ? (
          typeof health.data.memory_backend === "string" && health.data.memory_backend.trim()
            ? health.data.memory_backend
            : uiText("memoryBackendMissing")
        ) : health.state === "error" ? unavailable("the memory backend", health) : "loading…"}
      </div>
      <Gate id="roles" block={health}>
        {agents.length === 0 ? <div data-testid="pipeline-roles-empty">No data.</div> : (
          <div className="agents-pipeline-roles" data-spec-id="WID-161">
            {groups.map((g, gi) => (
              <div key={g.key} className="agents-pipeline-group" data-spec-id="WID-112" data-testid="pipeline-team-group" data-team={g.key}
                style={gi > 0 ? { borderTop: "1px solid var(--border)", marginTop: 4, paddingTop: 4 } : undefined}>
                <div className="agents-pipeline-group-label" data-testid="pipeline-team-label">{g.label}</div>
                {g.roles.map((id) => {
                  const a = byId.get(id)!;
                  const composed = a.composed === true;
                  const sourceRole = composedSourceRole(a);
                  return (
                    <div
                      key={id}
                      className="agents-pipeline-role"
                      data-testid="pipeline-role-row"
                      data-agent={id}
                      data-composed={composed ? "true" : undefined}
                      data-source-role={sourceRole}
                    >
                      <span className="agents-pipeline-role-name">{id}</span>
                      {composed && (
                        <span className="agents-pipeline-role-composed" data-testid="pipeline-role-composed">
                          {" "}({sourceRole ? `composed from ${sourceRole}` : "composed"})
                        </span>
                      )}
                      {a.busy !== undefined && <>: {text(a.busy)}/{text(a.total ?? a.slots)} slots</>}
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        )}
      </Gate>
      {(onShowPool || onOpenQueues) && (
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          {onShowPool && (
            <button type="button" aria-expanded={poolOpen} onClick={onShowPool}>
              {poolOpen ? "Hide pool & stand" : "Show pool & stand"}
            </button>
          )}
          {onOpenQueues && (
            <button
              type="button"
              className="toolbar-btn"
              title="Open the Queues & Incoming summary panel."
              onClick={onOpenQueues}
              data-testid="agents-open-queues-incoming"
            >
              Queues &amp; Incoming
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function countdown(until: unknown, now: number): string {
  const t = typeof until === "string" ? Date.parse(until) : NaN;
  if (Number.isNaN(t)) return "—";
  const s = Math.max(0, Math.round((t - now) / 1000));
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

export function AgentsPipelineSide({ onClose }: { onClose?: () => void }) {
  const [open, setOpen] = useState(true);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, []);
  const pool = useTool("pool_records_get", {}, open);
  // @implements REQ-214 — the stand projection is tiny; economy_get includes every plan's attempts.
  const standState = useTool("projection_get", { key: "stand" }, open);
  const accounts = pool.state === "ok" ? rows(pool.data.records) : [];
  // Roles running now per "provider/account": one active account per provider (COM-123).
  const running = new Map<string, string[]>();
  if (pool.state === "ok") {
    for (const a of rows(pool.data.active)) {
      const key = `${text(a.provider)}/${text(a.account_id)}`;
      running.set(key, [...(running.get(key) ?? []), text(a.role)]);
    }
  }
  const stand = standState.state === "ok" && typeof standState.data.state === "object" && standState.data.state ? (standState.data.state as Rec) : null;
  return (
    <aside className={`agents-pipeline-side${open ? "" : " agents-pipeline-side--collapsed"}`} data-spec-id="WID-157" data-testid="agents-pipeline-side">
      <button data-spec-id="CON-082" type="button" className="agents-pipeline-toggle" aria-expanded={open} onClick={() => onClose ? onClose() : setOpen(!open)}>{open ? "Hide pool & stand" : "Show pool & stand"}</button>
      {open && (
        <>
          <h4>Pool accounts</h4>
          <Gate id="pool" block={pool}>
            {accounts.length === 0 ? <div data-testid="pipeline-pool-empty">No data.</div> : (
              <table><thead><tr><th>Account</th><th>Provider</th><th>Running</th><th>State</th><th>5h</th><th>Weekly</th><th>Parked until</th></tr></thead>
                <tbody>{accounts.map((r) => (
                  <tr key={text(r.account_id)} data-testid="pipeline-pool-row">
                    <td>{text(r.account_id)}</td><td>{text(r.provider)}</td>
                    <td data-testid="pipeline-pool-running">{running.get(`${text(r.provider)}/${text(r.account_id)}`)?.join(", ") ?? "—"}</td>
                    <td data-testid="pipeline-pool-state">
                      {r.state === "unusable" ? "inoperable" : r.state === "parked" ? `parked ${countdown(r.disabled_until, now)}` : "—"}
                    </td>
                    <td>{pct(r.five_hour_utilization)}</td>
                    <td>{pct(r.seven_day_utilization)}</td><td>{r.disabled_until ? when(r.disabled_until) : "—"}</td>
                  </tr>))}</tbody></table>
            )}
          </Gate>
          <h4>Stand</h4>
          <Gate id="stand" block={standState}>
            {!stand ? <div data-testid="pipeline-stand-empty">No data.</div> : (
              <dl data-testid="pipeline-stand">
                <dt>Serving</dt><dd>{text(stand.serving ?? stand.copy)}</dd>
                <dt>Revision</dt><dd>{text(stand.revision)}</dd>
                <dt>Deployed</dt><dd>{when(stand.deployed_at)}</dd>
                <dt>Staleness</dt><dd>{text(stand.stale)}</dd>
              </dl>
            )}
          </Gate>
        </>
      )}
    </aside>
  );
}
