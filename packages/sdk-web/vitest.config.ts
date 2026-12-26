import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

// Pin the vitest root to this package directory so the include patterns and
// CLI filters resolve identically whether vitest is invoked from the repo
// root (`npx --prefix packages/sdk-web vitest run …`) or from inside the
// package. Without this, `root` falls back to the caller's cwd and the
// package-relative include globs never match.
const rootDir = fileURLToPath(new URL(".", import.meta.url));

export default defineConfig({
  root: rootDir,
  test: {
    include: [
      "test/capture-mode.test.ts",
      "test/feedback-match-vote.test.ts",
      "test/feedback-panel.test.ts",
      "test/feedback-boost-ui.test.ts",
      "test/feedback-boost-client.test.ts",
    ],
  },
});