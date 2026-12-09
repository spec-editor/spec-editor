import { defineConfig } from "vitest/config";

/** @implements REQ-226 -- select harness unit tests without collecting Playwright specs. */
export default defineConfig({
  test: { environment: "node", include: ["*.test.ts"], reporters: ["verbose"] },
});
