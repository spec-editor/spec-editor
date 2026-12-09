/**
 * @implements COM-2026
 * @implements COM-2021 -- build_vsix_from_pinned_build: the .vsix comes from the
 * pinned revision, never the working tree, with the current webview sections.
 * rebuild_editor_packages: src/editor_packages.py rebuilds the JetBrains and
 * Zed packages from the same pinned revision as the VS Code .vsix and prints
 * the revision of each package. Fixture tools stand in for npm, vsce, gradle
 * and cargo; they write real archives from the files they are given, so the
 * test can open each package and read back what it was built from.
 */
"use strict";
const assert = require("assert").strict;
const { spawnSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const zlib = require("zlib");

const REPO = path.resolve(__dirname, "../../../..");
const PYTHON = fs.existsSync(path.join(REPO, ".venv/bin/python"))
  ? path.join(REPO, ".venv/bin/python")
  : "python3";
const REVISION = "c".repeat(64);
const PROMOTED = "d".repeat(64);
const EDITORS = ["vscode", "jetbrains", "zed"];

function writeZip(file, entries) {
  const zlib = require("zlib");
  const local = [];
  const central = [];
  let offset = 0;
  for (const [name, content] of Object.entries(entries)) {
    const data = Buffer.from(content);
    const header = Buffer.alloc(30);
    header.writeUInt32LE(0x04034b50, 0);
    header.writeUInt16LE(20, 4);
    header.writeUInt16LE(33, 12); // 1980-01-01
    header.writeUInt32LE(zlib.crc32(data), 14);
    header.writeUInt32LE(data.length, 18);
    header.writeUInt32LE(data.length, 22);
    header.writeUInt16LE(Buffer.byteLength(name), 26);
    const record = Buffer.alloc(46);
    record.writeUInt32LE(0x02014b50, 0);
    record.writeUInt16LE(20, 4);
    record.writeUInt16LE(20, 6);
    header.copy(record, 10, 8, 30);
    record.writeUInt32LE(offset, 42);
    local.push(header, Buffer.from(name), data);
    central.push(record, Buffer.from(name));
    offset += header.length + Buffer.byteLength(name) + data.length;
  }
  const directory = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(central.length / 2, 8);
  end.writeUInt16LE(central.length / 2, 10);
  end.writeUInt32LE(directory.length, 12);
  end.writeUInt32LE(offset, 16);
  require("fs").writeFileSync(file, Buffer.concat([...local, directory, end]));
}

function readZip(source) {
  const archive = Buffer.isBuffer(source) ? source : fs.readFileSync(source);
  const end = archive.lastIndexOf(Buffer.from([0x50, 0x4b, 0x05, 0x06]));
  const entries = {};
  let at = archive.readUInt32LE(end + 16);
  for (let i = 0; i < archive.readUInt16LE(end + 10); i++) {
    const method = archive.readUInt16LE(at + 10);
    const size = archive.readUInt32LE(at + 20);
    const nameLength = archive.readUInt16LE(at + 28);
    const name = archive.toString("utf8", at + 46, at + 46 + nameLength);
    const header = archive.readUInt32LE(at + 42);
    const start = header + 30 + archive.readUInt16LE(header + 26) + archive.readUInt16LE(header + 28);
    const data = archive.subarray(start, start + size);
    entries[name] = method === 8 ? zlib.inflateRawSync(data) : Buffer.from(data);
    at += 46 + nameLength + archive.readUInt16LE(at + 30) + archive.readUInt16LE(at + 32);
  }
  return entries;
}

const TOOL = `
const fs = require("fs");
const path = require("path");
${writeZip.toString()}
const cwd = process.cwd();
const tool = path.basename(process.argv[1]);
const args = process.argv.slice(2);
const revision = process.env.SPEC_EDITOR_REVISION;
fs.appendFileSync(process.env.BUILD_LOG, JSON.stringify({ tool, args, cwd, revision }) + "\\n");
if (tool === process.env.FAIL_TOOL) process.exit(17);
// The pin is promoted while the build runs; the builder keeps the one it resolved.
const link = process.env.PIN_LINK;
if (path.basename(fs.realpathSync(link)) === revision) {
  fs.unlinkSync(link);
  fs.symlinkSync(process.env.PROMOTED_PIN, link);
}
const read = (name) => fs.readFileSync(path.join(cwd, name));
const tree = (root, prefix) => Object.fromEntries(
  fs.readdirSync(root, { recursive: true })
    .filter((name) => fs.statSync(path.join(root, name)).isFile())
    .map((name) => [prefix + name.split(path.sep).join("/"), fs.readFileSync(path.join(root, name))]));
if (tool === "npm" && args.join(" ") === "ci") {
  fs.mkdirSync(path.join(cwd, "node_modules"), { recursive: true });
} else if (tool === "npm" && args.join(" ") === "run export") {
  fs.mkdirSync(path.join(cwd, "out"));
  fs.writeFileSync(path.join(cwd, "out/index.html"),
    read("source.txt") + ' {"buildId":"' + revision + '"}');
} else if (tool === "node" && args.join(" ") === "esbuild.config.js --production") {
  fs.mkdirSync(path.join(cwd, "dist"));
  fs.copyFileSync(path.join(cwd, "src/extension.ts"), path.join(cwd, "dist/extension.js"));
} else if (tool === "npx" && args.slice(0, 5).join(" ") === "--no-install vsce package --no-dependencies --out") {
  writeZip(args[5], {
    "extension/package.json": read("package.json"),
    "extension/revision.txt": read("revision.txt"),
    ...tree(path.join(cwd, "dist"), "extension/dist/"),
  });
} else if (tool === "gradlew" && args.join(" ") === "buildPlugin --no-daemon") {
  fs.mkdirSync(path.join(cwd, "build/distributions"), { recursive: true });
  writeZip(path.join(cwd, "plugin.jar"), {
    "Plugin.class": read("src/Plugin.kt"),
    ...tree(path.join(cwd, "src/main/resources"), ""),
  });
  writeZip(path.join(cwd, "build/distributions/plugin.zip"),
    { "spec-editor/lib/plugin.jar": read("plugin.jar") });
} else if (tool === "cargo" && args.join(" ") === "build --locked --release --target wasm32-wasip1") {
  const out = path.join(process.env.CARGO_TARGET_DIR, "wasm32-wasip1/release");
  fs.mkdirSync(out, { recursive: true });
  fs.writeFileSync(path.join(out, "spec_editor_zed.wasm"),
    Buffer.concat([Buffer.from("\\0asm"), read("src/lib.rs")]));
} else {
  console.error("unexpected build command: " + tool + " " + args.join(" "));
  process.exit(64);
}
`;

function put(root, name, content, mode) {
  const file = path.join(root, name);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, content, mode ? { mode } : undefined);
}

describe("COM-2026.rebuild_editor_packages", function () {
  this.timeout(60000);
  let tmp, pin, link, output, log;

  beforeEach(() => {
    tmp = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "editor-packages-")));
    pin = path.join(tmp, "builds/revisions", REVISION);
    const promoted = path.join(tmp, "builds/revisions", PROMOTED);
    put(pin, ".blue-revision.json", JSON.stringify({ revision: REVISION }));
    put(promoted, ".blue-revision.json", JSON.stringify({ revision: PROMOTED }));
    for (const editor of EDITORS) {
      put(pin, `packages/${editor}-extension/package.json`, '{"version":"2.0.0"}');
      put(promoted, `packages/${editor}-extension/package.json`, '{"version":"2.0.1"}');
    }
    put(pin, "packages/vscode-extension/src/extension.ts", "pinned vscode");
    put(pin, "packages/vscode-extension/src/bridge.js", "pinned bridge");
    put(pin, "packages/vscode-extension/src/diagramView.js", "pinned diagram runtime");
    put(pin, "packages/vscode-extension/dist/diagramView.js", "stale diagram runtime");
    put(pin, "packages/jetbrains-extension/src/Plugin.kt", "pinned jetbrains");
    put(pin, "packages/jetbrains-extension/src/main/resources/frontend/stale.js", "stale webview");
    put(pin, "packages/jetbrains-extension/gradlew", `#!${process.execPath}\n${TOOL}`, 0o755);
    put(pin, "packages/zed-extension/src/lib.rs", "pinned zed");
    put(pin, "packages/zed-extension/extension.toml", 'id = "spec-editor"');
    put(pin, "packages/zed-extension/target/wasm32-wasip1/release/spec_editor_zed.wasm", "stale wasm");
    put(pin, "packages/frontend/source.txt", "pinned current sections");
    put(pin, "packages/e2e/package.json", "{}");
    put(pin, "packages/e2e-kit/package.json", "{}");
    put(pin, "scripts/build.js", "// pinned build script");
    link = path.join(tmp, "builds/current");
    fs.symlinkSync(pin, link);
    for (const tool of ["npm", "npx", "node", "cargo"]) {
      put(tmp, `bin/${tool}`, `#!${process.execPath}\n${TOOL}`, 0o755);
    }
    output = path.join(tmp, "output");
    log = path.join(tmp, "build.log");
  });

  afterEach(() => fs.rmSync(tmp, { recursive: true, force: true }));

  function build(extraEnv = {}) {
    return spawnSync(
      PYTHON,
      ["-m", "src.editor_packages", "--pinned-build", link, "--output", output],
      {
        cwd: REPO,
        encoding: "utf8",
        timeout: 50000,
        env: {
          ...process.env,
          PATH: path.join(tmp, "bin") + path.delimiter + process.env.PATH,
          BUILD_LOG: log,
          PIN_LINK: link,
          PROMOTED_PIN: path.join(tmp, "builds/revisions", PROMOTED),
          ...extraEnv,
        },
      },
    );
  }

  it("rebuild_editor_packages: JetBrains and Zed carry the pinned revision of the .vsix and each revision is printed", () => {
    const result = build();
    assert.equal(result.status, 0, result.stdout + result.stderr);
    assert.equal(path.basename(fs.realpathSync(link)), PROMOTED, "the pin was promoted mid-build");

    const receipt = JSON.parse(fs.readFileSync(path.join(output, REVISION, "packages.json"), "utf8"));
    assert.equal(receipt.revision, REVISION);
    assert.equal(receipt.source, pin);
    assert.deepEqual(Object.keys(receipt.packages).sort(), [...EDITORS].sort());
    const packages = {};
    for (const editor of EDITORS) {
      const record = receipt.packages[editor];
      assert.equal(record.revision, REVISION, editor);
      assert.match(result.stdout, new RegExp(`^${editor}: revision ${REVISION} -> .*${record.file}$`, "m"));
      packages[editor] = readZip(path.join(output, REVISION, record.file));
      assert.ok(!Object.keys(packages[editor]).some((name) => name.includes("stale")), editor);
    }

    const vsix = packages.vscode;
    const jetbrains = packages.jetbrains;
    const jar = readZip(jetbrains["spec-editor/lib/plugin.jar"]);
    const zed = packages.zed;
    for (const revision of [
      vsix["extension/revision.txt"],
      vsix["extension/dist/out/revision.txt"],
      jetbrains["spec-editor/revision.txt"],
      jar["revision.txt"],
      zed["revision.txt"],
    ]) {
      assert.equal(revision.toString().trim(), REVISION);
    }
    // JetBrains bundles the very webview the .vsix carries, not a copy of its own.
    assert.deepEqual(jar["frontend/index.html"], vsix["extension/dist/out/index.html"]);
    assert.match(jar["frontend/index.html"].toString(), /pinned current sections/);
    assert.equal(jar["Plugin.class"].toString(), "pinned jetbrains");
    assert.equal(zed["extension.wasm"].toString(), "\0asmpinned zed");
    assert.equal(zed["extension.toml"].toString(), 'id = "spec-editor"');

    const calls = fs.readFileSync(log, "utf8").trim().split("\n").map((line) => JSON.parse(line));
    assert.ok(calls.some((call) => call.tool === "gradlew") && calls.some((call) => call.tool === "cargo"));
    for (const call of calls) {
      assert.equal(call.revision, REVISION, `${call.tool} ${call.args.join(" ")}`);
      assert.ok(!call.cwd.startsWith(pin + path.sep) && !call.cwd.startsWith(REPO + path.sep), call.cwd);
    }
  });

  it("COM-2021.build_vsix_from_pinned_build: the .vsix is built from the pinned revision, not the working tree, and its webview has Traces, Inbox and Atlas", () => {
    put(pin, "packages/frontend/source.txt", "sections: Traces Inbox Atlas");
    const result = build();
    assert.equal(result.status, 0, result.stdout + result.stderr);
    const record = JSON.parse(fs.readFileSync(path.join(output, REVISION, "packages.json"), "utf8")).packages.vscode;
    assert.equal(record.revision, REVISION);
    assert.match(result.stdout, new RegExp(`^vscode: revision ${REVISION} -> .*${record.file}$`, "m"));
    const vsix = readZip(path.join(output, REVISION, record.file));
    assert.equal(vsix["extension/revision.txt"].toString().trim(), REVISION);
    assert.equal(vsix["extension/dist/extension.js"].toString(), "pinned vscode");
    assert.equal(vsix["extension/dist/bridge.js"].toString(), "pinned bridge");
    assert.equal(vsix["extension/dist/diagramView.js"].toString(), "pinned diagram runtime");
    assert.equal(vsix["extension/dist/out/revision.txt"].toString().trim(), REVISION);
    assert.notEqual(vsix["extension/dist/extension.js"].toString(),
      fs.readFileSync(path.join(REPO, "packages/vscode-extension/src/extension.ts"), "utf8"));
    const webview = vsix["extension/dist/out/index.html"].toString();
    for (const section of ["Traces", "Inbox", "Atlas"]) assert.match(webview, new RegExp(section));
    for (const call of fs.readFileSync(log, "utf8").trim().split("\n").map((line) => JSON.parse(line))) {
      assert.equal(call.revision, REVISION);
      assert.ok(!call.cwd.startsWith(REPO + path.sep) && !call.cwd.startsWith(pin + path.sep), call.cwd);
    }
  });

  it("rebuild_editor_packages: a pin without the Zed sources builds no package at all", () => {
    fs.rmSync(path.join(pin, "packages/zed-extension"), { recursive: true });
    const result = build();
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.match(result.stderr, /missing: packages\/zed-extension/);
    assert.ok(!fs.existsSync(output));
    assert.ok(!fs.existsSync(log));
  });

  it("rebuild_editor_packages: a failed Zed build publishes neither the .vsix nor the JetBrains package", () => {
    const result = build({ FAIL_TOOL: "cargo" });
    assert.equal(result.status, 1, result.stdout + result.stderr);
    assert.ok(!fs.existsSync(output));
  });
});
