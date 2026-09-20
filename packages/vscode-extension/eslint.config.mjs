// Minimal flat ESLint config for the Spec Editor VS Code extension.
// Combines eslint's own recommended rules with typescript-eslint's
// (non-type-checked) recommended rules, and downgrades unused-vars
// checks to warnings so the command can run to completion without
// blocking on pre-existing findings.
import js from "@eslint/js";
import tseslint from "@typescript-eslint/eslint-plugin";

export default [
  {
    ignores: ["dist/", "out/", ".vscode-test/", "src/test/*.js"],
  },
  js.configs.recommended,
  ...tseslint.configs["flat/recommended"],
  {
    rules: {
      "no-unused-vars": "warn",
      "@typescript-eslint/no-unused-vars": "warn",
    },
  },
];
