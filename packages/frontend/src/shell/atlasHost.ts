/**
 * Atlas host source — the full bridge (mandatory `loadSnapshot`/`loadElement`; optional `subscribe`, `editing`, `loadCoverage`, `overlays`, `speech`, `reportMetrics`) for `window.__specEditor.atlas`.
 *
 * @implements REQ-164 — bridge members; REQ-166 — editing and Cycle overlays as atlas layers.
 * @implements REQ-156 — returns the `coverage_divergence` data plus
 * `acceptance_counts` (element id -> length of attributes.acceptance), so the
 * atlas coverage columns follow views/coverageMatrixData.ts instead of
 * showing «Not loaded».
 */
import { createElement, type ReactNode } from "react";
import { ElementDiscussChat, type DiscussPresentation } from "@/components/ElementDiscussChat";
import { elementDiscussStore } from "./elementDiscussStore";
import { McpClient, getMcpBaseUrl, getMcpUrl, projectKeyHeaders } from "@/mcp/McpClient";
import { areCapabilitiesLoaded, hasCapabilityFeature } from "./capabilities";
import type { MethodologyClient } from "@/mcp/methodologyStore";
import { fetchElementTree } from "@/mcp/elementList";
import { loadTreeFilter } from "@/components/sidebar/model";
import { TRACE_REL_TYPES } from "@/views/traceScope";
import { getRegisteredDiagramOverlays } from "./registry";
import { getSelectedId } from "./selection";
import { isUnauthorizedView } from "./unauthorizedView";
import type { DiagramOverlay } from "./types";

export type AtlasCoverage = Record<string, unknown> & {
  acceptance_counts: Record<string, number>;
};

export async function loadCoverage(
  mcp: MethodologyClient,
  aspect?: string,
  elementIds?: string[],
): Promise<AtlasCoverage> {
  const args = aspect ? { aspect } : {};
  const div = await mcp.callToolJson<Record<string, unknown> & { error?: string }>("coverage_divergence", args);
  if (div.error) throw new Error(div.error);
  let ids = elementIds;
  if (!ids) {
    const list = await fetchElementTree<{ elements?: { id: string; aspect?: string }[] }>(mcp);
    ids = (list.elements ?? []).filter((e) => !aspect || e.aspect === aspect).map((e) => e.id);
  }
  const attrs = await mcp.callToolJson<{ attributes?: Record<string, { acceptance?: unknown[] }> }>(
    "element_attributes",
    { element_ids: ids },
  );
  const acceptance_counts: Record<string, number> = {};
  for (const [id, a] of Object.entries(attrs.attributes ?? {})) {
    acceptance_counts[id] = Array.isArray(a?.acceptance) ? a.acceptance.length : 0;
  }
  return { ...div, acceptance_counts };
}

// @implements WID-166
export async function loadDuplicationReport(mcp: MethodologyClient): Promise<Json> {
  const report = await mcp.callToolJson<Json & { error?: string }>("duplication_report", {});
  if (report.error) throw new Error(report.error);
  return report;
}

// Structural subset of the Codex declarations; the bridge object below is
// checked against it, so a missing mandatory member fails tsc.
type Json = Record<string, unknown>;
type AtlasOperationEvent = { elementId: string; operation?: string | null };
export interface AtlasHostSnapshot {
  schemaVersion: number;
  snapshot: { revision: string; operationEvents: AtlasOperationEvent[] } & Json;
  elements: Json[];
  notationProfile: Json | null;
}
export type AtlasWriteAck = { basedOnRevision: string; patch: Json };
export interface AtlasEditingPort {
  allocateId(r: { aspect: string; elementType: string }): Promise<string>;
  writeElement(r: Json & { expectedRevision: string }): Promise<AtlasWriteAck>;
  deleteElement(r: { id: string; expectedRevision: string }): Promise<AtlasWriteAck>;
  addRelationship(r: Json & { expectedRevision: string }): Promise<AtlasWriteAck>;
  removeRelationship(r: { recordId: string; expectedRevision: string }): Promise<AtlasWriteAck>;
  loadPins(r: { profile: string; scope: string }): Promise<Json>;
  savePins(r: Json): Promise<void>;
}
export interface AtlasHostApi {
  /** Prepared view IDs belong to this catalogue, never to the tile registry. */
  loadPrepared?(signal?: AbortSignal, scope?: TraceScope): Promise<AtlasPreparedCatalog>;
  loadSnapshot(signal?: AbortSignal): Promise<AtlasHostSnapshot>;
  loadElement(id: string, signal?: AbortSignal): Promise<Json>;
  subscribe?(listener: (update: AtlasHostSnapshot | AtlasWriteAck) => void): () => void;
  editing?: AtlasEditingPort;
  loadCoverage?(aspect?: string, signal?: AbortSignal): Promise<AtlasCoverage>;
  loadDuplicationReport?(signal?: AbortSignal): Promise<Json>;
  readonly overlays?: readonly DiagramOverlay[];
  speech?: Json;
  /** @implements CON-043 — Atlas mounts the same core chat as the element card. */
  discuss?: {
    render(elementId: string | null, presentation?: DiscussPresentation): ReactNode;
    ask(request: { elementId: string | null; message: string; context?: unknown }, signal?: AbortSignal): Promise<void>;
    stop(elementId: string | null): Promise<void>;
    subscribe(elementId: string | null, listener: (state: { turns: number; busy: boolean; ready: boolean; completed: string | null }) => void): () => void;
  };
  reportMetrics?(metrics: unknown): void;
}
export interface AtlasPreparedCatalog {
  projectId: string;
  fixtures: Array<{ id?: string; validation: { view: { id: string; projectId: string; traces?: unknown } | null } }>;
}
export interface AtlasHostGlobals { atlas: AtlasHostApi }

/** @implements REQ-174 — HostSnapshot/HostPatch envelope version of the Codex contract. */
export const HOST_SNAPSHOT_SCHEMA_VERSION = 2;
/** @implements REQ-174 — inner snapshot version GET /api/model/snapshot serves; independent of the envelope version. */
export const SERVED_SNAPSHOT_SCHEMA_VERSION = 1;

function route(path: string): string {
  return `${getMcpBaseUrl() ?? ""}${path}`;
}

async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const headers = projectKeyHeaders();
  const init: RequestInit = Object.keys(headers).length ? { signal, headers } : { signal };
  const res = await fetch(route(path), init);
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return (await res.json()) as T;
}

/**
 * Every write names its project (COM-1626): the engine's own key and path,
 * read once per client from `get_project_info`.
 *
 * @implements REQ-200 -- the Atlas edit in the release demo reaches the model.
 */
const identities = new WeakMap<MethodologyClient, Promise<Json>>();
function projectIdentity(mcp: MethodologyClient): Promise<Json> {
  let identity = identities.get(mcp);
  if (!identity) {
    identity = mcp
      .callToolJson<{ project_key?: string; project_path?: string }>("get_project_info", {})
      .then((info) => ({ project_key: info.project_key ?? "", project_path: info.project_path ?? "" }));
    identity.catch(() => identities.delete(mcp));
    identities.set(mcp, identity);
  }
  return identity;
}

/** Atlas write tools answer an ack or `{status: "refused", code, message}`. */
const EDIT_KEY = "specEditor.atlasEdit";

/** @implements COM-1532 — Edit toggle state: off by default, kept for the session. */
let editMode: boolean | null = null;

export function getAtlasEditMode(): boolean {
  if (editMode === null) {
    try {
      editMode = sessionStorage.getItem(EDIT_KEY) === "1";
    } catch {
      editMode = false;
    }
  }
  return editMode;
}

export function setAtlasEditMode(on: boolean): void {
  editMode = on;
  try {
    sessionStorage.setItem(EDIT_KEY, on ? "1" : "0");
  } catch {
    /* storage unavailable: the toggle then holds only for this mount */
  }
}

async function atlasTool<T>(mcp: MethodologyClient, tool: string, args: Json): Promise<T> {
  const out = await mcp.callToolJson<Json>(tool, { ...args, ...(await projectIdentity(mcp)) });
  if (out.status === "refused") {
    // @implements COM-2212 — a stale_revision refusal carries the changed elements so the view can recover.
    throw Object.assign(new Error(`${out.code}: ${out.message}`), {
      code: out.code, changedElements: out.changedElements, currentRevision: out.currentRevision,
    });
  }
  return out as T;
}

/** Adapt an atlas-tool `{revision, delta}` answer to the contract's `{basedOnRevision, patch: HostPatch}`. */
async function ackOf(out: Json): Promise<AtlasWriteAck> {
  const { revision, delta } = out as { revision: string; delta: Json & { previousRevision: string } };
  const full = await loadSnapshot();
  const ids = new Set<string>([...((delta.created as string[]) ?? []), ...((delta.updated as string[]) ?? [])]);
  const idOf = (r: unknown) => String(typeof r === "string" ? r : (r as Json).id);
  const added = new Set(((delta.relationshipsAdded as unknown[]) ?? []).map(idOf));
  const patch: Json = { schemaVersion: HOST_SNAPSHOT_SCHEMA_VERSION, sourcePath: full.snapshot.sourcePath, revision };
  const summaries = ((full.snapshot.elements as Json[]) ?? []).filter((e) => ids.has(e.id as string));
  if (summaries.length) patch.upsertedSummaries = summaries;
  const projections = full.elements.filter((e) => ids.has(e.id as string));
  if (projections.length) patch.upsertedProjections = projections;
  if ((delta.deleted as string[])?.length) patch.removedElementIds = delta.deleted;
  const rels = ((full.snapshot.relationships as Json[]) ?? []).filter((r) => added.has(r.id as string));
  if (rels.length) patch.addedRelationships = rels;
  const removed = ((delta.relationshipsRemoved as unknown[]) ?? []).map(idOf);
  if (removed.length) patch.removedRelationshipIds = removed;
  patch.diagnostics = full.snapshot.diagnostics ?? null;
  return { basedOnRevision: delta.previousRevision, patch };
}

/**
 * @implements REQ-164 — mandatory AtlasHostApi member, GET /api/model/snapshot.
 * @implements REQ-174 — envelope version HOST_SNAPSHOT_SCHEMA_VERSION, inner SERVED_SNAPSHOT_SCHEMA_VERSION.
 * The route serves the flat core Snapshot (COM-1522); the Codex contract wants
 * `HostSnapshot` = `{schemaVersion, snapshot, elements: EmbeddingElement[], notationProfile}`,
 * so the summaries lose `projection` and the per-element projections/code locations
 * move into `elements`.
 */
export async function loadSnapshot(signal?: AbortSignal): Promise<AtlasHostSnapshot> {
  const flat = await getJson<Json>("/api/model/snapshot", signal);
  const { elements = [], codeLocations = [], operationEvents, ...rest } = flat as Json & {
    elements?: Json[]; codeLocations?: Json[]; operationEvents: AtlasOperationEvent[];
  };
  const locations = new Map<string, Json[]>();
  for (const loc of codeLocations) {
    const id = String(loc.elementId);
    const line = (loc.line as number | null) ?? null;
    const list = locations.get(id) ?? [];
    list.push({
      path: loc.path,
      startLine: line,
      endLine: line,
      origin: "binding",
      inferred: false,
      // operator hotfix 2026-10-22 (owner report): the route sends `availability` (snapshot.schema.json), never `available`
      availability: (loc.availability as string | undefined) ?? "unverified",
    });
    locations.set(id, list);
  }
  return {
    schemaVersion: HOST_SNAPSHOT_SCHEMA_VERSION,
    snapshot: {
      ...rest,
      schemaVersion: SERVED_SNAPSHOT_SCHEMA_VERSION,
      revision: String(rest.revision),
      operationEvents,
      elements: elements.map(({ projection: _p, sourcePath, ...s }) => ({ ...s, sourcePath: sourcePath ?? "" })),
    },
    elements: elements.map((e) => ({ id: e.id, projection: e.projection ?? {}, codeLocations: locations.get(String(e.id)) ?? [] })),
    notationProfile: null,
  } as AtlasHostSnapshot;
}

/**
 * @implements REQ-164 — mandatory AtlasHostApi member, GET /api/model/element/<id>.
 * @implements REQ-210 — the served `text` / `frontMatter` become the inspector's `content` / `frontmatter`.
 */
export async function loadElement(id: string, signal?: AbortSignal): Promise<Json> {
  const { text, frontMatter, ...rest } = await getJson<Json>(`/api/model/element/${encodeURIComponent(id)}`, signal);
  return { ...rest, content: text ?? "", frontmatter: frontMatter ?? {} };
}

type JournalStamp = { ts?: string | null; agent?: string | null };
type JournalHistory = { events?: JournalStamp[]; truncated?: boolean };

/** How long an element's history answer serves another read of the same element. */
const HISTORY_REUSE_MS = 10_000;
const histories = new WeakMap<MethodologyClient, Map<string, { at: number; read: Promise<JournalHistory> }>>();

/**
 * One `journal_query` per element at load: a snapshot reload caused by another
 * element's change reuses the answer (`forgetHistory` drops a changed one).
 *
 * @implements REQ-099
 */
function elementHistory(mcp: MethodologyClient, id: string): Promise<JournalHistory> {
  let reads = histories.get(mcp);
  if (!reads) histories.set(mcp, (reads = new Map()));
  const known = reads.get(id);
  if (known && Date.now() - known.at < HISTORY_REUSE_MS) return known.read;
  const entry = { at: Date.now(), read: mcp.callToolJson<JournalHistory>("journal_query", { element: id, kinds: ["element/changed"], order: "desc", limit: 2000, fields: "summary" }) };
  reads.set(id, entry);
  entry.read.catch(() => { if (reads.get(id) === entry) reads.delete(id); });
  return entry.read;
}

/** A change of these elements (of any element without ids) makes their history answers stale. */
function forgetHistory(mcp: MethodologyClient, ids?: string[]): void {
  if (ids) ids.forEach((id) => histories.get(mcp)?.delete(id));
  else histories.delete(mcp);
}

/**
 * Element detail whose `provenance` carries `created` and `changed` ({ts, agent}) from the journal.
 *
 * @implements REQ-208
 */
export async function loadElementWithHistory(mcp: MethodologyClient, id: string, signal?: AbortSignal): Promise<Json> {
  // @implements REQ-099 — one journal_query serves both stamps; a second read only when the history is longer than one page.
  const [detail, history] = await Promise.all([
    loadElement(id, signal),
    elementHistory(mcp, id),
  ]);
  const events = history.events ?? [];
  const last = events[0];
  const first = history.truncated
    ? (await mcp.callToolJson<{ events?: JournalStamp[] }>("journal_query", { element: id, kinds: ["element/changed"], order: "asc", limit: 1 })).events?.[0]
    : events.at(-1);
  const stamp = (e?: JournalStamp) => (e ? { ts: e.ts ?? null, agent: e.agent ?? null } : null);
  return { ...detail, provenance: { created: stamp(first), changed: stamp(last) } };
}

/** How far a trace path continues from its element (source → requirement → component → code → test). */
const TRACE_PATH_DEPTH = 4;
const TRACE_PATH_NODES = 60;

/** Tree selection and text filter the Traces view is scoped to (WID-126). */
export interface TraceScope { element: string | null; aspect: string | null; filter: string }

/** Selection the Traces view follows: `element` or `aspect` from the URL. */
function urlSelection(): { element: string | null; aspect: string | null } {
  if (typeof window === "undefined") return { element: null, aspect: null };
  const q = new URLSearchParams(window.location.search);
  return { element: q.get("element"), aspect: q.get("aspect") };
}

/**
 * Prepared catalogue with one requirements-traceability view built from the host
 * snapshot (elements, relationships, code locations): one path per element that
 * has links, laid out as a walk over its links so Atlas accepts it, narrowed to the element or aspect selected in the URL. Run-time
 * operation events are not shown here; they stay on the Run axis.
 *
 * @implements SRC-BUG-770
 * @implements REQ-233 — sources, requirements, components, code and tests with links and coverage.
 * @implements REQ-255 — the view follows the element or aspect from the URL.
 * @implements REQ-256 — only trace links are drawn, so the opening graph stays readable.
 * @implements WID-127 — a path continues from the component to its code and tests.
 */
export async function loadPrepared(signal?: AbortSignal, scope?: TraceScope): Promise<AtlasPreparedCatalog> {
  const { snapshot, elements: projections } = await loadSnapshot(signal);
  const summaries = (snapshot.elements as Json[]) ?? [];
  const known = new Set(summaries.map((e) => String(e.id)));
  const aspectOf = new Map(summaries.map((e) => [String(e.id), String(e.aspect ?? "")]));
  // Only trace links, as on the Trace map: design links (scenario step ↔ UI state, «about») would
  // pack the overview into one wide band of unreadable boxes (@implements REQ-256).
  const rels = ((snapshot.relationships as Json[]) ?? []).filter(
    (r) => TRACE_REL_TYPES.has(String(r.relationshipType)) && known.has(String(r.source)) && known.has(String(r.target)),
  );
  const withCode = new Set(
    (projections as Array<{ id: unknown; codeLocations?: unknown[] }>).filter((e) => e.codeLocations?.length).map((e) => String(e.id)),
  );
  const linked = new Map<string, { ids: Set<string>; rels: string[]; links: Array<[string, string]> }>();
  const touch = (id: string) => {
    const l = linked.get(id) ?? { ids: new Set([id]), rels: [], links: [] };
    linked.set(id, l);
    return l;
  };
  for (const r of rels) {
    const from = touch(String(r.source));
    const to = touch(String(r.target));
    from.ids.add(String(r.target)); from.rels.push(String(r.id)); from.links.push([String(r.target), String(r.id)]);
    to.ids.add(String(r.source)); to.rels.push(String(r.id)); to.links.push([String(r.source), String(r.id)]);
  }
  const relType = new Map(rels.map((r) => [String(r.id), String(r.relationshipType)]));
  // Atlas paths are walks (record i joins elements i and i+1): a depth-first tour of the trace links
  // from the element, so it continues component → code → test, trimmed of its trailing way back.
  const walk = (id: string) => {
    const elementIds = [id];
    const relationshipIds: string[] = [];
    const seen = new Set([id]);
    const visit = (at: string, depth: number) => {
      if (depth >= TRACE_PATH_DEPTH) return;
      for (const [other, rel] of linked.get(at)!.links) {
        if (seen.has(other) || seen.size >= TRACE_PATH_NODES) continue;
        seen.add(other);
        elementIds.push(other); relationshipIds.push(rel);
        visit(other, depth + 1);
        elementIds.push(at); relationshipIds.push(rel);
      }
    };
    visit(id, 0);
    const last = Math.max(...[...seen].map((x) => elementIds.indexOf(x)));
    elementIds.length = last + 1;
    relationshipIds.length = last;
    return { elementIds, relationshipIds, reached: seen };
  };
  const url = scope ? { element: scope.element, aspect: scope.aspect } : urlSelection();
  const filter = (scope ? scope.filter : loadTreeFilter()).trim().toLowerCase();
  // `element=<aspect name>` selects that aspect, as the shell's own deep link does.
  const elementIsAspect = !!url.element && !known.has(url.element) && [...aspectOf.values()].includes(url.element);
  const sel = elementIsAspect ? { element: null, aspect: url.element } : url;
  const titleOf = new Map(summaries.map((e) => [String(e.id), String(e.title ?? e.name ?? "")]));
  const matchesFilter = (id: string) => !filter || `${id} ${titleOf.get(id) ?? ""}`.toLowerCase().includes(filter);
  // The selected element always gets a path, even with no trace link yet (REQ-255: a direct address opens its trace).
  if (sel.element && known.has(sel.element)) touch(sel.element);
  const ids = [...linked.keys()]
    .filter((id) => (sel.element ? id === sel.element : sel.aspect ? aspectOf.get(id) === sel.aspect : true))
    .sort();
  // @implements WID-126 — the tree filter keeps the paths that contain a matching element.
  const paths = ids.filter((id) => !filter || [...walk(id).reached].some(matchesFilter)).map((id) => {
    const l = linked.get(id)!;
    const { reached, ...steps } = walk(id);
    const isCode = (x: string) => withCode.has(x) || aspectOf.get(x) === "implementation";
    const coded = [...reached].filter(isCode).length;
    const tested = steps.relationshipIds.some((r) => relType.get(r) === "tested_by");
    return {
      id: `trace-${id}`,
      title: `${id}: ${reached.size - 1} linked elements`,
      explanation: `Traceability of ${id}: ${l.rels.length} links, ${coded} of ${reached.size} elements bound to code${tested ? ", covered by tests" : ""}.`,
      completeness: coded > 0 || tested ? "complete" : "partial",
      evidenceState: "current",
      ...steps,
      evidence: [{ kind: "element", id }],
    };
  });
  const projectId = String(snapshot.sourcePath ?? "");
  const revision = String(snapshot.revision);
  const view = {
    schemaVersion: 1,
    id: "host-requirements-traces",
    title: sel.element ?? sel.aspect ?? "Project overview",
    summary: "Requirements traceability: sources, requirements, components, code and tests.",
    projectId,
    sourceRevision: revision,
    requestId: null,
    producer: { name: "Host snapshot", kind: "external", description: "Elements, relationships and code locations of the host snapshot." },
    scope: {
      label: sel.element ?? sel.aspect ?? "Whole project",
      description: "Links come from model relationships; no path is inferred.",
      completeness: "partial",
      elementIds: [...new Set(paths.flatMap((p) => p.elementIds))],
      relationshipIds: [...new Set(paths.flatMap((p) => p.relationshipIds))],
    },
    lenses: [],
    findings: [],
    initialFocus: null,
    coverage: null,
    traces: {
      title: "Requirements traceability",
      definition: "Source → requirement → component → code → test links of the model.",
      anchorIds: paths.map((p) => p.elementIds[0]),
      paths,
    },
    work: null,
    narration: null,
  };
  return {
    schemaVersion: 1,
    projectId,
    projectName: String(snapshot.projectName ?? ""),
    sourceRevision: revision,
    fixtures: paths.length ? [{ id: view.id, title: view.title, validation: { view, diagnostics: [] } }] : [],
  } as unknown as AtlasPreparedCatalog;
}

export function createAtlasHost(mcp: MethodologyClient = new McpClient(getMcpUrl())): AtlasHostApi {
  const requireEditing = () => { if (!getAtlasEditMode()) throw new Error("Switch Edit on to change the model"); };
  const run = async (tool: string, args: Json) => {
    requireEditing();
    try {
      return ackOf(await atlasTool<Json>(mcp, tool, args));
    } finally {
      forgetHistory(mcp);
    }
  };
  const pinKey = async (profile: unknown, scope: unknown) =>
    `specEditor.atlasPins:${JSON.stringify([await projectIdentity(mcp), profile, scope])}`;
  const editing: AtlasEditingPort = {
    async allocateId({ aspect, elementType }) {
      requireEditing();
      return (await atlasTool<{ id: string }>(mcp, "atlas_allocate_id", { aspect, element_type: elementType })).id;
    },
    writeElement: (r) => {
      // Only the fields atlas_write_element takes; an element detail also carries read-side ones (`frontmatter`, `provenance`, ...).
      const { intent, id, aspect, title, content, parent, tags, status, attributes } = r as Json;
      return run("atlas_write_element", {
        intent, id, aspect, title, content, parent, tags, status, attributes,
        expected_revision: r.expectedRevision,
        element_type: r.elementType,
      });
    },
    deleteElement: ({ id, expectedRevision }) =>
      run("atlas_delete_element", { element_id: id, expected_revision: expectedRevision }),
    addRelationship: (r) =>
      run("atlas_add_relationship", {
        expected_revision: r.expectedRevision,
        source_id: r.source,
        rel_type: r.relationshipType,
        target_id: r.target,
        role: r.role,
      }),
    removeRelationship: ({ recordId, expectedRevision }) => {
      // The tool needs the owning element; a record id is `<source>:...`-free, so resolve it from the snapshot.
      return loadSnapshot().then((s) => {
        const rec = ((s.snapshot.relationships as Json[]) ?? []).find((x) => x.id === recordId);
        if (!rec) throw new Error(`unknown relationship record ${recordId}`);
        return run("atlas_remove_relationship", {
          expected_revision: expectedRevision,
          source_id: rec.source,
          record_id: recordId,
        });
      });
    },
    async loadPins({ profile, scope }) {
      const stored = sessionStorage.getItem(await pinKey(profile, scope));
      return { profile, scope, positions: stored ? JSON.parse(stored) : {} };
    },
    async savePins({ profile, scope, positions }) {
      requireEditing();
      const key = await pinKey(profile, scope);
      requireEditing();
      sessionStorage.setItem(key, JSON.stringify(positions));
    },
  };
  return {
    loadSnapshot,
    discuss: {
      render: (elementId, presentation) => createElement(ElementDiscussChat, { key: elementId ?? "@model", elementId, mcp, presentation }),
      ask: ({ elementId, message, context }, signal) => elementDiscussStore(mcp, elementId).send(message, context, signal),
      stop: (elementId) => elementDiscussStore(mcp, elementId).stop(),
      // @implements REQ-099 — the Inspector subscribes before it reveals the host's
      // selection; opening that thread in the same tick keeps chat_open to one call.
      subscribe(elementId, listener) {
        const selected = getSelectedId();
        if (selected !== elementId) void elementDiscussStore(mcp, selected).load().catch(() => {});
        const store = elementDiscussStore(mcp, elementId);
        const update = () => { const state = store.snapshot(); listener({ turns: state.turns.length, busy: state.busy, ready: state.ready,
          completed: state.turns.filter(turn => turn.status !== "running").at(-1)?.turn_id ?? null }); };
        const unsubscribe = store.subscribe(update); update(); return unsubscribe;
      },
    },
    loadElement: (id, signal) => loadElementWithHistory(mcp, id, signal),
    loadPrepared,
    subscribe(listener) {
      if (typeof EventSource === "undefined") return () => {};
      const key = projectKeyHeaders()["X-Project-Key"];
      const eventsPath = key ? `/api/model/events?project=${encodeURIComponent(key)}` : "/api/model/events";
      const es = new EventSource(route(eventsPath));
      let last = "";
      let lastFetchAt = 0;
      let inFlight = false;
      let pendingRev: string | null = null;
      let timer: ReturnType<typeof setTimeout> | undefined;
      const COOLDOWN_MS = 1000;
      const runFetch = () => {
        timer = undefined;
        if (inFlight || pendingRev === null) return;
        const rev = pendingRev;
        pendingRev = null;
        if (rev && rev === last) return;
        inFlight = true;
        lastFetchAt = Date.now();
        void loadSnapshot()
          .then((snap) => {
            last = snap.snapshot.revision;
            listener(snap);
          })
          .catch(() => {})
          .finally(() => {
            inFlight = false;
            if (pendingRev !== null) schedule();
          });
      };
      const schedule = () => {
        if (inFlight || timer !== undefined) return;
        const elapsed = Date.now() - lastFetchAt;
        if (elapsed >= COOLDOWN_MS) {
          runFetch();
        } else {
          timer = setTimeout(runFetch, COOLDOWN_MS - elapsed);
        }
      };
      // One patch or reload event per revision: coalesce rapid bursts while firing the first event after idle immediately.
      const onEvent = (e: Event) => {
        const event = JSON.parse((e as MessageEvent).data) as { revision?: string; ops?: { id?: string }[]; reason?: string };
        const rev = String(event.revision ?? "");
        // History holds only `element/changed` events: a patch names the elements it
        // changes, and a reload for another kind of element or relationship event adds none.
        if (event.ops) forgetHistory(mcp, event.ops.map((op) => String(op.id ?? "")));
        else if (event.reason === "element/changed" || !/^(element|relationship)\//.test(event.reason ?? "")) forgetHistory(mcp);
        if (rev && rev === last) return;
        pendingRev = rev;
        schedule();
      };
      es.addEventListener("patch", onEvent);
      es.addEventListener("reload", onEvent);
      return () => {
        if (timer !== undefined) clearTimeout(timer);
        es.close();
      };
    },
    // Read pins in navigation mode too; every mutation enforces the Edit gate.
    // Omit editing entirely in unauthorized read-only view so Atlas hides Edit/Create/Delete UI.
    ...(isUnauthorizedView() ? {} : { editing }),
    loadCoverage: (aspect) => loadCoverage(mcp, aspect),
    loadDuplicationReport: () => loadDuplicationReport(mcp),
    get overlays() {
      return getRegisteredDiagramOverlays();
    },
    ...(isUnauthorizedView()
      ? {}
      : {
          speech: {
            settings: { provider: "host-whisper" },
            /** @implements REQ-182 — the microphone asks the server before any recording request. */
            async status(signal?: AbortSignal) {
              if (areCapabilitiesLoaded() && !hasCapabilityFeature("voice-input")) {
                return {
                  engine: "host-off",
                  ready: false,
                  model: null,
                  maxSeconds: 0,
                  paidRequired: true,
                };
              }
              try {
                const headers = projectKeyHeaders();
                const init: RequestInit = Object.keys(headers).length ? { signal, headers } : { signal };
                const res = await fetch(route("/api/atlas/speech/status"), init);
                if (!res.ok) return { engine: "host-whisper", ready: false, model: null, maxSeconds: 60 };
                const body = (await res.json()) as {
                  engine?: string;
                  ready?: boolean;
                  model?: string | null;
                  maxSeconds?: number;
                  paid_required?: boolean;
                };
                return {
                  engine: body.engine ?? "host-whisper",
                  ready: body.ready === true,
                  model: body.model ?? null,
                  maxSeconds: body.maxSeconds ?? 60,
                  ...(body.paid_required ? { paidRequired: true } : {}),
                };
              } catch (error) {
                if (signal?.aborted) throw error;
                return { engine: "host-whisper", ready: false, model: null, maxSeconds: 60 };
              }
            },
            async transcribe(audio: Blob, language: string, signal: AbortSignal) {
              if (areCapabilitiesLoaded() && !hasCapabilityFeature("voice-input")) {
                throw new Error("Voice input is available in paid editions only");
              }
              const started = Date.now();
              const headers = projectKeyHeaders();
              const res = await fetch(route(`/api/atlas/speech?language=${encodeURIComponent(language)}`), {
                method: "POST",
                body: audio,
                signal,
                ...(Object.keys(headers).length ? { headers } : {}),
              });
              const body = (await res.json()) as { text?: string; reason?: string };
              if (!res.ok) throw new Error(body.reason ?? `speech: HTTP ${res.status}`);
              return { transcript: body.text ?? "", language, engine: "host-whisper", processingMs: Date.now() - started };
            },
          },
        }),
    reportMetrics() {},
  };
}
