"""Claude Code Stop Hook backed by TruthGateEngine.

Installable module (`python3 -m truth_gate.claude_hook --workspace <dir>`).
Reads Claude Code's Stop hook JSON payload from stdin, runs strict verification
on `last_assistant_message`, and returns `{"decision": "block", "reason": "..."}`
when any claim lacks local proof.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .engine import TruthGateEngine


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        chunks: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") in (None, "text"):
                txt = block.get("text")
                if isinstance(txt, str) and txt.strip():
                    chunks.append(txt.strip())
        return "\n".join(chunks)
    return ""


def _extract_from_transcript(transcript_path: Path) -> str:
    if not transcript_path.is_file():
        return ""
    try:
        lines = transcript_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""

    for raw_line in reversed(lines):
        line = raw_line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue

        if entry.get("type") == "assistant" and isinstance(entry.get("message"), dict):
            extracted = _extract_content_text(entry["message"].get("content"))
            if extracted:
                return extracted
        elif entry.get("role") == "assistant":
            extracted = _extract_content_text(entry.get("content"))
            if extracted:
                return extracted
    return ""


def _extract_candidate_text(payload: dict) -> str:
    for key in ("last_assistant_message", "assistant_message", "response", "text"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val
    transcript_path = payload.get("transcript_path")
    if isinstance(transcript_path, str) and transcript_path.strip():
        return _extract_from_transcript(Path(transcript_path.strip()))
    return ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Truth-Gate Stop hook for Claude Code")
    parser.add_argument("--workspace", default=None)
    args = parser.parse_args(argv)

    raw = sys.stdin.read().strip()
    if not raw:
        return 0

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 0

    if not isinstance(payload, dict):
        return 0

    # A Stop-hook continuation is not approval: verify the new draft and
    # receipts again. Claude Code owns the continuation limit.

    candidate = _extract_candidate_text(payload)
    if not candidate:
        return 0

    workspace = (
        args.workspace
        or payload.get("cwd")
        or os.environ.get("TRUTH_GATE_WORKSPACE")
        or os.getcwd()
    )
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
