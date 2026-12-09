# GrokBuild Adapter (CLI & IDE)

Generate ready-to-use config files in your workspace:

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init grokbuild
```

## 1. GrokBuild CLI (`~/.grok/config.toml`)

Append the generated `.grok/truth-gate.config.toml` to `~/.grok/config.toml`:

```toml
[mcp_servers.truth-gate]
command = "python3"
args = ["-m", "truth_gate.mcp_server", "--workspace", "/path/to/your/project"]
env = { PYTHONPATH = "/path/to/truth-gate" }
enabled = true
startup_timeout_sec = 30
tool_timeout_sec = 120
```

## 2. GrokBuild IDE (`.cursor/mcp.json`)

The `init grokbuild` command also writes `.cursor/mcp.json` for project-scoped IDE sessions:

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
