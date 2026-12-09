"use client";

/**
 * views/inbox/ModulesPanel.tsx — the Ops section's read-only Modules table from
 * `agent_health`: one row per extension point with its implementation, the
 * plugin that provides it and the version. No control changes a choice.
 *
 * @implements COM-1025
 */
import { ErrorBanner } from "@/components/ui";
import { unavailable, rows, text, useTool } from "@/components/AppBar/pipelineData";

export function ModulesPanel() {
  const health = useTool("agent_health");
  const modules = health.state === "ok" ? rows(health.data.modules) : [];
  if (health.state === "ok" && modules.length === 0) return null;
  return (
    <div className="modules-panel" data-testid="modules-panel" data-spec-id="WID-149">
      <h4>Modules</h4>
      {health.state === "loading" && <div aria-busy="true">Loading modules…</div>}
      {health.state === "error" && <ErrorBanner message={unavailable("Modules", health)} />}
      {health.state === "ok" && (
        <table>
          <thead><tr><th>Point</th><th>Implementation</th><th>Plugin</th><th>Version</th></tr></thead>
          <tbody>
            {modules.map((m) => (
              <tr key={text(m.point)} data-testid="modules-row">
                <td>{text(m.point)}</td><td>{text(m.implementation)}</td><td>{text(m.plugin)}</td><td>{text(m.version)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
