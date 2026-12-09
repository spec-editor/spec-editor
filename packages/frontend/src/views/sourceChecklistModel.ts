/**
 * Per-source checklist model (CON-157, CON-158): which elements the analysis of a
 * source produced, marked ready, to correct or new, with their delivery stage and
 * acceptance result. The Report checklist, the sources list and the source card
 * counts line all read `sourceCounts` of one `buildSourceChecklist` result, so
 * the numbers are equal everywhere.
 *
 * @implements CON-157, CON-158
 */
import type { ElementSummary } from "@/graph/types";

export type ChecklistState = "ready" | "to correct" | "new";

export interface ChecklistElement {
  /** Element id; a change without an id is keyed `new:<index>` until the analysis created it. */
  key: string;
  id: string | null;
  title: string;
  state: ChecklistState;
  confirmed: boolean;
  stage: string;
  acceptance: string;
}

export interface ChecklistRow {
  point: string;
  text: string;
  elements: ChecklistElement[];
}

export interface SourceCounts {
  ready: number;
  toCorrect: number;
  new: number;
  confirmed: number;
}

export interface SourceChecklist {
  sourceId: string;
  /** False when the source has no analysis document (older analyses). */
  analysed: boolean;
  rows: ChecklistRow[];
  /** Elements of the analysis that sit under no point row: no numbered points or dangling coverage. */
  loose: ChecklistElement[];
  counts: SourceCounts;
}

type Attrs = Record<string, unknown>;
export type AttributesById = Record<string, Attrs | undefined>;

interface Change { id?: string | null; title?: string }
interface Coverage { point?: string; change?: string | null }

const asArray = <T>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const asRecord = (v: unknown): Attrs => (v && typeof v === "object" && !Array.isArray(v) ? (v as Attrs) : {});

/** The ids an analysis of the source refers to: what the card needs to load before it can count. */
export function analysisElementIds(sourceAttrs: Attrs | undefined): string[] {
  const analysis = asRecord(sourceAttrs?.analysis);
  const doc = asRecord(analysis.document);
  const ids = [
    ...asArray<Change>(doc.requirement_changes).map((c) => c.id),
    ...asArray<string>(doc.violates),
    ...asArray<Coverage>(doc.point_coverage).map((c) => c.change),
    ...asArray<string>(analysis.requirements),
  ];
  return [...new Set(ids.filter((x): x is string => typeof x === "string" && x !== "" && !/^\d+$/.test(x)))];
}

export function buildSourceChecklist(
  sourceId: string,
  elements: Pick<ElementSummary, "id" | "title" | "status">[],
  attributes: AttributesById,
): SourceChecklist {
  const analysis = asRecord(attributes[sourceId]?.analysis);
  const doc = asRecord(analysis.document);
  const changes = asArray<Change>(doc.requirement_changes);
  const analysed = Object.keys(doc).length > 0;
  const byId = new Map(elements.map((e) => [e.id, e]));
  const violates = new Set(asArray<string>(doc.violates));
  const changed = new Set(changes.map((c) => c.id).filter((x): x is string => !!x));

  // A change without an id is created by the analysis; once applied its id is listed in `requirements`.
  const known = new Set([...changed, ...violates]);
  const created = asArray<string>(analysis.requirements).filter((id) => !known.has(id));
  let nextCreated = 0;
  const newIds = changes.map((c) => (c.id ? null : created[nextCreated++] ?? null));

  const make = (key: string, id: string | null, title: string, state: ChecklistState): ChecklistElement => {
    const el = id ? byId.get(id) : undefined;
    const attrs = id ? attributes[id] : undefined;
    const confirmed = el?.status === "confirmed";
    const total = Array.isArray(attrs?.acceptance) ? attrs.acceptance.length : 0;
    return {
      key, id, title: el?.title ?? title, state, confirmed,
      stage: id ? String(attrs?.delivery_state ?? el?.status ?? "unknown") : "not created",
      acceptance: !id ? "—" : total === 0 ? "No acceptance criteria" : confirmed || el?.status === "tested" ? `${total}/${total} passed` : `0/${total} passed`,
    };
  };

  const all = new Map<string, ChecklistElement>();
  changes.forEach((c, i) => {
    if (c.id) all.set(c.id, make(c.id, c.id, c.title ?? c.id, "to correct"));
    else {
      const id = newIds[i];
      all.set(id ?? `new:${i}`, make(id ?? `new:${i}`, id, c.title ?? `New element ${i + 1}`, "new"));
    }
  });
  for (const id of violates) if (!all.has(id)) all.set(id, make(id, id, id, "to correct"));

  // A coverage entry names a change by its id or by its position in requirement_changes.
  const resolve = (ref: unknown): ChecklistElement | undefined => {
    if (typeof ref !== "string" || ref === "") return undefined;
    if (all.has(ref)) return all.get(ref);
    if (/^\d+$/.test(ref) && changes[Number(ref)]) {
      const id = changes[Number(ref)].id ?? newIds[Number(ref)];
      return all.get(id ?? `new:${ref}`);
    }
    if (!byId.has(ref)) return undefined;
    // Covers the point unchanged: ready when tested or confirmed, otherwise it still needs work.
    const st = byId.get(ref)?.status;
    const el = make(ref, ref, ref, st === "confirmed" || st === "tested" ? "ready" : "to correct");
    all.set(ref, el);
    return el;
  };

  const points = asRecord(analysis.source_points);
  const placed = new Set<string>();
  const rows: ChecklistRow[] = Object.entries(points).map(([point, text]) => {
    const els: ChecklistElement[] = [];
    for (const cov of asArray<Coverage>(doc.point_coverage)) {
      if (cov.point !== point) continue;
      const el = resolve(cov.change);
      if (el && !els.includes(el)) els.push(el);
    }
    els.forEach((e) => placed.add(e.key));
    return { point, text: String(text), elements: els };
  });
  for (const cov of asArray<Coverage>(doc.point_coverage)) resolve(cov.change);

  const loose = [...all.values()].filter((e) => !placed.has(e.key));
  const list = [...all.values()];
  return {
    sourceId, analysed, rows, loose,
    counts: {
      ready: list.filter((e) => e.state === "ready").length,
      toCorrect: list.filter((e) => e.state === "to correct").length,
      new: list.filter((e) => e.state === "new").length,
      confirmed: list.filter((e) => e.confirmed).length,
    },
  };
}

/** The one counts line shown on the checklist header, the sources list and the source card. */
export function sourceCountsLine(c: SourceCounts): string {
  return `${c.ready} ready · ${c.toCorrect} to correct · ${c.new} new · ${c.confirmed} confirmed`;
}
