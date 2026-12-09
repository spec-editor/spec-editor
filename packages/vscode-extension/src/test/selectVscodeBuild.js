/**
 * @implements COM-2097
 * Operation select_vscode_build: VS Code specs launch only the
 * @vscode/test-electron build from a shared cache outside the (verify) copy
 * (SPEC_EDITOR_VSCODE_CACHE, default ~/.cache/spec-editor/vscode-test), never
 * the installed application. A missing build yields a skip reason.
 */
"use strict";
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

function sharedCache(env = process.env) {
  return env.SPEC_EDITOR_VSCODE_CACHE || path.join(os.homedir(), ".cache", "spec-editor", "vscode-test");
}

// Where @vscode/test-electron unpacks a build: vscode-<platform>-<version>/.
function executableIn(dir, platform) {
  const candidates = platform === "darwin"
    ? ["Visual Studio Code.app/Contents/MacOS/Electron", "Visual Studio Code.app/Contents/MacOS/Code"]
    : platform === "win32" ? ["Code.exe"] : ["code"];
  return candidates.map((file) => path.join(dir, file)).find((file) => fs.existsSync(file));
}

function selectVscodeBuild({ env = process.env, platform = process.platform } = {}) {
  const cache = sharedCache(env);
  const wanted = env.SPEC_EDITOR_VSCODE_VERSION;
  const builds = fs.existsSync(cache)
    ? fs.readdirSync(cache).filter((name) => name.startsWith("vscode-") && (!wanted || name.endsWith(`-${wanted}`)))
      .sort().reverse()
    : [];
  for (const name of builds) {
    const executable = executableIn(path.join(cache, name), platform);
    if (executable) return { executable, cache };
  }
  return {
    cache,
    skip: `no @vscode/test-electron build in ${cache}; download one there ` +
      "(downloadAndUnzipVSCode with cachePath) or set SPEC_EDITOR_VSCODE_CACHE",
  };
}

module.exports = { selectVscodeBuild, sharedCache };
