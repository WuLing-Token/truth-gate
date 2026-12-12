"""TruthGateEngine: Strict-blocking verification orchestrator."""

from __future__ import annotations

import hashlib
import hmac
import re
import time
from pathlib import Path
from typing import Any

from .claim_extractor import extract_claims, merge_claims, parse_explicit_claims
from .config import TruthGateConfig, load_config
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
from .verifiers.diff_consistency import _normalize_rel_path


class TruthGateEngine:
    """Evaluates candidate agent responses against local ground truth with STRICT blocking."""

    POLICY = "STRICT_BLOCK"

    def __init__(
        self,
        workspace_root: str | Path,
        ledger_path: str | Path | None = None,
        config: TruthGateConfig | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.config = config if config is not None else load_config(self.workspace_root)
        self.ledger = EvidenceLedger(
            self.workspace_root,
            ledger_path=ledger_path,
            max_receipts=self.config.max_receipts,
            ignored_paths=self.config.ignored_paths,
        )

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

    def ledger_status(self, max_age_seconds: int | None = None) -> dict[str, Any]:
        """Return current ledger receipt freshness plus git dirty files."""
        effective_max_age = (
            self.config.max_receipt_age_seconds
            if max_age_seconds is None
            else max_age_seconds
        )
        status = self.ledger.status_summary(max_age_seconds=effective_max_age)
        git_snap = get_git_change_snapshot(
            self.workspace_root,
            ignored_paths=tuple(self.config.ignored_paths),
        )
        status["git"] = {
            "is_git_repo": git_snap.is_git_repo,
            "session_base_head": self.ledger.session_base_head,
            "modified_files": sorted(git_snap.modified_files),
            "added_files": sorted(git_snap.added_files),
            "deleted_files": sorted(git_snap.deleted_files),
        }
        status["config_source"] = self.config.source_path
        return status

    def clear_ledger(self) -> dict[str, Any]:
        cleared = self.ledger.clear()
        return {"cleared_receipts": cleared}

    def evaluate(
        self,
        candidate_response: str,
        explicit_claims: list[dict[str, Any]] | None = None,
        base_ref: str | None = None,
        max_receipt_age_seconds: int | None = None,
    ) -> GateVerdict:
        """Strictly verify all claims in candidate_response.

        ANY single failed check across the 4 dimensions causes decision=BLOCKED
        and returns an actionable missing_evidence remediation checklist.
        """
        # Reload ledger in case another process updated it
        self.ledger.load()
        current_fp = self.ledger.current_fingerprint()
        effective_max_age = (
            self.config.max_receipt_age_seconds
            if max_receipt_age_seconds is None
            else max_receipt_age_seconds
        )

        effective_base_ref = base_ref
        if effective_base_ref is None and self.config.track_session_base_head:
            sess_base = self.ledger.session_base_head
            if sess_base:
                cur_head = self.ledger.current_git_head()
                if cur_head and cur_head != sess_base and self.ledger.is_ancestor(sess_base, cur_head):
                    effective_base_ref = sess_base

        explicit_claim_objs, explicit_errors = parse_explicit_claims(explicit_claims)
        extracted_claims = extract_claims(
            candidate_response,
            extra_ignore_file_names=self.config.ignore_file_names,
        )
        claims = merge_claims(explicit_claim_objs, extracted_claims)

        findings: list[Finding] = []
        remediations: list[RemediationStep] = []

        for err in explicit_errors:
            findings.append(
                Finding(
                    dimension="claim_validation",
                    status=FindingStatus.FAIL,
                    code="INVALID_EXPLICIT_CLAIM",
                    message=err["error"],
                    claim={"index": err["index"], "raw": err.get("raw")},
                )
            )
            remediations.append(
                RemediationStep(
                    code="INVALID_EXPLICIT_CLAIM",
                    dimension="claim_validation",
                    action=(
                        f"Fix malformed explicit_claims entry at index {err['index']}: "
                        f"{err['error']}"
                    ),
                    suggested_tool="truth_gate_verify_response",
                    suggested_args={},
                )
            )

        git_snap = None
        ignored_tuple = tuple(self.config.ignored_paths)
        claimed_deleted_files = {
            _normalize_rel_path(c.file_path)
            for c in claims
            if c.category == ClaimCategory.MODIFICATION
            and (c.action or "").lower() == "deleted"
            and c.file_path
            and not c.symbol
        }
        claimed_deleted_symbols = {
            (_normalize_rel_path(c.file_path), c.symbol)
            for c in claims
            if c.category == ClaimCategory.MODIFICATION
            and (c.action or "").lower() == "deleted"
            and c.file_path
            and c.symbol
        }

        for claim in claims:
            if claim.category == ClaimCategory.TEST_OR_BUILD:
                finding, rem = verify_command_receipt(
                    claim=claim,
                    ledger=self.ledger,
                    current_fingerprint=current_fp,
                    max_age_seconds=effective_max_age,
                    default_commands=self.config.default_commands,
                )
            elif claim.category == ClaimCategory.CODE_REFERENCE:
                norm_cfp = _normalize_rel_path(claim.file_path) if claim.file_path else ""
                if claim.subtype == "file" and norm_cfp and (
                    norm_cfp in claimed_deleted_files
                    or any(fp == norm_cfp for fp, _ in claimed_deleted_symbols)
                ):
                    if git_snap is None:
                        git_snap = get_git_change_snapshot(
                            self.workspace_root,
                            base_ref=effective_base_ref,
                            ignored_paths=ignored_tuple,
                        )
                    if git_snap.is_git_repo and norm_cfp in git_snap.deleted_files:
                        continue
                if (
                    claim.subtype == "symbol"
                    and norm_cfp
                    and claim.symbol
                    and (norm_cfp, claim.symbol) in claimed_deleted_symbols
                ):
                    if git_snap is None:
                        git_snap = get_git_change_snapshot(
                            self.workspace_root,
                            base_ref=effective_base_ref,
                            ignored_paths=ignored_tuple,
                        )
                    if git_snap.is_git_repo:
                        continue
                finding, rem = verify_code_reference(
                    claim=claim,
                    workspace_root=self.workspace_root,
                )
            elif claim.category == ClaimCategory.MODIFICATION:
                if git_snap is None:
                    git_snap = get_git_change_snapshot(
                        self.workspace_root,
                        base_ref=effective_base_ref,
                        ignored_paths=ignored_tuple,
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

    def _issue_gate_token(self, candidate_response: str, workspace_fingerprint: str) -> str:
        ts = int(time.time())
        secret = self.ledger.get_or_create_session_secret()
        sig = hmac.new(
            secret.encode("utf-8"),
            f"{workspace_fingerprint}:{ts}:{candidate_response}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]
        return f"tg_ok_{ts}_{sig}"

    def verify_gate_token(
        self,
        gate_token: str,
        candidate_response: str,
        workspace_fingerprint: str | None = None,
        max_age_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Verify that an HMAC gate_token was issued for this response, session, and workspace state."""
        self.ledger.load()
        current_fp = workspace_fingerprint or self.ledger.current_fingerprint()
        effective_max_age = (
            self.config.max_receipt_age_seconds
            if max_age_seconds is None
            else max_age_seconds
        )

        m = re.match(r"^tg_ok_(\d+)_([0-9a-f]{24})$", (gate_token or "").strip())
        if not m:
            return {
                "valid": False,
                "reason": "invalid_token_format",
                "issued_at": None,
                "workspace_fingerprint": current_fp,
            }

        issued_at = int(m.group(1))
        provided_sig = m.group(2)
        secret = self.ledger.session_secret
        if not secret:
            return {
                "valid": False,
                "reason": "missing_session_secret",
                "issued_at": issued_at,
                "workspace_fingerprint": current_fp,
            }

        age = time.time() - issued_at
        if age < -5:
            return {
                "valid": False,
                "reason": "token_from_future",
                "issued_at": issued_at,
                "workspace_fingerprint": current_fp,
            }
        if age > effective_max_age:
            return {
                "valid": False,
                "reason": "token_expired",
                "issued_at": issued_at,
                "workspace_fingerprint": current_fp,
            }

        expected_sig = hmac.new(
            secret.encode("utf-8"),
            f"{current_fp}:{issued_at}:{candidate_response}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:24]
        if not hmac.compare_digest(provided_sig, expected_sig):
            return {
                "valid": False,
                "reason": "signature_or_workspace_mismatch",
                "issued_at": issued_at,
                "workspace_fingerprint": current_fp,
            }

        return {
            "valid": True,
            "reason": None,
            "issued_at": issued_at,
            "workspace_fingerprint": current_fp,
        }
