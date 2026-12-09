import { useEffect, useState } from "react";
import { getMcpBaseUrl } from "@/mcp/McpClient";

/**
 * @implements COM-1736
 * Page-level banner «stand copy: <copy>, data not live» when `/capabilities` of the connected
 * MCP server reports `core.copy` other than blue; absent on the blue copy.
 */
export function StandBanner() {
  const [copy, setCopy] = useState<string | null>(null);
  useEffect(() => {
    const base = getMcpBaseUrl();
    if (!base) return;
    let alive = true;
    fetch(`${base}/capabilities`)
      .then((res) => (res.ok ? res.json() : {}))
      .then((caps: { core?: { copy?: string } }) => alive && setCopy(caps?.core?.copy ?? null))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);
  if (!copy || copy === "blue") return null;
  return (
    <div role="alert" className="stand-banner" data-spec-id="WID-144" data-testid="stand-banner">
      {`stand copy: ${copy}, data not live`}
    </div>
  );
}
