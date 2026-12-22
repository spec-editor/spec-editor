import fs from "node:fs";
import path from "node:path";
import { defineConfig } from "vitest/config";

const atlasVitestInstalled = fs.existsSync(
  path.resolve(__dirname, "../../plugins/atlas/node_modules/vitest"),
);

// Local-time tests (timeline, duty summary) are written for UTC+3. The zone is
// pinned in the main process, before any worker starts: a per-project `env`
// only reaches forked workers, so under the threads pool the host's zone leaked
// into those tests.
// @implements REQ-101
process.env.TZ = "Europe/Moscow";

export default defineConfig({
  // Matches Next's own automatic JSX runtime, so .tsx test/component files
  // don't need an explicit `import React from "react"` just to satisfy the
  // classic transform (esbuild's default here, unlike Next's swc build).
  esbuild: {
    jsx: "automatic",
    jsxImportSource: "react",
  },
  test: {
    projects: [
      {
        extends: true,
        test: {
          name: "frontend",
          // Default environment stays "node" (fast, no DOM) for the existing pure
          // logic tests. `Tooltip.test.tsx` opts into jsdom itself via a
          // `// @vitest-environment jsdom` docblock, since it renders real DOM
          // and dispatches native events — no other test needs that today.
          environment: "node",
          setupFiles: ["./vitest.setup.ts"],
          include: [
            "src/**/__tests__/**/*.test.ts",
            "src/**/__tests__/**/*.test.tsx",
            "src/**/__tests__/**/*.spec.ts",
            "src/**/__tests__/**/*.spec.tsx",
          ],
        },
      },
      // Acceptance commands started here may name Atlas tests by their
      // repository path (plugins/atlas/src/...).
      // @implements REQ-382
      ...(atlasVitestInstalled ? ["../../plugins/atlas"] : []),
    ],
  },
  resolve: {
    // Host and imported Atlas components must use the same React runtime.
    dedupe: ["react", "react-dom"],
    alias: {
      "@": path.resolve(__dirname, "src"),
      "@spec-editor/sdk-web": path.resolve(__dirname, "../sdk-web/src/index.ts"),
    },
  },
});
