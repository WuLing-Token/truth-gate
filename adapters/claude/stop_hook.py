#!/usr/bin/env python3
"""Claude Code Stop Hook backed by TruthGateEngine.

Reads Claude Code's Stop hook JSON payload from stdin, runs strict verification
on `last_assistant_message` (or `transcript_path` fallback), and returns
`{"decision": "block", "reason": "..."}` when any claim lacks local proof.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from truth_gate import TruthGateEngine


def _extract_candidate_text(payload: dict) -> str:
    for key in ("last_assistant_message", "assistant_message", "response", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Truth-Gate Stop hook for Claude Code")
    parser.add_argument(
        "--workspace",
        default=os.environ.get("TRUTH_GATE_WORKSPACE", os.getcwd()),
    )
    args = parser.parse_args(argv)

    raw = sys.stdin.read().strip()
    if not raw:
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0

    # Avoid infinite loop if Claude Code marks this stop hook as already active
    if payload.get("stop_hook_active"):
        return 0

    candidate = _extract_candidate_text(payload)
    if not candidate:
        return 0

    workspace = payload.get("cwd") or args.workspace
    engine = TruthGateEngine(workspace_root=Path(workspace))
    verdict = engine.evaluate(candidate)

    if verdict.allowed:
        return 0

    reasons = [f"[{f.code}] {f.message}" for f in verdict.findings if f.status.value == "FAIL"]
    steps = [f"- {m.action}" for m in verdict.missing_evidence]
    block_msg = "Truth-Gate blocked this response:\n" + "\n".join(reasons)
    if steps:
        block_msg += "\n\nRequired before replying:\n" + "\n".join(steps)

    print(json.dumps({"decision": "block", "reason": block_msg}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
