"use client";

/**
 * @implements WID-064
 * @implements WID-140
 *
 * Pool indicator of the Agents screen (SCR-014): the pool record each agent
 * runs on, the records waiting out a limit (reset time in local time plus a
 * countdown that ticks without a reload), and the records with broken
 * credentials as a separate state. Data comes from the read-only
 * `pool_records_get` MCP tool; only identifiers and metadata are shown.
 * `compact` is the engine-strip variant: the active records only.
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { toPoolIndicatorModel, type PoolIndicatorModel } from "@/domain/pool-indicator";
import { sharedToolRead } from "@/components/AppBar/pipelineData";
import { colors } from "@/styles/theme";
import { uiText } from "@/config/uiPresentation";
import { formatWhen } from "@/views/board/DeliveryColumns";
import { useModelFormatter } from "@/views/timeline/modelFormatter";

function countdown(until: string | null, now: number): string {
  const t = until ? Date.parse(until) : NaN;
  if (Number.isNaN(t)) return "—";
  const s = Math.max(0, Math.round((t - now) / 1000));
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(Math.floor(s / 3600))}:${p(Math.floor((s % 3600) / 60))}:${p(s % 60)}`;
}

function localTime(until: string | null): string {
  const t = until ? Date.parse(until) : NaN;
  return Number.isNaN(t) ? "—" : formatWhen(new Date(t).toISOString());
}

export function PoolIndicator({ compact, className }: { compact?: boolean; className?: string }) {
  const formatModel = useModelFormatter();
  const mcp = useMcp();
  const [model, setModel] = useState<PoolIndicatorModel>(() => toPoolIndicatorModel(null));
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    let alive = true;
    const load = () =>
      sharedToolRead(mcp, "pool_records_get")
        .then((r) => alive && setModel(toPoolIndicatorModel(r)))
        .catch(() => alive && setModel(toPoolIndicatorModel(null)));
    load();
    const poll = setInterval(load, 30000);
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => {
      alive = false;
      clearInterval(poll);
      clearInterval(tick);
    };
  }, [mcp]);

  return (
    <div className={`pool-indicator ${className || ""}`} data-spec-id="WID-064" data-testid="pool-indicator">
      {model.empty && <span data-testid="pool-indicator-empty">{uiText("poolIndicatorEmpty")}</span>}
      {model.active.map((a) => (
        <div key={`${a.role}-${a.provider}-${a.accountId}`} data-testid="pool-active">
          {a.role && `${a.role}: `}
          {a.provider} / {a.accountId} / {formatModel(a.model)}
        </div>
      ))}
      {!compact &&
        model.limited.map((l) => (
          <div
            key={`l-${l.provider}-${l.accountId}-${l.model}`}
            data-testid="pool-limited"
            style={{ color: colors.accent.warning }}
          >
            ⏳ {l.provider} / {l.accountId} / {formatModel(l.model)} — {localTime(l.disabledUntil)} ({countdown(l.disabledUntil, now)})
          </div>
        ))}
      {!compact &&
        model.broken.map((b) => (
          <div
            key={`b-${b.provider}-${b.accountId}-${b.model}`}
            data-testid="pool-broken"
            style={{ color: colors.accent.error, fontWeight: 600 }}
          >
            ⛔ {b.provider} / {b.accountId} / {formatModel(b.model)} — {uiText("poolIndicatorBroken")}
          </div>
        ))}
    </div>
  );
}
