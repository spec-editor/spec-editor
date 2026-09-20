/**
 * `spec-editor-blob:` scheme — a read-only `TextDocumentContentProvider`
 * that resolves one stored version of an element (via the `element_at` MCP
 * tool) to plain text, for `vscode.diff` (task 6.2c, "diff as the basis").
 *
 * URI shape: `spec-editor-blob:/<element_id>/<hash>.md?label=<before|after>`
 * — `label` is cosmetic only (the diff editor's tab title comes from
 * `vscode.diff`'s own title argument, not from this provider); resolution
 * only needs `element_id` + `hash`. `hash === "empty"` (see
 * `buildBlobUriString`'s `hash: null` case — created: no "before" version;
 * deleted: no "after" version) resolves to an empty document without
 * calling `element_at` at all.
 *
 * No *value* import of `vscode` here (only `import type`, erased at
 * compile time) — mirrors `opsTree.ts`'s trick so this module bundles
 * standalone with esbuild and runs under plain `node --test`, no Extension
 * Host needed. See `src/test/blobDocuments.node.test.js` and the
 * `test-unit` npm script.
 */
import type * as vscode from "vscode";

export const BLOB_SCHEME = "spec-editor-blob";

const EMPTY_HASH_TOKEN = "empty";

export type CallMcpFn = (toolName: string, args: Record<string, any>) => Promise<string>;

export interface ParsedBlobUri {
  elementId: string;
  hash: string;
  label: string | null;
}

/** Minimal shape this module needs from a URI — a real `vscode.Uri` (which
 * satisfies it) in production, or a plain object in tests. */
export interface UriLike {
  path: string;
  query: string;
  toString(): string;
}

/**
 * Build a `spec-editor-blob:` URI string for one element version.
 * `hash === null` means "no version on this side" — pass the result to
 * `vscode.Uri.parse(...)` at the call site (kept a plain string here, not
 * a `vscode.Uri`, so this module never needs `vscode` at runtime).
 */
export function buildBlobUriString(elementId: string, hash: string | null, label: string): string {
  const hashSegment = hash ?? EMPTY_HASH_TOKEN;
  return (
    `${BLOB_SCHEME}:/${encodeURIComponent(elementId)}/${encodeURIComponent(hashSegment)}.md` +
    `?label=${encodeURIComponent(label)}`
  );
}

/**
 * Parse a `spec-editor-blob:/<element_id>/<hash>.md?label=<label>` URI.
 * `null` if the path isn't exactly `<element_id>/<hash>.md`.
 */
export function parseBlobUri(uri: UriLike): ParsedBlobUri | null {
  const segments = uri.path.replace(/^\/+/, "").split("/");
  if (segments.length !== 2) return null;
  const [elementIdEncoded, hashFileEncoded] = segments;
  if (!elementIdEncoded || !hashFileEncoded) return null;

  const elementId = decodeURIComponent(elementIdEncoded);
  const hashFile = decodeURIComponent(hashFileEncoded);
  const hash = hashFile.endsWith(".md") ? hashFile.slice(0, -3) : hashFile;
  if (!elementId || !hash) return null;

  let label: string | null = null;
  const query = uri.query.startsWith("?") ? uri.query.slice(1) : uri.query;
  for (const pair of query.split("&")) {
    if (!pair) continue;
    const [key, value] = pair.split("=");
    if (key === "label") label = value !== undefined ? decodeURIComponent(value) : "";
  }
  return { elementId, hash, label };
}

/**
 * Fetch (and cache, by `<element_id>@<hash>`) one blob's text via
 * `element_at`. `cache` is owned by the caller — one `Map` per
 * `BlobDocumentProvider` instance — so repeated "Before"/"After" opens of
 * the same hash never re-call MCP: content at a given hash is immutable
 * (content-addressed blob storage), so a cache entry never needs to
 * expire.
 */
export async function resolveBlobContent(
  parsed: ParsedBlobUri,
  callMcp: CallMcpFn,
  cache: Map<string, string>,
): Promise<string> {
  if (parsed.hash === EMPTY_HASH_TOKEN) return "";

  const cacheKey = `${parsed.elementId}@${parsed.hash}`;
  const cached = cache.get(cacheKey);
  if (cached !== undefined) return cached;

  try {
    const raw = await callMcp("element_at", { element_id: parsed.elementId, hash: parsed.hash });
    const result = JSON.parse(raw);
    if (result?.error) return `Error loading version: ${result.error}`;
    const text = typeof result?.text === "string" ? result.text : "";
    cache.set(cacheKey, text);
    return text;
  } catch (e: any) {
    return `Error loading version: ${e?.message || e}`;
  }
}

/**
 * `TextDocumentContentProvider` for the `spec-editor-blob:` scheme. One
 * instance per activation, registered in `extension.ts`:
 *
 *     const blobProvider = new BlobDocumentProvider(callMcp);
 *     context.subscriptions.push(
 *       vscode.workspace.registerTextDocumentContentProvider(BLOB_SCHEME, blobProvider),
 *     );
 */
export class BlobDocumentProvider implements vscode.TextDocumentContentProvider {
  private cache = new Map<string, string>();

  constructor(private callMcp: CallMcpFn) {}

  async provideTextDocumentContent(uri: vscode.Uri): Promise<string> {
    const parsed = parseBlobUri(uri);
    if (!parsed) return `Invalid spec-editor-blob URI: ${uri.toString()}`;
    return resolveBlobContent(parsed, this.callMcp, this.cache);
  }
}
