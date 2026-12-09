"use client";

/**
 * useControlVisibility — shared guard for WID-057: a control whose action
 * depends on an MCP tool being present on the connected server must be
 * absent from the DOM when that tool isn't there, not rendered disabled.
 *
 * @implements WID-057
 *
 * Resolves once per (client, toolName): `null` while the check is in
 * flight — callers should render nothing in that state too, not a
 * disabled control — then `true`/`false`. A failed `listTools()` call
 * resolves to `false`, same as the tool genuinely being absent.
 *
 * `ElementDetail`'s Edit/New-sibling/Delete actions and `EditToolbar`'s
 * "＋ New element" button both gate on `write_element` through this hook
 * rather than each running its own `listTools()` check.
 */
import { useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";

export function useControlVisibility(toolName: string): boolean | null {
  const mcp = useMcp();
  const [available, setAvailable] = useState<boolean | null>(null);

  useEffect(() => {
    let cancelled = false;
    setAvailable(null);
    mcp
      .listTools()
      .then((tools) => {
        if (!cancelled) setAvailable(tools.some((t) => t.name === toolName));
      })
      .catch(() => {
        if (!cancelled) setAvailable(false);
      });
    return () => {
      cancelled = true;
    };
  }, [mcp, toolName]);

  return available;
}
