# ChatGPT Adapter (Codex CLI & ChatGPT HTTP Connectors)

## 1. Codex CLI (local stdio)

Generate `.codex/truth-gate.config.toml` and `AGENTS.md` rule snippet:

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init chatgpt
```

Then append the generated block to `~/.codex/config.toml`:

```toml
[mcp_servers.truth-gate]
command = "python3"
args = ["-m", "truth_gate.mcp_server", "--workspace", "/path/to/your/project"]
env = { PYTHONPATH = "/path/to/truth-gate" }
```

And append `.codex/truth-gate-AGENTS.md` to your project's `AGENTS.md`.

## 2. ChatGPT Web / Desktop Connectors (Streamable HTTP)

ChatGPT Connectors talk to MCP servers over HTTP rather than local stdio. Start `truth-gate` in HTTP mode with a Bearer token:

```bash
PYTHONPATH=/path/to/truth-gate python3 -m truth_gate.mcp_server \
  --workspace /path/to/your/project \
  --transport http \
  --host 127.0.0.1 \
  --port 8765 \
  --auth-token "replace-with-a-random-secret"
```

- Health check: `GET http://127.0.0.1:8765/health`
- MCP JSON-RPC endpoint: `POST http://127.0.0.1:8765/mcp` with header `Authorization: Bearer <token>`

If connecting from ChatGPT Web, expose port `8765` through a local tunnel (such as `cloudflared` or `ngrok`) and register the tunnel's `/mcp` URL with the same Bearer token.
