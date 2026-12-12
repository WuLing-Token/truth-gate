"""Local CLI wrapper for Truth-Gate."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .adapters import SUPPORTED_HOSTS, write_adapter_files
from .engine import TruthGateEngine
from .mcp_server import DEFAULT_MAX_BODY_BYTES, TruthGateMCPServer


def _parse_check_ref_spec(spec: str) -> dict[str, Any]:
    raw = spec.strip()
    symbol: str | None = None
    if "::" in raw:
        raw, sym = raw.rsplit("::", 1)
        if sym.strip():
            symbol = sym.strip()

    line_start: int | None = None
    line_end: int | None = None
    m = re.match(r"^(.+?):(\d+)(?:-(\d+))?$", raw)
    if m:
        file_path = m.group(1)
        line_start = int(m.group(2))
        line_end = int(m.group(3)) if m.group(3) else line_start
    else:
        file_path = raw

    out: dict[str, Any] = {"file_path": file_path}
    if line_start is not None:
        out["line_start"] = line_start
        out["line_end"] = line_end
    if symbol is not None:
        out["symbol"] = symbol
    return out


def _read_candidate_input(text: str | None, file_path: str | None) -> tuple[str | None, int]:
    if text is not None:
        return text, 0
    if file_path:
        try:
            with open(file_path, encoding="utf-8") as fh:
                return fh.read(), 0
        except OSError as exc:
            print(f"Error reading file '{file_path}': {exc}", file=sys.stderr)
            return None, 1
    if sys.stdin.isatty():
        print(
            "Error: provide --text, --file, or pipe candidate text via stdin.",
            file=sys.stderr,
        )
        return None, 2
    return sys.stdin.read(), 0


def _load_explicit_claims_arg(raw_val: str | None) -> list[dict[str, Any]] | None:
    if raw_val is None:
        return None
    if raw_val.startswith("@"):
        payload = Path(raw_val[1:]).read_text(encoding="utf-8")
    else:
        payload = raw_val
    parsed = json.loads(payload)
    if not isinstance(parsed, list):
        raise ValueError("--explicit-claims must decode to a JSON array.")
    return parsed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="truth-gate",
        description="Truth-Gate: Strict evidence-based verification gate CLI.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--workspace",
        default=os.environ.get("TRUTH_GATE_WORKSPACE", os.getcwd()),
        help="Target workspace directory.",
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    run_p = sub.add_parser("run", help="Run a verification command and seal a receipt.")
    run_p.add_argument("command", help="Shell command to execute.")
    run_p.add_argument(
        "--category",
        choices=["test", "build", "lint", "typecheck", "custom"],
        default=None,
    )
    run_p.add_argument("--cwd", default=None, help="Subdirectory relative to workspace root.")
    run_p.add_argument("--timeout", type=int, default=120, help="Command timeout in seconds.")

    verify_p = sub.add_parser("verify", help="Verify a candidate response text.")
    verify_p.add_argument("--text", help="Candidate response text.")
    verify_p.add_argument("--file", help="Path to file containing candidate response text.")
    verify_p.add_argument("--base-ref", default=None, help="Optional git base ref (e.g. HEAD~1).")
    verify_p.add_argument(
        "--max-age",
        type=int,
        default=None,
        help="Maximum receipt age in seconds (defaults to workspace config).",
    )
    verify_p.add_argument(
        "--explicit-claims",
        default=None,
        help="JSON array string (or @path/to/claims.json) of explicit claims.",
    )

    check_p = sub.add_parser(
        "check",
        help="Pre-flight check file paths, line ranges, and symbols (e.g. src/app.py:10-20::fn).",
    )
    check_p.add_argument("refs", nargs="+", help="Reference specs to verify.")

    token_p = sub.add_parser("verify-token", help="Verify an HMAC gate_token against current state.")
    token_p.add_argument("--token", required=True, help="gate_token string (tg_ok_...).")
    token_p.add_argument("--text", help="Candidate response text.")
    token_p.add_argument("--file", help="Path to file containing candidate response text.")
    token_p.add_argument("--max-age", type=int, default=None, help="Max token age in seconds.")

    init_p = sub.add_parser(
        "init",
        help="Generate MCP config & rule files for ChatGPT/Codex, Claude, Antigravity, or GrokBuild.",
    )
    init_p.add_argument(
        "host",
        choices=[*SUPPORTED_HOSTS, "all"],
        help="Target host platform.",
    )
    init_p.add_argument("--overwrite", action="store_true", help="Overwrite existing config files.")
    init_p.add_argument(
        "--python",
        default=None,
        help="Python executable for generated configs (or 'auto' to use sys.executable).",
    )

    status_p = sub.add_parser("status", help="Show current ledger receipt freshness and git dirty files.")
    status_p.add_argument("--max-age", type=int, default=None, help="Receipt TTL in seconds.")

    sub.add_parser("clear", help="Clear all receipts from the session ledger.")

    serve_p = sub.add_parser("serve", help="Start the Truth-Gate MCP server (stdio or http).")
    serve_p.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.add_argument("--auth-token", default=os.environ.get("TRUTH_GATE_AUTH_TOKEN"))
    serve_p.add_argument("--cors-origin", action="append", default=None)
    serve_p.add_argument("--max-body-bytes", type=int, default=DEFAULT_MAX_BODY_BYTES)
    serve_p.add_argument("--no-block-as-error", action="store_true")

    args = parser.parse_args(argv)

    if args.subcommand == "init":
        result = write_adapter_files(
            host=args.host,
            workspace_root=args.workspace,
            overwrite=args.overwrite,
            python_executable=args.python,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.subcommand == "serve":
        server = TruthGateMCPServer(
            workspace_root=args.workspace,
            block_as_error=(False if args.no_block_as_error else None),
        )
        if args.transport == "http":
            server.serve_http(
                host=args.host,
                port=args.port,
                auth_token=args.auth_token,
                allowed_origins=args.cors_origin,
                max_body_bytes=args.max_body_bytes,
            )
        else:
            server.serve_stdio()
        return 0

    engine = TruthGateEngine(workspace_root=args.workspace)

    if args.subcommand == "run":
        try:
            receipt = engine.run_command(
                args.command,
                category=args.category,
                timeout_seconds=args.timeout,
                cwd=args.cwd,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 2
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        rc = int(receipt["exit_code"])
        if rc == 0:
            return 0
        if rc < 0:
            return 128 + abs(rc)
        return (rc & 0xFF) or 1

    if args.subcommand == "verify":
        candidate, err_code = _read_candidate_input(args.text, args.file)
        if candidate is None:
            return err_code
        try:
            explicit = _load_explicit_claims_arg(args.explicit_claims)
        except (OSError, ValueError) as exc:
            print(f"Error loading --explicit-claims: {exc}", file=sys.stderr)
            return 2

        verdict = engine.evaluate(
            candidate,
            explicit_claims=explicit,
            base_ref=args.base_ref,
            max_receipt_age_seconds=args.max_age,
        )
        print(json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2))
        return 0 if verdict.allowed else 2

    if args.subcommand == "check":
        parsed_refs = [_parse_check_ref_spec(spec) for spec in args.refs]
        result = engine.check_references(parsed_refs)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["all_verified"] else 2

    if args.subcommand == "verify-token":
        candidate, err_code = _read_candidate_input(args.text, args.file)
        if candidate is None:
            return err_code
        res = engine.verify_gate_token(
            gate_token=args.token,
            candidate_response=candidate,
            max_age_seconds=args.max_age,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["valid"] else 2

    if args.subcommand == "status":
        print(json.dumps(engine.ledger_status(max_age_seconds=args.max_age), ensure_ascii=False, indent=2))
        return 0

    if args.subcommand == "clear":
        print(json.dumps(engine.clear_ledger(), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
