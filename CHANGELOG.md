# Changelog

All notable changes to **Truth-Gate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Reject success evidence from pipelines and failure-overriding shell lists while retaining `&&` verification chains.
- Persist and reject receipts whose workspace inputs changed during execution, including after reload or source reversion.
- Recheck Claude Stop-hook continuations rather than treating `stop_hook_active` as approval.
- Verify symbol deletion against baseline/current definitions instead of removed call sites.
- Contain Windows commands in kill-on-close Job Objects before resuming the shell; timeout terminates descendants as well as the shell.
- Mask generic-language string/template text before symbol matching while preserving JavaScript template expressions and line coordinates.
- Preserve command receipts when output contains undecodable bytes.

### Changed
- Make test/benchmark subprocess commands use the current Python interpreter and host-shell quoting.
- Add focused review regressions and Ubuntu/Windows CI on Python 3.11–3.13 with warnings treated as errors.

## [0.3.0] - 2026-12-12

### Added
- **MCP protocol negotiation, `outputSchema`, and Streamable HTTP sessions**: Negotiates `2024-11-05`, `2025-03-26`, and `2025-06-18` (default `2025-06-18`), publishes `outputSchema` on all 5 tools, adds configurable `block_as_error` (`--no-block-as-error` / `TRUTH_GATE_BLOCK_AS_ERROR`), and implements `Mcp-Session-Id` lifecycle with `DELETE /mcp`.
- **Project configuration, compound receipts, HMAC tokens & session tracking**: Added `.truth_gate.toml` / `pyproject.toml [tool.truth_gate]` support (`TruthGateConfig`, `load_config`), multi-category `CommandReceipt.categories` with word-boundary compound command inference, `max_receipts` pruning, `ignored_paths` & `ignore_file_names`, HMAC-SHA256 `gate_token` issuance & `TruthGateEngine.verify_gate_token`, and automatic `session_base_head` diff tracking.
- **Multi-language manifests, workspace venv & Makefile verification**: Extended Dimension 4 with PEP 735 `[dependency-groups]`, Poetry groups, `requirements/*.txt`, workspace `.venv`/`venv`/`env` `site-packages` scanning, JS workspaces, `Cargo.toml`, `go.mod`, `Gemfile`, `composer.json`, `pom.xml`/`build.gradle(.kts)`, and multi-target/`.PHONY`/`include` Makefile parsing.
- **CLI & adapter upgrades**: Added `--version`, `check`, `verify-token`, `serve`, `run --cwd --timeout`, `verify --max-age --explicit-claims`, `status --max-age`, `init --python`, TTY stdin guards, cross-platform quoting, pip-install `PYTHONPATH` omission, UTF-8 JSON output, and per-host `next_steps`.

### Security
- **Workspace fingerprinting & locking**: Content-hashed workspace fingerprints that invalidate receipts on edits to already-dirty files, automatic `.truth_gate/` self-exclusion, dotfile & path-traversal guards, and cross-platform atomic ledger file locking.
- **HTTP transport & hook hardening**: Loopback-only default host/Origin/Host DNS-rebinding protections, configurable request body limits, fail-closed `explicit_claims` validation, and Claude Stop hook workspace/transcript safety fixes.

### Fixed
- **Code reference & diff precision**: Added 2 MiB large-file and `\x00` binary-file guards, recursive Python AST symbol/decorator/field extraction, comment stripping for non-Python files, combined line+symbol overlap checks (`SYMBOL_LINE_MISMATCH`), disabled `@@` hunk-header fallback for existing `.py` files, and added deleted file/symbol verification, non-ASCII/spaced/staged/subdirectory/base-ref git diff support, and trivial/masked command receipt detection.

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
