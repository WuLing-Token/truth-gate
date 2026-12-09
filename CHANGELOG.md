# Changelog

All notable changes to **Truth-Gate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.1] - 2026-12-09

### Fixed
- **Cross-platform Claude Stop Hook & packaging**: Bundled the hook as an installable module (`python3 -m truth_gate.claude_hook`), made `adapters/claude/stop_hook.py` self-bootstrap `sys.path` without `PYTHONPATH=`, and double-quoted path arguments so spaces and Windows shells work cleanly.
- **HTTP MCP compatibility**: Added `OPTIONS` CORS preflight (`204`) and JSON-RPC 2.0 batch array support in `truth_gate.mcp_server`.
- **Command timeout handling**: `EvidenceLedger.run_and_record` now catches `subprocess.TimeoutExpired` and seals a failed receipt (`exit_code=124`) instead of raising an unhandled exception.

## [0.2.0] - 2026-12-09

### Added
- **Multi-Host Adapters (`adapters/` + `truth-gate init <host>`)**: Dedicated configs, rules, and guides for **ChatGPT** (Codex CLI + HTTP Connectors), **Claude** (Claude Code `.mcp.json` + deterministic `Stop` hook + Claude Desktop), **Antigravity** (`.agents/mcp_config.json` + Python SDK), and **GrokBuild** (`~/.grok/config.toml` + `.cursor/mcp.json`).
- **Streamable HTTP MCP Transport (`--transport http`)**: Pure-stdlib HTTP JSON-RPC 2.0 server at `POST /mcp` + `GET /health` with optional Bearer token auth (`--auth-token`) for ChatGPT Connectors and remote HTTP MCP clients.
- **Bilingual Documentation**: English `README.md` and Chinese `README.zh-CN.md`.

### Fixed
- **Diff symbol verification (`diff_consistency`)**: Now parses exact changed line numbers and checks Python AST symbol spans plus changed `+`/`-` diff lines and hunk headers, eliminating false passes from unchanged `-U3` context lines.
- **Claim extraction (`claim_extractor`)**: Strips fenced code blocks before prose extraction so illustrative code snippets do not trigger false-positive blocks.

## [0.1.0] - 2026-12-09

### Added
- Core strict-blocking engine (`TruthGateEngine`), workspace-fingerprinted `EvidenceLedger`, bilingual `claim_extractor`, 4 local verifiers (`command_receipt`, `code_reference`, `diff_consistency`, `env_dependency`), zero-dependency stdio MCP server, and local CLI.
