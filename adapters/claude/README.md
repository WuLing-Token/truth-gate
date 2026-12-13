# Claude Adapter (Claude Code & Claude Desktop)

## Claude Code (project scope)

Generate `.mcp.json`, hook config, and rule snippet directly in your project:

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init claude
```

Or register via CLI:

```bash
claude mcp add --scope project truth-gate \
  -e PYTHONPATH=/path/to/truth-gate \
  -- python3 -m truth_gate.mcp_server --workspace .
```

### Optional: hard Stop Hook

To enforce `truth-gate` even if the model forgets to call `truth_gate_verify_response`, merge `.claude/truth-gate-hooks.json` into your project's `.claude/settings.json`:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"/path/to/truth-gate/adapters/claude/stop_hook.py\" --workspace \".\""
          }
        ]
      }
    ]
  }
}
```

The hook verifies each new draft, including continuations with `stop_hook_active=true`.
That flag does not mean the evidence passed. Claude Code applies its own Stop-hook
continuation limit; a host override, disabled hook, or interrupted session cannot
be represented as Truth-Gate approval. Check the gate verdict when enforcing an
external delivery policy.

If installed via `pip install -e .`, you can also invoke the bundled module directly:

```json
"command": "python3 -m truth_gate.claude_hook --workspace \".\""
```

## Claude Desktop

Add to `claude_desktop_config.json`:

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
