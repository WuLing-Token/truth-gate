"""Dimension 1: Command & Test Receipt Verifier."""

from __future__ import annotations

import time
from typing import Tuple

from ..ledger import EvidenceLedger
from ..models import Claim, CommandReceipt, Finding, FindingStatus, RemediationStep

DEFAULT_REMEDIATION_COMMANDS = {
    "test": "pytest  # or your project's test command",
    "build": "npm run build  # or your project's build command",
    "lint": "ruff check .  # or your project's lint command",
    "typecheck": "mypy .  # or tsc --noEmit",
}


def verify_command_receipt(
    claim: Claim,
    ledger: EvidenceLedger,
    current_fingerprint: str,
    max_age_seconds: int = 1800,
) -> Tuple[Finding, RemediationStep | None]:
    """Verify a test/build/lint/typecheck claim against fresh, exit-code-0 receipts."""
    wanted_category = (claim.subtype or "test").lower()
    wanted_target = (claim.target or "").lower().strip()
    now = time.time()

    matching: list[CommandReceipt] = []
    for r in ledger.receipts:
        if wanted_target and wanted_target in r.command.lower():
            matching.append(r)
        elif r.category.lower() == wanted_category:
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
                "command": wanted_target or DEFAULT_REMEDIATION_COMMANDS.get(wanted_category, "pytest"),
                "category": wanted_category,
            },
        )
        return finding, remediation

    # Evaluate the most recent matching receipt first
    latest = max(matching, key=lambda r: r.timestamp)
    age = round(now - latest.timestamp, 1)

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
