/**
 * VSCode Extension E2E test runner.
 *
 * Launches VSCode with the extension, runs Mocha tests.
 * Requires: VSCode installed (or downloaded automatically).
 *
 * Usage: node src/test/runTests.js
 */
const { runTests } = require("@vscode/test-electron");
const path = require("path");
const fs = require("fs");
const net = require("net");

const MCP_PORT = 8088;

/**
 * Remove element files left behind in the E2E test workspace (Product/aspects)
 * by a previous run. The suite creates/deletes elements (e.g. "modules" entries
 * with auto-generated ids like MOD-001) without fully cleaning up after itself;
 * leftovers accumulate across runs and can collide with ids generated in a
 * later run, causing intermittent failures such as a newly created element
 * not showing up in list_all_elements. Only touches Product/aspects, never
 * methodology.yaml or anything outside the fixture workspace.
 */
function cleanTestWorkspace() {
  const aspectsDir = path.resolve(__dirname, "../../../../Product/aspects");
  try {
    const entries = fs.readdirSync(aspectsDir, { withFileTypes: true });
    for (const entry of entries) {
      fs.rmSync(path.join(aspectsDir, entry.name), {
        recursive: true,
        force: true,
      });
    }
    console.log(
      "Cleaned test workspace: " + aspectsDir + " (" + entries.length + " entries removed)",
    );
  } catch {
    // aspects/ doesn't exist yet — nothing to clean
  }
}

/**
 * Resolve once MCP_PORT is free; reject when somebody else holds it.
 *
 * @implements COM-128 -- this step never frees the port by killing whoever
 * listens on it. It used to run `lsof -ti :8088 | xargs kill -9` plus
 * `docker compose stop mcp`, which took down processes this suite knows
 * nothing about: the developer stand's own supervised MCP server (queue and
 * runs in flight included) and the docker proxy publishing the same port
 * (SRC-BUG-066). A restart is requested from inside the server and carried
 * out by its supervisor; no other step applies code by killing a port. The
 * extension under test spawns its own server here, so a busy port is a setup
 * error to report — stop your own stand, or point `specEditor.mcpPort`
 * elsewhere — and never a process to kill.
 */
function requirePortFree() {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", (err) => {
      reject(
        new Error(
          `port ${MCP_PORT} is already in use (${err.code}): the E2E run needs it ` +
            `for the MCP server the extension spawns against the test workspace. ` +
            `Stop your own stand on ${MCP_PORT} (or set specEditor.mcpPort to a ` +
            `free port) and re-run — this runner does not kill port listeners.`,
        ),
      );
    });
    probe.once("listening", () => probe.close(() => resolve()));
    probe.listen(MCP_PORT, "127.0.0.1");
  });
}

async function main() {
  try {
    // If this script itself is run from a terminal hosted inside VS Code
    // (e.g. VS Code's own integrated terminal, or an extension host such as
    // Claude Code's), VS Code sets ELECTRON_RUN_AS_NODE=1 in the shell env.
    // @vscode/test-electron spawns the downloaded VS Code/Electron binary
    // inheriting process.env, so that flag leaks into the child and makes
    // the packaged app run as a bare Node process instead of launching the
    // UI — it then tries to require() the workspace path positional arg as
    // a script, failing with "Cannot find module '<workspace>'". Strip it
    // (and the parent VS Code IPC hook, which could otherwise cause the
    // spawned instance to try to attach to the host window) before
    // launching so the test instance always starts as a real, standalone
    // VS Code app. See https://github.com/microsoft/vscode-test/issues/79.
    delete process.env.ELECTRON_RUN_AS_NODE;
    delete process.env.VSCODE_IPC_HOOK;

    // Pre-test check: the MCP port must be free — we report it, never free it
    console.log("Checking port " + MCP_PORT + " before tests...");
    await requirePortFree();
    cleanTestWorkspace();
    // Path to the extension
    const extensionDevelopmentPath = path.resolve(__dirname, "../../");

    // Path to test files (plain JS — no compilation needed)
    const extensionTestsPath = path.resolve(__dirname, "./e2e.test.js");

    // Test workspace (a spec-editor project)
    const testWorkspace = path.resolve(__dirname, "../../../../Product");

    console.log("Extension path:", extensionDevelopmentPath);
    console.log("Test path:", extensionTestsPath);
    console.log("Workspace:", testWorkspace);

    // Download VSCode, unzip, launch, run tests
    await runTests({
      extensionDevelopmentPath,
      extensionTestsPath,
      launchArgs: [
        testWorkspace,
        "--user-data-dir",
        "/tmp/vscode-test-userdata-" + Date.now(),
      ],
      // Use stable VSCode, download if needed
      version: "stable",
    });
  } catch (err) {
    console.error("E2E test failed:", err);
    process.exit(1);
  }

  // Check latest log file for ERROR entries.
  // The extension writes /tmp/spec-editor-<timestamp>.log
  // and creates a symlink /tmp/spec-editor-latest.log -> that file.
  try {
    const fs = require("fs");
    const candidates = [
      "/tmp/spec-editor-test-latest.log",
      "/tmp/spec-editor-latest.log",
    ];
    let checked = false;
    for (const logPath of candidates) {
      if (!fs.existsSync(logPath)) continue;
      const log = fs.readFileSync(logPath, "utf-8");
      const errors = log.split("\n").filter((l) => l.includes(" ERROR "));
      if (errors.length > 0) {
        console.log("\n=== LOG ERRORS FOUND in " + logPath + " ===");
        errors.forEach((e) => console.log(e));
        process.exit(1);
      }
      console.log("\nLog check (" + logPath + "): no ERROR entries");
      checked = true;
      break;
    }
    if (!checked) {
      console.log("No log file found — skipping log check");
    }
  } catch {
    // log file may not exist
  }
}

main();
