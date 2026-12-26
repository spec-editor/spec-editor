// Acceptance commands run from the repository root. Each project keeps its own
// configuration, source tree and dependencies. Vitest does not follow projects
// nested inside a project config, so the plugin UI trees are listed here
// directly (via a glob, so no individual plugin path is spelled out); paths
// given on the command line (e.g. plugins/<plugin>/src/...) are matched from
// the repository root.
// @implements REQ-382
export default {
  test: {
    projects: ["packages/frontend", "plugins/atlas", "plugins/*/ui"],
  },
};
