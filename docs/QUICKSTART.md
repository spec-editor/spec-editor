# Quickstart

Get from zero to a structured specification in 5 minutes.

## 1. Install

```bash
pip install spec-editor
```

## 2. Create a project

```bash
spec-editor init my-project --with-example
cd my-project
```

This creates a project with a sample requirements document in `source/readme.md`.

For a blank project, omit `--with-example`. Use `--non-interactive` to skip prompts.

If the methodology you pick declares `roles:` (the bundled `waterfall`
template does), `init` also proposes a starter `agents.yaml` instantiated
from those roles instead of the generic two-agent default — see
[MIGRATION-1.4.md](MIGRATION-1.4.md) §3.

## 3. Run the agents

```bash
spec-editor run
```

Two AI agents (DeepSeek Reasoner) discuss the requirements and produce
a structured specification in `aspects/`. They create modules, scenarios,
data models, UI, metrics, and non-functional requirements.

> **Requires API key.** Set `DEEPSEEK_API_KEY` in `.env` or environment.
> Have a Claude Code subscription instead? Set `provider: claude-code` in
> `agents.yaml` and skip the API key — see [FAQ.md](FAQ.md).

## 4. See the result

```bash
spec-editor view     # Interactive graph in browser
spec-editor status   # Summary table
spec-editor validate # Check for errors
```

`spec-editor view` renders a static Mermaid page of the graph and opens it in
the browser. The full web UI described in the
[README](../README.md#web-ui-experimental) — a left sidebar (Reqs/Agents),
a grouped view switcher (Spec/Agents), a pannable/zoomable diagram, a
Chat tab to talk to an agent from the browser, and create/edit/delete for
elements — is served with `make web` on the fixed port
http://127.0.0.1:3080 next to the MCP server on 8088.

## 5. Try the demo (no API key needed)

```bash
spec-editor demo
```

Opens a pre-generated bookstore specification in your browser.
See what the output looks like before you run the agents.

## 6. Connect to your AI coding agent

```bash
spec-editor mcp &    # Start MCP server in background
```

Add to your agent's MCP config (`.mcp.json`):

```json
{
  "mcpServers": {
    "spec-editor": {
      "command": "spec-editor",
      "args": ["mcp", "-p", "."]
    }
  }
}
```

Now Claude Code, Cursor, or Zed can read your specification
for context-aware code generation.

## 7. Export

```bash
spec-editor export -f html    # Styled HTML report
spec-editor export -f srs     # IEEE 830 Markdown
spec-editor export -f trlc    # BMW-compatible
```

## See what an agent changed

Every element write is content-addressed, so you can always ask what a
run (or any other change) actually did, without leaving the CLI:

```bash
spec-editor status                  # shows the latest run id
spec-editor diff --run <run_id>     # what that run changed, field by field
spec-editor diff --element MOD-001  # one element's full version history
```

The same `ChangeSet` renders as a `DiffPanel` in the Runs view (web UI) —
open a run's inspector for a before/after per element, right next to the
tree.

A commercial plugin can extend this same `--run`/`--change`/`--element`
scope further — see the "Pro plugin" section in the
[README](../README.md#pro-plugin).

## What's next

- [View the architecture](ARCHITECTURE.md) — pipeline, components, CLI reference
- [Connect via MCP](../readme_mcp.md) — full API reference
- [Contribute prompts](CONTRIBUTING_PROMPTS.md) — improve agent quality
