# Spec Editor Plugin for Antigravity (`agy`)

Specification-driven development for Antigravity: exposes the `spec-editor` MCP server, methodology rules, and synchronized skills (`write-source`, `check-traceability`).

## Installation

### From GitHub (bundle: MCP + rules + skills)

```bash
agy plugin install https://github.com/spec-editor/spec-editor/tree/main/packages/antigravity-plugin
```

### MCP-only into your machine configuration

```bash
spec-editor mcp install --client antigravity -p /path/to/your/project
```

### Streamable HTTP (optional, faster when `spec-editor` server is running)

Replace the `mcp_config.json` entry with:

```json
{
  "mcpServers": {
    "spec-editor": {
      "url": "http://127.0.0.1:8088/mcp"
    }
  }
}
```
