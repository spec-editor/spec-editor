<p align="center">
  <h1 align="center">Spec Editor</h1>
  <h3 align="center">Active Memory Layer for Requirements & Code — powered by AI agents</h3>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-blue.svg" alt="Apache 2.0"></a>
  <a href="https://www.python.org/downloads/"><img src="https://img.shields.io/badge/python-3.11+-blue.svg" alt="Python 3.11+"></a>
  <a href="crates/"><img src="https://img.shields.io/badge/Rust-native_core-orange.svg?logo=rust" alt="Rust native core"></a>
  <a href="#multi-language-tracing-sdks"><img src="https://img.shields.io/badge/SDKs-Python%20|%20TS%20|%20Rust%20|%20Go%20|%20Java%20|%20C%23-blueviolet.svg" alt="Multi-language SDKs"></a>
  <a href="tests/"><img src="https://img.shields.io/badge/tests-9000+-green.svg" alt="9000+ tests"></a>
  <a href="#vs-code-extension"><img src="https://img.shields.io/badge/VS_Code-extension-blue.svg" alt="VS Code extension"></a>
  <a href="#web-ui"><img src="https://img.shields.io/badge/Web_UI-included-green.svg" alt="Web UI"></a>
  <a href="#deepseek-harness-plugin"><img src="https://img.shields.io/badge/DeepSeek_Harness-plugin-blue.svg" alt="DeepSeek Harness plugin"></a>
</p>

<p align="center">
  <a href="https://spec-editor.com/demos/">▶ Watch the screencasts (with voiceover)</a>
</p>

<!-- @implements COM-2053 -->
> **Beta.** This is a beta version. Feedback and problems can be discussed at info@radianceteam.com. Active testers receive the commercial plugin free of charge.

---

**Spec Editor is an active memory layer for AI-driven development.**
Unlike passive docs, this memory is alive — AI agents continuously debate,
cross-reference, and evolve the project knowledge.

```bash
# One-liner install (macOS / Linux):
curl -sSL https://raw.githubusercontent.com/spec-editor/spec-editor/main/install.sh | bash

# Or via pip (requires Python 3.11+):
pip install spec-editor && spec-editor init -p my-project --with-example
```

> *Every AI coding agent suffers from amnesia between sessions. Spec Editor gives them — and your team — a shared, persistent memory that grows smarter with every run. Not a wiki. Not a task tracker. An active, self-maintaining knowledge base that debates its own completeness.*

---

## Why Now?

Cursor, Copilot, and Claude Code have made AI-assisted coding mainstream. But they all share one critical flaw: **no memory between sessions**. Every conversation starts from zero.

Spec Editor is the missing layer — a **team memory for the AI era**. Solo developers get a structured analysis process they'd otherwise skip. Teams get a single source of truth that stays in sync with code via `@implements` traceability.

> Built with 2 years of LLM engineering experience and 20+ years in software development.

---

## What is Spec Editor?

Spec Editor is an **active memory system** for your project. AI agents don't just
write to it — they debate, cross-validate, and continuously refine the knowledge.
Every specification element is a version-controlled artifact that any AI coding
agent can query via MCP.

```
         ┌─────────────────────────────────────┐
         │           ACTIVE MEMORY              │
         │                                      │
         │   ┌──────┐  ┌──────┐  ┌─────────┐   │
         │   │Agent 1│  │Agent 2│  │Orchestr.│  │  ← debate & refine
         │   └──┬───┘  └───┬───┘  └────┬────┘   │
         │      │          │           │        │
         │      ▼          ▼           ▼        │
         │   ┌──────────────────────────────┐   │
         │   │  Structured Knowledge Base   │   │  ← YAML + Markdown + Git
         │   │  MOD-001  SCN-007  ENT-004   │   │
         │   └──────────────────────────────┘   │
         │                                      │
         │   MCP → Cursor, Claude, Zed, ...     │  ← any agent can query
         └─────────────────────────────────────┘
```

Built around a **pluggable methodology system** — define any set of aspects
(for ex. modules, scenarios, UI, entities, NFRs), their relationships, and the
agent skills that populate them. Create your own or use the built-in waterfall.

**It is:**
- An **active memory layer** — AI agents debate, maintain, and evolve project knowledge
- A methodology engine — define your own aspects, relationships, and agent skills in YAML
- An architectural code generator — produces structured code from patterns (hexagonal, DDD, MVC)
- An MCP server — 102+ tools for external AI agents to read, search, and drive your specification
- A VS Code extension + web UI — tree view, diagrams, trace map, and inline validation, no terminal required

**It is NOT:**
- A replacement for human decision-making — agents debate, humans decide

> [!NOTE]
> **Recommended setup:** run on an AI subscription (tested with **Claude Opus 5.5**, **Gemini Neon**, and **OpenAI Astra**) — no API keys required. Also works with any OpenAI-compatible API (e.g. DeepSeek Reasoner).
> **Free & Open Source** — Apache 2.0. No per-seat pricing, no vendor lock-in, your data stays in your Git repo.

---

## Who Is This For?

- **Business analysts** — turn stakeholder interviews and vague docs into structured specs
- **System analysts** — decompose requirements into modules, data models, and API contracts
- **Engineering teams** — need traceability across the whole requirements model
- **Technical PMs** — tired of Word docs and Jira tickets drifting apart over time
- **AI-assisted developers** — using Cursor, Claude Code, or Zed — give your coding agent full spec context
- **AI agent developers** — give your agents a shared, persistent memory of project requirements, decisions, and code contracts via MCP
- **Vibe-coders** — gives you a secret sauce of technical architecture and professional-grade requirements

---

## Before & After

**Input** — a single paragraph in `source/readme.md`:

> "We need a user authentication system with login, registration, and password reset."

**Output** — structured specification in `aspects/`:

```
aspects/
├── modules/MOD-003.md        Authentication Module
├── user_scenarios/SCN-007.md  User Login (happy path, error states, rate limiting)
├── user_scenarios/SCN-008.md  Password Reset (email flow, token expiry)
├── user_interface/UI-005.md   Login Form (widgets, validation rules)
├── data_entities/ENT-004.md   User entity (fields, constraints, relationships)
└── non_functional/NFR-002.md  Auth latency < 200ms, bcrypt hashing, OWASP compliance
```

Each element is a version-controlled Markdown file with YAML frontmatter —
diffable, mergeable, and connected via bidirectional traceability links.

---

## Why Not Just Prompt an LLM Directly?

A raw LLM prompt produces superficial, flat requirements. Spec Editor's
multi-agent debate and methodology-driven structure produce deeply
connected specifications — much better than what any single LLM prompt
can achieve.

| What happens with raw LLM | What spec-editor does |
|---|---|
| Single perspective | Multi-agent debate with structured rounds |
| No adversarial review | Agents challenge each other — edge cases, contradictions caught |
| Freeform output | Methodology-driven: modules, scenarios, UI, data, NFR, metrics |
| No persistent memory | **Full project memory** — every decision, requirement, and relationship is versioned in Git |

---

## Quick Start

<!-- @implements COM-613 -->
<!-- @implements COM-2391 -->
<!-- @implements COM-598 -->

```bash
pip install spec-editor

# 1. Create a project with example specification
spec-editor init -p my-project --with-example
cd my-project
spec-editor ui                # prints its address and opens your browser
spec-editor account status    # check connected provider and quota windows

# 2. Analyse a source using your configured provider
spec-editor source add --file source/readme.md
spec-editor source list        # sources with id, title, status, tags

# or add one element by hand via ops; prints "<id> <path>"
spec-editor ops element add --type module --title "Order Export" --check "pytest tests -q"

# 3. Connect to your AI coding agent
spec-editor mcp &             # start MCP server in background
# Add the MCP config to your agent (see below)

# 4. Export and validate
spec-editor export -f html    # styled HTML report
spec-editor export -f srs     # IEEE 830 Markdown
spec-editor validate          # check methodology compliance
```

Configure your provider in `local.yaml` before adding and analysing a source
(see [Configuration](#configuration)). `source add` starts the analysis, which writes elements and
links to the model in `aspects/` and sends questions to the Inbox. Every source
added by any path (CLI, channels, web UI, MCP) is analysed the same way; there is
no per-source command.

With the [commercial plugin](https://spec-editor.com), describe accounts in the
project's `local.yaml`, log in with that account, then run
`spec-editor agents start`.

---

## Use an AI subscription locally (Recommended)

**Recommended usage is on a local AI subscription** — tested with **Claude Opus 5.5**, **Gemini Neon**, and **OpenAI Astra** via `claude-code`, `gemini-subscription`, and `chatgpt-subscription`. No paid API keys are required.

### ChatGPT subscription (`chatgpt-subscription`)

Eligible accounts can authorize Spec Editor to use their ChatGPT plan without
an API key. This is a separate connection from your Codex login:

```bash
spec-editor account login --account main
spec-editor account status --account main --models
spec-editor account status --account main --probe   # small live tool round trip; uses plan allowance
```

Add and probe an account of any provider (claude-code, codex, chatgpt-subscription,
gemini-subscription, litellm, ollama) with its MCP connection in one step; all
configured accounts are listed by `spec-editor account status --all`:

```bash
spec-editor account setup main --provider chatgpt-subscription -p .
```

Use an available model ID from `spec-editor account status --models` in `local.yaml`:

```yaml
llm:
  provider: chatgpt-subscription
  model: gpt-6.1-sol
  account_id: main
```

For routing through [the commercial plugin](https://spec-editor.com), merge [the example model registry](data/chatgpt.models.example.yaml)
into `config/llm.models.yaml`, add a pool record under `llm.models` with
`account_id: main`, `provider: chatgpt-subscription`, and the model ID, and set
`llm.default_provider.provider: chatgpt-subscription`. Explicit role profiles
in `agents.yaml` must refer to the new model registry ID. One ChatGPT account
is sufficient; Claude accounts are not required for an OpenAI-only pool.

For coding tasks, install Codex CLI with app-server support and set
`coding.backend: chatgpt-subscription` and `coding.account_id: main`. With a
role profile from the commercial plugin, select the model through `roles.coding.llm` in `agents.yaml`;
otherwise set `coding.model` to the selected model. Do not set both: the role
router rejects duplicate model settings. The adapter uses the configured code repository,
an isolated Codex configuration, the project's read-only MCP tools, a workspace
write sandbox with no shell network access, and no interactive approvals.
Start Spec Editor MCP before running coding tasks. Existing project verification
and task integration remain responsible for accepting the edits.

**Google Gemini subscription (via Antigravity CLI).** Set `provider: gemini-subscription`
to drive the unmodified local `agy` binary under your own Google login (no API key,
no token handling by Spec Editor). Sign in once by running `agy`, then register and
check the connection:

```bash
spec-editor account setup gemini-main --provider gemini-subscription -p .
spec-editor account status --provider gemini-subscription
spec-editor account status --provider gemini-subscription --models
spec-editor account status --provider gemini-subscription --probe  # small live call; uses plan quota
```

By default only one Gemini account is active; any additional Gemini account added with
`account setup` is written with `disabled_until` set (multi-account routing remains
in code). See [data/gemini.models.example.yaml](data/gemini.models.example.yaml) for
`config/llm.models.yaml` records (`gemini-4-neon` with effort ladder `low`→`xhigh`,
`gemini-4-carbon`, plus `claude-opus-5-5` inside Antigravity for vision). Billing and
usage limits remain between you and Google.

Roles such as the analyst use the shared, permission-scoped MCP tool loop when
the caller does not supply its own tools. Coding applies the configured turn,
stall, repetition, refusal and internal cost limits, and installs and verifies
Spec Editor's own command-policy hook in the isolated Codex home before a turn
starts. Claude Code remains available through the same provider factory and
account pool; account selection stays within the selected provider.

After configuring the routes, `spec-editor agents start -p /path/to/project`
starts the control server and the separate coding/tester/devops execution loop.
When using a pinned runtime build, promote the updated provider code before
starting workers. An opt-in live check is available as
`scripts/check_chatgpt_subscription_live.py --coding-adapter --role-check --policy-check`.

OAuth records live under `~/.config/spec-editor/chatgpt/` with owner-only
permissions. `SPEC_EDITOR_CHATGPT_AUTH_DIR` can select another protected local
directory. Do not put tokens into project YAML. Use `spec-editor account logout
--account main` to revoke the connection. Subscription failures never trigger
an implicit paid API-key fallback; separately configured fallback routes still
follow your routing policy.

Subscription requests currently stream Responses with local history replay;
the route does not accept the common `temperature` or `max_tokens` controls.
Token usage is recorded, but subscription allowance percentages are unavailable
and internal cost estimates are not subscription charges.

This implementation supports local macOS/Linux installations. Hosted or paid
subscription sharing requires OpenAI eligibility/approval and a separate
tenant-bound credential service; this local connection must not be shared
between hosted users. See the official [integration overview](https://developers.openai.com/siwc/token-sharing-open-source)
and [current protocol limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).

## Connect to AI Coding Assistants (MCP)

Spec Editor runs an MCP server for any MCP-compatible agent
(Zed, Cursor, Claude Code, Windsurf, etc.).

```bash
spec-editor mcp &   # start in background
```

Add to the workspace-root `.mcp.json` (git-ignored; the VS Code extension writes it for you):

```json
{
  "mcpServers": {
    "spec-editor": {
      "command": "spec-editor",
      "args": ["mcp", "-p", "/absolute/path/to/project"]
    }
  }
}
```

### What Your Agent Gets

| Tool | Description |
|------|-------------|
| `search_elements` | Full-text search across requirements |
| `read_element` | Read any specification element by ID |
| `list_all_elements` | Browse entire specification |
| `run_validate` / `run_metrics` | Check methodology compliance / compute spec metrics |
| `changeset_get` / `element_at` / `element_versions` | Diff and version history for any element |

Full tool list: [docs/MCP.md](docs/MCP.md). Plugins can add further
tools on top of these.

Add `@implements("REQ-ID")` decorators to your code, then run
`spec-editor ops context --file <path>` to pull the linked requirements into
context — a fast way to trace a bug back to the spec element it was built
to satisfy.

Full API reference: [docs/MCP.md](docs/MCP.md)

---

## VS Code Extension

The **VS Code extension is tested and ready** (primary IDE integration; JetBrains and Zed packages are also built with releases).

Install from the `.vsix` bundled with the `spec-editor` Python package (requires VS Code's `code` CLI on `PATH`; interactive `spec-editor init` also offers to install or upgrade it automatically):

```bash
spec-editor vscode install
spec-editor vscode status
```

Or install a downloaded release `.vsix` explicitly from GitHub Releases (or via the VS Code Extensions view → **Install from VSIX…**):

```bash
spec-editor vscode install --vsix /path/to/spec-editor-vscode-2.2.0.vsix
```

**What you get:**
- **Tree view** — browse aspects and all spec elements
- **Validation panel** — see errors and warnings inline as you work
- **Mermaid diagrams** — visualize relationships between elements

The extension automatically connects to the MCP server started by `spec-editor mcp`.

---

## Web UI

Launch a browser-based interface to explore your specification visually:

```bash
spec-editor ui [-p PATH] [--port PORT] [--no-open]
```

It attaches to the project's MCP server (or starts one), serves the built
frontend on `127.0.0.1` at the web port of the project's registry record, prints the URL and opens the browser
(`--no-open` only prints it). Ctrl-C stops both servers.

There is no `make web` target; `spec-editor ui` is the way to serve the
built frontend.

Ideal for team reviews, stakeholder walkthroughs, and non-technical users.
A web-cloud version is coming!

**What's in it:** a left sidebar with a **Reqs** tab — the element tree,
following whichever aspect chip you clicked, with a filter box and an
"Only this aspect" toggle — and an **Agents** tab. A grouped view
switcher covers the **Spec** views (Diagram, Trace map) and the
**Agents** views (Agents, Runs, Prompts), each reachable via a
`?view=<mode>` link you can bookmark or share. The Diagram view pans,
zooms (toolbar or scroll wheel), and drills into an element's own
sub-diagram on double click. The Agents view's inspector is tabbed:
**Chat** with an agent directly from the browser, **Tasks**/**Log** to
see what it's working on and what it actually did, **Questions** to
answer what it's asked you. And you can create, edit, and delete
elements — and edit their relationships — from the UI itself, no editor
required.

A commercial plugin can add further tabs and view groups on top of this —
see [Commercial Plugin](#commercial-plugin) below.

---

## How It Works

```
┌──────────────────────────────────────────────────────────────┐
│                     SPEC EDITOR                              │
│                                                              │
│  SOURCE DOCUMENTS                                            │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐                      │
│  │ PDF/TXT  │ │ Telegram │ │  Voice   │  ...                 │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘                      │
│       │             │            │                            │
│       ▼             ▼            ▼                            │
│  ┌─────────────────────────────────────┐                     │
│  │        Ingestion Pipeline           │                     │
│  │  PDF → text, spam filter, SRC gen   │                     │
│  └─────────────────┬───────────────────┘                     │
│                    ▼                                          │
│  ┌─────────────────────────────────────┐                     │
│  │        AGENT DIALOGUE               │                     │
│  │  ┌──────────┐  ┌──────────┐         │                     │
│  │  │ Agent 1  │  │ Agent 2  │  +Orch  │                     │
│  │  │ modules  │  │scenarios │         │                     │
│  │  └────┬─────┘  └────┬─────┘         │                     │
│  │       │   debate    │               │                     │
│  │       ▼             ▼               │                     │
│  │  ┌─────────────────────────────┐    │                     │
│  │  │  Skill-based helpers        │    │                     │
│  │  │  scenario_decomposer,       │    │                     │
│  │  │  ui_navigator, metrics_linker   │                     │
│  │  └─────────────────────────────┘    │                     │
│  └─────────────────┬───────────────────┘                     │
│                    ▼                                          │
│  ┌─────────────────────────────────────┐                     │
│  │         SPECIFICATION               │                     │
│  │  aspects/modules/    MOD-001.md     │                     │
│  │  aspects/scenarios/  SCN-001.md     │                     │
│  │  aspects/entities/   ENT-001.md     │                     │
│  └──────────────────┬──────────────────┘                     │
│                     ▼                                        │
│  ┌──────────────────────────────────────┐                    │
│  │           MCP SERVER                  │                    │
│  │  102+ tools — read_element,           │                    │
│  │  search_elements, run_validate,      │                    │
│  │  changeset_get, ...                   │                    │
│  └──────────────────┬───────────────────┘                    │
│                     ▼                                        │
│  ┌──────────────────────────────────────┐                    │
│  │     AI CODING AGENTS                  │                    │
│  │  Claude Code · Cursor · Zed · ...    │                    │
│  │  Code with full spec context          │                    │
│  └──────────────────┬───────────────────┘                    │
│                     ▼                                        │
│  ┌──────────────────────────────────────┐                    │
│  │    VS CODE EXTENSION + WEB UI        │                    │
│  │  Tree view · Diagrams · Validation   │                    │
│  │  Browser UI for non-technical users  │                    │
│  └──────────────────────────────────────┘                    │
└──────────────────────────────────────────────────────────────┘

```

### Key Features

| Feature | Description |
|---------|-------------|
| **Multi-agent dialogue** | 2 agents + orchestrator debate requirements in structured rounds |
| **Pluggable methodologies** | Define any set of aspects, relationships, and agent skills in YAML — not locked into one framework |
| **Skill-based helpers** | Agents spawn specialised helpers: scenario decomposer, UI navigator, metrics linker |
| **Architectural codegen** | Generates code following patterns: hexagonal, DDD, clean architecture, MVC |
| **MCP server** | 102+ tools — connect to Claude Code, Cursor, Zed for context-aware code generation and specification access |
| **Export formats** | SRS (IEEE 830), TRLC (BMW), OpenAPI 3.0, Jira CSV, styled HTML |
| **Git-native** | Everything is Markdown + YAML in git — version, diff, merge, blame |
| **Rust native core** | Hot-path crates in `crates/`: `se-model-index`, `tracestorage`, `se-loop`, `se-server`, `viz-core`, and `se-core-py` PyO3 bindings |
| **Multi-language `@implements` SDKs** | Thin runtime tracing SDKs for Python, TypeScript/JavaScript, Rust, Go, Java, and C# with zero-overhead no-op fallback |
| **Pluggable subsystems** | Swappable backends for ingestion, visualization, storage, secrets, events, auth, and notifications |

---

## Multi-Language Tracing SDKs

Thin, non-blocking runtime tracing SDKs emit canonical `@implements` operation events into Spec Editor's trace store when attached (via `SPEC_EDITOR_RECEIVER_URL` or `runtime/tracestorage/receiver.json`), and degrade to a safe zero-overhead no-op fallback when unattached — never crashing or blocking host apps:

| Language | Package / Path |
|----------|----------------|
| **Python** | `src/tracing.py` (`@implements` decorator & trace helpers) |
| **TypeScript / JavaScript** | [`packages/sdk-ts/`](packages/sdk-ts/) |
| **Rust** | [`crates/se-trace-sdk/`](crates/se-trace-sdk/) |
| **Go** | [`packages/sdk-go/`](packages/sdk-go/) |
| **Java** | [`packages/sdk-java/`](packages/sdk-java/) |
| **C#** | [`packages/sdk-csharp/`](packages/sdk-csharp/) |

---

## Supported Methodologies

Specifications follow a **methodology** — a YAML-defined structure of aspects,
element types, cross-aspect relationships, and agent skills. Create your own
or use the built-in ones:

| Methodology | What it generates | Status |
|-------------|-------------------|--------|
| **software** *(alias: `waterfall`)* | Full software spec: modules, scenarios, UI, entities, non-functional, implementation, metrics, sources | ✅ Bundled (default) |
| **lean** | Lightweight 4-aspect backlog: backlog, sources, implementation, metrics | ✅ Bundled |
| **agile** | Sprint backlog: epics → user stories → acceptance criteria + Jira CSV | 🔜 Coming |
| **scrum** | Agile + sprints (goal, capacity, focus factor, velocity, DoD) | 🔜 Coming |
| **kanban** | Agile + workflow stages (WIP limits, cycle time, throughput) | 🔜 Coming |
| **api-first** | OpenAPI 3.0 contract (service → endpoint → schema + auth) | 🔜 Coming |

Create your own methodology in YAML — define aspects, element types,
cross-aspect relationships, and agent skills. See `data/methodologies/software.yaml`
for the default 8-aspect software example (`waterfall` remains available as an alias).

### Reverse Engineering

<!-- @implements COM-2018 -->
Already have code but no spec? Reengineering of an existing code project is part
of the free version. `spec-editor init` creates the project, then
`spec-editor reengineer` builds the model from the code:

```bash
spec-editor init
spec-editor reengineer
```

`spec-editor init` gives you a valid empty model, so you can also fill it by hand
(`spec-editor validate` checks it as you go).

Supported languages: Python, TypeScript, JavaScript, Go, Java, Kotlin, Rust.

The commercial plugin adds the next step: the delivery of changes through the
pipeline.

---

## CLI Commands

Commands are organized into four primary groups (`spec-editor --help`). Pass `spec-editor --all-commands` to view operator and deprecated commands as well.

```bash
# Project
spec-editor init -p ./my-project             # Initialize project (--with-example for sample data)
spec-editor start                            # Start full stack: MCP, web UI, delivery engine & workers (--all / --no-ui / --dry-run)
spec-editor stop                             # Stop full stack gracefully (--cut / --force / --no-ui / --all)
spec-editor account setup main --provider chatgpt-subscription -p ./my-project
spec-editor account login --account main     # Authorize a subscription connection
spec-editor account logout --account main    # Revoke a subscription connection
spec-editor account list -p ./my-project     # List configured accounts and enabled/disabled state
spec-editor account enable <id>              # Re-enable a disabled provider account
spec-editor account disable <id>             # Disable a provider account (excludes it from routing)
spec-editor account status -p ./my-project   # Active provider & quota (--all / --models / --probe)
spec-editor ui -p ./my-project               # Start web UI on 127.0.0.1 (--port / --no-open)
spec-editor status -p ./my-project           # Summary counts & connectivity metrics
spec-editor validate -p ./my-project         # Validate specification & code links
spec-editor update                           # Update spec-editor to the newer release

# Agents
spec-editor agents start -p ./my-project     # Start execution contour and workers (alias; prefer top-level `spec-editor start`)
spec-editor agents status -p ./my-project    # Contours, roles, slots busy/total, active tasks
spec-editor agents slots -p ./my-project     # Slot pool summary per role
spec-editor agents restart -p ./my-project   # Drain with SIGTERM and restart
spec-editor agents stop -p ./my-project      # Graceful stop (runs in flight finish; prefer top-level `spec-editor stop`)
spec-editor agents cancel -p ./my-project    # Remove a refused/stuck task
spec-editor questions list -p ./my-project   # List open agent questions
spec-editor questions answer -p ./my-project # Answer an open agent question
spec-editor reengineer -p ./my-project       # Model an existing codebase and wait

# Sources
spec-editor source add --file FILE -p ./my-project   # Add from file, inline text, or channel
spec-editor source list -p ./my-project              # List sources (id, title, status, tags)
spec-editor source import -p ./my-project            # Import OpenSLO file or OpenSpec folder
spec-editor source sync -p ./my-project              # Bidirectional sync with tracker channels

# Export & integration
spec-editor diff -p ./my-project --run RUN_ID        # Show a ChangeSet (--run/--change/--element/--since)
spec-editor export -p ./my-project -f html           # Export HTML / SRS / TRLC / OpenAPI / Jira / Compliance
spec-editor impact -p ./my-project --since HEAD~1    # Model elements whose code changed since rev
spec-editor mcp -p ./my-project                      # Start MCP server (stdio / json-rpc)
spec-editor mcp install --client deepseek-harness -p ./my-project
```

**Operator & inspection commands** (see `spec-editor ops --help` and `spec-editor --all-commands`):
- `spec-editor ops <cmd>`: `adaptation`, `context`, `element`, `gate`, `log`, `memory`, `profile`, `stats`, `trace`.
- Additional operator commands: `coverage`, `plugins`, `vscode`, `widget`, `methodology`, `migrate`, `config`, `code`, `build`, `deploy-record`, `license`, `propose-starting-kpis`.
- **Deprecated flat commands** (`element`, `context`, `gate`, `log`, `memory`, `profile`, `stats`, `trace`, `adaptation`, `view`, `demo`) now live under `spec-editor ops <cmd>`, `spec-editor ui`, and `spec-editor init -p my-project --with-example`.

Running `spec-editor` with no command opens the CLI menu (`--no-menu` prints the
usage text instead). Gate modes (auto, consensus, human) set how each stage is
approved; the duty coordinator proposes remedies for stuck work
(docs/OPERATOR_ON_DUTY.md); the Atlas is the embedded map view in the web UI
(`view=atlas`, docs/ARCHITECTURE.md).

A commercial plugin extends the core beyond the requirements model; the
extension points are documented in docs/PLUGINS.md.

---

## Diff, versions, and roles

Every element write is content-addressed, and the same `ChangeSet` /
`DiffPanel` shows up wherever "what changed" matters — a run's own result,
an element's full version history, or a spec-wide window of activity.

- **Diff everywhere** — `spec-editor diff --run/--change/--element/--since`,
  read-only MCP `changeset_get`/`element_at`/`element_versions`, and the
  frontend `DiffPanel` wired into Runs and Trace map; in VS Code, "Show
  changes"/"Show History" open a native `vscode.diff`.
- **Roles from the methodology** — `methodology.yaml` can declare `roles:`
  (name/skills/aspects/llm_profile); the analysis-agent registry becomes
  the union of methodology roles and `agents.yaml: roles:` overrides.
- **e2e-kit and scenario videos** — `packages/e2e` records Playwright
  scenarios as mp4s (see `packages/e2e/SCENARIOS.md`) alongside the checks
  that prove the same pass.

**Run on your Claude Code subscription.** The `claude-code` LLM provider
shells out to your locally installed `claude` CLI, authenticated by
`claude login`, no API key needed (see Configuration below).

---

## Configuration

For everyday use, **subscription providers are recommended** (`claude-code`, `gemini-subscription`, `chatgpt-subscription` — tested with Claude Opus 5.5, Gemini Neon, and OpenAI Astra). API-key providers (`deepseek`, `openai`, `anthropic`) are also supported in `agents.yaml`:

```yaml
agents:
  agent_1:
    provider: deepseek     # or openai, anthropic
    model: deepseek/deepseek-reasoner
    temperature: 0.7
  agent_2:
    provider: deepseek
    model: deepseek/deepseek-reasoner
    temperature: 0.7
  orchestrator:
    provider: deepseek
    model: deepseek/deepseek-reasoner
```

More configuration options are available through the VS Code extension:
`Ctrl+Shift+P` → type `Spec Editor` to access settings, project switching,
and MCP controls.

**Run on your Claude Code subscription.** No API key? Set
`provider: claude-code` instead — it runs your locally installed `claude`
CLI headless, authenticated by `claude login`:

```yaml
agents:
  agent_1:
    provider: claude-code
    model: opus       # or: sonnet, fable, haiku — see `claude --help`
```

`spec-editor init` skips the API-key prompt for this provider. Details and
limits: [docs/FAQ.md](docs/FAQ.md), "Can I use my Claude Code subscription
instead of API keys?".

**OpenAI-compatible API.** Off by default. Set
`SPEC_EDITOR__OPENAI_API__ENABLED=true` to serve `/v1/chat/completions` and
`/v1/models` for external chat clients (e.g. Open WebUI); the agent
registry defaults to `["spec-editor"]` and can be overridden with
`SPEC_EDITOR__OPENAI_API__AGENTS='["spec-editor"]'`. While disabled, both
endpoints answer 404.

---

## Contributing

Prompts are the engine of Spec Editor. Better prompts = better specifications.

- **Language packs** — translations for EN, RU, DE, ES, FR, ID, KO, PT, TR, ZH. Missing your language? Add `data/prompts/xx.yaml` (and optionally `data/methodologies/waterfall-xx.yaml`) and open a PR.
- **LLM-specific tuning** — DeepSeek, GPT-4, Claude each respond differently. Share your tuned prompts.
- **Few-shot examples** — help us add domain-specific examples.

Got ideas? **Open an issue** or **submit a PR** — we review everything.

---

## Process profiling

Use `spec-editor ops profile targets` to list spec-editor processes, then capture
one with `spec-editor ops profile capture --pid PID --mode cpu --duration 30`.
Use `--mode gil` to sample threads holding Python's GIL. Captures and JSON
metadata are stored under `.spec-editor/profiles/` in the project and can be
opened as a Speedscope profile. On Linux, `py-spy` may need ptrace permission;
when attach is denied, retry the capture with `sudo spec-editor ops profile
capture --pid PID`.

---

## Claude Code Plugin

<!-- @implements COM-2051.document_plugin_install -->

This repository is also a Claude Code plugin (`.claude-plugin/plugin.json`)
that gives Claude access to read, write and validate the project model over
MCP. It includes the `check-traceability` and `write-source` skills.

**Install** from this repository's `spec-editor` marketplace. Requires
Claude Code and [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
(`uvx` on your PATH). Open Claude Code in an initialized Spec Editor project.

```bash
claude plugin marketplace add spec-editor/spec-editor
claude plugin install spec-editor@spec-editor
```

**What the plugin runs.** Claude Code uses the launcher in `.mcp.json` to
start the local MCP server with an exact package version:

```bash
uvx --from spec-editor==2.2.0 spec-editor mcp -p "${CLAUDE_PROJECT_DIR}"
```

`${CLAUDE_PROJECT_DIR}` is the project directory supplied by Claude Code.
The server reads and writes that project's model and runs model validation
and traceability checks when its MCP tools are called. The bundled skills
are Markdown instructions: `check-traceability` asks Claude to check and
link existing elements; `write-source` asks it to record a request as a
source and derive linked specification elements. They contain no executable
scripts or hooks. The server also loads separately installed Spec Editor
extensions for the project.

**What it sends.** Claude Code sends MCP requests and tool arguments
(such as request text, element IDs and paths) to the local server over
stdin. The server returns tool results over stdout, including requested
model/source text, file paths, relationships and validation findings.
Claude Code can send these results to Claude's model service as conversation
context under your Claude Code settings. The bundled stdio configuration
specifies no HTTP listener or telemetry endpoint. Additional Spec Editor
extensions and provider calls can send data to services configured for the
project.

**What it fetches.** The install commands fetch the marketplace and plugin
files from `spec-editor/spec-editor` on GitHub. At launch, `uvx` fetches
`spec-editor==2.2.0` and its dependencies from PyPI (or your configured Python
package index) when they are absent from its cache. It may also download a
compatible Python interpreter if one is unavailable locally.

**Offline submission check.** From the repository root, run:

```bash
python3 scripts/check_plugin_submission.py
```

This requires non-empty manifest fields (`name`, `version`, `description`,
`license`, `homepage` and `repository`), rejects `http://localhost` URLs,
requires an exact launcher version, and rejects binary files, minified code
and files over 256 KiB in `.claude-plugin/`, `.mcp.json` and the declared
skills folder. Exactly 256 KiB is allowed. It prints findings and exits
non-zero if any are found, or exits 0 with no findings. It does not install
or fetch anything.

---

## DeepSeek Harness Plugin

Spec Editor also includes a plugin bundle for [DeepSeek Harness (`dsh`)](https://github.com/deepseek-ai/deepseek-harness) in [`packages/dsh-plugin/`](packages/dsh-plugin/README.md) (`dsh-plugin-spec-editor`), bundling the `@deepseek-ai/dsh-mcp-client` bridge together with the `write-source` and `check-traceability` skills.

**Install the full bundle into a `dsh` profile:**

```bash
dsh plugin --profile desktop add /path/to/spec-editor/packages/dsh-plugin
```

**Or install MCP client configuration directly via the CLI:**

```bash
spec-editor mcp install --client deepseek-harness -p /path/to/your/project
```

See [`packages/dsh-plugin/README.md`](packages/dsh-plugin/README.md) for `cordis.patch.yml` / Streamable HTTP options, and [`packages/antigravity-plugin/README.md`](packages/antigravity-plugin/README.md) for the sibling Antigravity plugin bundle.

---

## Commercial Plugin

A commercial plugin extends the core beyond the requirements model —
through the same extension points described in
[docs/PLUGINS.md](docs/PLUGINS.md). The OSS core never imports plugin
code directly; it works standalone as a requirements and methodology tool
with or without it.

**More features:** see [spec-editor.com](https://spec-editor.com) for what
the plugin adds and how to get it.

See the [licence guide](docs/LICENCE.md) for buying, installing, activating and
checking the [commercial plugin](https://spec-editor.com) on macOS, Linux,
Windows and on-premise.

---

## Documentation

- [Quickstart](docs/QUICKSTART.md) — 5-minute setup
- [Upgrading from 0.2.x to 2.0](docs/MIGRATION-1.4.md) — migrating an existing 0.2.x project
- [Architecture](docs/ARCHITECTURE.md) — pipeline, components, CLI reference
- [Duty coordinator](docs/OPERATOR_ON_DUTY.md) — resident operator remedies
- [Plugins](docs/PLUGINS.md) — the plugin extension points (e.g. the commercial plugin)
- [Commercial plugin licence](docs/LICENCE.md) — purchase, installation, activation and status
- [MCP API Reference](docs/MCP.md) — MCP server tools
- [Extension Integration](docs/EXTENSION_INTEGRATION.md) — VS Code + MCP setup
- [e2e Scenarios](packages/e2e/SCENARIOS.md) — Playwright scenario suite + demo videos
- [Contributing Prompts](docs/CONTRIBUTING_PROMPTS.md) — how to improve agent quality
- [CONTRIBUTING.md](CONTRIBUTING.md) — code contributions
- [CHANGELOG.md](CHANGELOG.md) — release history

---

## License

Apache 2.0 — see [LICENSE](LICENSE).
