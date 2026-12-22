import { defineConfig } from "vitest/config";

export default defineConfig({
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
