# FAQ

## General

### What does Spec Editor actually do?

It takes unstructured requirements (PDFs, text documents, chat logs) and
produces a structured, traceable specification with modules, scenarios,
data models, UI sections, and non-functional requirements. It uses multiple
AI agents in debate to catch edge cases and contradictions.

### How is this different from just prompting ChatGPT?

A single LLM prompt gives you flat, superficial output. Spec Editor runs
a multi-agent debate: two agents challenge each other's work, an orchestrator
moderates, and specialized helpers decompose scenarios, link metrics, and
navigate UI flows. The result is deeply connected — not just a list of bullets.

### How is this different from Jira / Confluence / Notion?

Those are *documentation* tools. Spec Editor is a *requirements engineering*
tool. It generates the structure, enforces methodology, and maintains
bidirectional traceability to code. You can export to Jira CSV — they
complement each other.

---

## Setup & Usage

### Do I need an API key?

Yes, for `spec-editor agents start`. Set `DEEPSEEK_API_KEY` in your `.env` file.
Get one at [platform.deepseek.com](https://platform.deepseek.com).

You can try `spec-editor demo` without an API key — it opens a
pre-generated example specification in your browser.

### What does it cost to run?

A typical `spec-editor agents start` costs $0.05–0.30 with DeepSeek Reasoner.
With GPT-4 it would be 3–5× more. Exact cost depends on the size of
your source documents and the number of dialogue rounds.

### Can I use OpenAI or Anthropic instead of DeepSeek?

Yes. Edit `agents.yaml`:

```yaml
agents:
  agent_1:
    provider: openai
    model: gpt-4o
  agent_2:
    provider: openai
    model: gpt-4o
  orchestrator:
    provider: openai
    model: gpt-4o
```

Set `OPENAI_API_KEY` in `.env`. Works with any OpenAI-compatible API.

### Can I use my Claude Code subscription instead of API keys?

Yes. Set `provider: claude-code` in `agents.yaml` (or `local.yaml`'s `llm:`
block) — it shells out to your locally installed `claude` CLI in headless
mode, authenticated with `claude login`, so no `ANTHROPIC_API_KEY` (or any
key) is needed:

```yaml
agents:
  agent_1:
    provider: claude-code
    model: opus       # or: sonnet, fable, haiku — see `claude --help`
  agent_2:
    provider: claude-code
    model: sonnet
```

`spec-editor init` skips the API-key question for this provider.

Limits to know about:

- **No tool calling.** Every call runs with the CLI's built-in tools
  disabled, so an agent using `claude-code` never calls functions — the
  analysis supervisor automatically runs in no-tools mode for it (same
  fallback every other non-tool-calling provider already uses).
- **No temperature/max_tokens control.** The CLI has no equivalent flags;
  both are silently ignored.
- **Cost is whatever the Claude Code CLI itself reports** for that call
  (its own `total_cost_usd`), not a metered invoice you can reconcile —
  see "How are LLM costs estimated, and can I trust the numbers?" below.
- **Your subscription's own rate limits apply** — spec-editor doesn't add
  or lift any.

### Can I use my Google Gemini subscription instead of API keys?

Yes. Set `provider: gemini-subscription` — Spec Editor launches the unmodified local
Antigravity CLI (`agy`) under your own Google login, so no API key is needed and
Spec Editor never reads or stores Google tokens:

1. Install the Antigravity CLI and sign in once by running `agy`.
2. Register the account and probe your project's MCP server:
   `spec-editor account setup gemini-main --provider gemini-subscription -p .`
3. Check status, quota windows, and available model slugs with:
   `spec-editor account status --provider gemini-subscription` and
   `spec-editor account models --provider gemini-subscription`.

Each role keeps the same MCP tool allowlist as on `claude-code` (the acceptance
judge remains single-turn without tools). By default one Gemini account is enabled
and any additional record is written parked (`disabled_until`); billing and plan
quotas remain directly between you and Google.

### Does it work offline?

Not yet for AI generation. The offline `.license` file validation
works without internet, but the agents need an LLM API.

---

## Features

### What programming languages does traceability support?

Python, TypeScript, JavaScript, Go, Java, Kotlin, Rust. Add
`@implements("REQ-ID")` decorators/annotations to link code to requirements.

### Can I create my own methodology?

Yes. Methodologies are YAML files defining aspects, element types,
and relationships. See `data/methodologies/waterfall.yaml` for the format.
Place custom methodologies in your project's `methodology.yaml`.

### Does it integrate with my IDE?

Yes, via MCP (Model Context Protocol). Spec Editor exposes 20+ tools
that any MCP-compatible agent can use: Claude Code, Cursor, Zed,
Windsurf, and others.

### Can it generate code?

It generates code *skeletons* from templates (SQLAlchemy models, FastAPI
routers, React components, pytest tests). It does NOT do AI code generation —
that's what your coding agent (Claude Code, Cursor, etc.) does, using
spec-editor's MCP tools for context.

---

## Troubleshooting

### "methodology.yaml not found"

Run `spec-editor init` first — it creates the project structure.

### "LLM request timed out"

The API request took too long. Try:
- Check your API key is valid
- Reduce the source document size
- Increase timeout: `SPEC_EDITOR__LLM_REQUEST_TIMEOUT=120`

### "No module named 'src.licensing.gumroad'"

This is expected in the OSS version. GumRoad license validation requires
the plugin. The Free tier uses offline or noop validation by default.

---

### How do I disable the journal or memory?

Set the environment variable `SPEC_EDITOR_JOURNAL=0` to disable the event
journal entirely, or `SPEC_EDITOR_MEMORY=0` to disable the memory layers
regardless of the configured backend. Both are read at the point of use, so
they take effect immediately — no config file change needed.

### How are LLM costs estimated, and can I trust the numbers?

`cost_usd` on `agent_stats`/journal events is computed by matching the
model id against `data/llm_prices.yaml` (glob patterns, first match wins),
optionally overridden per-project via `local.yaml: llm_prices:` or per-agent
via `agents.yaml`'s `llm.price:`. These are the best-known **public list
prices** at the time the table was written — they don't reflect volume
discounts, enterprise pricing, or promotions, and providers change prices
without notice. Treat them as a dashboard estimate, never as a substitute
for your provider's actual invoice.

---

## Diff & versions

### How do I see what an agent changed?

`spec-editor diff --run <run_id>` shows every element that run touched —
fields/attributes before→after, relationships added/removed, and a unified
diff of the body — because every element write is content-addressed
(`journal/blobs/`) and journaled with `before_hash`/`after_hash`. Scope to
a whole change instead of one run with `--change IMP-ID`, to one element's
full history with `--element ID`, or to a time window with `--since`. The
same data renders as a `DiffPanel` in the Runs and Trace map views — no
CLI needed if you're already in VS Code or the web UI.

### How do I record scenario videos?

`cd packages/e2e && ./run.sh --demo` runs the Playwright scenario suite
(`packages/e2e/SCENARIOS.md`) and records each scenario as it's checked,
landing mp4 + vertical mp4 + poster + `summary.md` under
`packages/e2e/runs/<timestamp>/` (`runs/latest` always points at the
newest). `./run.sh --demo --grep S1` films just one scenario; `./run.sh`
without `--demo` runs the same checks without recording.

## plugin

### What does the plugin add?

A commercial plugin that extends the core beyond the requirements model.
The extension points it uses are documented in [PLUGINS.md](PLUGINS.md);
the OSS core never imports it and works standalone without it.

## Web UI

### Where's the chat with an agent, and the task log?

Open the **Agents** view, select an agent, and use the inspector's tabs:
**Chat** sends a message through `spec_editor_system chat` (one stateless
LLM call per turn — the browser keeps the conversation in `localStorage`,
never in the journal); **Tasks** lists that agent's queued/running/done/
failed tasks; clicking one opens **Log**, that task's whole journal
timeline (its own run plus anything it delegated), with a calls/cost/
duration summary; **Questions** shows what it's asked you, answered
inline. The same three tabs are reachable straight from the left
sidebar's Agents tab — click a task or a question under an agent there
and the Agents view opens on the matching tab.
