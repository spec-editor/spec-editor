// Acceptance commands run from the repository root. Each project keeps its own
// configuration, source tree and dependencies. Vitest does not follow projects
// nested inside a project config, so plugins/atlas is listed here directly;
// paths given on the command line (e.g. plugins/atlas/src/...) are matched
// from the repository root.
// @implements REQ-382
export default {
  test: {
    projects: ["packages/frontend", "plugins/atlas"],
  },
};
