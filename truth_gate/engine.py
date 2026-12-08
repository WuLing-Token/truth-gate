"""TruthGateEngine: Strict-blocking verification orchestrator."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

from .claim_extractor import extract_claims
from .ledger import EvidenceLedger
from .models import (
    Claim,
    ClaimCategory,
    Finding,
    FindingStatus,
    GateDecision,
    GateVerdict,
    RemediationStep,
)
from .verifiers import (
    get_git_change_snapshot,
    verify_code_reference,
    verify_command_receipt,
    verify_diff_consistency,
    verify_env_dependency,
)


class TruthGateEngine:
    """Evaluates candidate agent responses against local ground truth with STRICT blocking."""

    POLICY = "STRICT_BLOCK"

    def __init__(
        self,
        workspace_root: str | Path,
        ledger_path: str | Path | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.ledger = EvidenceLedger(self.workspace_root, ledger_path=ledger_path)

    def run_command(
        self,
        command: str,
        category: str | None = None,
        timeout_seconds: int = 120,
        cwd: str | None = None,
    ) -> dict[str, Any]:
        """Run a verification command and seal its workspace-fingerprinted receipt."""
        receipt = self.ledger.run_and_record(
            command=command,
            category=category,
            timeout_seconds=timeout_seconds,
            cwd=cwd,
        )
        return receipt.to_dict()

    def check_references(self, references: list[dict[str, Any]]) -> dict[str, Any]:
        """Pre-flight check for a batch of file/line/symbol references."""
        findings: list[dict[str, Any]] = []
        all_ok = True
        for ref in references:
            claim = Claim(
                category=ClaimCategory.CODE_REFERENCE,
                raw_text=str(ref.get("file_path", "")),
                subtype="symbol" if ref.get("symbol") else ("line" if ref.get("line_start") else "file"),
                file_path=ref.get("file_path"),
                line_start=ref.get("line_start"),
                line_end=ref.get("line_end"),
                symbol=ref.get("symbol"),
                source="explicit",
            )
            finding, _ = verify_code_reference(claim, self.workspace_root)
            if finding.status == FindingStatus.FAIL:
                all_ok = False
            findings.append(finding.to_dict())
        return {
            "all_verified": all_ok,
            "checked": len(findings),
            "findings": findings,
        }

    def ledger_status(self, max_age_seconds: int = 1800) -> dict[str, Any]:
        """Return current ledger receipt freshness plus git dirty files."""
        status = self.ledger.status_summary(max_age_seconds=max_age_seconds)
        git_snap = get_git_change_snapshot(self.workspace_root)
        status["git"] = {
            "is_git_repo": git_snap.is_git_repo,
            "modified_files": sorted(git_snap.modified_files),
            "added_files": sorted(git_snap.added_files),
            "deleted_files": sorted(git_snap.deleted_files),
        }
        return status

    def clear_ledger(self) -> dict[str, Any]:
        cleared = self.ledger.clear()
        return {"cleared_receipts": cleared}

    def evaluate(
        self,
        candidate_response: str,
        explicit_claims: list[dict[str, Any]] | None = None,
        base_ref: str | None = None,
        max_receipt_age_seconds: int = 1800,
    ) -> GateVerdict:
        """Strictly verify all claims in candidate_response.

        ANY single failed check across the 4 dimensions causes decision=BLOCKED
        and returns an actionable missing_evidence remediation checklist.
        """
        # Reload ledger in case another process updated it
        self.ledger.load()
        current_fp = self.ledger.current_fingerprint()
        claims = extract_claims(candidate_response, explicit_claims=explicit_claims)

        findings: list[Finding] = []
        remediations: list[RemediationStep] = []
        git_snap = None

        for claim in claims:
            if claim.category == ClaimCategory.TEST_OR_BUILD:
                finding, rem = verify_command_receipt(
                    claim=claim,
                    ledger=self.ledger,
                    current_fingerprint=current_fp,
                    max_age_seconds=max_receipt_age_seconds,
                )
            elif claim.category == ClaimCategory.CODE_REFERENCE:
                finding, rem = verify_code_reference(
                    claim=claim,
                    workspace_root=self.workspace_root,
                )
            elif claim.category == ClaimCategory.MODIFICATION:
                if git_snap is None:
                    git_snap = get_git_change_snapshot(
                        self.workspace_root,
                        base_ref=base_ref,
                    )
                finding, rem = verify_diff_consistency(
                    claim=claim,
                    snapshot=git_snap,
                )
            elif claim.category == ClaimCategory.ENV_DEPENDENCY:
                finding, rem = verify_env_dependency(
                    claim=claim,
                    workspace_root=self.workspace_root,
                )
            else:
                continue

            findings.append(finding)
            if rem is not None:
                remediations.append(rem)

        passed = sum(1 for f in findings if f.status == FindingStatus.PASS)
        failed = sum(1 for f in findings if f.status == FindingStatus.FAIL)

        if failed > 0:
            decision = GateDecision.BLOCKED
            allowed = False
            gate_token = None
            summary = (
                f"BLOCKED: {failed} of {len(findings)} verifiable claim(s) failed strict "
                f"evidence verification. Complete the missing_evidence steps and retry."
            )
        else:
            decision = GateDecision.APPROVED
            allowed = True
            gate_token = self._issue_gate_token(candidate_response, current_fp)
            summary = (
                f"APPROVED: all {passed} verifiable claim(s) passed strict evidence checks."
                if passed > 0
                else "APPROVED: no verifiable factual claims required blocking."
            )

        return GateVerdict(
            decision=decision,
            allowed=allowed,
            policy=self.POLICY,
            summary=summary,
            workspace_fingerprint=current_fp,
            checked_claims_count=len(findings),
            passed_count=passed,
            failed_count=failed,
            findings=findings,
            missing_evidence=remediations,
            gate_token=gate_token,
        )

    @staticmethod
    def _issue_gate_token(candidate_response: str, workspace_fingerprint: str) -> str:
        ts = int(time.time())
        digest = hashlib.sha256(
            f"{workspace_fingerprint}:{ts}:{candidate_response}".encode("utf-8")
        ).hexdigest()[:20]
        return f"tg_ok_{ts}_{digest}"
