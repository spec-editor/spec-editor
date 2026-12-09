"use client";

/** Run × Profiler. @implements CON-150 @implements COM-1453 @implements COM-1454 @implements REQ-406 — empty hint «Pick a profile», failure shows Retry that reloads the list and the open profile */
import { useEffect, useMemo, useState } from "react";
import type { ViewComponentProps } from "@/shell/types";
import { uiText } from "@/config/uiPresentation";
import { useMcp } from "@/mcp/McpContext";
import { ErrorBanner } from "@/components/ui";

type Frame = { name?: string; file?: string; line?: number; lineNumber?: number; element?: string | null };
type Profile = { id: string; process: string; revision?: string; created_at?: string; sweep_rule?: string; incident?: { id: string; kind?: string; ts?: string; cpu_percent?: number } | null; profile?: { shared?: { frames?: Frame[] }; profiles?: Array<{ samples?: number[][]; weights?: number[] }> } };
type Row = { key: string; name: string; file: string; line: number; self: number; total: number; element: string | null };

function rowsOf(p: Profile | null): Row[] {
  const sampled = p?.profile?.profiles?.[0];
  const frames = p?.profile?.shared?.frames ?? [];
  if (!sampled) return [];
  const rows = new Map<string, Row>();
  sampled.samples?.forEach((stack, i) => {
    const weight = Number(sampled.weights?.[i] ?? 1);
    stack.forEach((idx, depth) => {
      const f = frames[idx] ?? {};
      const name = f.name ?? "unknown";
      const file = f.file ?? "";
      const line = Number(f.line ?? f.lineNumber ?? 0);
      const key = `${name}|${file}|${line}`;
      const row = rows.get(key) ?? { key, name, file, line, self: 0, total: 0, element: f.element ?? null };
      row.total += weight;
      if (depth === stack.length - 1) row.self += weight;
      rows.set(key, row);
    });
  });
  return [...rows.values()].sort((a, b) => b.total - a.total);
}

type Node = Row & { path: string; depth: number; start: number; children: Map<string, Node> };

/** Stack-path tree: one node per distinct call path, positioned by cumulative inclusive time. */
function treeOf(p: Profile | null): Node[] {
  const sampled = p?.profile?.profiles?.[0];
  const frames = p?.profile?.shared?.frames ?? [];
  const root = new Map<string, Node>();
  sampled?.samples?.forEach((stack, i) => {
    const weight = Number(sampled.weights?.[i] ?? 1);
    let level = root; let parent = "";
    stack.forEach((idx, depth) => {
      const f = frames[idx] ?? {};
      const name = f.name ?? "unknown"; const file = f.file ?? ""; const line = Number(f.line ?? f.lineNumber ?? 0);
      const path = `${parent}/${name}|${file}|${line}`;
      const n = level.get(path) ?? { key: `${name}|${file}|${line}`, name, file, line, self: 0, total: 0, element: f.element ?? null, path, depth, start: 0, children: new Map() };
      n.total += weight;
      if (depth === stack.length - 1) n.self += weight;
      level.set(path, n); level = n.children; parent = path;
    });
  });
  const flat: Node[] = [];
  const place = (level: Map<string, Node>, start: number) => {
    let at = start;
    for (const n of level.values()) { n.start = at; flat.push(n); place(n.children, at); at += n.total; }
  };
  place(root, 0);
  return flat;
}

export function ProfileFlameGraphView({ setViewMode, onSelect }: ViewComponentProps) {
  const mcp = useMcp();
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [active, setActive] = useState<Profile | null>(null);
  const [other, setOther] = useState<Profile | null>(null);
  const [profileId, setProfileId] = useState("");
  const [compareId, setCompareId] = useState("");
  const [query, setQuery] = useState("");
  const [zoom, setZoom] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reloads, setReloads] = useState(0);
  useEffect(() => { mcp.callToolJson<Profile[]>("profile_list", {}).then(setProfiles).catch(e => setError(String(e))); }, [mcp, reloads]);
  const load = async (id: string, secondary = false) => {
    secondary ? setCompareId(id) : setProfileId(id);
    if (!id) { secondary ? setOther(null) : setActive(null); return; }
    try { setError(""); const p = await mcp.callToolJson<Profile>("profile_get", { profile_id: id }); secondary ? setOther(p) : setActive(p); }
    catch (e) { setError(String(e)); }
  };
  const capture = async () => {
    setBusy(true); setError("");
    try { await mcp.callToolJson("profile_capture", { target: "control", mode: "cpu", duration: 10 }); const p = await mcp.callToolJson<Profile[]>("profile_list", {}); setProfiles(p); if (p[0]) await load(p[0].id); }
    catch (e) { setError(String(e)); } finally { setBusy(false); }
  };
  // @implements REQ-406 — retain failed selections so Retry reloads the requested profiles too.
  const retry = () => { setError(""); setReloads(n => n + 1); if (profileId) void load(profileId); if (compareId) void load(compareId, true); };
  const [picked, setPicked] = useState<Node | null>(null);
  const [events, setEvents] = useState<Array<{ ts?: string; type?: string; message?: string }>>([]);
  const [eventsError, setEventsError] = useState("");
  const nodes = useMemo(() => treeOf(active), [active]);
  const diff = useMemo(() => new Map(treeOf(other).map(n => [n.path, n.total])), [other]);
  const zoomNode = zoom ? nodes.find(n => n.path === zoom) ?? null : null;
  const lo = zoomNode?.start ?? 0;
  const span = Math.max(1e-9, zoomNode?.total ?? nodes.filter(n => n.depth === 0).reduce((a, n) => a + n.total, 0));
  const shown = nodes.filter(n => !zoomNode || (n.path.startsWith(zoomNode.path) || zoomNode.path.startsWith(n.path)));
  const q = query.toLowerCase();
  const hit = (n: Node) => !!q && `${n.name} ${n.file} ${n.element ?? ""}`.toLowerCase().includes(q);
  const pick = (n: Node) => {
    setPicked(n); setEvents([]); setEventsError("");
    if (n.element) mcp.callToolJson<{ events?: typeof events; error?: string }>("element_events", { element_id: n.element }).then(r => {
      if (r.error) throw new Error(r.error);
      setEvents(r.events ?? []);
    }).catch(e => setEventsError(String(e)));
  };
  const openElement = (id: string | null) => { if (id) { onSelect(id); setViewMode("editor"); } };
  return <section data-spec-id="WID-147" className="profile-flame-graph" aria-label="Runtime flame graph">
    {profiles.length === 0 && !error && <p data-testid="profiler-empty">{uiText("emptyProfiler")}</p>}
    {profiles.length > 0 && !active && !error && <p data-spec-id="CON-195" data-testid="profiler-pick-hint">{uiText("pickProfile")}</p>}
    <header>{active?.sweep_rule && <p>Sweep rule: {active.sweep_rule}</p>}<button onClick={capture} disabled={busy}>{busy ? "Capturing 10s profile…" : "Capture control profile (10s)"}</button>
      <select aria-label="Profile" value={profileId} onChange={e => load(e.target.value)}><option value="">Choose profile</option>{profiles.map(p => <option key={p.id} value={p.id}>{p.created_at ?? p.id} · {p.process} · {p.revision?.slice(0, 8) ?? "unreleased"}{p.incident ? ` · incident ${p.incident.id}` : ""}</option>)}</select>
      <select aria-label="Compare profile" value={compareId} onChange={e => load(e.target.value, true)}><option value="">No comparison</option>{profiles.filter(p => p.id !== active?.id).map(p => <option key={p.id} value={p.id}>{p.created_at ?? p.id} · {p.revision?.slice(0, 8) ?? "unreleased"}</option>)}</select>
      <input aria-label="Search frames" placeholder="Search frame / file / element" value={query} onChange={e => setQuery(e.target.value)} />{zoom && <button onClick={() => setZoom(null)}>Reset zoom</button>}</header>
    {active?.incident && <p data-testid="profile-incident">Incident {active.incident.id} ({active.incident.kind ?? "incident"}{active.incident.cpu_percent != null ? `, CPU ${active.incident.cpu_percent} %` : ""}) — profile recorded automatically by the Ops tick</p>}
    {error && <div data-testid="profiler-error"><ErrorBanner message={error} hint={uiText("profilerFailedHint")} onRetry={retry} /></div>}
    {active && !nodes.length && !error && <p data-spec-id="CON-195">{uiText("emptyProfileSamples")}</p>}
    <div role="list" className="profile-frames" style={{ position: "relative", height: `${(Math.max(0, ...shown.map(n => n.depth)) + 1) * 22}px` }}>{shown.map(n => {
      const left = (n.start - lo) / span * 100; const width = n.total / span * 100;
      const delta = other ? n.total - (diff.get(n.path) ?? 0) : null;
      return <button role="listitem" key={n.path} data-element={n.element ?? undefined} title={`${n.name} · ${n.file}:${n.line} · inclusive ${n.total.toFixed(1)} · self ${n.self.toFixed(1)}${delta != null ? ` · Δ ${delta >= 0 ? "+" : ""}${delta.toFixed(1)}` : ""}`}
        onClick={() => pick(n)} onDoubleClick={() => setZoom(n.path)}
        style={{ position: "absolute", top: n.depth * 22, height: 20, left: `${Math.max(0, left)}%`, width: `${Math.max(0.3, width)}%`, overflow: "hidden", whiteSpace: "nowrap", fontSize: 11, outline: hit(n) ? "2px solid var(--flame-hit)" : picked?.path === n.path ? "2px solid var(--flame-picked)" : undefined, background: delta == null ? undefined : delta > 0 ? "var(--flame-slower)" : delta < 0 ? "var(--flame-faster)" : undefined }}>{n.name}</button>;
    })}</div>
    {picked && <aside data-testid="profile-frame-details"><h3>{picked.name}</h3>
      <p>{picked.file}:{picked.line} · inclusive {picked.total.toFixed(1)} · self {picked.self.toFixed(1)}</p>
      <button onClick={() => setZoom(picked.path)}>Zoom to frame</button>
      {picked.element ? <><button onClick={() => openElement(picked.element)}>Open {picked.element}</button>
        {eventsError ? <ErrorBanner message={eventsError} hint={uiText("profileEventsFailedHint")} onRetry={() => pick(picked)} /> : events.length ?
          <ul aria-label="Operation events">{events.slice(0, 20).map((e, i) => <li key={i}>{e.ts} {e.type} {e.message}</li>)}</ul> :
          <p data-spec-id="CON-195">{uiText("emptyProfileEvents")}</p>}</> : <p>{uiText("unlinkedProfileFrame")}</p>}</aside>}
    {active && <p>Profile {active.id} · release {active.revision ?? "unknown"} {other && `compared with ${other.id} · release ${other.revision ?? "unknown"}`}</p>}
  </section>;
}
