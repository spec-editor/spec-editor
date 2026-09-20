/**
 * VSCode WebView E2E test — opens View Diagram, captures console output.
 * Run: node src/test/webview-e2e.js
 */
const { runTests } = require("@vscode/test-electron");
const path = require("path");

async function main() {
  // See src/test/runTests.js for why: VS Code leaks ELECTRON_RUN_AS_NODE
  // (and its IPC hook) into terminals it hosts, which breaks a spawned
  // test VS Code instance if inherited.
  delete process.env.ELECTRON_RUN_AS_NODE;
  delete process.env.VSCODE_IPC_HOOK;

  const extDir = path.resolve(__dirname, "../../");
  const testFile = path.resolve(__dirname, "./webview-test.js");
  const workspace = path.resolve(__dirname, "../../../../Product");

  await runTests({
    extensionDevelopmentPath: extDir,
    extensionTestsPath: testFile,
    launchArgs: [
      workspace,
      "--disable-extensions",
      "--user-data-dir",
      "/tmp/vscode-webview-test",
    ],
    version: "stable",
  });
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
