"use client";

/**
 * views/inbox/PoolTablePanel.tsx — the Ops section's per-account pool table,
 * rendered off the read-only `pool_records_get` MCP tool: account_id,
 * provider, tariff, state, five-hour and seven-day utilisation with reset
 * time, accumulated spend per account and for the pool, and for a parked
 * record its reason and a ticking countdown. Only identifiers and metadata
 * are shown — the payload carries no token, key or credential path. Reads
 * the way the Agents panel does (`useTool`): empty only for a zero-record answer.
 *
 * @implements WID-071
 * @implements COM-926
 * @implements REQ-190
 * @implements WID-102
 */
import { useEffect, useState } from "react";
import { unavailable, useTool } from "@/components/AppBar/pipelineData";
import { uiText } from "@/config/uiPresentation";
import { formatWhen } from "@/views/board/DeliveryColumns";

interface Spend {
  cost_usd: number | null;
}

interface PoolRow {
  account_id: string;
  provider: string;
  tariff: string | null;
  state: string;
  disabled_until: string | null;
  park_reason: string | null;
  unusable_reason: string | null;
  five_hour_utilization: number | null;
  five_hour_resets_at: string | null;
  seven_day_utilization: number | null;
  seven_day_resets_at: string | null;
  spend: Spend | null;
}

interface ActiveRow {
  role: string;
  provider: string;
  account_id: string;
}

interface PoolPayload {
  records?: PoolRow[];
  active?: ActiveRow[];
  pool_spend?: Spend | null;
}

const pct = (v: number | null) => (typeof v === "number" ? `${Math.round(v <= 1 ? v * 100 : v)}%` : "—");
const usd = (s: Spend | null | undefined) => (typeof s?.cost_usd === "number" ? s.cost_usd.toFixed(2) : "—");
const at = (iso: string | null) => {
  const t = iso ? Date.parse(iso) : NaN;
  return Number.isNaN(t) ? "—" : formatWhen(new Date(t).toISOString());
};

function countdown(until: string | null, now: number): string {
  const t = until ? Date.parse(until) : NaN;
  if (Number.isNaN(t)) return "—";
  const s = Math.max(0, Math.round((t - now) / 1000));
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

/** `ready`: the screen's main data (the inbox feed) has answered; nothing is requested before (WID-102). */
export function PoolTablePanel({ ready = false }: { ready?: boolean }) {
  const block = useTool("pool_records_get", {}, ready);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, []);

  const data = block.state === "ok" ? (block.data as unknown as PoolPayload) : null;
  const rows = data?.records ?? [];
  // Roles running now per "provider/account": one active account per provider (COM-123).
  const running = new Map<string, string[]>();
  for (const a of data?.active ?? []) {
    const key = `${a.provider}/${a.account_id}`;
    running.set(key, [...(running.get(key) ?? []), a.role]);
  }

  return (
    <div className="pool-table-panel" data-spec-id="WID-150" data-testid="pool-table-panel">
      <h4>{uiText("poolTitle")}</h4>
      {block.state === "loading" && <div data-testid="pool-table-loading">{uiText("poolLoading")}</div>}
      {block.state === "error" && <div role="alert" data-testid="pool-table-error">{unavailable("The account pool", block)}</div>}
      {block.state === "ok" && rows.length === 0 && (
        <div data-testid="pool-table-empty">{uiText("poolEmpty")}</div>
      )}
      {block.state === "ok" && rows.length > 0 && (
        <table data-testid="pool-table">
          <thead>
            <tr>
              <th>{uiText("poolColAccount")}</th>
              <th>{uiText("poolColProvider")}</th>
              <th>{uiText("poolColTariff")}</th>
              <th>{uiText("poolColState")}</th>
              <th>{uiText("poolColFiveHour")}</th>
              <th>{uiText("poolColSevenDay")}</th>
              <th>{uiText("poolColSpent")}</th>
              <th>{uiText("poolColParked")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr
                key={`${r.provider}/${r.account_id}`}
                data-testid="pool-table-row"
                data-active={running.has(`${r.provider}/${r.account_id}`) ? "true" : undefined}
              >
                <td>
                  {r.account_id}
                  {running.has(`${r.provider}/${r.account_id}`) && (
                    <span data-testid="pool-active-marker">
                      {" "}
                      ● {uiText("poolActive")} ({running.get(`${r.provider}/${r.account_id}`)?.join(", ")})
                    </span>
                  )}
                </td>
                <td>{r.provider}</td>
                <td>{r.tariff ?? "—"}</td>
                <td>{r.state}</td>
                <td>
                  {pct(r.five_hour_utilization)} · {at(r.five_hour_resets_at)}
                </td>
                <td>
                  {pct(r.seven_day_utilization)} · {at(r.seven_day_resets_at)}
                </td>
                <td>{usd(r.spend)}</td>
                <td>
                  {r.state === "parked" &&
                    `${r.park_reason ?? "—"} · ${countdown(r.disabled_until, now)}`}
                  {r.state === "unusable" && (r.unusable_reason ?? "—")}
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr data-testid="pool-table-total">
              <td colSpan={6}>{uiText("poolTotal")}</td>
              <td>{usd(data?.pool_spend)}</td>
              <td />
            </tr>
          </tfoot>
        </table>
      )}
    </div>
  );
}
