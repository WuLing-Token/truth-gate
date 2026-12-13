# truth-gate

English | [简体中文](README.zh-CN.md)

[![CI](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml/badge.svg)](https://github.com/WuLing-Token/truth-gate/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A local verification gate and MCP server for coding agents. It checks claims in a draft response against your actual workspace before the agent replies, and blocks anything that lacks local proof.

Pure Python 3.11+ standard library. Zero runtime dependencies.

## Real Benchmark: Before vs. After (60 Scenarios)

| Metric | No Gate (Plain Agent) | Basic Script (`exit_code` / `is_file` / `git status`) | With **`truth-gate`** |
| :--- | :--- | :--- | :--- |
| **Hallucination / unverified-claim interception (40 flawed drafts)** | `0.0%` (0/40) | `22.5%` (9/40) | **`87.5%`** (35/40) |
| **Unverified-claim slip-through rate (lower is better)** | `100.0%` | `77.5%` | **`12.5%`** (-87.5 pts) |
| ↳ Dim 1: Stale / missing / bypassed test & build claims | `0.0%` (0/10) | `20.0%` (2/10) | **`90.0%`** (9/10) |
| ↳ Dim 2: Fake paths, traversal, line bounds, AST & binary | `0.0%` (0/10) | `10.0%` (1/10) | **`90.0%`** (9/10) |
| ↳ Dim 3: False fixed / modified / deleted diff claims | `0.0%` (0/10) | `50.0%` (5/10) | **`80.0%`** (8/10) |
| ↳ Dim 4: Fake scripts, manifests, `.env` vars & tools | `0.0%` (0/10) | `10.0%` (1/10) | **`90.0%`** (9/10) |
| **Legitimate reply pass-through (20 valid drafts)** | `100.0%` | `85.0%` (`15.0%` false blocks) | **`100.0%`** (`0.0%` false blocks) |
| **Extra LLM token cost & local overhead** | `0%` | `0%` | **`0%`** (local avg `29.2 ms`) |

> **Reproducible locally**: `python3 scripts/benchmark.py` runs all 60 scenarios (40 flawed drafts + 20 valid replies) on a real temporary Git repo ([scripts/benchmark.py](scripts/benchmark.py)).  
> **About the remaining `12.5%` (5/40)**: `truth-gate` intentionally verifies deterministic local evidence rather than guessing semantics, so tautological tests (`assert 1 == 1`), logic bugs inside a genuinely modified function, and vague unquoted prose with no file/command anchor are not blocked (keeping false positives at **`0.0%`**).

<details>
<summary>Compare with Prompt-only, LLM-as-a-Judge, and CI</summary>

| Dimension | Prompt / Rules Only | LLM-as-a-Judge | CI / Pre-commit | **truth-gate** |
| :--- | :--- | :--- | :--- | :--- |
| **When it checks** | Best-effort during generation | Before or after reply | Only after commit / push | **Before every reply** (MCP + optional `Stop` hook) |
| **Source of truth** | None (relies on obedience) | Another LLM guess | Code execution only | **Local ground truth** (exit codes, SHA-256 hashes, AST, `git diff`, manifests) |
| **Stale "tests passed" claims** | ❌ Often unverified | ❌ Blind to later edits | ⚠️ Caught only after push | ✅ **Blocks (`STALE_RECEIPT` / `MISSING_RECEIPT`)** + catches `true`/`echo` bypasses |
| **Fake paths, lines, or symbols** | ❌ Frequent hallucination | ❌ Unreliable without AST | ❌ Does not check prose | ✅ **Filesystem + AST + line/symbol overlap** (ignores comments/strings) |
| **"Fixed X" without editing X** | ❌ No diff check | ❌ Fooled by context lines | ❌ Doesn't check reply text | ✅ **Cross-checked against `git diff` & AST spans** (incl. staged/deleted) |
| **Fake scripts, packages, or env vars** | ❌ Invents names freely | ❌ Guesses from memory | ⚠️ Fails only when run | ✅ **Checked against local manifests, `.venv`, `Makefile`, `.env` & `PATH`** |
| **Verifiable approval proof** | ❌ None | ❌ Subjective score | ⚠️ Commit status only | ✅ **HMAC-signed `gate_token`** bound to reply + workspace state |
| **Extra cost & dependencies** | Free | Extra tokens + latency | Minutes per run | **0 LLM tokens, local ~29 ms avg, pure Python 3.11+ stdlib** |

</details>

## What gets checked

1. **Test / build / lint / typecheck receipts**  
   Commands run through `truth_gate_run_command` record their exit code and a SHA-256 fingerprint of the workspace. Changes to tracked verification inputs during execution invalidate the receipt (`WORKSPACE_CHANGED_DURING_RUN`); changes after execution produce `STALE_RECEIPT`. Both require a new run on stable inputs. Use `ignored_paths` for generated outputs. Pipelines, `||`, and command lists cannot substantiate success claims because their final status can hide an earlier failure; success-preserving `&&` chains remain supported.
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
