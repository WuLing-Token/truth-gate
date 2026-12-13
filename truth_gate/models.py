"""Core data models for Truth-Gate."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ClaimCategory(str, Enum):
    TEST_OR_BUILD = "test_or_build"
    CODE_REFERENCE = "code_reference"
    MODIFICATION = "modification"
    ENV_DEPENDENCY = "env_dependency"


class FindingStatus(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"


class GateDecision(str, Enum):
    APPROVED = "APPROVED"
    BLOCKED = "BLOCKED"


@dataclass
class CommandReceipt:
    """Immutable receipt of a locally executed verification command."""

    receipt_id: str
    command: str
    category: str  # test | build | lint | typecheck | custom
    exit_code: int
    timestamp: float
    duration_ms: int
    workspace_fingerprint: str
    cwd: str
    stdout_tail: str = ""
    stderr_tail: str = ""
    categories: list[str] = field(default_factory=list)
    workspace_changed_during_run: bool = False

    def __post_init__(self) -> None:
        normalized: list[str] = []
        if self.category:
            normalized.append(str(self.category))
        for cat in self.categories or []:
            c = str(cat).strip()
            if c and c not in normalized:
                normalized.append(c)
        self.categories = normalized or (["custom"] if not self.category else [self.category])

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CommandReceipt":
        raw_cats = data.get("categories")
        parsed_cats = [str(c) for c in raw_cats if isinstance(c, str) and c.strip()] if isinstance(raw_cats, list) else []
        return cls(
            receipt_id=str(data["receipt_id"]),
            command=str(data["command"]),
            category=str(data["category"]),
            exit_code=int(data["exit_code"]),
            timestamp=float(data["timestamp"]),
            duration_ms=int(data.get("duration_ms", 0)),
            workspace_fingerprint=str(data["workspace_fingerprint"]),
            cwd=str(data.get("cwd", "")),
            stdout_tail=str(data.get("stdout_tail", "")),
            stderr_tail=str(data.get("stderr_tail", "")),
            categories=parsed_cats,
            workspace_changed_during_run=bool(data.get("workspace_changed_during_run", False)),
        )


@dataclass
class Claim:
    """A structured verifiable assertion extracted from a candidate response."""

    category: ClaimCategory
    raw_text: str
    subtype: str = ""  # e.g., test/build/lint/typecheck, file/line/symbol, package/script/env_var
    file_path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    symbol: str | None = None
    target: str | None = None  # package name, script name, env var, or command keyword
    action: str | None = None  # modified | added | deleted | fixed
    source: str = "extracted"  # extracted | explicit

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["category"] = self.category.value
        return data


@dataclass
class Finding:
    """Verification result for a single claim."""

    dimension: str
    status: FindingStatus
    code: str
    message: str
    claim: dict[str, Any] = field(default_factory=dict)
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dimension": self.dimension,
            "status": self.status.value,
            "code": self.code,
            "message": self.message,
            "claim": self.claim,
            "evidence": self.evidence,
        }


@dataclass
class RemediationStep:
    """Actionable requirement the agent must satisfy to pass the gate."""

    code: str
    dimension: str
    action: str
    suggested_tool: str
    suggested_args: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GateVerdict:
    """Final strict-blocking decision returned by TruthGateEngine."""

    decision: GateDecision
    allowed: bool
    policy: str
    summary: str
    workspace_fingerprint: str
    checked_claims_count: int
    passed_count: int
    failed_count: int
    findings: list[Finding] = field(default_factory=list)
    missing_evidence: list[RemediationStep] = field(default_factory=list)
    gate_token: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision.value,
            "allowed": self.allowed,
            "policy": self.policy,
            "summary": self.summary,
            "workspace_fingerprint": self.workspace_fingerprint,
            "checked_claims_count": self.checked_claims_count,
            "passed_count": self.passed_count,
            "failed_count": self.failed_count,
            "findings": [f.to_dict() for f in self.findings],
            "missing_evidence": [m.to_dict() for m in self.missing_evidence],
            "gate_token": self.gate_token,
        }
