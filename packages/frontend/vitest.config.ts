import { defineConfig } from "vitest/config";
import path from "node:path";

export default defineConfig({
  // Matches Next's own automatic JSX runtime, so .tsx test/component files
  // don't need an explicit `import React from "react"` just to satisfy the
  // classic transform (esbuild's default here, unlike Next's swc build).
  esbuild: {
    jsx: "automatic",
    jsxImportSource: "react",
  },
  test: {
    // Default environment stays "node" (fast, no DOM) for the existing pure
    // logic tests. `Tooltip.test.tsx` opts into jsdom itself via a
    // `// @vitest-environment jsdom` docblock, since it renders real DOM
    // and dispatches native events — no other test needs that today.
    environment: "node",
    include: ["src/**/__tests__/**/*.test.ts", "src/**/__tests__/**/*.test.tsx"],
  },
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
});
