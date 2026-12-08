# Changelog

All notable changes to **Truth-Gate** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-09

### Added
- **Core Verification Engine (`TruthGateEngine`)**: Strict-blocking (`STRICT_BLOCK`) gate evaluating candidate agent responses across 4 local truth dimensions and returning structured `APPROVED` (`gate_token`) or `BLOCKED` (`missing_evidence`) verdicts.
- **Session Evidence Ledger (`EvidenceLedger`)**: Executes verification commands locally, seals exit-code receipts with SHA-256 workspace fingerprints, and automatically invalidates stale receipts (`STALE_RECEIPT`) whenever workspace files change.
- **Bilingual Claim Extractor (`claim_extractor`)**: Extracts verifiable assertions in both Chinese and English across test/build/lint/typecheck, file/line/symbol references, modification claims, and local environment/dependencies.
- **4 Local Verifiers**:
  - `command_receipt`: Validates fresh exit-code-0 command receipts.
  - `code_reference`: Validates file existence, line range bounds, and Python AST / multi-language symbol definitions.
  - `diff_consistency`: Validates modification/fix claims against `git status`, `git diff`, and optional `base_ref..HEAD`.
  - `env_dependency`: Validates `package.json` scripts/dependencies, `pyproject.toml`, `requirements.txt`, `Makefile` targets, `.env`/process env vars, and `PATH` executables.
- **Zero-Dependency MCP Server (`truth_gate.mcp_server`)**: Pure-stdlib JSON-RPC 2.0 over stdio exposing `truth_gate_run_command`, `truth_gate_verify_response`, `truth_gate_check_references`, `truth_gate_ledger_status`, and `truth_gate_clear_ledger`.
- **Local CLI (`truth-gate`)**: Subcommands `run`, `verify`, `status`, and `clear` for standalone testing and script integration.
- **Test Suite**: Unit tests for all 4 dimensions and end-to-end stdio MCP handshake integration tests.
