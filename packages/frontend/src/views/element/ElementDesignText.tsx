"use client";

/**
 * views/element/ElementDesignText.tsx — design × text of a selected element
 * (with or without time/media in the address): the element card — text,
 * attributes, links, acceptance criteria each with its last verify result,
 * plan and tasks with status and the deploy it waits for. No open questions
 * (they are in the Inbox) and no Mermaid diagram.
 *
 * @implements WID-079
 * @implements WID-020 — a breakpoint element's card mounts the Breakpoint Inspector
 * @implements CON-035
 * @implements CON-043
 * @implements CON-044
 * @implements CON-045
 * @implements CON-092
 * @implements CON-093
 * @implements CON-094
 * @implements CON-095
 * @implements CON-096
 * @implements CON-205 — acceptance text wraps in its own column beside natural-width metadata.
 * @implements CON-209 — element card shows tested status with its own icon and colour
 * @implements COM-1159 — a `kpi` element's card shows value vs target from `kpi_values`
 * @implements CON-143 — Code location opens a read-only file view in the web version
 * @implements CON-090 — Code section after Relationships, before Provenance
 * @implements CON-214 — live signals, last live observation, overdue waiting and per-state live coverage
 * @implements WID-115 — the one element card: main column, right panel and Delivery inspector
 * @implements COM-3040 — milestone detail shows a computed readiness table and N of M ready summary
 * @implements COM-3047 — element card shows a deduplicated marker when a confirmed source still has open elements
 */
import { selectElementState } from "@/graph/elementState";
import { useEffect, useState, type ReactNode } from "react";
import { ElementDiscuss } from "@/components/ElementDiscussChat";
import { useMcp } from "@/mcp/McpContext";
import { sharedToolRead } from "@/components/AppBar/pipelineData";
import { getMcpUrl, getProjectPath } from "@/mcp/McpClient";
import { CARD_TIMEOUT_MS, ViewCard, type ElementViewResult } from "@/components/ViewCard";
import { useSelection } from "@/shell/selection";
import { MarkdownText } from "@/components/MarkdownText";
import { uiText } from "@/config/uiPresentation";
import { formatWhen, whenTitle } from "@/views/board/DeliveryColumns";
import { BreakpointInspector } from "@/components/breakpoints/BreakpointInspector";
import { isBreakpointId } from "@/components/breakpoints/BreakpointRowActions";
import { KpiCardBlock } from "@/views/kpi/KpiViews";
import { confirmText, sendAction, type DeliveryAction } from "@/views/board/deliveryActions";
import { openCriterion } from "@/views/element/CriterionPanel";
import { RelationshipEditor } from "@/components/edit/RelationshipEditor";
import { useControlVisibility } from "@/mcp/useControlVisibility";
import { useHasPlugins } from "@/shell/pluginLoader";
import { SourceCardCounts } from "@/views/SourceChecklist";
import { useDetailSections } from "@/shell/registry";
import type { MethodologyResult, RelationshipsByType } from "@/edit/types";

interface DesignTask {
  task_id: string;
  status: string;
  number?: string | null;
  goal?: string;
  role?: string | null;
  run_id?: string | null;
  fix_rounds?: number;
}

interface DesignOwn {
  plan: { plan_id: string; status: string | null } | null;
  tasks: DesignTask[];
  verify: { criterion: string; result: string; ts?: string | null; run_id?: string | null }[];
  deploy: { state?: string; host?: string | null; revision?: string | number | null } | null;
  open_questions?: number;
}

interface DesignCriterion {
  id?: string;
  kind?: string;
  expected?: string;
  command?: string;
  judge_prompt?: string;
}

export interface DesignLiveSignal {
  kind?: string | null;
  name?: string | null;
  operation?: string | null;
  operations?: string[];
  host?: string | null;
}

export interface DesignLiveObservation {
  ts?: string | null;
  revision?: string | number | null;
  run_id?: string | null;
  event_seq?: number | null;
  event_kind?: string | null;
  operation?: string | null;
  outcome?: string | null;
  host?: string | null;
}

export interface DesignLiveStateMark {
  observed?: boolean;
  first_seen?: string | null;
  trace_id?: string | null;
}

export interface DesignLiveOperationCoverage {
  operation: string;
  name?: string | null;
  states?: Record<string, DesignLiveStateMark>;
}

export interface DesignLiveEvidence {
  verdict?: string;
  reason?: string | null;
  signal?: DesignLiveSignal | null;
  observed?: boolean;
  waiting?: boolean;
  overdue?: boolean;
  expected_at?: string | null;
  promotion?: { ts?: string | null; revision?: string | number | null; host?: string | null } | null;
  last_observation?: DesignLiveObservation | null;
  state_coverage?: DesignLiveOperationCoverage[];
}

export interface MilestoneReadinessRow {
  element: string;
  title?: string | null;
  status?: string | null;
  ready?: boolean;
  where_now?: { state?: string; [key: string]: unknown } | string | null;
  blocker?: string | null;
  next_step?: string | null;
}

export interface MilestoneReadiness {
  ready: number;
  total: number;
  summary?: string;
  main_blocker?: { element: string; title?: string | null; reason: string } | null;
  rows: MilestoneReadinessRow[];
}

export interface ConfirmedSourceOpenMarker {
  marker?: string;
  element_id: string;
  source_id: string;
  element_status?: string | null;
}

interface DesignCard extends ElementViewResult {
  title?: string;
  status?: string;
  aspect?: string;
  element_type?: string;
  parent?: string | null;
  children?: string[];
  tags?: string[];
  derived_from?: string[];
  last_change?: { ts?: string | null; agent?: string | null } | null;
  /** Last 3 `element/changed` events, newest first. */
  changes?: { ts?: string | null; agent?: string | null }[];
  /** The analysis that wrote the element. */
  analysis?: { source?: string; analyst?: string | null; ts?: string | null } | null;
  path?: string | null;
  titles?: Record<string, string>;
  kernel_attributes?: string[];
  /** Attributes the methodology declares for the element's type. */
  attribute_fields?: AttributeField[];
  relationship_labels?: Record<string, string>;
  content?: string;
  attributes?: Record<string, unknown>;
  acceptance?: DesignCriterion[];
  relationships?: Record<string, { target?: string; target_id?: string; suspect?: boolean | null; changed_side?: string | null; changed_at?: string | null; review_state?: string | null }[]>;
  live_evidence?: DesignLiveEvidence | null;
  milestone_readiness?: MilestoneReadiness | null;
  confirmed_source_open_markers?: ConfirmedSourceOpenMarker[];
  own?: DesignOwn;
}

interface AttributeField {
  name: string;
  label?: string;
  type?: string;
}

/** Where the card is shown; the Delivery inspector opens it with Delivery expanded. */
export type CardPlacement = "main" | "panel" | "inspector";

/** One entry of the header's overflow menu («⋯»). */
export interface CardMenuItem {
  id: string;
  label: string;
  testid: string;
  /** Model element the entry implements, as its `data-spec-id`. */
  specId?: string;
  danger?: boolean;
  onSelect: () => void;
}

/** Read state of the card's own aggregate, shown per section. */
interface ReadState {
  loading: boolean;
  error: string | null;
  /** Re-reads the aggregate after a failed or timed-out call (COM-515). */
  retry?: () => void;
}

function CancelPlan({ planId }: { planId: string }) {
  const mcp = useMcp();
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const answer = (removeCode: boolean) => {
    setAsking(false);
    mcp
      .callToolJson("cancel_plan", { plan_id: planId, remove_code: removeCode })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)));
  };
  return (
    <div data-spec-id="CON-035" data-testid="cancel-plan">
      <button className="toolbar-btn" data-testid="cancel-plan-button" onClick={() => setAsking(true)}>
        {uiText("cardCancelPlan")}
      </button>
      {asking && (
        <div data-testid="cancel-plan-question" role="dialog">
          <p>{uiText("cardCancelPlanQuestion")}</p>
          <button className="toolbar-btn" data-testid="cancel-plan-yes" onClick={() => answer(true)}>
            {uiText("cardCancelPlanYes")}
          </button>
          <button className="toolbar-btn" data-testid="cancel-plan-no" onClick={() => answer(false)}>
            {uiText("cardCancelPlanNo")}
          </button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </div>
  );
}

/** Deep link `?breakpoint=<id>` while the inspector is shown. */
function useBreakpointDeepLink(id: string | null) {
  useEffect(() => {
    if (!id) return;
    const url = new URL(window.location.href);
    url.searchParams.set("breakpoint", id);
    window.history.replaceState(null, "", url);
    return () => {
      const u = new URL(window.location.href);
      if (u.searchParams.get("breakpoint") === id) {
        u.searchParams.delete("breakpoint");
        window.history.replaceState(null, "", u);
      }
    };
  }, [id]);
}

/** Stroke glyphs of the card: statuses, criterion kinds, the suspect-link marker. No emoji. */
const ICONS: Record<string, string> = {
  draft: "M8 3a5 5 0 1 0 0 10A5 5 0 0 0 8 3Z",
  reviewed: "M8 3a5 5 0 1 0 0 10A5 5 0 0 0 8 3ZM8 6.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Z",
  // @implements CON-209
  tested: "M8 3a5 5 0 1 0 0 10A5 5 0 0 0 8 3ZM5.8 8.2l1.6 1.6 2.9-3.1",
  confirmed: "M3 8.5l3.2 3L13 4.5",
  deprecated: "M4 4l8 8M12 4l-8 8",
  deterministic: "M3 4l4 4-4 4M9 12h4",
  judge: "M1.5 8s2.4-4 6.5-4 6.5 4 6.5 4-2.4 4-6.5 4S1.5 8 1.5 8ZM8 6.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3Z",
  suspect: "M8 2.5l6 10.5H2L8 2.5ZM8 7v3M8 11.8v.2",
};

function CardIcon({ name }: { name: string }) {
  return (
    <svg className="element-design-text-icon" data-icon={name} viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">
      <path d={ICONS[name] ?? ICONS.draft} fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

const DEPLOYED = new Set(["done", "finished", "succeeded", "completed", "deployed", "released"]);

/**
 * Delivery state chip of the header, from the element's plan projection:
 * draft, in plan, coding, verifying or released.
 * @implements CON-094
 */
export function deliveryState(own: DesignOwn | undefined): string {
  if (own?.deploy?.state && DEPLOYED.has(own.deploy.state)) return "released";
  if (!own?.plan) return "draft";
  const states = own.tasks.map((t) => taskState(t.status));
  if (states.includes("claimed")) return "coding";
  if (states.length > 0 && states.every((s) => s === "done")) return "verifying";
  return "in plan";
}

/** Scalars and lists of scalars only; nested objects are dropped, never dumped as JSON. */
function attrValue(v: unknown): string | null {
  if (typeof v === "boolean") return uiText(v ? "cardYes" : "cardNo");
  if (typeof v === "string" || typeof v === "number") return String(v);
  if (Array.isArray(v) && v.every((x) => ["string", "number", "boolean"].includes(typeof x))) return v.join(", ");
  return null;
}

/**
 * Rows of the Attributes table: the element's own attributes, kernel ones first, custom after.
 * @implements CON-095
 */
export function attributeRows(attributes: Record<string, unknown> | undefined, kernel: string[] = []): (readonly [string, string])[] {
  const { acceptance: _ac, ...attrs } = attributes ?? {};
  const rows = Object.entries(attrs).flatMap(([k, v]) => {
    const shown = attrValue(v);
    return shown === null || shown === "" ? [] : [[k, shown] as const];
  });
  const rank = (k: string) => (kernel.includes(k) ? 0 : 1);
  return rows.sort((a, b) => rank(a[0]) - rank(b[0]));
}

/**
 * The Attributes table: the attributes the methodology declares for the type that have a value,
 * labelled by short name with the declared title as help; then the element's other attributes.
 * An empty value is not listed. Kernel attributes come first.
 * @implements CON-095
 */
export function attributeTable(attributes: Record<string, unknown> | undefined, kernel: string[] = [], fields: AttributeField[] = []): { key: string; label: string; help?: string; value: string }[] {
  const own = new Map(attributeRows(attributes, kernel));
  const declared = fields.filter((f) => f.name !== "acceptance");
  const names = new Set(declared.map((f) => f.name));
  const rows = [
    ...declared.filter((f) => own.has(f.name)).map((f) => ({ key: f.name, label: f.name, help: f.label, value: own.get(f.name)! })),
    ...[...own].filter(([k]) => !names.has(k)).map(([k, v]) => ({ key: k, label: k, value: v })),
  ];
  const rank = (k: string) => (kernel.includes(k) ? 0 : 1);
  return rows.sort((a, b) => rank(a.key) - rank(b.key));
}

/**
 * Links grouped by relationship type; parent and derived_from are groups like any other.
 * @implements CON-095
 */
export function linkGroups(d: Pick<DesignCard, "derived_from" | "parent" | "children" | "relationships">): (readonly [string, string[]])[] {
  const groups: (readonly [string, string[]])[] = [
    ["parent", d.parent ? [d.parent] : []],
    ["children", d.children ?? []],
    ["derived_from", d.derived_from ?? []],
    ...Object.entries(d.relationships ?? {}).map(([role, entries]) => [role, entries.map((e) => e.target ?? e.target_id ?? "").filter(Boolean)] as const),
  ];
  return groups.filter(([, targets]) => targets.length > 0);
}

/** Suspect links (FIE-027) keyed `role:target`, with the hint text: changed side, date, analyst review state. Never recomputed here.
 * @implements CON-095 */
function suspectLinks(d: Pick<DesignCard, "relationships">): Map<string, string> {
  const out = new Map<string, string>();
  for (const [role, entries] of Object.entries(d.relationships ?? {})) {
    for (const e of entries) {
      if (!e.suspect) continue;
      const parts = [uiText("cardSuspectLink")];
      if (e.changed_side) parts.push(uiText("cardSuspectSide", { side: e.changed_side }));
      if (e.changed_at) parts.push(uiText("cardSuspectDate", { date: formatWhen(e.changed_at) }));
      if (e.review_state) parts.push(uiText("cardSuspectReview", { state: e.review_state }));
      out.set(`${role}:${e.target ?? e.target_id}`, parts.join(" · "));
    }
  }
  return out;
}

const GROUP_LABEL: Record<string, string> = { parent: "cardGroupParent", children: "cardGroupChildren", derived_from: "cardGroupDerivedFrom" };

/** Label of a relationship group: the type's own title, else its name in words. */
function groupLabel(role: string, labels: Record<string, string> = {}): string {
  return GROUP_LABEL[role] ? uiText(GROUP_LABEL[role]) : labels[role] || role.replace(/_/g, " ");
}

/** «Re-analyze»: asks once, then queues the analysis of the element's source. */
function Reanalyze({ sourceId }: { sourceId?: string }) {
  const mcp = useMcp();
  const [result, setResult] = useState<string | null>(null);
  const run = () => {
    if (!sourceId) return;
    const action: DeliveryAction = { kind: "reanalyze", sourceId };
    if (!window.confirm(confirmText(action))) return;
    void sendAction(mcp, action).then((r) => setResult(r.text));
  };
  return (
    <div data-testid="design-reanalyze">
      <button className="toolbar-btn" data-testid="design-reanalyze-button" disabled={!sourceId} onClick={run}>
        {uiText("cardReanalyze")}
      </button>
      {result && <span role="status">{result}</span>}
    </div>
  );
}

interface CodeBinding {
  element_id: string;
  path: string;
  abs_path?: string | null;
  line: number;
  symbol?: string;
  language?: string;
  revision?: string | null;
  drift?: string;
}

interface CodeBindingsResult {
  bindings: CodeBinding[];
  counts?: Record<string, number>;
  error?: string;
}

const DRIFT_MARK: Record<string, string> = {
  marker_present: "marker present",
  element_changed_after_code: "element changed after the code",
  code_changed_after_confirmed: "code changed after the element confirmed",
  dangling: "dangling",
};

/** Code section of the card: rows come from the code_bindings tool, never a repo scan. */
/** CON-152: pause before the Code index is read again after a failed read. */
const CODE_RETRY_MS = 3000;
const CODE_REUSE_MS = 10_000;

function CodeSection({ elementId }: { elementId: string }) {
  const mcp = useMcp();
  const [data, setData] = useState<CodeBindingsResult | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    const controller = new AbortController();
    const source = `code_bindings(${elementId})`;
    const settle = (publish: () => void) => {
      if (!live) return;
      live = false;
      clearTimeout(timer);
      publish();
    };
    // @implements CON-152 — a failed read keeps the last rows and retries by
    // itself; the section carries no error or Retry of its own (the card shows
    // one message for the screen).
    const fail = (_e: unknown) => settle(() => { retryTimer = setTimeout(() => setAttempt((n) => n + 1), CODE_RETRY_MS); });
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    // This index is independent of the journal aggregate. Its deadline and
    // retry affect only Code, including when a bridge ignores cancellation.
    const timer = setTimeout(() => {
      fail(uiText("loadingTimeoutBody", { source, seconds: CARD_TIMEOUT_MS / 1000 }));
      controller.abort();
    }, CARD_TIMEOUT_MS);
    // @implements REQ-099 — code_bindings is one shared read at load, never repeated per mount.
    sharedToolRead(mcp, "code_bindings", { element_id: elementId }, CODE_REUSE_MS, controller.signal)
      .then((res) => {
        const r = res as unknown as CodeBindingsResult;
        if (typeof r.error === "string") fail(r.error);
        else settle(() => setData(r));
      })
      .catch(fail);
    return () => {
      live = false;
      clearTimeout(timer);
      clearTimeout(retryTimer);
      // @implements REQ-099
      // @implements REQ-099#AC-7 — a remount reuses this read; cleanup must not cancel it.
    };
  }, [mcp, elementId, attempt]);
  const run = (tool: string, args: Record<string, unknown>) => {
    setActionError(null);
    return mcp
      .callToolJson(tool, args)
      .then((r) => setNote(JSON.stringify(r).slice(0, 400)))
      .catch((e: unknown) => setActionError(`${tool}: ${e instanceof Error ? e.message : String(e)}`));
  };
  const root = getProjectPath().replace(/\/$/, "");
  const rows = data?.bindings ?? [];
  // CON-143: the web version shows a read-only view of the file at the line;
  // the VS Code extension keeps opening the file in the editor.
  const inEditor = getMcpUrl() === "vscode://mcp";
  const [viewer, setViewer] = useState<{ path: string; line: number; start: number; content: string; error?: string } | null>(null);
  const openLocation = (path: string, line: number, absolutePath?: string | null) => {
    const start = Math.max(1, line - 20);
    // Bindings can belong to a repository outside the model directory.
    // read_file resolves the relative path within that binding's repository.
    const codeDir = absolutePath ? absolutePath.slice(0, -path.length).replace(/\/$/, "") : root;
    setViewer({ path, line, start, content: "" });
    mcp
      .callToolJson<{ content?: string; start_line?: number; error?: string }>("read_file", { code_dir: codeDir, file_path: path, start_line: start, end_line: line + 40 })
      .then((r) => setViewer({ path, line, start: r.start_line ?? start, content: r.content ?? "", error: r.error }))
      .catch((e: unknown) => setViewer({ path, line, start, content: "", error: e instanceof Error ? e.message : String(e) }));
  };
  return (
    <section data-testid="design-code" data-spec-id="CON-090" className="element-design-text-panel element-design-text-code">
      <h4>{uiText("cardCode")}</h4>
      {!data && <Skeleton />}
      <button className="toolbar-btn" data-testid="code-search-markers" onClick={() => run("search_code", { code_dir: root, pattern: `@implements\\W+${elementId}` })}>
        {uiText("cardCodeSearch")}
      </button>
      {data && rows.length === 0 && (
        <p data-testid="code-empty">
          {uiText("cardCodeEmpty")}{" "}
          <button className="toolbar-btn" data-testid="code-verify-traceability" onClick={() => run("verify_traceability", {})}>
            {uiText("cardCodeVerify")}
          </button>
        </p>
      )}
      {data?.counts && (
        <p data-testid="code-counts">
          {Object.entries(data.counts).map(([id, n]) => `${id}: ${n}`).join(", ")}
        </p>
      )}
      <ul>
        {rows.map((b, i) => (
          <li key={`${b.element_id}:${b.path}:${b.line}:${i}`} data-testid="code-row">
            {data?.counts && <span>{b.element_id} </span>}
            <a
              data-testid="code-location"
              href={`vscode://file/${b.abs_path ?? `${root}/${b.path}`}:${b.line}`}
              onClick={inEditor ? undefined : (e) => { e.preventDefault(); openLocation(b.path, b.line, b.abs_path); }}
            >
              {b.path}:{b.line}
            </a>{" "}
            {b.symbol} · {b.language} · {b.revision ?? "—"} · {DRIFT_MARK[b.drift ?? ""] ?? b.drift}
          </li>
        ))}
      </ul>
      {viewer && (
        <div data-testid="code-viewer" role="dialog" aria-label={`${viewer.path}:${viewer.line}`} className="element-design-text-code-viewer">
          <p>
            <strong>{viewer.path}:{viewer.line}</strong>{" "}
            <button type="button" className="toolbar-btn" data-testid="code-viewer-close" onClick={() => setViewer(null)}>×</button>
          </p>
          {viewer.error && <p role="alert" className="element-design-text-error">{viewer.error}</p>}
          <pre>
            {viewer.content.split("\n").map((text, i) => {
              const n = viewer.start + i;
              return (
                <div key={n} data-testid={n === viewer.line ? "code-viewer-line-active" : "code-viewer-line"} data-line={n}
                  style={n === viewer.line ? { background: "rgba(255, 213, 0, 0.35)" } : undefined}>
                  {String(n).padStart(5)}  {text}
                </div>
              );
            })}
          </pre>
        </div>
      )}
      {actionError && <p role="alert" className="element-design-text-error">{actionError}</p>}
      {note && <pre data-testid="code-note">{note}</pre>}
    </section>
  );
}

const firstLine = (text?: string) => (text ?? "").trim().split("\n")[0];

/** One-line expectation of a criterion: what it expects, else what it runs. */
export function criterionLine(ac: DesignCriterion): string {
  return firstLine(ac.expected) || firstLine(ac.command) || firstLine(ac.judge_prompt);
}

/** Text of a task row: the first line of its goal, else its role — never a queue id alone. */
export function taskLine(t: DesignTask): string {
  return firstLine(t.goal) || t.role || "";
}

const RESULT_BADGE: Record<string, string> = { passed: "pass", failed: "fail", unverifiable: "unverifiable" };

const TASK_STATE: Record<string, string> = {
  done: "done", merged: "done", verified: "done", finished: "done",
  running: "claimed", claimed: "claimed",
  pending: "pending", queued: "pending", redispatched: "pending",
};

/** Mark of a task in the strip: done, claimed or pending; any other status as it is. */
export function taskState(status: string): string {
  return TASK_STATE[status] ?? status;
}

const runHref = (runId: string) => `?view=runs&element=${encodeURIComponent(runId)}`;
const eventHref = (elementId: string, seq: number | string) =>
  `?view=run-log&element=${encodeURIComponent(elementId)}&seq=${encodeURIComponent(String(seq))}`;
const LIVE_COVERAGE_STATES = ["ok", "empty", "refused"] as const;

/**
 * Live confirmation evidence of the element card from the load_card aggregate:
 * declared live signal, last live observation, overdue waiting and per-state live coverage.
 * @implements CON-214
 */
function LiveSignalsPanel({ elementId, live, state }: { elementId: string; live?: DesignLiveEvidence | null; state?: ReadState }) {
  if (!live) return null;
  const pending = !!state?.loading || !!state?.error;
  const signal = live.signal ?? null;
  const coverage = live.state_coverage ?? [];
  const last = live.last_observation ?? null;
  const entryCount = (signal ? 1 : 0) + coverage.length;
  if (entryCount === 0 && !pending) {
    return (
      <section data-testid="design-live-signals" data-spec-id="CON-214" className="element-design-text-panel is-empty">
        <h4>{uiText("cardLiveSignals")}</h4>
        <p className="element-design-text-empty" data-testid="design-empty">{uiText("cardEmptyLiveSignals")}</p>
      </section>
    );
  }
  const observedLabel = live.observed ? uiText("cardLiveObserved") : uiText("cardLiveNotObserved");
  const lastRevision = last?.revision != null && last.revision !== "" ? String(last.revision) : "";
  return (
    <section data-testid="design-live-signals" data-spec-id="CON-214" className="element-design-text-panel element-design-text-live">
      <h4>
        {uiText("cardLiveSignals")}
        {!pending && <> <span className="element-design-text-count">{entryCount}</span></>}
      </h4>
      {state?.loading ? (
        <Skeleton />
      ) : state?.error ? null : (
        <>
          {signal && (
            <p className="element-design-text-rows element-design-text-live-row" data-testid="design-live-signal">
              <span className="element-design-text-meta">{uiText("cardLiveDeclaredSignal")}</span>
              {signal.kind && <span className="element-design-text-meta" data-testid="design-live-signal-kind">{signal.kind}</span>}
              {signal.name && <strong data-testid="design-live-signal-name">{signal.name}</strong>}
              {signal.operation && <code data-testid="design-live-signal-operation">{signal.operation}</code>}
              {signal.host && <span className="element-design-text-meta" data-testid="design-live-signal-host">{signal.host}</span>}
              <span
                className="element-design-text-badge"
                data-result={live.observed ? "pass" : live.overdue ? "unverifiable" : undefined}
                data-observed={String(!!live.observed)}
                data-testid="design-live-signal-observed"
              >
                {observedLabel}
              </span>
            </p>
          )}
          {(live.waiting || live.overdue) && (
            <p className="element-design-text-rows element-design-text-live-row" data-testid="design-live-waiting">
              {live.waiting && (
                <span className="element-design-text-badge" data-testid="design-live-waiting-state">
                  {uiText("cardLiveWaiting")}
                </span>
              )}
              {live.overdue && (
                <span className="element-design-text-badge" data-result="unverifiable" data-testid="design-live-overdue">
                  {uiText("cardLiveOverdue")}
                </span>
              )}
              {live.expected_at && (
                <span className="element-design-text-meta" data-testid="design-live-expected">
                  {uiText("cardLiveExpectedAt")}{" "}
                  <time data-testid="design-live-expected-time" dateTime={live.expected_at} title={whenTitle(live.expected_at)}>
                    {formatWhen(live.expected_at)}
                  </time>
                </span>
              )}
            </p>
          )}
          {last && (
            <p className="element-design-text-rows element-design-text-live-row" data-testid="design-live-last-observation">
              <span className="element-design-text-meta">{uiText("cardLiveLastObservation")}</span>
              {last.ts && (
                <time data-testid="design-live-last-time" dateTime={last.ts} title={whenTitle(last.ts)}>
                  {formatWhen(last.ts)}
                </time>
              )}
              {lastRevision !== "" && (
                <span data-testid="design-live-last-revision">{uiText("cardLiveRevision", { revision: lastRevision })}</span>
              )}
              {last.run_id ? (
                <a data-testid="design-live-last-link" href={runHref(last.run_id)}>{uiText("cardRunLink")}</a>
              ) : last.event_seq != null ? (
                <a data-testid="design-live-last-link" href={eventHref(elementId, last.event_seq)}>
                  {uiText("cardLiveEventLink", { seq: last.event_seq })}
                </a>
              ) : null}
            </p>
          )}
          {coverage.length > 0 && (
            <div className="element-design-text-live-coverage" data-testid="design-live-coverage">
              <h5>{uiText("cardLiveStateCoverage")}</h5>
              <ul className="element-design-text-rows" data-testid="design-live-coverage-list">
                {coverage.map((entry) => (
                  <li key={entry.operation} className="element-design-text-live-row" data-testid="design-live-coverage-op" data-operation={entry.operation}>
                    <code data-testid="design-live-op-name">{entry.operation}</code>
                    {entry.name && entry.name !== entry.operation && (
                      <span className="element-design-text-meta" data-testid="design-live-op-short">{entry.name}</span>
                    )}
                    {LIVE_COVERAGE_STATES.map((stateKey) => {
                      const mark = entry.states?.[stateKey];
                      const isObserved = !!mark?.observed;
                      const stateLabel = uiText(`cardLiveState_${stateKey}`);
                      const statusLabel = isObserved ? uiText("cardLiveObserved") : uiText("cardLiveNotObserved");
                      return (
                        <span
                          key={stateKey}
                          className="element-design-text-badge"
                          data-testid={`design-live-state-${stateKey}`}
                          data-state={stateKey}
                          data-observed={String(isObserved)}
                          data-result={isObserved ? "pass" : undefined}
                          title={mark?.first_seen ? whenTitle(mark.first_seen) : undefined}
                        >
                          {uiText("cardLiveStateStatus", { state: stateLabel, status: statusLabel })}
                        </span>
                      );
                    })}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** @implements CON-096 — last-result badge (pass, fail, unverifiable or never run) with its time, linking to the run that produced it. */
function ResultBadge({ result, ts, runId }: { result?: string; ts?: string | null; runId?: string | null }) {
  const badge = result ? RESULT_BADGE[result] ?? result : uiText("cardNeverRun");
  const className = "element-design-text-badge";
  return (
    <>
      {runId ? (
        <a className={className} data-result={badge} data-testid="design-ac-result" href={runHref(runId)}>{badge}</a>
      ) : (
        <span className={className} data-result={badge} data-testid="design-ac-result">{badge}</span>
      )}
      {ts && <time className="element-design-text-meta" data-testid="design-ac-result-time" dateTime={ts} title={whenTitle(ts)}>{formatWhen(ts)}</time>}
    </>
  );
}

const COLLAPSED_KEY = "spec-editor:card-collapsed";

function readCollapsed(type: string): string[] {
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(`${COLLAPSED_KEY}:${type}`) ?? "[]");
    return Array.isArray(stored) ? stored.map(String) : [];
  } catch {
    return [];
  }
}

/** @implements CON-093 — collapsed state of a card section, remembered per element type. */
function useCollapsed(type: string, section?: string, expanded = false) {
  const [collapsed, setCollapsed] = useState(false);
  useEffect(() => {
    if (section) setCollapsed(!expanded && readCollapsed(type).includes(section));
  }, [type, section, expanded]);
  const toggle = () => {
    if (!section) return;
    const rest = readCollapsed(type).filter((s) => s !== section);
    window.localStorage.setItem(`${COLLAPSED_KEY}:${type}`, JSON.stringify(collapsed ? rest : [...rest, section]));
    setCollapsed(!collapsed);
  };
  return [collapsed, toggle] as const;
}

/** @implements CON-093 — a section's own skeleton while its read is pending. */
function Skeleton() {
  return (
    <div className="element-design-text-skeleton" data-testid="design-section-skeleton" aria-busy="true">
      <span />
      <span />
    </div>
  );
}

interface PanelProps {
  testid: string;
  title: string;
  count?: number;
  empty?: string;
  section?: string;
  type?: string;
  specId?: string;
  /** Opens expanded whatever was remembered (the Delivery inspector's Delivery section). */
  expanded?: boolean;
  /** The section's own read: a skeleton while pending, its error inline. */
  state?: ReadState;
  /** Plugin sections registered into this named section. */
  extra?: ReactNode;
  children?: ReactNode;
}

/**
 * @implements CON-093 — panel with title and count; an empty one collapses to one catalog line.
 * With `section` it is one of the card's named sections: collapsible, remembered per element `type`.
 */
export function Panel({ testid, title, count, empty, section, type = "", specId = "CON-093", expanded, state, extra, children }: PanelProps) {
  const [collapsed, toggle] = useCollapsed(type, section, expanded);
  // @implements CON-168 — «No …» and a zero count only after a successful answer: neither while loading nor after a failed read.
  const pending = !!state?.loading || !!state?.error;
  if (count === 0 && !pending && !extra) {
    return (
      <section data-testid={testid} data-spec-id={specId === "CON-092" ? "CON-092" : specId === "CON-095" ? "CON-095" : "CON-093"} data-card-section={section} className="element-design-text-panel is-empty">
        <h4>{title}</h4>
        <p className="element-design-text-empty" data-testid="design-empty">{empty}</p>
      </section>
    );
  }
  return (
    <section data-testid={testid} data-spec-id={specId === "CON-092" ? "CON-092" : specId === "CON-095" ? "CON-095" : "CON-093"} data-card-section={section} data-collapsed={section ? collapsed : undefined} className="element-design-text-panel">
      <h4>
        {section ? (
          <button type="button" className="element-design-text-toggle" data-testid="design-section-toggle" aria-expanded={!collapsed} onClick={toggle}>{title}</button>
        ) : title}
        {count !== undefined && !pending && <> <span className="element-design-text-count">{count}</span></>}
      </h4>
      {!collapsed && (state?.loading ? (
        <Skeleton />
      ) : state?.error ? null : (
        <>
          {count === 0 ? <p className="element-design-text-empty" data-testid="design-empty">{empty}</p> : children}
          {extra}
        </>
      ))}
    </section>
  );
}

const CLAMP_LINES = 12;
const LINE_CHARS = 80;

/** Whether a text is longer than the clamp: its lines at the 80-character column. */
export function exceedsClamp(text: string): boolean {
  const lines = text.split("\n").reduce((n, l) => n + Math.max(1, Math.ceil(l.length / LINE_CHARS)), 0);
  return lines > CLAMP_LINES;
}

/** @implements CON-092 — markdown text clamped to about 12 lines, «Show more» reveals the rest. */
export function Description({ text, onSelect }: { text: string; onSelect?: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const long = exceedsClamp(text);
  return (
    <>
      <div className={`element-design-text-prose${long && !open ? " is-clamped" : ""}`} data-spec-id="CON-132" data-testid="element-design-text-prose">
        <MarkdownText text={text} onSelect={onSelect} />
      </div>
      {long && (
        <button type="button" className="element-design-text-more" data-testid="design-text-more" aria-expanded={open} onClick={() => setOpen(!open)}>
          {uiText(open ? "cardShowLess" : "cardShowMore")}
        </button>
      )}
    </>
  );
}

/** @implements CON-094 — the overflow menu («⋯») that holds Edit, New sibling, Lineage and Delete. */
function OverflowMenu({ items }: { items: CardMenuItem[] }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <div className="element-design-text-menu">
      <button type="button" className="toolbar-btn" aria-haspopup="menu" aria-expanded={open} aria-label={uiText("cardMoreActions")} data-tip={uiText("cardMoreActions")} data-testid="element-card-overflow-btn" onClick={() => setOpen(!open)}>
        ⋯
      </button>
      {open && (
        <div role="menu" className="element-design-text-menu-list" data-testid="element-card-overflow-menu">
          {items.map((item) => (
            <button key={item.id} type="button" role="menuitem" className={item.danger ? "is-danger" : undefined} data-spec-id={item.specId === "WID-062" ? "WID-062" : item.specId === "WID-118" ? "WID-118" : "CON-094"} data-testid={item.testid} onClick={() => { setOpen(false); item.onSelect(); }}>
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

interface CardProps {
  elementId: string;
  d: DesignCard;
  state: ReadState;
  placement: CardPlacement;
  onNavigate?: (id: string) => void;
  menu?: CardMenuItem[];
  reload: () => void;
}

/** @implements COM-3047 — deduplicate confirmed-source-open-elements markers per (element, source) pair. */
export function deduplicateConfirmedSourceMarkers(
  markers?: ConfirmedSourceOpenMarker[] | null,
): ConfirmedSourceOpenMarker[] {
  if (!markers || markers.length === 0) return [];
  const seen = new Set<string>();
  const unique: ConfirmedSourceOpenMarker[] = [];
  for (const item of markers) {
    if (!item?.element_id || !item?.source_id) continue;
    const key = `${item.element_id}\0${item.source_id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    unique.push(item);
  }
  return unique;
}

/** @implements COM-3047 — deduplicated marker per (element, confirmed source) pair on the element card. */
function ConfirmedSourceOpenMarkers({
  elementId,
  markers,
  titles,
  select,
}: {
  elementId: string;
  markers?: ConfirmedSourceOpenMarker[] | null;
  titles?: Record<string, string>;
  select: (id: string) => void;
}) {
  const unique = deduplicateConfirmedSourceMarkers(markers);
  if (unique.length === 0) return null;
  return (
    <div
      className="element-design-text-markers"
      data-testid="confirmed-source-open-markers"
      role="status"
    >
      {unique.map((m) => {
        const isSourceCard = elementId === m.source_id;
        const targetId = isSourceCard ? m.element_id : m.source_id;
        const label = uiText(
          isSourceCard ? "cardConfirmedSourceOpenSource" : "cardConfirmedSourceOpenElement",
        );
        return (
          <span
            key={`${m.element_id}:${m.source_id}`}
            className="element-design-text-marker"
            data-testid="confirmed-source-open-marker"
            data-marker={m.marker ?? "confirmed_source_open_elements"}
            data-element-id={m.element_id}
            data-source-id={m.source_id}
          >
            <span>{label}</span>
            <button
              type="button"
              className="element-id-chip"
              data-testid="confirmed-source-open-marker-target"
              data-element-id={targetId}
              onClick={() => select(targetId)}
            >
              {targetId}
              {titles?.[targetId] && (
                <span className="element-id-chip-title"> · {titles[targetId]}</span>
              )}
            </button>
            {m.element_status && (
              <span
                className="element-design-text-marker-status"
                data-testid="confirmed-source-open-marker-status"
              >
                ({m.element_status})
              </span>
            )}
          </span>
        );
      })}
    </div>
  );
}

/** @implements CON-094 — sticky header: breadcrumb, title, id badge, chip row, last change, actions. */
function CardHeader({ elementId, d, select, menu }: { elementId: string; d: DesignCard; select: (id: string) => void; menu?: CardMenuItem[] }) {
  const sources = d.derived_from ?? [];
  const delivery = d.own ? deliveryState(d.own) : null;
  return (
    <header className="element-design-text-header" data-spec-id="CON-094" data-testid="design-header">
      <nav className="element-design-text-breadcrumb" aria-label={uiText("cardBreadcrumb")} data-testid="design-header-breadcrumb">
        {d.aspect && (
          <a className="element-design-text-link" data-testid="design-header-aspect" href={`?time=design&media=text&aspect=${encodeURIComponent(d.aspect)}`}>{d.aspect}</a>
        )}
        {d.parent && (
          <>
            <span aria-hidden="true"> › </span>
            <button type="button" className="element-design-text-link" data-element-id={d.parent} data-testid="design-header-parent" onClick={() => select(d.parent as string)}>
              {d.titles?.[d.parent] || d.parent}
            </button>
          </>
        )}
      </nav>
      <div className="element-design-text-title-row">
        <h3 className="element-design-text-title" data-testid="design-header-title">{d.title ?? elementId}</h3>
        <button type="button" className="element-design-text-id-badge" data-element-id={elementId} data-testid="design-header-id" data-tip={uiText("cardCopyId")} onClick={() => void navigator.clipboard?.writeText(elementId)}>
          {elementId}
        </button>
      </div>
      <div className="element-design-text-chips" data-testid="design-header-chips">
        {d.status && (
          <span className="element-design-text-chip element-design-text-status" data-spec-id="CON-209" data-chip="status" data-status={d.status} data-state-label={selectElementState({ status: d.status }).label} data-testid="design-header-status">
            <CardIcon name={d.status} />
            {d.status}
          </span>
        )}
        {d.element_type && <span className="element-design-text-chip" data-chip="type" data-testid="design-header-type">{d.element_type}</span>}
        {delivery && <span className="element-design-text-chip" data-chip="delivery" data-delivery={delivery} data-testid="design-header-delivery">{delivery}</span>}
        {(d.tags ?? []).map((t) => (
          <span key={t} className="element-design-text-chip is-tag" data-chip="tag" data-testid="design-header-tag">{t}</span>
        ))}
        {sources.map((s) => (
          <button key={s} type="button" className="element-design-text-chip element-id-chip" data-chip="derived-from" data-element-id={s} data-testid="design-header-source" onClick={() => select(s)}>
            {s}
          </button>
        ))}
      </div>
      <ConfirmedSourceOpenMarkers
        elementId={elementId}
        markers={d.confirmed_source_open_markers}
        titles={d.titles}
        select={select}
      />
      {d.last_change?.ts && (
        <p className="element-design-text-updated" data-testid="design-header-last-change">
          {uiText("cardUpdated")} <time dateTime={d.last_change.ts} title={whenTitle(d.last_change.ts)}>{formatWhen(d.last_change.ts)}</time>
          {d.last_change.agent && <> {uiText("cardUpdatedBy", { who: d.last_change.agent })}</>}
        </p>
      )}
      {d.aspect === "sources" && <SourceCardCounts sourceId={elementId} />}
      <div className="element-design-text-actions">
        <ElementDiscuss key={elementId} elementId={elementId} />
        {d.own?.plan && <CancelPlan planId={d.own.plan.plan_id} />}
        <Reanalyze sourceId={sources[0]} />
        {d.path && (
          <a className="toolbar-btn" data-testid="design-open-vscode" href={`vscode://file/${d.path}`}>
            {uiText("cardOpenInVsCode")}
          </a>
        )}
        {menu && menu.length > 0 && <OverflowMenu items={menu} />}
      </div>
    </header>
  );
}

/** The relationship editor, behind «Edit links»; the methodology is read when it opens. */
function LinksEditor({ elementId, d, select, reload }: { elementId: string; d: DesignCard; select: (id: string) => void; reload: () => void }) {
  const mcp = useMcp();
  const canWrite = useControlVisibility("write_element") === true;
  const [open, setOpen] = useState(false);
  const [methodology, setMethodology] = useState<MethodologyResult | null>(null);
  useEffect(() => {
    if (!open || methodology) return;
    let live = true;
    mcp
      .callToolJson<MethodologyResult>("get_methodology", {})
      .then((m) => live && setMethodology(m))
      .catch(() => {});
    return () => {
      live = false;
    };
  }, [open, methodology, mcp]);
  if (!canWrite) return null;
  return (
    <>
      <button type="button" className="toolbar-btn" data-testid="design-edit-links" aria-expanded={open} onClick={() => setOpen(!open)}>
        {uiText("cardEditLinks")}
      </button>
      {open && (
        <RelationshipEditor
          elementId={elementId}
          aspect={d.aspect ?? ""}
          relationships={(d.relationships ?? {}) as RelationshipsByType}
          titleFor={(id) => d.titles?.[id]}
          methodology={methodology}
          editable
          onNavigate={select}
          onChanged={reload}
        />
      )}
    </>
  );
}

function Card({ elementId, d, state, placement, onNavigate, menu, reload }: CardProps) {
  const breakpoint = isBreakpointId(elementId);
  useBreakpointDeepLink(breakpoint ? elementId : null);
  const { selectElement } = useSelection();
  const select = onNavigate ?? selectElement;
  const plugins = useDetailSections();
  const hasPlugins = useHasPlugins();
  const verify = new Map((d.own?.verify ?? []).map((v) => [v.criterion, v]));
  const attrRows = attributeTable(d.attributes, d.kernel_attributes, d.attribute_fields);
  const groups = linkGroups(d);
  const suspect = suspectLinks(d);
  const linkCount = groups.reduce((n, [, e]) => n + e.length, 0);
  const acceptance = d.acceptance ?? [];
  const tasks = d.own?.tasks ?? [];
  const plan = d.own?.plan;
  const deploy = d.own?.deploy;
  const revision = deploy?.revision ?? "";
  const sources = d.derived_from ?? [];
  const changes = d.changes ?? [];
  const openQuestions = d.own?.open_questions ?? 0;
  const type = d.element_type ?? "";
  // @implements STE-027 — a parent, child, source or relationship chip navigates to its element.
  const chip = (id: string, testid: string, tip?: string) => (
    <button key={id} type="button" className={tip ? "element-id-chip element-id-chip--suspect" : "element-id-chip"} title={tip} data-element-id={id} data-testid={testid} onClick={() => select(id)}>
      {id}
      {d.titles?.[id] && <span className="element-id-chip-title"> · {d.titles[id]}</span>}
    </button>
  );
  // Plugin sections render inside the named section they register into, never after the last one.
  const extra = (name: "acceptance" | "delivery") => {
    const mine = plugins.filter((s) => (s.section ?? "delivery") === name);
    if (mine.length === 0 || state.loading) return undefined;
    return (
      <div className="element-design-text-plugins" data-testid="design-plugin-sections">
        {mine.map(({ id, component: PluginSection }) => (
          <PluginSection key={id} elementId={elementId} onNavigate={select} />
        ))}
      </div>
    );
  };
  return (
    <div className="element-design-text-body">
      <CardHeader elementId={elementId} d={d} select={select} menu={menu} />
      {breakpoint && <BreakpointInspector breakpointId={elementId} />}
      {d.element_type === "kpi" && <KpiCardBlock elementId={elementId} />}
      {d.element_type === "milestone" && <MilestoneReadinessCard readiness={d.milestone_readiness} select={select} />}
      <Panel testid="design-text" title={uiText("cardText")} empty={uiText("cardEmptyText")} count={d.content || state.loading ? undefined : 0} section="description" type={type} specId="CON-092" state={state}>
        <Description text={d.content ?? ""} onSelect={select} />
      </Panel>
      <Panel testid="design-attributes" title={uiText("cardAttributes")} empty={uiText("cardEmptyAttributes")} count={attrRows.length} section="attributes" type={type} state={state}>
        <table data-spec-id="CON-095" data-testid="design-attributes-table" className="report-table">
          <tbody>
            {attrRows.map((row) => (
              <tr key={row.key} data-attr={row.key}>
                <th scope="row" title={row.help}>{row.label}</th>
                <td>{row.value}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Panel>
      <Panel testid="design-acceptance" title={uiText("cardAcceptance")} empty={uiText("cardEmptyAcceptance")} count={acceptance.length} section="acceptance" type={type} state={state} extra={extra("acceptance")}>
        <ul data-spec-id="CON-096" className="element-design-text-rows">
          {acceptance.map((ac, i) => {
            const last = ac.id ? verify.get(ac.id) : undefined;
            const open = () => openCriterion({ elementId, ...ac, result: last?.result, ts: last?.ts });
            return (
              <li key={ac.id ?? i} data-spec-id="CON-205" className="element-design-text-acceptance-row" data-testid="design-ac-row" role="button" tabIndex={0} onClick={open} onKeyDown={(e) => e.key === "Enter" && open()}>
                <strong data-testid="design-ac-id">{ac.id}</strong>
                <span className="element-design-text-meta element-design-text-kind" data-testid="design-ac-kind" title={ac.kind} aria-label={ac.kind}>
                  <CardIcon name={ac.kind ?? ""} />
                  <span className="element-design-text-kind-label">{ac.kind}</span>
                </span>
                <span className="element-design-text-line" data-testid="design-ac-expected">{criterionLine(ac)}</span>
                <span className="element-design-text-acceptance-result">
                  <ResultBadge result={last?.result} ts={last?.ts} runId={last?.run_id} />
                </span>
              </li>
            );
          })}
        </ul>
      </Panel>
      {hasPlugins && <Panel testid="design-delivery" title={uiText("cardDelivery")} section="delivery" type={type} expanded={placement === "inspector"} state={state} extra={extra("delivery")}>
      <Panel testid="design-plan" title={uiText("cardPlan")} empty={uiText("cardEmptyPlan")} count={tasks.length + (plan ? 1 : 0)} state={state}>
        {plan && (
          <p data-spec-id="CON-096">
            <span className="element-id-chip" data-testid="design-plan-chip">{plan.plan_id}</span>{" "}
            {plan.status && <span className="element-design-text-result" data-testid="design-plan-status">{plan.status}</span>}
          </p>
        )}
        {tasks.length > 0 && (
        <ul data-spec-id="CON-096" className="element-design-text-rows element-design-text-strip" data-testid="design-task-strip">
          {tasks.map((t) => (
            <li key={t.task_id} data-testid="design-task" data-state={taskState(t.status)}>
              {t.number && <strong data-testid="design-task-number">{t.number}</strong>}
              <span className="element-design-text-line" data-testid="design-task-goal">{taskLine(t)}</span>
              <span className="element-design-text-result" data-testid="design-task-status">{t.status}</span>
              {!!t.fix_rounds && (
                <span className="element-design-text-badge" data-testid="design-task-fix">
                  {uiText("cardFixRounds", { count: t.fix_rounds })}
                </span>
              )}
              <a data-testid="design-task-run" href={runHref(t.run_id ?? t.task_id)}>{uiText("cardRunLink")}</a>
            </li>
          ))}
        </ul>
        )}
      </Panel>
      <Panel testid="design-deploy" title={uiText("cardDeploy")} empty={uiText("cardEmptyDeploy")} count={deploy?.state ? 1 : 0} state={state}>
        <p data-spec-id="CON-096" className="element-design-text-rows">
          {deploy?.host && <span data-testid="design-deploy-host">{deploy.host}</span>}
          {revision !== "" && <span data-testid="design-deploy-revision">{uiText("cardDeployRevision", { revision })}</span>}
          <span className="element-design-text-result" data-testid="design-deploy-state">{deploy?.state}</span>
        </p>
      </Panel>
      <LiveSignalsPanel elementId={elementId} live={d.live_evidence} state={state} />
      {openQuestions > 0 && (
        <a className="element-design-text-inbox" data-spec-id="CON-096" data-testid="design-inbox-link" href={`?view=inbox&inboxQuery=${encodeURIComponent(elementId)}`}>
          {uiText("cardInboxLink", { count: openQuestions })}
        </a>
      )}
      </Panel>}
      {!hasPlugins && <LiveSignalsPanel elementId={elementId} live={d.live_evidence} state={state} />}
      <Panel testid="design-links" title={uiText("cardLinks")} empty={uiText("cardEmptyLinks")} count={linkCount} section="relationships" type={type} state={state} extra={state.loading ? undefined : <LinksEditor elementId={elementId} d={d} select={select} reload={reload} />}>
        <div data-spec-id="CON-095">
          {groups.map(([role, targets]) => (
            <div key={role} className="element-design-text-link-group" data-testid="design-link-group" data-role={role}>
              <h5>{groupLabel(role, d.relationship_labels)}</h5>
              <ul>
                {targets.map((t) => (
                  <li key={t}>
                    {chip(t, "design-link-chip", suspect.get(`${role}:${t}`))}
                    {suspect.has(`${role}:${t}`) && (
                      <span className="element-design-text-suspect" data-testid="design-link-suspect" aria-hidden="true">
                        <CardIcon name="suspect" />
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </Panel>
      <CodeSection elementId={elementId} />
      <Panel testid="design-provenance" title={uiText("cardProvenance")} empty={uiText("cardEmptyProvenance")} count={sources.length + changes.length} section="provenance" type={type} specId="CON-095" state={state}>
        <ul className="element-design-text-rows" data-testid="design-provenance-sources">
          {sources.map((s) => (
            <li key={s}>{chip(s, "design-provenance-source")}</li>
          ))}
        </ul>
        {d.analysis && (
          <p className="element-design-text-meta" data-testid="design-provenance-analysis">
            {uiText("cardAnalysis", { source: d.analysis.source ?? "", analyst: d.analysis.analyst || uiText("cardUnknownActor") })}
            {d.analysis.ts && <> · <time dateTime={d.analysis.ts} title={whenTitle(d.analysis.ts)}>{formatWhen(d.analysis.ts)}</time></>}
          </p>
        )}
        {changes.length > 0 && (
          <ol className="element-design-text-rows element-design-text-changes" data-testid="design-provenance-changes">
            {changes.map((c, i) => (
              <li key={`${c.ts}:${i}`} data-testid="design-provenance-change">
                {c.ts && <time dateTime={c.ts} title={whenTitle(c.ts)}>{formatWhen(c.ts)}</time>}
                <span className="element-design-text-meta">{c.agent || uiText("cardUnknownActor")}</span>
              </li>
            ))}
          </ol>
        )}
        <a className="element-design-text-history" data-testid="design-show-history" href={`?element=${encodeURIComponent(elementId)}&time=run&media=text`}>
          {uiText("cardShowHistory")}
        </a>
      </Panel>
    </div>
  );
}

function formatMilestoneWhereNow(whereNow: MilestoneReadinessRow["where_now"]): string {
  if (!whereNow) return "—";
  if (typeof whereNow === "string") return whereNow;
  return whereNow.state ? String(whereNow.state) : "—";
}

// @implements COM-3040
function MilestoneReadinessCard({
  readiness,
  select,
}: {
  readiness?: MilestoneReadiness | null;
  select: (id: string) => void;
}) {
  if (!readiness) return null;
  const rows = readiness.rows ?? [];
  const summary = readiness.summary ?? `${readiness.ready} of ${readiness.total} ready`;
  return (
    <section
      className="element-design-text-panel milestone-readiness-card"
      data-testid="milestone-readiness-card"
    >
      <header className="milestone-readiness-header">
        <h4>Readiness</h4>
        <span className="milestone-readiness-summary" data-testid="milestone-readiness-summary">
          {summary}
        </span>
      </header>
      {rows.length === 0 ? (
        <p className="empty-state" data-testid="milestone-readiness-empty">
          No included elements
        </p>
      ) : (
        <table className="report-table milestone-readiness-table" data-testid="milestone-readiness-table">
          <thead>
            <tr>
              <th>Element</th>
              <th>Status</th>
              <th>Where now</th>
              <th>Blocker</th>
              <th>Next step</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr
                key={row.element}
                data-testid="milestone-readiness-row"
                data-element-id={row.element}
                data-ready={row.ready ? "true" : "false"}
              >
                <td>
                  <button
                    type="button"
                    className="element-id-chip"
                    data-testid="milestone-readiness-chip"
                    onClick={() => select(row.element)}
                  >
                    {row.element}
                    {row.title && <span className="element-id-chip-title"> · {row.title}</span>}
                  </button>
                </td>
                <td data-testid="milestone-readiness-status">{row.status ?? "—"}</td>
                <td data-testid="milestone-readiness-where">{formatMilestoneWhereNow(row.where_now)}</td>
                <td data-testid="milestone-readiness-blocker">{row.blocker ?? "—"}</td>
                <td data-testid="milestone-readiness-next">{row.next_step ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

export interface ElementDesignTextProps {
  elementId: string;
  /** Observation window of the card's own delivery facts. */
  window?: string;
  placement?: CardPlacement;
  /** Chips select through this; omitted, through the shell selection. */
  onNavigate?: (id: string) => void;
  /** Entries of the header's overflow menu. */
  menu?: CardMenuItem[];
  /** `Esc` closes the card (its right-panel instance). */
  onClose?: () => void;
}

/**
 * The element card — the one component that shows an element in the Design × Text
 * main column, the right panel and the Delivery inspector.
 * @implements WID-115
 */
export function ElementDesignText({ elementId, window: viewWindow = "24h", placement = "main", onNavigate, menu, onClose }: ElementDesignTextProps) {
  useEffect(() => {
    if (!onClose) return;
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (t && (/^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable)) return;
      // An open menu or dialog takes the key first.
      if (document.querySelector('[role="menu"], [role="dialog"]')) return;
      onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  const card = (d: DesignCard, state: ReadState, reload: () => void) => (
    <Card elementId={elementId} d={d} state={state} placement={placement} onNavigate={onNavigate} menu={menu} reload={reload} />
  );
  return (
    <div className="element-design-text" data-spec-id="WID-079" data-testid="element-design-text" data-element-card={placement}>
      <ViewCard
        elementId={elementId}
        time="design-time"
        media="text"
        window={viewWindow}
        // @implements CON-152 -- a failed aggregate read leaves no section skeleton:
        // the card's one message names the source and carries the Retry.
        pending={(state) => card({}, { loading: !state.error, error: state.error }, state.retry)}
      >
        {(data: ElementViewResult, reload: () => void) => card(data as DesignCard, { loading: false, error: null }, reload)}
      </ViewCard>
    </div>
  );
}
