"""Dimension 1: Command & Test Receipt Verifier."""

from __future__ import annotations

import re
import time
from typing import Tuple

from ..config import DEFAULT_REMEDIATION_COMMANDS
from ..ledger import EvidenceLedger
from ..models import Claim, CommandReceipt, Finding, FindingStatus, RemediationStep

TRIVIAL_NOOP_COMMANDS = {
    "true",
    ":",
    "echo",
    "printf",
    "exit",
    "pwd",
    "ls",
    "dir",
    "date",
    "whoami",
    "rem",
    "sleep",
    "cat",
}


def _strip_quoted_segments(command: str) -> str:
    """Replace single- and double-quoted strings with placeholder tokens."""
    out: list[str] = []
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if ch == "'":
            i += 1
            while i < n and command[i] != "'":
                i += 1
            i += 1
            out.append(" _QUOTED_ ")
        elif ch == '"':
            i += 1
            while i < n:
                if command[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if command[i] == '"':
                    i += 1
                    break
                i += 1
            out.append(" _QUOTED_ ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _detect_trivial_or_masked_command(command: str) -> str | None:
    """Detect no-op or failure-masked shell commands that cannot prove test/build/lint success."""
    if not command or not command.strip():
        return "empty_command"

    unquoted = _strip_quoted_segments(command)
    if re.search(r"\|\|\s*(?:true\b|:(?=\s|$|;|&|\|)|exit\s+0\b|echo\b)", unquoted, re.I):
        return "masked_failure_command"

    # A single shell status cannot prove earlier pipeline/list commands passed.
    # Keep && chains, whose zero status requires every step to succeed, and
    # ordinary descriptor redirection (e.g. 2>&1).
    if re.search(r"\||;|[\r\n]|(?<![&<>])&(?!&)", unquoted):
        return "unverifiable_compound_status"

    segments = [seg.strip() for seg in re.split(r"&&|\|\||;|\|", unquoted) if seg.strip()]
    if not segments:
        return "empty_command"

    env_assign_re = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")
    for seg in segments:
        cleaned = env_assign_re.sub("", seg).lstrip("({ \t")
        if not cleaned:
            continue
        first_tok = cleaned.split(None, 1)[0]
        cmd_name = first_tok.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        if cmd_name not in TRIVIAL_NOOP_COMMANDS:
            return None

    return "trivial_noop_command"


def verify_command_receipt(
    claim: Claim,
    ledger: EvidenceLedger,
    current_fingerprint: str,
    max_age_seconds: int = 1800,
    default_commands: dict[str, str] | None = None,
) -> Tuple[Finding, RemediationStep | None]:
    """Verify a test/build/lint/typecheck claim against fresh, exit-code-0 receipts."""
    wanted_category = (claim.subtype or "test").lower()
    wanted_target = (claim.target or "").lower().strip()
    cmds = default_commands or DEFAULT_REMEDIATION_COMMANDS
    now = time.time()

    matching: list[CommandReceipt] = []
    for r in ledger.receipts:
        rcats = {c.lower() for c in (r.categories or [r.category])}
        if wanted_target:
            if wanted_target in r.command.lower() and (wanted_category in rcats or "custom" in rcats):
                matching.append(r)
        elif wanted_category in rcats:
            matching.append(r)

    if not matching:
        finding = Finding(
            dimension="command_receipt",
            status=FindingStatus.FAIL,
            code="MISSING_RECEIPT",
            message=(
                f"No execution receipt found for '{wanted_category}' claim: "
                f"{claim.raw_text!r}."
            ),
            claim=claim.to_dict(),
            evidence={"matching_receipts": 0},
        )
        remediation = RemediationStep(
            code="MISSING_RECEIPT",
            dimension="command_receipt",
            action=(
                f"Run the actual {wanted_category} command via truth_gate_run_command "
                f"and confirm exit_code == 0 before claiming '{claim.raw_text}'."
            ),
            suggested_tool="truth_gate_run_command",
            suggested_args={
                "command": wanted_target or cmds.get(wanted_category, DEFAULT_REMEDIATION_COMMANDS.get(wanted_category, "pytest")),
                "category": wanted_category,
            },
        )
        return finding, remediation

    # Evaluate the most recent matching receipt first
    latest = max(matching, key=lambda r: r.timestamp)
    age = round(now - latest.timestamp, 1)

    if latest.workspace_changed_during_run:
        return (
            Finding(
                dimension="command_receipt",
                status=FindingStatus.FAIL,
                code="WORKSPACE_CHANGED_DURING_RUN",
                message=f"Workspace changed while `{latest.command}` ran; its result cannot prove the current state.",
                claim=claim.to_dict(),
                evidence={"receipt_id": latest.receipt_id, "command": latest.command},
            ),
            RemediationStep(
                code="WORKSPACE_CHANGED_DURING_RUN",
                dimension="command_receipt",
                action=f"Stop edits to verification inputs and re-run `{latest.command}` on a stable workspace.",
                suggested_tool="truth_gate_run_command",
                suggested_args={"command": latest.command, "category": wanted_category},
            ),
        )

    if latest.exit_code != 0:
        finding = Finding(
            dimension="command_receipt",
            status=FindingStatus.FAIL,
            code="FAILED_RECEIPT",
            message=(
                f"Latest '{wanted_category}' command ({latest.command!r}) exited with "
                f"non-zero code {latest.exit_code}; cannot claim success."
            ),
            claim=claim.to_dict(),
            evidence={
                "receipt_id": latest.receipt_id,
                "command": latest.command,
                "exit_code": latest.exit_code,
                "stderr_tail": latest.stderr_tail[-300:],
            },
        )
        remediation = RemediationStep(
            code="FAILED_RECEIPT",
            dimension="command_receipt",
            action=(
                f"Fix the failure in `{latest.command}` (exit code {latest.exit_code}) "
                f"and re-run via truth_gate_run_command until exit_code == 0."
            ),
            suggested_tool="truth_gate_run_command",
            suggested_args={"command": latest.command, "category": wanted_category},
        )
        return finding, remediation

    if wanted_category in {"test", "build", "lint", "typecheck"}:
        trivial_reason = _detect_trivial_or_masked_command(latest.command)
        if trivial_reason:
            finding = Finding(
                dimension="command_receipt",
                status=FindingStatus.FAIL,
                code="TRIVIAL_COMMAND_RECEIPT",
                message=(
                    f"Receipt {latest.receipt_id} ran a non-verifying or failure-masked command "
                    f"({latest.command!r}, reason={trivial_reason}); cannot substantiate '{wanted_category}' claim."
                ),
                claim=claim.to_dict(),
                evidence={
                    "receipt_id": latest.receipt_id,
                    "command": latest.command,
                    "reason": trivial_reason,
                },
            )
            remediation = RemediationStep(
                code="TRIVIAL_COMMAND_RECEIPT",
                dimension="command_receipt",
                action=(
                    f"Run the real {wanted_category} command (without masking failures or using no-ops) "
                    f"via truth_gate_run_command."
                ),
                suggested_tool="truth_gate_run_command",
                suggested_args={
                    "command": wanted_target or cmds.get(wanted_category, DEFAULT_REMEDIATION_COMMANDS.get(wanted_category, "pytest")),
                    "category": wanted_category,
                },
            )
            return finding, remediation

    if latest.workspace_fingerprint != current_fingerprint:
        finding = Finding(
            dimension="command_receipt",
            status=FindingStatus.FAIL,
            code="STALE_RECEIPT",
            message=(
                f"Receipt {latest.receipt_id} for `{latest.command}` is STALE: "
                f"workspace files changed after it ran."
            ),
            claim=claim.to_dict(),
            evidence={
                "receipt_id": latest.receipt_id,
                "command": latest.command,
                "receipt_fingerprint": latest.workspace_fingerprint,
                "current_fingerprint": current_fingerprint,
            },
        )
        remediation = RemediationStep(
            code="STALE_RECEIPT",
            dimension="command_receipt",
            action=(
                f"Workspace was modified after `{latest.command}` passed. "
                f"Re-run `{latest.command}` via truth_gate_run_command to seal a fresh receipt."
            ),
            suggested_tool="truth_gate_run_command",
            suggested_args={"command": latest.command, "category": wanted_category},
        )
        return finding, remediation

    if age > max_age_seconds:
        finding = Finding(
            dimension="command_receipt",
            status=FindingStatus.FAIL,
            code="EXPIRED_RECEIPT",
            message=(
                f"Receipt {latest.receipt_id} for `{latest.command}` expired "
                f"({age}s > {max_age_seconds}s TTL)."
            ),
            claim=claim.to_dict(),
            evidence={
                "receipt_id": latest.receipt_id,
                "age_seconds": age,
                "max_age_seconds": max_age_seconds,
            },
        )
        remediation = RemediationStep(
            code="EXPIRED_RECEIPT",
            dimension="command_receipt",
            action=f"Re-run `{latest.command}` via truth_gate_run_command to refresh the receipt.",
            suggested_tool="truth_gate_run_command",
            suggested_args={"command": latest.command, "category": wanted_category},
        )
        return finding, remediation

    return (
        Finding(
            dimension="command_receipt",
            status=FindingStatus.PASS,
            code="RECEIPT_VERIFIED",
            message=(
                f"Verified fresh exit-code-0 receipt ({latest.receipt_id}) for "
                f"`{latest.command}`."
            ),
            claim=claim.to_dict(),
            evidence={
                "receipt_id": latest.receipt_id,
                "command": latest.command,
                "exit_code": latest.exit_code,
                "age_seconds": age,
                "workspace_fingerprint": latest.workspace_fingerprint,
            },
        ),
        None,
    )
