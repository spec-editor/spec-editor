# Spec Editor Plugin for Claude Code

Spec Editor gives Claude Code an active, version-controlled memory layer for requirements, architecture components, and `@implements` code traceability over MCP. Use it to reverse-engineer requirements from an existing codebase, evolve structured specifications alongside code, and verify traceability across specs, source files, and tests.

## What this plugin bundles

- **`spec-editor` MCP server** (`server.py` launched over stdio via `uv run --frozen` using the locked PyPI release pinned in `uv.lock`).
- **Skills** (`write-source` and `check-traceability`) synced from the open-source repository.

## How it runs and what data it touches

- When started, `server.py` reads the `CLAUDE_PROJECT_DIR` environment variable (falling back to the working directory) to identify the active project workspace, then starts `spec-editor mcp -p <project_dir>` locally over stdio.
- All specification reads, edits, validation checks, and `@implements` traceability scans operate locally inside the open project directory (`aspects/`, `sources_raw/`, `methodology.yaml`, and source files).
- Running the MCP server itself sends no project contents, source code, or credentials to any external Spec Editor server. External model requests occur only if you explicitly invoke CLI features or configured providers in your project settings.

## Installation

Install directly from the Claude plugin directory, or from GitHub:

```bash
claude plugin install https://github.com/spec-editor/spec-editor/tree/main/packages/claude-plugin
```

Documentation: https://github.com/spec-editor/spec-editor/blob/main/docs/QUICKSTART.md
