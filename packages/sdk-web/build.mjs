#!/usr/bin/env node
// Builds packages/sdk-web:
//   dist/spec-editor-sdk.js   IIFE, window.SpecEditorSDK  (minified)
//   dist/index.js             ESM                          (minified)
//   dist/index.d.ts + friends via tsc (type declarations + type-check gate)
//
// Prints the gzip size of the IIFE bundle and fails the build if it grows
// past the 16 KB gzip budget (full v2.2.0 feedback + boost + offline queue widget).

import { execFileSync } from "node:child_process";
import { gzipSync } from "node:zlib";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import path from "node:path";
import esbuild from "esbuild";

const here = path.dirname(fileURLToPath(import.meta.url));
const pkgRequire = createRequire(path.join(here, "package.json"));
const entry = path.join(here, "src/index.ts");
const outIife = path.join(here, "dist/spec-editor-sdk.js");
const outEsm = path.join(here, "dist/index.js");

const GZIP_BUDGET_BYTES = 16 * 1024;

console.log("[sdk-web] type-checking + emitting declarations (tsc)...");
execFileSync(
  process.execPath,
  [pkgRequire.resolve("typescript/bin/tsc"), "-p", here, "--emitDeclarationOnly"],
  { stdio: "inherit" },
);

console.log("[sdk-web] bundling IIFE (window.SpecEditorSDK)...");
await esbuild.build({
  entryPoints: [entry],
  bundle: true,
  format: "iife",
  globalName: "SpecEditorSDK",
  target: "es2020",
  minify: true,
  outfile: outIife,
  legalComments: "none",
});

console.log("[sdk-web] bundling ESM (dist/index.js)...");
await esbuild.build({
  entryPoints: [entry],
  bundle: true,
  format: "esm",
  target: "es2020",
  minify: true,
  outfile: outEsm,
  legalComments: "none",
});

const iifeBytes = readFileSync(outIife);
const gzipped = gzipSync(iifeBytes);

console.log(
  `[sdk-web] dist/spec-editor-sdk.js: ${iifeBytes.length} bytes raw, ${gzipped.length} bytes gzip (budget ${GZIP_BUDGET_BYTES} bytes)`,
);

if (gzipped.length > GZIP_BUDGET_BYTES) {
  console.error(`[sdk-web] FAIL: gzip size ${gzipped.length}B exceeds the ${GZIP_BUDGET_BYTES}B budget`);
  process.exit(1);
}

console.log("[sdk-web] build OK");
