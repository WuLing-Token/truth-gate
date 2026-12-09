"""Truth-Gate: Strict evidence-based verification gate for AI coding agents."""

from .adapters import SUPPORTED_HOSTS, build_adapter_files, write_adapter_files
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

__version__ = "0.2.0"

__all__ = [
    "TruthGateEngine",
    "EvidenceLedger",
    "SUPPORTED_HOSTS",
    "build_adapter_files",
    "write_adapter_files",
    "Claim",
    "ClaimCategory",
    "CommandReceipt",
    "Finding",
    "FindingStatus",
    "GateDecision",
    "GateVerdict",
    "RemediationStep",
]
