# Quickstart

Get from zero to a structured specification in 5 minutes.

<!-- @implements COM-2053 -->
> **Beta.** This is a beta version. Feedback and problems can be discussed at info@radianceteam.com. Active testers receive the commercial plugin free of charge.

## 1. Install

```bash
pip install spec-editor
```

Type `spec-editor` in a terminal and pick an action from the menu (arrows and
Enter, a number shortcut, Esc or `q` to leave). Without a TTY, or with
`--no-menu`, it prints the usage text. On Windows terminals, or wherever cursor
control is unavailable, the menu switches to numbered prompts with the same
actions. Actions that need arguments (for example `source add`) print the exact
command line instead of running it, so you can copy it.

### Release check

<!-- @implements COM-2851 -->

Spec Editor looks for a newer final release in the background, at most once per
interval per machine (one hour by default). It reads only
`https://pypi.org/pypi/spec-editor/json`, also for a repository install, and the
request sends only the package name. The result is kept in
`~/.spec-editor/release_check.json` (`SPEC_EDITOR_HOME` moves that directory).

To turn the check off, set `release_check: false` in the project's `local.yaml`,
or set the environment variable `SPEC_EDITOR_RELEASE_CHECK=0` (it overrides
`local.yaml`). No request is then made and no newer version is reported.
`release_check_interval_s` in `local.yaml` changes the interval, in seconds.

### Update

<!-- @implements COM-2853 -->

```bash
spec-editor update
```

It updates only the spec-editor package, to the newer version the release check
found, in the environment it is installed in:

- installed from PyPI (pip, uv, pipx or `uv tool`): exactly that version;
- installed from the repository: it fetches the tags, moves fast-forward to the
  tag `v<version>` and reinstalls the tree. With local changes (untracked files
  included) it refuses and shows the commands.

Before the update counts, a new process imports the new version and checks the
version it reports; otherwise the previous version is restored or kept. In a
container, without write access, or while a server of the project is bound to
another address than localhost, it only shows the commands to run. Restart
running servers after `spec-editor update`.

The local web server of `spec-editor ui` offers the same update on
`/api/update`, to its own page only. It lists running work and waits for it
unless you choose to update now, then restarts the project's HTTP servers and
itself on the same port. A failed or refused update returns its output and the
old version keeps running. A server run by a supervisor is not updated this way.

## 2. Create a project

```bash
spec-editor init -p my-project --with-example
cd my-project
```

This creates a project with a sample requirements document in `source/readme.md`.

For a blank project, omit `--with-example`. Use `--non-interactive` to skip prompts.

If the methodology you pick declares `roles:` (the bundled `waterfall`
template does), `init` also proposes a starter `agents.yaml` instantiated
from those roles instead of the generic two-agent default — see
[MIGRATION-1.4.md](MIGRATION-1.4.md) §3.

## 3. Start Spec Editor (or open only the web interface)

From your project folder (or any subfolder inside it — `-p` is optional):

```bash
spec-editor start
```

`spec-editor start` starts the project's full stack (MCP server, web UI, delivery engine, and workers, plus the native receiver when available) and prints the URLs. Use `spec-editor start --no-ui` to start only the delivery contours, or `spec-editor start --all` to start every registered project.

Stop the full stack cleanly with:

```bash
spec-editor stop            # Graceful stop (in-flight runs finish)
spec-editor stop --cut      # Interrupt active runs and return tasks to the queue
spec-editor stop --all      # Stop every registered project
```

To open **only** the web interface without starting the delivery stack:

```bash
spec-editor ui
```

`spec-editor ui` serves the web interface, prints its address from the
project's registry record and opens your browser.

### Analyse a source

<!-- @implements COM-613 -->
<!-- @implements COM-2391 -->
<!-- @implements COM-598 -->

Configure your own provider in `local.yaml` (see
[Configuration](../README.md#configuration)), then add and analyse a source:

```bash
spec-editor source add --file source/readme.md
spec-editor source list
```

This open-source path writes elements and links to the model and puts questions
in the Inbox. Every added source is analysed on its own once a provider is
configured; there is no per-source command or MCP tool.

With the [commercial plugin](https://spec-editor.com), configure accounts in
the project's `local.yaml`, log in with that account and run
`spec-editor agents start`.

### Putting spec-editor on an existing code project

<!-- @implements COM-2018 -->
Already have code but no spec? Reengineering of an existing code project is part
of the free version. In the folder with your code, `spec-editor init` creates the
project, then `spec-editor reengineer` builds the model from the code:

```bash
spec-editor init
spec-editor reengineer
```

`spec-editor init` gives you a valid empty model, so you can also fill it by hand
(`spec-editor validate` checks it as you go).

## 4. See the result

```bash
spec-editor ui       # Web UI in browser
spec-editor status   # Summary table
spec-editor validate # Check for errors
```

`spec-editor ui` starts the full web UI described in the
[README](../README.md#web-ui); use the address it prints.

## 5. Try the example project (no LLM setup required to browse)

```bash
spec-editor init -p my-project --with-example
```

Creates a sample specification project so you can see what the output looks like before building your own.

## 6. Connect to your AI coding agent

```bash
spec-editor mcp &    # Start MCP server in background
```

Add to the workspace-root `.mcp.json` (git-ignored; the VS Code extension writes it for you):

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
scope further — see the "plugin" section in the
[README](../README.md#commercial-plugin).

## What's next

- [View the architecture](ARCHITECTURE.md) — pipeline, components, CLI reference
- [Connect via MCP](MCP.md) — full API reference
- [Contribute prompts](CONTRIBUTING_PROMPTS.md) — improve agent quality
