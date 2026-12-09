import { uiText } from "@/config/uiPresentation";
/**
 * @implements REQ-054
 *
 * The stand panel's self-embedding guard: the browser-side half of
 * `src/ui/checks.py`'s `stand_url_self_reference`, which pins the same rule for
 * the Python callers. Two independent checks, because an address alone cannot
 * prove what a server returns:
 *
 * - `standUrlSelfReference` compares the HOST-* address with the address of the
 *   running application *before* anything is embedded — same origin **and**
 *   same (or nested) route means the iframe would load the spec-editor itself,
 *   so it is not embedded at all. An address that cannot be read as an http(s)
 *   address is `unknown`, and `unknown` is not embeddable either: the panel
 *   fails closed rather than handing an unparsed string to an iframe.
 * - `specEditorDocumentDepth` looks at the document that actually loaded, and
 *   at the documents inside its own frames, at any nesting depth — a stand that
 *   re-embeds the spec-editor through a frame of its own is the same forbidden
 *   recursion one level down. Cross-origin frames are inaccessible and are
 *   skipped: they cannot be the spec-editor of *this* origin.
 *
 * Both return the data the placeholder needs (the address that was checked and
 * the HOST-* attribute to fix) rather than rendering anything themselves, so
 * they stay testable without a DOM.
 */

/** The HOST-* attribute the placeholder tells the user to fix. */
export const STAND_URL_ATTRIBUTE = "base_url";

export type StandVerdict = "self" | "external" | "unknown";

export interface StandUrlCheck {
  verdict: StandVerdict;
  /** Only a proven-external address may be put into the iframe. */
  embeddable: boolean;
  /** Human-readable explanation for the placeholder. */
  reason: string;
  /** HOST-* attribute to fix. */
  attribute: string;
  /** The address that was checked, resolved against the app address. */
  checkedUrl: string | null;
  /** Frame nesting level a self-reference was found at (0 = the address). */
  depth: number;
}

/** Fingerprints of the spec-editor interface itself, in a loaded document. */
export const SPEC_EDITOR_DOCUMENT_MARKERS = ["spec-editor", "spec editor"] as const;

const EMBEDDABLE_PROTOCOLS = ["http:", "https:"];

interface UrlParts {
  url: string;
  origin: string;
  route: string;
}

function urlParts(raw: string, base?: string): UrlParts | null {
  let parsed: URL;
  try {
    parsed = base ? new URL(raw, base) : new URL(raw);
  } catch {
    return null;
  }
  if (!EMBEDDABLE_PROTOCOLS.includes(parsed.protocol) || !parsed.hostname) return null;
  return { url: parsed.href, origin: parsed.origin, route: normalizeRoute(parsed.pathname) };
}

/** Leading slash, no duplicate and no trailing slashes. */
function normalizeRoute(path: string): string {
  const segments = path.split("/").filter((segment) => segment !== "");
  return segments.length > 0 ? `/${segments.join("/")}` : "/";
}

function hasScheme(raw: string): boolean {
  return /^[a-z][a-z0-9+.-]*:/i.test(raw);
}

/** Parse the env address, resolving a relative one against the app address. */
function resolveEnvUrl(rawEnv: string, rawApp: string): UrlParts | null {
  const direct = urlParts(rawEnv);
  if (direct !== null) return direct;
  // An explicit non-http(s) scheme (`about:`, `javascript:`, …) is never
  // resolved against the app address — it is simply not embeddable.
  if (!rawApp || hasScheme(rawEnv)) return null;
  return urlParts(rawEnv, rawApp);
}

/**
 * The env route is the app's own route, or lives underneath it. The app route
 * is taken as-is: an app served at `/` only collides with `/` itself, so a
 * genuine stand on the same origin under another path stays embeddable — a
 * document that turns out to be the app anyway is still caught by
 * `specEditorDocumentDepth`.
 */
function sameRoute(env: string, app: string): boolean {
  if (env === app) return true;
  if (app === "/") return false;
  return env.startsWith(`${app}/`);
}

/**
 * Decide whether a stand address points back at the spec-editor itself.
 *
 * @implements REQ-054
 */
export function standUrlSelfReference(
  envUrl: string | null | undefined,
  appUrl: string | null | undefined,
): StandUrlCheck {
  const rawEnv = typeof envUrl === "string" ? envUrl.trim() : "";
  const rawApp = typeof appUrl === "string" ? appUrl.trim() : "";

  if (!rawEnv) {
    return check("unknown", uiText("standRefUnset", { attribute: STAND_URL_ATTRIBUTE }), null);
  }

  const resolved = resolveEnvUrl(rawEnv, rawApp);
  if (resolved === null) {
    return check(
      "unknown",
      uiText("standRefNotHttp"),
      rawEnv,
    );
  }

  const app = rawApp ? urlParts(rawApp) : null;
  if (app !== null && app.origin === resolved.origin && sameRoute(resolved.route, app.route)) {
    return check(
      "self",
      uiText("standRefSelf"),
      resolved.url,
    );
  }

  return check("external", uiText("standRefExternal"), resolved.url);
}

function check(
  verdict: StandVerdict,
  reason: string,
  checkedUrl: string | null,
  depth = 0,
): StandUrlCheck {
  return {
    verdict,
    embeddable: verdict === "external",
    reason,
    attribute: STAND_URL_ATTRIBUTE,
    checkedUrl,
    depth,
  };
}

/** The `self` verdict for a document that turned out to be the spec-editor. */
export function standDocumentSelfReference(depth: number, checkedUrl: string | null): StandUrlCheck {
  const reason =
    depth === 0
      ? uiText("standRefDocSelf")
      : uiText("standRefNested", { depth });
  return check("self", reason, checkedUrl, depth);
}

/**
 * The shallowest frame depth at which `doc` (or a document nested in it) is the
 * spec-editor interface, or `null` if none of the reachable documents is.
 *
 * @implements REQ-054
 */
export function specEditorDocumentDepth(
  doc: Document | null | undefined,
  depth = 0,
  seen: Set<Document> = new Set(),
): number | null {
  if (!doc || seen.has(doc)) return null;
  seen.add(doc);

  if (isSpecEditorDocument(doc)) return depth;

  let frames: NodeListOf<HTMLIFrameElement | HTMLFrameElement>;
  try {
    frames = doc.querySelectorAll("iframe, frame");
  } catch {
    return null;
  }
  for (const frame of Array.from(frames)) {
    const nested = frameDocument(frame);
    const hit = specEditorDocumentDepth(nested, depth + 1, seen);
    if (hit !== null) return hit;
  }
  return null;
}

/** A frame's document, or `null` when it is cross-origin or not loaded yet. */
function frameDocument(frame: HTMLIFrameElement | HTMLFrameElement): Document | null {
  try {
    return frame.contentDocument ?? null;
  } catch {
    // Cross-origin: inaccessible, and therefore not this origin's spec-editor.
    return null;
  }
}

function isSpecEditorDocument(doc: Document): boolean {
  try {
    // The app's own markup contract (REQ-006) and its shell global — either one
    // is present in every spec-editor document and in no stand.
    if (doc.querySelector("[data-spec-id]") !== null) return true;
    const view = doc.defaultView as (Window & { __specEditor?: unknown }) | null;
    if (view && view.__specEditor !== undefined) return true;
    const title = (doc.title || "").toLowerCase();
    return SPEC_EDITOR_DOCUMENT_MARKERS.some((marker) => title.includes(marker));
  } catch {
    return false;
  }
}
