# truth-gate

English | [简体中文](README.zh-CN.md)

[![CI](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A local verification gate and MCP server for coding agents. It checks claims in a draft response against your actual workspace before the agent replies, and blocks anything that lacks local proof.

Pure Python 3.11+ standard library. Zero runtime dependencies.

## What gets checked

1. **Test / build / lint / typecheck receipts**  
   Commands run through `truth_gate_run_command` record their exit code and a SHA-256 fingerprint of the workspace. If any file changes after a passing run, that receipt is marked `STALE_RECEIPT` and blocked until re-run.
2. **File paths, line numbers, and symbols**  
   Verifies referenced paths exist inside the workspace, line ranges are in bounds, and cited symbols exist (via `ast` for Python, declaration/token matching for JS/TS/Go/Rust/etc.).
3. **Git diff consistency**  
   Cross-checks "fixed / modified / added / deleted" claims against `git status`, `git diff`, and an optional `base_ref..HEAD`. Symbol-level checks inspect Python AST line spans and changed diff lines only, not unchanged context lines.
4. **Local scripts, packages, and env vars**  
   Reads `package.json`, `pyproject.toml`, `requirements.txt`, `Makefile`, `.env` / process env keys, and `PATH` executables to catch nonexistent scripts, packages, or variables.

## Example gate output

When an agent tries to say `"All tests passed; fixed verify_token in src/auth.py"` without running tests or touching `verify_token`:

```json
{
  "decision": "BLOCKED",
  "allowed": false,
  "policy": "STRICT_BLOCK",
  "failed_count": 2,
  "findings": [
    {
      "dimension": "command_receipt",
      "status": "FAIL",
      "code": "MISSING_RECEIPT",
      "message": "No execution receipt found for 'test' claim: 'All tests passed'."
    },
    {
      "dimension": "diff_consistency",
      "status": "FAIL",
      "code": "UNMODIFIED_FILE",
      "message": "Claimed 'src/auth.py' was fixed, but git diff shows it is untouched."
    }
  ],
  "missing_evidence": [
    {
      "code": "MISSING_RECEIPT",
      "suggested_tool": "truth_gate_run_command",
      "suggested_args": { "command": "pytest", "category": "test" }
    }
  ],
  "gate_token": null
}
```

Once the edit lands and tests pass on the current workspace state, `truth_gate_verify_response` returns `"decision": "APPROVED"` with a short `gate_token` bound to that workspace fingerprint.

## Supported hosts

| Host | Transport | Config / Integration | Adapter Guide |
| :--- | :--- | :--- | :--- |
| **ChatGPT** (Codex CLI & Connectors) | `stdio` / `http` | `~/.codex/config.toml` + `POST /mcp` | [adapters/chatgpt](adapters/chatgpt/README.md) |
| **Claude** (Claude Code & Desktop) | `stdio` | `.mcp.json` + optional `Stop` hook | [adapters/claude](adapters/claude/README.md) |
| **Antigravity** (IDE, CLI & SDK) | `stdio` / `http` | `.agents/mcp_config.json` / `McpStdioServer` | [adapters/antigravity](adapters/antigravity/README.md) |
| **GrokBuild** (CLI & IDE) | `stdio` | `~/.grok/config.toml` / `.cursor/mcp.json` | [adapters/grokbuild](adapters/grokbuild/README.md) |

Generate ready-to-use config files for any target workspace in one command:

```bash
python3 -m truth_gate.cli --workspace /path/to/your/project init claude
python3 -m truth_gate.cli --workspace /path/to/your/project init chatgpt
python3 -m truth_gate.cli --workspace /path/to/your/project init antigravity
python3 -m truth_gate.cli --workspace /path/to/your/project init grokbuild
```

For hosts that connect over Streamable HTTP (such as ChatGPT Connectors or Antigravity `serverUrl`):

```bash
python3 -m truth_gate.mcp_server \
  --workspace /path/to/your/project \
  --transport http \
  --host 127.0.0.1 \
  --port 8765 \
  --auth-token "your-secret-token"
```

## MCP tools

- `truth_gate_run_command` — run a shell command in the workspace and save a fingerprinted receipt
- `truth_gate_verify_response` — verify a draft response (returns `APPROVED` + `gate_token`, or `BLOCKED` + `missing_evidence`)
- `truth_gate_check_references` — batch-check file paths, line ranges, and symbols
- `truth_gate_ledger_status` — show saved receipts (`fresh` / `stale_reason`) and dirty git files
- `truth_gate_clear_ledger` — clear the current session ledger

## CLI

```bash
python3 -m truth_gate.cli --workspace . run "pytest" --category test
python3 -m truth_gate.cli --workspace . verify --text "All tests passed; updated src/auth.py."
python3 -m truth_gate.cli --workspace . status
```

## Tests

```bash
python3 -W default -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
