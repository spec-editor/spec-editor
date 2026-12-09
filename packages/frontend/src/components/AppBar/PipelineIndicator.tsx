"use client";

/**
 * @implements WID-091
 * @implements WID-102
 * @implements COM-933 — shows «restarting to <rev>» while the server restarts after a blue promotion
 * @implements REQ-190 — hover gives the reason for the shown state
 * @implements COM-921— shows a supervisor restart after failed health probes, with its reason
 * @implements COM-2621 — shows the lifecycle state and the running warm-up step with its elapsed time
 *
 * Header chip showing pipeline state (stopped / attention / normal / no data, or a
 * neutral pending state while loading). Problem states open their reason
 * in place, with an explicit link to Timeline → Agents (REQ-190).
 */
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { pipelineLabel, usePipelineState } from "@/components/AppBar/pipelineData";
import { uiText } from "@/config/uiPresentation";
import { useHasPlugins } from "@/shell/pluginLoader";
import { findView } from "@/shell/registry";
import { formatWhen } from "@/views/board/DeliveryColumns";

/** Address of Timeline → Agents as the shell registers it (view id `timeline` and its time × media cell). */
export function agentsHref(): string {
  const view = findView("timeline")?.view;
  return `?time=${view?.timeAxis ?? "design"}&media=${view?.mediaAxis ?? "dynamic"}&view=timeline`;
}

export function PipelineIndicator() {
  const { state, reason, lastAnswerAt, restart, restartingTo, lifecycle } = usePipelineState();
  const hasPlugins = useHasPlugins();
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLDivElement>(null);
  const popup = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState({ top: 0, left: 0 });
  const reasonId = useId();
  const why = [reason, restart, lifecycle && `Lifecycle: ${lifecycle}.`].filter(Boolean).join(" ");
  const warming = typeof lifecycle === "string" && lifecycle !== "running";
  useLayoutEffect(() => {
    if (!open || !wrap.current) return;
    const anchor = wrap.current.getBoundingClientRect();
    const width = Math.min(406, window.innerWidth - 24);
    setPosition({ top: anchor.bottom + 6, left: Math.max(12, Math.min(anchor.right - width, window.innerWidth - width - 12)) });
    popup.current?.querySelector("a")?.focus({ preventScroll: true });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const close = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as Node) && !popup.current?.contains(e.target as Node)) setOpen(false); };
    const dismiss = () => setOpen(false);
    const scroll = (e: Event) => { if (!popup.current?.contains(e.target as Node)) dismiss(); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") { setOpen(false); wrap.current?.querySelector("button")?.focus(); } };
    document.addEventListener("pointerdown", close);
    document.addEventListener("keydown", escape);
    document.addEventListener("scroll", scroll, true);
    window.addEventListener("resize", dismiss);
    return () => {
      document.removeEventListener("pointerdown", close);
      document.removeEventListener("keydown", escape);
      document.removeEventListener("scroll", scroll, true);
      window.removeEventListener("resize", dismiss);
    };
  }, [open]);

  if (!hasPlugins) return null;
  return (
    <div className="appbar-pipeline-wrap" ref={wrap}>
      <button
        type="button"
        className={`toolbar-btn appbar-pipeline-indicator appbar-pipeline-${state}`}
        data-spec-id="WID-091"
        data-testid="pipeline-indicator"
        data-state={state}
        data-lifecycle={lifecycle ?? undefined}
        data-restart-reason={restart?.startsWith("restarted:") ? "health_probe_failed" : undefined}
        title={why}
        data-tip={why}
        aria-expanded={open}
        aria-controls={reasonId}
        onClick={() => state === "normal" ? window.location.assign(agentsHref()) : setOpen((value) => !value)}
      >
        {state === "restarting" && restartingTo ? `restarting to ${restartingTo}` : pipelineLabel(state)}
        {state === "nodata" && lastAnswerAt ? ` (last ${formatWhen(lastAnswerAt.toISOString())})` : ""}
        {restart ? ` · ${restart}` : ""}
        {warming ? ` · ${lifecycle}` : ""}
      </button>
      {open && createPortal(
        <div ref={popup} id={reasonId} style={position} className="appbar-pipeline-reason" role="region" aria-label={uiText("pipelineReasonLabel")} data-testid="pipeline-reason">
          <p>{why}</p>
          <a href={agentsHref()}>{uiText("pipelineOpenAgents")}</a>
          <button type="button" className="toolbar-btn" onClick={() => { setOpen(false); wrap.current?.querySelector("button")?.focus(); }}>{uiText("pipelineCloseReason")}</button>
        </div>, document.body,
      )}
    </div>
  );
}
