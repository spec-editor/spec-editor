# Spec Editor Plugin for DeepSeek Harness (`dsh`)

Bundles the `@deepseek-ai/dsh-mcp-client` bridge configuration for Spec Editor and registers Spec Editor's methodology skills (`write-source`, `check-traceability`) via `@deepseek-ai/dsh-skill-filesystem`.

## Installation

### Install plugin bundle into a DeepSeek Harness profile

```bash
dsh plugin --profile web add dsh-plugin-spec-editor
```

Or install directly from this monorepo directory / GitHub:

```bash
dsh plugin --profile desktop add /path/to/spec-editor/packages/dsh-plugin
```

### MCP-only into your profile `cordis.patch.yml`

```bash
DSH_PROFILE=web spec-editor mcp install --client deepseek-harness -p /path/to/your/project
```

### Streamable HTTP override (`cordis.patch.yml`)

```yaml
- id: spec-editor-mcp
  name: '@deepseek-ai/dsh-mcp-client'
  config:
    transport: streamable-http
    serverName: spec-editor
    url: http://127.0.0.1:8088/mcp
    failOnStartupError: false
```
