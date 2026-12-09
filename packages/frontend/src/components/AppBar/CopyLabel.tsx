import { useEffect, useState } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";

/**
 * @implements COM-308
 * @implements COM-1190
 * @implements WID-066
 * Copy label, first line of the Run × Text Log view (not in the app bar): «green stand · revision <rev>» when the MCP server
 * reports `core.copy == "green"` in `/capabilities`; nothing on the blue copy.
 */
export function CopyLabel() {
  const [info, setInfo] = useState<{ copy?: string; revision?: string } | null>(null);
  useEffect(() => {
    const base = getMcpBaseUrl();
    if (!base) return;
    let alive = true;
    fetch(`${base}/capabilities`)
      .then((res) => (res.ok ? res.json() : {}))
      .then((caps: { core?: { copy?: string; revision?: string } }) => alive && setInfo(caps?.core ?? null))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  if (info?.copy !== "green") return null;
  return (
    <span className="copy-label" data-spec-id="WID-066" data-testid="copy-label">
      {`green stand · revision ${info.revision ?? "unknown"}`}
    </span>
  );
}
