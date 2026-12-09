/**
 * @implements CON-083
 * @implements WID-047
 * @implements CON-084 — a question without a short title falls back to the
 * first line of its text, routing tags and plan id removed.
 *
 * Splits an Owner Inbox item's text into what its row shows: a human title
 * with no routing tags, the routing tags as one chip, and the element the
 * item is about. For a delivery question it also reads the plan id and the
 * ids of the failed acceptance criteria that the panel shows.
 */

/** A bracket tag: `[team:delivery]`, `[gate:x]`, or a bare element id `[CON-071]`. */
const TAG_RE = /\[([^\]\n]+)\]/g;
const ELEMENT_ID_RE = /^[A-Z]{2,}-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$/;
const ROUTING_RE = /^(?:team|gate|owner|audience|route)\b[:=]?/i;

export interface InboxRowParts {
  title: string;
  /** Routing tags with their brackets removed, e.g. `team:delivery`. */
  routing: string[];
  elementId?: string;
  planId?: string;
  failedCriteria: string[];
}

const noPlanId = (s: string) =>
  s.replace(/\bPLAN-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/g, "").replace(/\s+/g, " ").trim();

export function inboxRowParts(title: string, text = ""): InboxRowParts {
  const routing: string[] = [];
  let elementId: string | undefined;
  const clean = (s: string) =>
    s
      .replace(TAG_RE, (_m, inner: string) => {
        const tag = inner.trim();
        if (ELEMENT_ID_RE.test(tag)) {
          elementId ??= tag;
          return "";
        }
        if (ROUTING_RE.test(tag)) {
          routing.push(tag);
          return "";
        }
        return _m;
      })
      .replace(/\s+/g, " ")
      .trim();
  const cleanTitle = clean(title);
  // The first line is taken before `clean` collapses whitespace, which would join all lines.
  const cleanText = clean(text.split("\n").find((l) => clean(l)) ?? "");
  const body = text || title;
  const planId = /\bPLAN-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/.exec(body)?.[0];
  const failedCriteria = [...new Set(body.match(/\bAC-\d+\b/g) ?? [])];
  return {
    title: noPlanId(cleanTitle || cleanText || title),
    routing: [...new Set(routing)],
    elementId,
    planId,
    failedCriteria,
  };
}

/**
 * @implements COM-2575 — `resolve_row_element_column`: the element ids the
 * question context names, each one shown; a dash only when it names none.
 * Without context ids the id read from the text's tags is used.
 */
export function resolveRowElementColumn(contextIds: string[] | undefined, textId?: string): string[] {
  const ids = [...new Set((contextIds ?? []).filter(Boolean))];
  if (ids.length === 0 && textId) return [textId];
  return ids;
}
