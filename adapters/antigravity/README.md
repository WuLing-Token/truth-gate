# Antigravity Adapter (IDE, CLI, App & Python SDK)

## 1. Workspace or Global `mcp_config.json`

Generate `.agents/mcp_config.json` in your workspace:

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init antigravity
```

Antigravity loads MCP servers from:
- Workspace scope: `<workspace>/.agents/mcp_config.json`
- Global scope: `~/.gemini/config/mcp_config.json`

Config format:

```json
{
  "mcpServers": {
    "truth-gate": {
      "command": "python3",
      "args": ["-m", "truth_gate.mcp_server", "--workspace", "/path/to/your/project"],
      "env": {
        "PYTHONPATH": "/path/to/truth-gate"
      }
    }
  }
}
```

Or connect over Streamable HTTP via `serverUrl`:

```json
{
  "mcpServers": {
    "truth-gate": {
      "serverUrl": "http://127.0.0.1:8765/mcp"
    }
  }
}
```

## 2. Antigravity Python SDK

```python
from google.antigravity import Agent, LocalAgentConfig, types

truth_gate_server = types.McpStdioServer(
    name="truth_gate",
    command="python3",
    args=["-m", "truth_gate.mcp_server", "--workspace", "/path/to/your/project"],
    env={"PYTHONPATH": "/path/to/truth-gate"},
)

config = LocalAgentConfig(mcp_servers=[truth_gate_server])
```
