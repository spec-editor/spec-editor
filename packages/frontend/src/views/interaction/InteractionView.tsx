"use client";

/**
 * views/interaction/InteractionView.tsx — design × dynamic of the view axes
 * (`?time=design&media=dynamic`), the «Interaction» tab: the steps of a
 * chosen scenario drawn in `next_step` order as interactions between chosen
 * lanes. Lanes, scenario and link rule live in the address (`lanes`,
 * `scenario`, `hops`, `rel`) and are restored from it on reload.
 *
 * @implements WID-012
 * @implements REQ-191 — default scenario with steps, full-sentence empty state, one message per step, wide searchable selects
 * @implements WID-097
 * @implements SRC-780 — diagram fills the area, wrapped labels, no bottom participant copies, scenario chosen in the tree (no dropdown), Fit and 100 % buttons
 * @implements COM-1869 — render_participant_headers: headers stick to the top while the diagram scrolls, no bottom copies (mirrorActors: false)
 * @implements CON-029 — link rule (max hops, counted relationship types)
 * @implements CON-030 — mode description before lanes and a scenario are chosen
 * @implements CON-061 — one-line toolbar, diagram owns the panel
 * @implements CON-062 — diagram viewport
 * @implements CON-063 — sticky lane headers, numbered messages, hover details, click opens the step
 * @implements CON-031 — lanes, scenario and rule kept in the address
 *
 * The same body serves run × image (`runMode`): the steps are limited to those
 * with operation events from `query_runtime` inside the window.
 * @implements WID-099
 * @implements CON-041 — only steps that happened, explanatory empty state
 * @implements CON-042 — count and last time per step, narrowing to one run
 * @implements REQ-406 — a failed load shows a hint and Retry that reloads the model and the runtime events
 * @implements COM-1492 — run selector stays mounted with «no events in this window» when the window is empty
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { ComponentPropsWithoutRef } from "react";
import { fitTransform, toCssTransform, zoomByFactor, zoomByWheel, type Transform } from "@/diagram/viewport";
import { resolveColor } from "../../styles/theme";
import { useThemeVersion } from "../../styles/themeChoice";
import { useMcp } from "@/mcp/McpContext";
import { fetchElementList, invalidateElementList } from "@/mcp/elementList";
import { uiText } from "@/config/uiPresentation";
import { formatWhen } from "../board/DeliveryColumns";
import { LoadingState, ErrorBanner } from "@/components/ui";
import type { ViewComponentProps } from "@/shell/types";
import {
  buildSequenceSource,
  chooseDefaultScenario,
  defaultLanes,
  eligibleScenarios,
  linkedElementIds,
  parseInteractionParams,
  scenarioStepList,
  serializeInteractionParams,
  stepActivity,
  windowSince,
  type InteractionState,
  type ModelElement,
  type OperationEvent,
} from "./interactionModel";

const MIN_LABEL_PX = 13;
const STEP_ID = /\b[A-Z]{2,}-\d+\b/;

/** @implements REQ-191 — size the selected label with its rendered typography and room for the arrow. */
function ReadableSelect({ style, ...props }: ComponentPropsWithoutRef<"select">) {
  const ref = useRef<HTMLSelectElement>(null);
  useLayoutEffect(() => {
    const select = ref.current;
    if (!select) return;
    const resize = () => {
      const css = getComputedStyle(select);
      const label = document.createElement("span");
      Object.assign(label.style, { position: "fixed", visibility: "hidden", whiteSpace: "pre" });
      for (const property of ["font-family", "font-size", "font-weight", "font-style", "font-stretch", "font-variant", "font-feature-settings", "font-variation-settings", "letter-spacing", "word-spacing", "text-transform"]) {
        label.style.setProperty(property, css.getPropertyValue(property));
      }
      label.textContent = select.selectedOptions[0]?.label ?? "";
      document.body.appendChild(label);
      const textWidth = label.getBoundingClientRect().width;
      label.remove();
      const edges = [css.paddingLeft, css.paddingRight, css.borderLeftWidth, css.borderRightWidth]
        .reduce((total, value) => total + (parseFloat(value) || 0), 0);
      select.style.width = `${Math.ceil(textWidth + edges + 36)}px`;
    };
    resize();
    document.fonts?.addEventListener("loadingdone", resize);
    return () => document.fonts?.removeEventListener("loadingdone", resize);
  });
  return <select {...props} ref={ref} style={{ ...style, boxSizing: "border-box", flex: "0 0 auto" }} />;
}

/**
 * @implements COM-1868 — render_message_labels: lifeline spacing (actor width + margin) is
 * sized so the longest message label wraps to two lines; capped so the diagram stays usable.
 */
function labelSpacing(source: string): number {
  const CHAR_PX = 7.5;
  const MARGIN = 60;
  const longest = Math.max(0, ...source.split("\n").filter((l) => /->>|Note over/.test(l)).map((l) => l.slice(l.indexOf(":") + 1).trim().length));
  return Math.min(520, Math.max(220, Math.ceil((longest * CHAR_PX) / 2) - MARGIN));
}

/** @implements REQ-191 — interrupt lifelines wherever a label occupies their column. */
function gapLifelines(svg: SVGSVGElement) {
  const labels = [...svg.querySelectorAll<SVGTextElement>("text")];
  // Mermaid identifies these lines as actor0, actor1, etc. Its renderer
  // overwrites their actor-line class, so select the actual generated ids.
  for (const line of svg.querySelectorAll<SVGLineElement>("line[id]")) {
    if (!/^actor\d+$/.test(line.id)) continue;
    line.setAttribute("data-interaction-lifeline", "");
    const matrix = line.getCTM();
    if (!matrix) continue;
    const x = line.x1.baseVal.value;
    const start = Math.min(line.y1.baseVal.value, line.y2.baseVal.value);
    const end = Math.max(line.y1.baseVal.value, line.y2.baseVal.value);
    const gaps = labels.flatMap((label) => {
      const labelMatrix = label.getCTM();
      if (!labelMatrix || !label.textContent?.trim()) return [];
      const box = label.getBBox();
      const transform = matrix.inverse().multiply(labelMatrix);
      const points = [new DOMPoint(box.x, box.y), new DOMPoint(box.x + box.width, box.y + box.height)]
        .map((point) => point.matrixTransform(transform));
      const left = Math.min(points[0].x, points[1].x) - 4;
      const right = Math.max(points[0].x, points[1].x) + 4;
      return x >= left && x <= right ? [[Math.min(points[0].y, points[1].y) - 4, Math.max(points[0].y, points[1].y) + 4]] : [];
    }).sort((a, b) => a[0] - b[0]);
    if (!gaps.length) continue;
    let cursor = start;
    const segments: SVGLineElement[] = [];
    const append = (from: number, to: number) => {
      if (to <= from) return;
      const segment = line.cloneNode(false) as SVGLineElement;
      segment.removeAttribute("id");
      segment.setAttribute("y1", String(from));
      segment.setAttribute("y2", String(to));
      segments.push(segment);
    };
    for (const [from, to] of gaps) {
      if (to <= cursor || from >= end) continue;
      append(cursor, Math.max(cursor, from));
      cursor = Math.min(end, Math.max(cursor, to));
    }
    append(cursor, end);
    line.replaceWith(...segments);
  }
}

/**
 * @implements CON-062 — viewport: fit on load (labels >= 13px), Ctrl/Cmd+wheel
 * zoom at the cursor, drag pan, double-click fit, keys +/-/0, plain wheel scrolls
 * @implements CON-061 — the SVG fills the panel below the toolbar
 * @implements COM-1868 — message labels wrap to two lines, full text on hover (<title>), spacing from the longest label
 * @implements CON-063 — sticky lane headers; hovering a message shows its step's
 * full title and id; clicking it opens the step
 */
function Diagram({
  source,
  fallbackSource,
  titles,
  fitRef,
  zoomRef,
  actualRef,
  onOpen,
  onRetry,
}: {
  source: string;
  /** Drawn when `source` does not parse (COM-1106: branches listed in a note). */
  fallbackSource?: string;
  titles: Map<string, string>;
  fitRef: { current: (() => void) | null };
  zoomRef: { current: ((factor: number) => void) | null };
  actualRef: { current: (() => void) | null };
  onOpen: (id: string) => void;
  onRetry: () => void;
}) {
  const vp = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const themeVersion = useThemeVersion();
  const [error, setError] = useState<string | null>(null);
  const [t, setT] = useState<Transform>({ scale: 1, x: 0, y: 0 });
  const [tip, setTip] = useState<{ x: number; y: number; text: string } | null>(null);
  const tr = useRef(t);
  tr.current = t;

  const fit = useCallback(() => {
    const svg = host.current?.querySelector("svg");
    if (!svg || !vp.current || !host.current) return;
    host.current.style.transform = "none";
    const c = vp.current.getBoundingClientRect();
    const r = svg.getBoundingClientRect();
    if (!r.width || !r.height) return;
    // Smallest label as rendered at scale 1 — the svg's viewBox may already shrink it.
    const sizes = [...svg.querySelectorAll<SVGTextElement>("text")]
      .filter((n) => (n.textContent ?? "").trim())
      .map((n) => (parseFloat(getComputedStyle(n).fontSize) || 16) * (n.getScreenCTM()?.a || 1));
    const px = sizes.length ? Math.min(...sizes) : 16;
    const next = fitTransform({ width: c.width, height: c.height }, { width: r.width, height: r.height }, 1, 8);
    const scale = Math.max(next.scale, MIN_LABEL_PX / px);
    setT({ scale, x: Math.max(0, (c.width - r.width * scale) / 2), y: 0 });
  }, []);
  const zoom = useCallback((factor: number) => {
    const rect = vp.current?.getBoundingClientRect();
    setT((cur) => zoomByFactor(cur, rect ? { x: rect.width / 2, y: rect.height / 2 } : { x: 0, y: 0 }, factor));
  }, []);
  fitRef.current = fit;
  actualRef.current = () => setT((cur) => ({ ...cur, scale: 1, x: 0, y: 0 }));
  zoomRef.current = zoom;

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        mermaid.initialize({
          startOnLoad: false,
          theme: "base",
          sequence: { mirrorActors: false, wrap: true, width: labelSpacing(source), actorMargin: 60, useMaxWidth: false },
          themeVariables: {
            primaryColor: resolveColor("var(--accent)"),
            primaryTextColor: resolveColor("var(--text)"),
            lineColor: resolveColor("var(--text-muted)"),
            secondaryColor: resolveColor("var(--bg-panel)"),
            tertiaryColor: resolveColor("var(--bg-input)"),
          },
        });
        const hasFallback = !!fallbackSource && fallbackSource !== source;
        const drawn = hasFallback && !(await mermaid.parse(source, { suppressErrors: true })) ? fallbackSource! : source;
        // @implements COM-1106 — fragments that parse but fail to render fall back to the branch note.
        const { svg } = await mermaid
          .render(`interaction-${Date.now()}`, drawn)
          .catch((e) => (hasFallback && drawn !== fallbackSource ? mermaid.render(`interaction-${Date.now()}-f`, fallbackSource!) : Promise.reject(e)));
        if (cancelled || !host.current) return;
        host.current.innerHTML = svg;
        // CON-061: size the drawing by its content, not by the panel — no empty rows below the last message.
        const el = host.current.querySelector("svg");
        const vb = el?.viewBox.baseVal;
        if (el && vb && vb.width && vb.height) {
          el.style.maxWidth = "none";
          el.setAttribute("width", String(vb.width));
          el.setAttribute("height", String(vb.height));
        }
        if (el) {
          // COM-1868: the full label is the native hover text of every message.
          el.querySelectorAll<SVGTextElement>(".messageText").forEach((n) => {
            const title = document.createElementNS("http://www.w3.org/2000/svg", "title");
            title.textContent = (n.textContent ?? "").trim();
            n.appendChild(title);
          });
          gapLifelines(el);
        }
        fit();
      } catch (e) {
        if (!cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [source, fallbackSource, fit, themeVersion]);

  // Ctrl/Cmd+wheel zooms at the cursor; a plain wheel is left to scroll the panel.
  useEffect(() => {
    const el = vp.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const rect = el.getBoundingClientRect();
      setT((cur) => zoomByWheel(cur, { x: e.clientX - rect.left, y: e.clientY - rect.top }, e.deltaY));
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [error]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null;
      if (el && (/^(input|textarea|select)$/i.test(el.tagName) || el.isContentEditable)) return;
      if (e.key === "+" || e.key === "=") zoom(1.2);
      else if (e.key === "-" || e.key === "_") zoom(1 / 1.2);
      else if (e.key === "0") fit();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [fit, zoom]);

  // CON-063: sticky lane headers — each top actor group (box + label) is moved
  // down to the viewport's top edge once panning would take it above it.
  useLayoutEffect(() => {
    const svg = host.current?.querySelector("svg");
    const top = vp.current?.getBoundingClientRect().top;
    if (!svg || top === undefined) return;
    svg.querySelectorAll<SVGGraphicsElement>(".actor-top").forEach((n) => {
      const g = (n.tagName.toLowerCase() === "rect" ? n.parentElement : n) as SVGGraphicsElement | null;
      if (!g) return;
      // Drawn last so the header paints over the messages it scrolls past.
      if (g.parentNode?.parentNode === svg) svg.appendChild(g);
      g.removeAttribute("transform");
      const r = g.getBoundingClientRect();
      if (r.top < top) g.setAttribute("transform", `translate(0 ${(top - r.top) / (g.getScreenCTM()?.d || 1)})`);
    });
  }, [t]);

  const stepOf = (target: EventTarget | null): { id: string; title: string } | null => {
    const el = (target as Element | null)?.closest?.(".messageText, .noteText");
    const m = el?.textContent?.match(STEP_ID);
    return el && m ? { id: m[0], title: titles.get(m[0]) ?? (el.textContent ?? "").replace(/^\s*\d+\.\s*/, "") } : null;
  };

  // @implements REQ-517 — pointer events support both mouse and touch pan/tap on tablet.
  const onPointerDown = (e: React.PointerEvent) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    const pointerId = e.pointerId;
    const sx = e.clientX;
    const sy = e.clientY;
    const { x, y } = tr.current;
    let moved = false;
    const move = (ev: PointerEvent) => {
      if (ev.pointerId !== pointerId) return;
      if (Math.abs(ev.clientX - sx) + Math.abs(ev.clientY - sy) > 3) moved = true;
      setT((cur) => ({ scale: cur.scale, x: x + ev.clientX - sx, y: y + ev.clientY - sy }));
    };
    const cleanup = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", cancel);
    };
    const up = (ev: PointerEvent) => {
      if (ev.pointerId !== pointerId) return;
      cleanup();
      if (moved) return;
      const step = stepOf(ev.target);
      if (step) onOpen(step.id);
    };
    const cancel = (ev: PointerEvent) => {
      if (ev.pointerId !== pointerId) return;
      cleanup();
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", cancel);
  };

  if (error) return <ErrorBanner message={error} hint={uiText("interactionFailedHint")} onRetry={onRetry} />;
  return (
    <div
      ref={vp}
      className="interaction-viewport"
      data-testid="interaction-viewport"
      style={{ position: "relative", flex: 1, minHeight: 0, overflow: "hidden", cursor: "grab", touchAction: "none" }}
      onPointerDown={onPointerDown}
      onDoubleClick={fit}
      onMouseMove={(e) => {
        const step = stepOf(e.target);
        const rect = vp.current?.getBoundingClientRect();
        setTip(step && rect ? { x: e.clientX - rect.left + 12, y: e.clientY - rect.top + 12, text: `${step.title} — ${step.id}` } : null);
      }}
      onMouseLeave={() => setTip(null)}
    >
      <div
        ref={host}
        data-spec-id="CON-063"
        data-testid="interaction-diagram"
        style={{ transformOrigin: "0 0", transform: toCssTransform(t), width: "max-content" }}
      />
      {tip && (
        <div data-testid="interaction-tooltip" role="tooltip" style={{ position: "absolute", left: tip.x, top: tip.y, pointerEvents: "none" }} className="interaction-tooltip">
          {tip.text}
        </div>
      )}
    </div>
  );
}

export function InteractionView(props: ViewComponentProps) {
  return <InteractionBody runMode={false} selectedId={props.selectedId} onSelect={props.onSelect} window={props.window} />;
}

export function RunInteractionView(props: ViewComponentProps) {
  return <InteractionBody runMode selectedId={props.selectedId} onSelect={props.onSelect} window={props.window} />;
}

const ALL_RUNS = "__all";
const LAST_SCENARIO_KEY = "interaction.lastScenario";
const readLastScenario = () => (typeof window === "undefined" ? null : window.localStorage.getItem(LAST_SCENARIO_KEY));

function InteractionBody({ runMode, selectedId, onSelect, window: selectedWindow }: { runMode: boolean; selectedId: string | null; onSelect: (id: string) => void; window: string }) {
  const mcp = useMcp();
  const fitRef = useRef<(() => void) | null>(null);
  const zoomRef = useRef<((factor: number) => void) | null>(null);
  const actualRef = useRef<(() => void) | null>(null);
  const [ruleOpen, setRuleOpen] = useState(false);
  const [laneFilter, setLaneFilter] = useState("");
  const [events, setEvents] = useState<OperationEvent[]>([]);
  const [runChoice, setRunChoice] = useState<string | null>(null);
  const windowParam = selectedWindow || (typeof window === "undefined" ? "" : (new URLSearchParams(window.location.search).get("window") ?? ""));
  // Freeze the boundary for this selected window. State updates from loading
  // events must not shift the boundary and restart pagination on every render.
  const [since, setSince] = useState(() => windowSince(windowParam));
  const [eventsReady, setEventsReady] = useState(!runMode);
  const [elements, setElements] = useState<ModelElement[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloads, setReloads] = useState(0);
  // @implements REQ-406 — Retry refetches the model even when only runtime data or rendering failed.
  const retry = () => {
    invalidateElementList();
    setError(null);
    setElements(null);
    setEvents([]);
    setEventsReady(!runMode);
    setReloads((n) => n + 1);
  };
  const [state, setState] = useState<InteractionState>(() =>
    parseInteractionParams(typeof window === "undefined" ? "" : window.location.search),
  );

  const windowKeyRef = useRef(windowParam);
  if (windowKeyRef.current !== windowParam) {
    windowKeyRef.current = windowParam;
    setSince(windowSince(windowParam));
    setEvents([]);
    setEventsReady(!runMode);
  }

  useEffect(() => {
    const controller = new AbortController();
    let c = false;
    fetchElementList<{ elements: ModelElement[] }>(mcp)
      .then((r) => !c && setElements(r.elements ?? []))
      .catch((e) => !c && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      c = true;
    };
  }, [mcp, reloads]);

  useEffect(() => {
    if (!runMode) return;
    const controller = new AbortController();
    let c = false;
    (async () => {
      // @implements REQ-099
      // @implements REQ-099#AC-7 — one bounded read supplies the initial diagram.
      // @implements REQ-392 — keep the initial sample bounded to 400 events.
      const r = await mcp.callToolJson<{ events?: OperationEvent[]; error?: string }>("query_runtime", {
        limit: 400,
        ...(since ? { since } : {}),
      });
      if (c || controller.signal.aborted) return;
      if (r.error) throw new Error(r.error);
      if (!c && !controller.signal.aborted) {
        setEvents(r.events ?? []);
        setEventsReady(true);
      }
    })().catch((e) => !c && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      c = true;
      controller.abort();
    };
  }, [mcp, runMode, since, reloads]);

  const update = (next: InteractionState) => {
    setState(next);
    const search = serializeInteractionParams(next, window.location.search);
    window.history.replaceState(window.history.state, "", `${window.location.pathname}${search}${window.location.hash}`);
  };

  const byId = useMemo(() => new Map((elements ?? []).map((e) => [e.id, e])), [elements]);
  const scenarios = useMemo(() => eligibleScenarios(elements ?? []), [elements]);
  const isScenario = (id: string | null | undefined) => !!id && (scenarios.some((s) => s.id === id) ||
    (new URLSearchParams(window.location.search).get("scenario") === id && (elements ?? []).some((e) => e.id === id && e.aspect === "user_scenarios" && e.element_type !== "step")));
  const explicitScenario = (id: string | null | undefined) => !!id && (state.scenario === id || new URLSearchParams(window.location.search).get("scenario") === id);

  // @implements COM-1870 — CON-030: a scenario selected in the tree becomes the diagram's scenario.
  useEffect(() => {
    if (isScenario(selectedId) && selectedId !== state.scenario) update({ ...state, scenario: selectedId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId, scenarios]);
  // Explicit selections may be empty. Automatic choices need visible messages.
  const addressElement = typeof window === "undefined" ? null : new URLSearchParams(window.location.search).get("element");
  const lastScenario = readLastScenario();
  const defaultScenario = useMemo(
    () => chooseDefaultScenario(scenarios, elements ?? [], state.rule, lastScenario, runMode ? events : undefined),
    [scenarios, elements, state.rule, lastScenario, runMode, events],
  );
  const scenarioId =
    [state.scenario, selectedId, addressElement].find((id) => isScenario(id) &&
      (scenarios.some((s) => s.id === id) || explicitScenario(id))) ??
    defaultScenario?.id ?? null;
  // Remember the scenario last used on the tab, including an automatically chosen one.
  useEffect(() => {
    if (scenarioId && eventsReady) window.localStorage.setItem(LAST_SCENARIO_KEY, scenarioId);
  }, [scenarioId, eventsReady]);
  const relTypes = useMemo(() => {
    const s = new Set<string>(state.rule.relTypes);
    (elements ?? []).forEach((e) => Object.keys(e.relationships ?? {}).forEach((t) => s.add(t)));
    return [...s].sort();
  }, [elements, state.rule.relTypes]);

  if (error) {
    return <ErrorBanner message={error} hint={uiText("interactionFailedHint")}
      onRetry={retry} />;
  }
  if (!elements || !eventsReady) return <LoadingState message={uiText("interactionLoading")} onRetry={retry} />;

  const scenario = scenarioId ? byId.get(scenarioId) : undefined;
  const allSteps = scenario ? scenarioStepList(scenario, byId) : [];
  // CON-029: without chosen lanes, default to the elements the steps reach under the rule.
  const fallbackLanes = state.lanes.length || !allSteps.length ? [] : defaultLanes(scenario!.id, allSteps, elements, state.rule);
  const lanes = (state.lanes.length ? state.lanes : fallbackLanes).map((id) => byId.get(id)).filter((e): e is ModelElement => !!e);
  const ready = lanes.length > 0 && !!scenario && allSteps.length > 0;
  const runIds = [...new Set(events.map((e) => e.run_id).filter((r): r is string => !!r))].sort();
  // @implements CON-154 — run label: title/element and start time via formatWhen, raw ISO in the tooltip.
  // @implements CON-155 — run picker options name the run by title/element and time, never the run id alone.
  const runInfo = new Map<string, { start: string; element: string }>();
  for (const ev of events) {
    const cur = ev.run_id ? runInfo.get(ev.run_id) : undefined;
    if (ev.run_id && (!cur || ev.ts < cur.start)) runInfo.set(ev.run_id, { start: ev.ts, element: ev.element_id });
  }
  const runLabel = (r: string) => {
    const i = runInfo.get(r);
    if (!i) return r;
    const t = byId.get(i.element)?.title;
    return `${t ? `${t} (${i.element})` : i.element} · ${formatWhen(i.start)}`;
  };
  // CON-042: until the user chooses, the newest run of the tab's scenario is selected.
  const newestRun = (() => {
    const reach = new Set<string>();
    for (const st of allSteps) linkedElementIds(st.id, elements, state.rule).forEach((id) => reach.add(id));
    let best = "";
    let bestTs = "";
    for (const ev of events) if (ev.run_id && reach.has(ev.element_id) && ev.ts > bestTs) [best, bestTs] = [ev.run_id, ev.ts];
    return best;
  })();
  const runId = runChoice === null ? newestRun : runChoice === ALL_RUNS ? "" : runChoice;
  const activity = runMode ? stepActivity(allSteps, events.filter((e) => !runId || e.run_id === runId), elements, state.rule) : undefined;
  const steps = activity ? allSteps.filter((st) => activity.has(st.id)) : allSteps;

  return (
    <div className="interaction-view themed-panel" data-spec-id={runMode ? "WID-099" : "WID-097"} style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0, minWidth: 0, maxWidth: "100%", padding: 0, gap: 0 }} data-testid={runMode ? "run-interaction-view" : "interaction-view"}>
      {/* Preserve readable values on narrow panels by scrolling the single row. */}
      <div style={{ position: "relative", flexShrink: 0, minWidth: 0 }}>
      <div
        className="interaction-controls"
        data-spec-id="CON-061"
        style={{ display: "flex", flexDirection: "row", flexWrap: "nowrap", alignItems: "center", gap: 8, padding: "8px 12px", minWidth: 0, whiteSpace: "nowrap", overflowX: "auto" }}
      >
        <label style={{ flexShrink: 0 }}>
          Scenario
          <input
            data-testid="interaction-scenario"
            aria-label="Current scenario"
            value={scenarioId ? `${scenario?.title ? `${scenario.title} ` : ""}${scenarioId}` : ""}
            title={scenario?.title ?? "Choose a scenario in the element tree"}
            readOnly
            style={{ width: `${Math.max(8, (scenarioId?.length ?? 0) + (scenario?.title?.length ?? 0) + 3)}ch` }}
          />
        </label>
        {runMode && (
          <label data-spec-id="CON-042" style={{ flexShrink: 0 }}>
            {uiText("runInteractionRun")}
            <ReadableSelect data-testid="run-interaction-run" value={runId || ALL_RUNS} onChange={(e) => setRunChoice(e.target.value)}>
              <option value={ALL_RUNS}>{uiText("runInteractionAllRuns")}</option>
              {runIds.map((r) => (
                <option key={r} value={r} title={runInfo.get(r)?.start ?? r}>
                  {runLabel(r)}
                </option>
              ))}
            </ReadableSelect>
          </label>
        )}
        <ul data-testid="interaction-lanes" style={{ display: "flex", gap: 4, margin: 0, padding: 0, listStyle: "none", flex: "0 0 auto" }}>
          {state.lanes.map((id) => (
            <li key={id} title={`${id} ${byId.get(id)?.title ?? ""}`} style={{ minWidth: 0, maxWidth: 160, overflow: "hidden", textOverflow: "ellipsis" }}>
              {id} {byId.get(id)?.title}
              <button type="button" aria-label={`remove ${id}`} onClick={() => update({ ...state, lanes: state.lanes.filter((l) => l !== id) })}>
                ×
              </button>
            </li>
          ))}
        </ul>
        <input
          type="search"
          aria-controls="interaction-lane-options"
          data-testid="interaction-lane-filter"
          aria-label={uiText("interactionAddLane")}
          placeholder="Search"
          value={laneFilter}
          style={{ flex: "0 0 140px", minWidth: 140 }}
          onChange={(e) => setLaneFilter(e.target.value)}
        />
        <ReadableSelect
          id="interaction-lane-options"
          data-testid="interaction-add-lane"
          aria-label={uiText("interactionAddLane")}
          value=""
          style={{ minWidth: 260 }}
          onChange={(e) => {
            if (!e.target.value) return;
            update({ ...state, lanes: [...state.lanes, e.target.value] });
            setLaneFilter("");
          }}
        >
          <option value="">{uiText("interactionAddLane")}</option>
          {elements
            .filter((e) => !state.lanes.includes(e.id) && `${e.id} ${e.title}`.toLowerCase().includes(laneFilter.trim().toLowerCase()))
            .map((e) => (
              <option key={e.id} value={e.id}>
                {e.id} {e.title}
              </option>
            ))}
        </ReadableSelect>
        <label data-spec-id="CON-029" style={{ flexShrink: 0 }}>
          {uiText("interactionMaxHops")}
          <input
            type="number"
            min={0}
            style={{ width: 48 }}
            data-testid="interaction-hops"
            value={state.rule.maxHops}
            onChange={(e) => update({ ...state, rule: { ...state.rule, maxHops: Math.max(0, Math.floor(Number(e.target.value)) || 0) } })}
          />
        </label>
        <button type="button" data-testid="interaction-link-rule" aria-expanded={ruleOpen} style={{ flexShrink: 0 }} onClick={() => setRuleOpen(!ruleOpen)}>
          Link rule ▾
        </button>
        {/* @implements COM-1871 — render_fit_controls: Fit and 100 % buttons, same behaviour as on Graph */}
        <span style={{ marginLeft: "auto", display: "flex", gap: 4, flexShrink: 0 }}>
          <button type="button" data-testid="interaction-fit" onClick={() => fitRef.current?.()}>Fit</button>
          <button type="button" data-testid="interaction-actual" onClick={() => actualRef.current?.()}>100 %</button>
          <button type="button" data-testid="interaction-zoom-out" aria-label="Zoom out" onClick={() => zoomRef.current?.(1 / 1.2)}>−</button>
          <button type="button" data-testid="interaction-zoom-in" aria-label="Zoom in" onClick={() => zoomRef.current?.(1.2)}>+</button>
        </span>
      </div>
      {ruleOpen && (
          <fieldset
            data-testid="interaction-rel-types"
            style={{ position: "absolute", top: "100%", right: 0, zIndex: 10, background: "var(--panel-bg, var(--bg-panel))" }}
          >
            <legend>{uiText("interactionRelTypes")}</legend>
            {relTypes.map((t) => (
              <label key={t}>
                <input
                  type="checkbox"
                  checked={state.rule.relTypes.includes(t)}
                  onChange={(e) =>
                    update({
                      ...state,
                      rule: {
                        ...state.rule,
                        relTypes: e.target.checked ? [...state.rule.relTypes, t] : state.rule.relTypes.filter((x) => x !== t),
                      },
                    })
                  }
                />
                {t}
              </label>
            ))}
          </fieldset>
        )}
      </div>
      {/* COM-1492: no run-time data in the window — marked empty state, controls stay mounted. */}
      {/* @implements COM-1867 — the hint is only an empty state, shown when no scenario is chosen */}
      {!runMode && !scenario ? (
        <div>
          <p data-spec-id="CON-030" data-testid="interaction-empty-hint">{uiText("dynamicEmptyCard")}</p>
          <p data-testid="interaction-pick-scenario">{uiText("interactionPickScenario")}</p>
        </div>
      ) : scenario && allSteps.length === 0 ? (
        <p data-spec-id="CON-030" data-testid="interaction-no-steps">
          <a href={`?element=${scenario.id}`} data-testid="interaction-no-steps-link" onClick={(e) => { e.preventDefault(); onSelect(scenario.id); }}>
            {scenario.id}
          </a>{" "}
          {uiText("interactionNoSteps")}{" "}
          <span data-testid="interaction-no-steps-hint">{uiText("interactionNoStepsHint")}</span>
        </p>
      ) : runMode && events.length === 0 ? (
        <div>
          <p data-spec-id="CON-041" data-testid="run-interaction-empty">no events in this window</p>
          <p>{uiText("runInteractionNoEventsHint")}</p>
        </div>
      ) : ready && runMode && steps.length === 0 ? (
        <p data-spec-id="CON-041" data-testid="run-interaction-empty">{uiText("runInteractionEmpty")}</p>
      ) : ready ? (
        <Diagram
          source={buildSequenceSource(lanes, steps, elements, state.rule, activity)}
          fallbackSource={buildSequenceSource(lanes, steps, elements, state.rule, activity, false)}
          titles={new Map(steps.map((st) => [st.id, st.title]))}
          fitRef={fitRef} zoomRef={zoomRef} actualRef={actualRef} onOpen={onSelect} onRetry={retry} />
      ) : (
        <p data-spec-id="CON-030" data-testid="interaction-description">{uiText("interactionDescription")}</p>
      )}
    </div>
  );
}
