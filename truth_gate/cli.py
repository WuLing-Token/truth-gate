"""Local CLI wrapper for Truth-Gate."""

from __future__ import annotations

import argparse
import json
import os
import sys

from .adapters import SUPPORTED_HOSTS, write_adapter_files
from .engine import TruthGateEngine


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="truth-gate",
        description="Truth-Gate: Strict evidence-based verification gate CLI.",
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

    verify_p = sub.add_parser("verify", help="Verify a candidate response text.")
    verify_p.add_argument("--text", help="Candidate response text.")
    verify_p.add_argument("--file", help="Path to file containing candidate response text.")
    verify_p.add_argument("--base-ref", default=None, help="Optional git base ref (e.g. HEAD~1).")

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

    sub.add_parser("status", help="Show current ledger receipt freshness and git dirty files.")
    sub.add_parser("clear", help="Clear all receipts from the session ledger.")

    args = parser.parse_args(argv)

    if args.subcommand == "init":
        result = write_adapter_files(
            host=args.host,
            workspace_root=args.workspace,
            overwrite=args.overwrite,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    engine = TruthGateEngine(workspace_root=args.workspace)

    if args.subcommand == "run":
        receipt = engine.run_command(args.command, category=args.category)
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0 if receipt["exit_code"] == 0 else receipt["exit_code"]

    if args.subcommand == "verify":
        if args.text is not None:
            candidate = args.text
        elif args.file:
            with open(args.file, encoding="utf-8") as fh:
                candidate = fh.read()
        else:
            candidate = sys.stdin.read()

        verdict = engine.evaluate(candidate, base_ref=args.base_ref)
        print(json.dumps(verdict.to_dict(), ensure_ascii=False, indent=2))
        return 0 if verdict.allowed else 2

    if args.subcommand == "status":
        print(json.dumps(engine.ledger_status(), ensure_ascii=False, indent=2))
        return 0

    if args.subcommand == "clear":
        print(json.dumps(engine.clear_ledger(), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
