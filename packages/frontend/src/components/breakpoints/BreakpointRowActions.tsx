"use client";

/**
 * BreakpointRowActions — the "Mark obsolete" / "Restore" action on a
 * breakpoint's row of the Delivery tab. It reuses the card's pieces: the
 * label from `shell/breakpointRemoval`, the confirmation from
 * `ObsoleteToggleDialog`, and the same `breakpoint_set_lifecycle` MCP call
 * the card writes through; no tool is added. The confirmed state goes out
 * as a `breakpoint-lifecycle-changed` window event, which the card's view
 * listens to, so row and card agree without a reload.
 *
 * @implements CON-051
 */
import { useCallback, useEffect, useState } from "react";
import { useMcp } from "@/mcp/McpContext";
import { lifecycleToggleLabel, type BreakpointLifecycleState } from "@/shell/breakpointRemoval";
import { resolveObsoleteToggleTarget } from "@/shell/breakpointObsoleteToggleOutcome";
import { ObsoleteToggleDialog } from "./ObsoleteToggleDialog";

export const BREAKPOINT_LIFECYCLE_EVENT = "breakpoint-lifecycle-changed";
const SET_LIFECYCLE_TOOL = "breakpoint_set_lifecycle";

/** Breakpoint source elements, as the card view recognises them. */
export function isBreakpointId(id: string): boolean {
  return id.startsWith("SRC-BP-");
}

export function BreakpointRowActions({ breakpointId, title }: { breakpointId: string; title?: string }) {
  const mcp = useMcp();
  const [state, setState] = useState<BreakpointLifecycleState | null>(null);
  const [asking, setAsking] = useState<HTMLElement | null | false>(false);
  const [busy, setBusy] = useState(false);
  const [undo, setUndo] = useState<BreakpointLifecycleState | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    mcp
      .callToolJson<{ lifecycle_state?: string; lifecycle?: string }>("breakpoint_get", { id: breakpointId })
      .then((r) => {
        const s = r.lifecycle_state ?? r.lifecycle ?? "active";
        if (live && (s === "active" || s === "obsolete")) setState(s);
      })
      .catch(() => {});
    const onChange = (e: Event) => {
      const d = (e as CustomEvent<{ id: string; lifecycle: string }>).detail;
      if (d?.id === breakpointId && (d.lifecycle === "active" || d.lifecycle === "obsolete")) setState(d.lifecycle);
    };
    window.addEventListener(BREAKPOINT_LIFECYCLE_EVENT, onChange);
    return () => {
      live = false;
      window.removeEventListener(BREAKPOINT_LIFECYCLE_EVENT, onChange);
    };
  }, [mcp, breakpointId]);

  const write = useCallback(
    async (target: BreakpointLifecycleState): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        const r = await mcp.callToolJson<{ error?: string }>(SET_LIFECYCLE_TOOL, {
          id: breakpointId,
          lifecycle: target,
          by: "operator",
        });
        if (r?.error) throw new Error(r.error);
        setState(target);
        window.dispatchEvent(
          new CustomEvent(BREAKPOINT_LIFECYCLE_EVENT, { detail: { id: breakpointId, lifecycle: target } }),
        );
        return true;
      } catch (e) {
        setError(e instanceof Error ? e.message : "Lifecycle change failed");
        return false;
      } finally {
        setBusy(false);
      }
    },
    [mcp, breakpointId],
  );

  if (!state) return null;
  const summary = { id: breakpointId, title: title ?? breakpointId, lifecycleState: state };

  return (
    <span data-spec-id="CON-051" data-testid="delivery-bp-lifecycle">
      <button
        type="button"
        className="toolbar-btn"
        disabled={busy}
        onClick={(e) => setAsking(e.currentTarget)}
        data-testid="delivery-bp-lifecycle-toggle"
      >
        {lifecycleToggleLabel(state)}
      </button>
      {asking !== false && (
        <ObsoleteToggleDialog
          breakpoint={summary}
          busy={busy}
          returnFocusTo={asking}
          onCancel={() => setAsking(false)}
          onConfirm={() => {
            const previous = state;
            void write(resolveObsoleteToggleTarget(previous)).then((ok) => {
              setAsking(false);
              if (ok) setUndo(previous);
            });
          }}
        />
      )}
      {undo && (
        <span role="status" data-testid="delivery-bp-lifecycle-undo-bar">
          {state === "obsolete" ? "Marked obsolete" : "Restored"}{" "}
          <button
            type="button"
            className="toolbar-btn"
            disabled={busy}
            onClick={() => void write(undo).then((ok) => ok && setUndo(null))}
            data-testid="delivery-bp-lifecycle-undo"
          >
            Undo
          </button>
        </span>
      )}
      {error && (
        <span role="alert" data-testid="delivery-bp-lifecycle-error">
          {error}
        </span>
      )}
    </span>
  );
}
