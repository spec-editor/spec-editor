/** @implements COM-611, COM-612 */
const assert = require("assert");
const pkg = require("../../package.json");

const EXPECTED = [
  "specEditor.open",
  "specEditor.newProject",
  "specEditor.viewDiagram",
  "specEditor.validate",
  "specEditor.openSettings",
  "specEditor.restartMcp",
  "specEditor.run",
  "specEditor.runPending",
  "specEditor.startMcp",
  "specEditor.viewQuestions",
  "specEditor.reengineer",
  "specEditor.stopRun",
  "specEditor.setApiKey",
  "specEditor._openMethodology",
  "specEditor.createElement",
  "specEditor.editElement",
  "specEditor.deleteElement",
  "specEditor.showLog",
  "specEditor.resetProject",
  "specEditor.tabReqs",
  "specEditor.tabAgents",
  "specEditor.tabOps",
  "specEditor.openAgentChat",
  "specEditor.openAgentSettings",
  "specEditor.toggleAgentPaused",
  "specEditor.toggleTaskPaused",
  "specEditor.showChanges",
  "specEditor.showChangesForElement",
  "specEditor.showCodeForElement",
  "specEditor.exportSpec"
];

describe("static commands", () => {
  const declared = pkg.contributes.commands.map((c) => c.command);

  it("manifest declares exactly the expected commands", () => {
    assert.deepStrictEqual(declared, EXPECTED);
  });

  it("every declared command has a palette title", () => {
    for (const c of pkg.contributes.commands) {
      assert.ok(c.title, c.command);
    }
  });

  it("server-requiring commands report the server is not running", () => {
    const src = require("fs").readFileSync(require("path").join(__dirname, "../extension.ts"), "utf8");
    assert.ok(src.includes("Spec Editor server is not running."));
  });

  it("extension sources contain no removed CLI names", () => {
    const fs = require("fs");
    const path = require("path");
    const srcDir = path.join(__dirname, "..");
    const removed = [["install", "vscode"], ["validate", "links"], ["import", "openslo"], ["deploy", "record"]].map((p) => p.join("-"));
    for (const f of fs.readdirSync(srcDir).filter((n) => /\.(ts|js)$/.test(n))) {
      const text = fs.readFileSync(path.join(srcDir, f), "utf8");
      for (const name of removed) {
        assert.ok(!text.includes(name), `${f} mentions removed CLI name ${name}`);
      }
    }
  });
});
