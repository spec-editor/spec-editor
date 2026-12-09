Run the webview menu smoke from the repository root:

```sh
make test-e2e-vscode PINNED_BUILD=/path/to/builds/se/current
```

The target resolves the pin once, builds its VSIX with the current webview,
installs that exact artifact into a clean VS Code extensions directory using
`--install-extension`, and launches VS Code without a development extension.
To smoke an already built artifact from `packages/vscode-extension`:

```sh
SPEC_EDITOR_VSIX=/absolute/path/to/spec-editor-vscode-<revision>.vsix npm run test-sections-vsix
```

To smoke the working tree instead:

```sh
npm run test-sections
```

`npm test` also includes the working-tree smoke. Install the extension and frontend npm
dependencies and the Python project environment first. The with-plugin run
requires a real UI plugin under `plugins/`, including that plugin's build tools
and dependencies. A missing or unloadable plugin fails the test.

The smoke builds installed plugin UIs,
and launches real VS Code twice against separate generated fixture projects:
once with plugins enabled and once using the OSS profile. It clicks Inbox and
every time/media/view combination, verifies that all registered views opened,
and fails for any Chromium console error or uncaught exception, including CSP
and resource loading errors. Failed views are reported together.

A desktop session is required; on Linux CI, run with `xvfb-run -a`.
Only the `@vscode/test-electron` build in the shared cache
(`SPEC_EDITOR_VSCODE_CACHE`, default `~/.cache/spec-editor/vscode-test`) is
launched, never an installed VS Code; specs skip with a reason when it is missing.
`SPEC_EDITOR_VSCODE_VERSION` narrows the cached build.
`SPEC_EDITOR_TEST_PYTHON` selects Python (default: the repository's `.venv`).

Each run writes screenshots, section inventories, errors and MCP logs under
`.vscode-test/sections-*/`. Each mode owns its MCP process group, dynamic server
port, project, installation home, VS Code profile and extensions directory.
The tests do not use `Product/` or a running development server.
`report.html` attaches each section's PNG; `results.json` records their paths,
the installed VSIX path and its SHA-256. A missing screenshot fails the smoke.
