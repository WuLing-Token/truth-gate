"""Truth-Gate: Strict evidence-based verification gate for AI coding agents."""

from .engine import TruthGateEngine
from .ledger import EvidenceLedger
from .models import (
    Claim,
    ClaimCategory,
    CommandReceipt,
    Finding,
    FindingStatus,
    GateDecision,
    GateVerdict,
    RemediationStep,
)

__version__ = "0.1.0"

__all__ = [
    "TruthGateEngine",
    "EvidenceLedger",
    "Claim",
    "ClaimCategory",
    "CommandReceipt",
    "Finding",
    "FindingStatus",
    "GateDecision",
    "GateVerdict",
    "RemediationStep",
]
