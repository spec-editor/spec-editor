/**
 * @implements REQ-218 -- the export marker carries the same revision as Next's build.
 * @implements COM-823 -- Next writes BUILD_ID into .next; revision.txt goes into the directory
 * holding the exported pages (SPEC_NEXT_DIST_DIR, else out).
 */
import { readFileSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";

if (process.env.STATIC_EXPORT || process.env.npm_lifecycle_event === "postexport") {
  const revision = readFileSync(resolve(".next", "BUILD_ID"), "utf8").trim();
  if (!revision) throw new Error("Frontend build has no revision");
  writeFileSync(resolve(process.env.SPEC_NEXT_DIST_DIR || "out", "revision.txt"), revision, "utf8");
}
