/** @implements REQ-218 @implements REQ-219 */
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";
import { copyFileSync, mkdirSync, mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { expect, it } from "vitest";

it.each(["SPEC_NEXT_BUILD_ID", "DEPLOY_SNAPSHOT_REVISION_ID"])("pins the displayed revision and Next routes to the build snapshot from %s", (key) => {
  const env = { ...process.env };
  delete env.SPEC_NEXT_BUILD_ID;
  delete env.DEPLOY_SNAPSHOT_REVISION_ID;
  env[key] = "snapshot-996";
  const script = `const c=require(process.argv[1]); c.generateBuildId().then(id=>process.stdout.write(JSON.stringify({id,revision:c.env.NEXT_PUBLIC_BUILD_REVISION})))`;
  const actual = JSON.parse(execFileSync(process.execPath, ["-e", script, resolve(__dirname, "../../../../next.config.js")], { env, encoding: "utf8" }));
  expect(actual).toEqual({ id: "snapshot-996", revision: "snapshot-996" });
});

it("uses the promoted source marker when rebuilding a pinned tree without deploy environment", () => {
  const root = mkdtempSync(resolve(tmpdir(), "frontend-revision-"));
  try {
    const frontend = resolve(root, "packages/frontend");
    mkdirSync(frontend, { recursive: true });
    copyFileSync(resolve(__dirname, "../../../../next.config.js"), resolve(frontend, "next.config.js"));
    writeFileSync(resolve(root, ".blue-revision.json"), JSON.stringify({ revision: "promoted-snapshot" }));
    const env = { ...process.env };
    delete env.SPEC_NEXT_BUILD_ID;
    delete env.DEPLOY_SNAPSHOT_REVISION_ID;
    const script = `const c=require(process.argv[1]); c.generateBuildId().then(id=>process.stdout.write(JSON.stringify({id,revision:c.env.NEXT_PUBLIC_BUILD_REVISION})))`;
    const actual = JSON.parse(execFileSync(process.execPath, ["-e", script, resolve(frontend, "next.config.js")], { env, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }));
    expect(actual).toEqual({ id: "promoted-snapshot", revision: "promoted-snapshot" });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
