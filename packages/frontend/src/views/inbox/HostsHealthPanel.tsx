"use client";

/**
 * views/inbox/HostsHealthPanel.tsx — the Ops section's list of every HOST-*
 * from `agent_health`: ports, current revision and the separate HTTP probe of
 * base_url and mcp_url. A failed probe marks the host not live and names the
 * failing URL.
 *
 * @implements REQ-112
 * @implements REQ-113
 * @implements REQ-099 — shares one in-flight `agent_health` call with the other panels at load.
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { LoadingState, ErrorBanner } from "@/components/ui";
import { sharedToolRead } from "@/components/AppBar/pipelineData";

interface Probe {
  url: string | null;
  ok: boolean;
  status: number | null;
  error: string | null;
}

interface HostHealth {
  id: string;
  ui_port: number | null;
  mcp_port: number | null;
  current_revision: string | null;
  base_url_probe: Probe;
  mcp_url_probe: Probe;
  live: boolean;
  failing_urls: string[];
}

const probeText = (p: Probe) => `${p.url ?? "—"} ${p.ok ? "OK" : `FAIL${p.status ? ` ${p.status}` : ""}`}`;

/** @implements REQ-188 — an empty failing list is omitted from the host line. */
export function HostsHealthPanel() {
  const mcp = useMcp();
  const [hosts, setHosts] = useState<HostHealth[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const result = (await sharedToolRead(mcp, "agent_health")) as { hosts?: HostHealth[] };
      setHosts(result.hosts ?? []);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load hosts");
      setHosts(null);
    } finally {
      setLoading(false);
    }
  }, [mcp]);

  useEffect(() => {
    void load();
  }, [load]);

  if (hosts?.length === 0 && !loading && !error) return null;

  return (
    <div className="hosts-health-panel" data-testid="hosts-health-panel" data-spec-id="WID-148">
      <h4>Hosts</h4>
      {loading && <LoadingState message="Loading hosts…" source="agent_health" onRetry={() => void load()} />}
      {error && <ErrorBanner message={error} onRetry={() => void load()} />}
      {hosts && !loading && (
        <ul>
          {hosts.map((h) => {
            const failing = h.failing_urls.map((url) => url.trim()).filter(Boolean);
            return (
              <li
                key={h.id}
                data-testid={`host-${h.id}`}
                data-live={String(h.live)}
                style={h.live ? undefined : { color: "var(--host-stale)", fontWeight: 600 }}
              >
                {h.id} · {h.live ? "live" : "not live"} · UI {h.ui_port ?? "—"} · MCP {h.mcp_port ?? "—"} · rev{" "}
                {h.current_revision ?? "—"} · base {probeText(h.base_url_probe)} · mcp {probeText(h.mcp_url_probe)}
                {!h.live && failing.length > 0 && ` · failing: ${failing.join(", ")}`}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
