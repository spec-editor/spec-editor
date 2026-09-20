// Unit tests for src/blobDocuments.ts — URI parsing/building + cached blob
// resolution, no VS Code.
//
// blobDocuments.ts only has a *type-only* `vscode` import (erased at
// compile time), so — exactly like opsTree.ts — it can be bundled
// standalone with esbuild and exercised with plain `node --test` (no
// Electron/VS Code host needed). The `test-unit` npm script bundles
// src/blobDocuments.ts to dist/blobDocuments.test.js before running this
// file.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {
  BLOB_SCHEME,
  buildBlobUriString,
  parseBlobUri,
  resolveBlobContent,
  BlobDocumentProvider,
} = require("../../dist/blobDocuments.test.js");

/** Mimics enough of `vscode.Uri` for `parseBlobUri`/`BlobDocumentProvider`
 * — `vscode.Uri.parse(uriString)` splits into `.path`/`.query` the same
 * way; this stands in for it in a `vscode`-free test. */
function mockUri(uriString) {
  const [withoutScheme, query = ""] = uriString.slice(`${BLOB_SCHEME}:`.length).split("?");
  return {
    path: withoutScheme,
    query,
    toString() {
      return uriString;
    },
  };
}

// ── buildBlobUriString / parseBlobUri round-trip ────────────────────────

test("buildBlobUriString + parseBlobUri round-trip a normal hash", () => {
  const uriString = buildBlobUriString("MOD-1", "abc123", "before");
  assert.equal(uriString, `${BLOB_SCHEME}:/MOD-1/abc123.md?label=before`);
  const parsed = parseBlobUri(mockUri(uriString));
  assert.deepEqual(parsed, { elementId: "MOD-1", hash: "abc123", label: "before" });
});

test("buildBlobUriString encodes an element id with special characters", () => {
  const uriString = buildBlobUriString("IMP-1/x", "hash", "after");
  const parsed = parseBlobUri(mockUri(uriString));
  assert.equal(parsed.elementId, "IMP-1/x");
  assert.equal(parsed.hash, "hash");
  assert.equal(parsed.label, "after");
});

test("a null hash builds the 'empty' sentinel segment", () => {
  const uriString = buildBlobUriString("IMP-1", null, "before");
  assert.equal(uriString, `${BLOB_SCHEME}:/IMP-1/empty.md?label=before`);
  const parsed = parseBlobUri(mockUri(uriString));
  assert.equal(parsed.hash, "empty");
});

test("parseBlobUri returns null for a path with the wrong number of segments", () => {
  assert.equal(parseBlobUri({ path: "/only-one-segment", query: "" }), null);
  assert.equal(parseBlobUri({ path: "/a/b/c", query: "" }), null);
  assert.equal(parseBlobUri({ path: "/", query: "" }), null);
});

test("parseBlobUri strips a trailing .md and tolerates a missing label", () => {
  const parsed = parseBlobUri({ path: "/MOD-1/deadbeef.md", query: "" });
  assert.deepEqual(parsed, { elementId: "MOD-1", hash: "deadbeef", label: null });
});

// ── resolveBlobContent ───────────────────────────────────────────────────

test("resolveBlobContent returns '' for the empty-hash sentinel without calling MCP", async () => {
  let called = false;
  const callMcp = async () => {
    called = true;
    return "{}";
  };
  const text = await resolveBlobContent(
    { elementId: "IMP-1", hash: "empty", label: "before" },
    callMcp,
    new Map(),
  );
  assert.equal(text, "");
  assert.equal(called, false);
});

test("resolveBlobContent fetches via element_at and caches by <elementId>@<hash>", async () => {
  let calls = 0;
  const callMcp = async (toolName, args) => {
    calls += 1;
    assert.equal(toolName, "element_at");
    assert.deepEqual(args, { element_id: "MOD-1", hash: "abc123" });
    return JSON.stringify({ element: { id: "MOD-1" }, text: "# MOD-1\ncontent" });
  };
  const cache = new Map();
  const parsed = { elementId: "MOD-1", hash: "abc123", label: "before" };

  const first = await resolveBlobContent(parsed, callMcp, cache);
  assert.equal(first, "# MOD-1\ncontent");
  assert.equal(calls, 1);

  const second = await resolveBlobContent(parsed, callMcp, cache);
  assert.equal(second, "# MOD-1\ncontent");
  assert.equal(calls, 1, "second resolve for the same hash must hit the cache, not MCP again");
});

test("resolveBlobContent surfaces an element_at {error} without throwing", async () => {
  const callMcp = async () => JSON.stringify({ error: "No stored version found for hash 'x'" });
  const text = await resolveBlobContent(
    { elementId: "MOD-1", hash: "x", label: "before" },
    callMcp,
    new Map(),
  );
  assert.match(text, /No stored version found/);
});

test("resolveBlobContent surfaces a callMcp rejection without throwing", async () => {
  const callMcp = async () => {
    throw new Error("MCP unavailable");
  };
  const text = await resolveBlobContent(
    { elementId: "MOD-1", hash: "x", label: "before" },
    callMcp,
    new Map(),
  );
  assert.match(text, /MCP unavailable/);
});

// ── BlobDocumentProvider ──────────────────────────────────────────────────

test("BlobDocumentProvider.provideTextDocumentContent resolves a well-formed URI", async () => {
  const callMcp = async () => JSON.stringify({ text: "resolved text" });
  const provider = new BlobDocumentProvider(callMcp);
  const content = await provider.provideTextDocumentContent(
    mockUri(buildBlobUriString("MOD-1", "abc123", "after")),
  );
  assert.equal(content, "resolved text");
});

test("BlobDocumentProvider.provideTextDocumentContent reports an invalid URI without throwing", async () => {
  const provider = new BlobDocumentProvider(async () => "{}");
  const content = await provider.provideTextDocumentContent({
    path: "/not/a/valid/blob/uri",
    query: "",
    toString: () => "spec-editor-blob:/not/a/valid/blob/uri",
  });
  assert.match(content, /Invalid spec-editor-blob URI/);
});
