"""Session Evidence Ledger with workspace fingerprinting and anti-staleness checks."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .models import CommandReceipt

IGNORED_DIRS = {
    ".git",
    ".truth_gate",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    ".mypy_cache",
    ".pytest_cache",
    "dist",
    "build",
}


def compute_workspace_fingerprint(workspace_root: Path) -> str:
    """Compute a deterministic fingerprint of the workspace's current file state.

    Uses Git HEAD + status + content hashes of dirty/untracked files when inside a
    Git repository; falls back to walking source file mtimes/sizes otherwise.
    Any edit after a command run changes this fingerprint and invalidates stale receipts.
    """
    hasher = hashlib.sha256()
    root = workspace_root.resolve()

    if (root / ".git").exists():
        head = _run_git(root, ["rev-parse", "HEAD"])
        hasher.update(f"HEAD:{head}\n".encode("utf-8"))

        status_out = _run_git(root, ["status", "--porcelain", "-uall"])
        hasher.update(f"STATUS:\n{status_out}\n".encode("utf-8"))

        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            rel_path = line[3:].strip()
            if " -> " in rel_path:
                rel_path = rel_path.split(" -> ", 1)[1].strip()
            rel_path = rel_path.strip('"')
            if rel_path.startswith(".truth_gate"):
                continue
            target = root / rel_path
            if target.is_file():
                try:
                    data = target.read_bytes()
                    file_hash = hashlib.sha256(data).hexdigest()
                    hasher.update(f"FILE:{rel_path}:{file_hash}\n".encode("utf-8"))
                except OSError:
                    hasher.update(f"FILE:{rel_path}:UNREADABLE\n".encode("utf-8"))
            else:
                hasher.update(f"MISSING:{rel_path}\n".encode("utf-8"))
        return hasher.hexdigest()[:24]

    entries: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in IGNORED_DIRS)
        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            rel = full.relative_to(root).as_posix()
            try:
                st = full.stat()
                entries.append(f"{rel}:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                entries.append(f"{rel}:ERR")
    hasher.update("\n".join(entries).encode("utf-8"))
    return hasher.hexdigest()[:24]


def _run_git(cwd: Path, args: list[str]) -> str:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def infer_command_category(command: str) -> str:
    """Classify a shell command into test, build, lint, typecheck, or custom."""
    low = command.lower()
    if any(
        tok in low
        for tok in (
            "pytest",
            "unittest",
            "vitest",
            "jest",
            "mocha",
            "go test",
            "cargo test",
            "npm test",
            "npm run test",
            "pnpm test",
            "yarn test",
            "mvn test",
            "gradle test",
        )
    ):
        return "test"
    if any(
        tok in low
        for tok in (
            "mypy",
            "pyright",
            "tsc",
            "typecheck",
            "type-check",
            "flow check",
        )
    ):
        return "typecheck"
    if any(
        tok in low
        for tok in (
            "ruff",
            "flake8",
            "pylint",
            "eslint",
            "biome",
            "clippy",
            "golangci-lint",
            "npm run lint",
            "pnpm lint",
        )
    ):
        return "lint"
    if any(
        tok in low
        for tok in (
            "npm run build",
            "pnpm build",
            "yarn build",
            "vite build",
            "webpack",
            "cargo build",
            "go build",
            "mvn package",
            "gradle build",
            "python -m build",
            "make build",
            "gcc ",
            "g++ ",
            "clang ",
        )
    ):
        return "build"
    return "custom"


class EvidenceLedger:
    """Stores, loads, and validates command execution receipts for a workspace."""

    def __init__(
        self,
        workspace_root: str | Path,
        ledger_path: str | Path | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        if ledger_path is not None:
            self.ledger_path = Path(ledger_path).resolve()
        else:
            self.ledger_path = self.workspace_root / ".truth_gate" / "ledger.json"
        self._receipts: list[CommandReceipt] = []
        self.load()

    def load(self) -> None:
        if not self.ledger_path.is_file():
            self._receipts = []
            return
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            self._receipts = [
                CommandReceipt.from_dict(item) for item in raw.get("receipts", [])
            ]
        except (OSError, ValueError, KeyError):
            self._receipts = []

    def save(self) -> None:
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "workspace_root": str(self.workspace_root),
            "receipts": [r.to_dict() for r in self._receipts],
        }
        self.ledger_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def clear(self) -> int:
        count = len(self._receipts)
        self._receipts = []
        self.save()
        return count

    @property
    def receipts(self) -> list[CommandReceipt]:
        return list(self._receipts)

    def current_fingerprint(self) -> str:
        return compute_workspace_fingerprint(self.workspace_root)

    def run_and_record(
        self,
        command: str,
        category: str | None = None,
        timeout_seconds: int = 120,
        cwd: str | None = None,
    ) -> CommandReceipt:
        """Execute a verification command locally and seal its receipt in the ledger."""
        exec_cwd = (
            (self.workspace_root / cwd).resolve()
            if cwd
            else self.workspace_root
        )
        try:
            exec_cwd.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError("cwd must remain within workspace_root") from exc

        resolved_category = category or infer_command_category(command)
        started = time.monotonic()
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(exec_cwd),
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            exit_code = proc.returncode
            stdout_tail = proc.stdout[-1500:] if proc.stdout else ""
            stderr_tail = proc.stderr[-1500:] if proc.stderr else ""
        except subprocess.TimeoutExpired as exc:
            exit_code = 124
            raw_out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            raw_err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
            stdout_tail = raw_out[-1500:]
            stderr_tail = (raw_err + f"\nCommand timed out after {timeout_seconds}s.").strip()[-1500:]

        duration_ms = int((time.monotonic() - started) * 1000)
        fingerprint = self.current_fingerprint()

        receipt = CommandReceipt(
            receipt_id=f"rcpt_{uuid.uuid4().hex[:12]}",
            command=command,
            category=resolved_category,
            exit_code=exit_code,
            timestamp=time.time(),
            duration_ms=duration_ms,
            workspace_fingerprint=fingerprint,
            cwd=str(exec_cwd.relative_to(self.workspace_root)) if exec_cwd != self.workspace_root else ".",
            stdout_tail=stdout_tail,
            stderr_tail=stderr_tail,
        )
        self._receipts.append(receipt)
        self.save()
        return receipt

    def record_receipt(self, receipt: CommandReceipt) -> CommandReceipt:
        """Record an already constructed receipt (useful for programmatic integration)."""
        self._receipts.append(receipt)
        self.save()
        return receipt

    def status_summary(self, max_age_seconds: int = 1800) -> dict[str, Any]:
        """Summarize all receipts and whether each is FRESH or STALE."""
        now = time.time()
        current_fp = self.current_fingerprint()
        items = []
        for r in self._receipts:
            age = round(now - r.timestamp, 1)
            fp_match = r.workspace_fingerprint == current_fp
            within_ttl = age <= max_age_seconds
            fresh = fp_match and within_ttl
            items.append(
                {
                    "receipt_id": r.receipt_id,
                    "command": r.command,
                    "category": r.category,
                    "exit_code": r.exit_code,
                    "age_seconds": age,
                    "fresh": fresh,
                    "stale_reason": (
                        None
                        if fresh
                        else (
                            "workspace_modified_after_run"
                            if not fp_match
                            else "receipt_expired"
                        )
                    ),
                }
            )
        return {
            "workspace_root": str(self.workspace_root),
            "workspace_fingerprint": current_fp,
            "receipt_count": len(items),
            "receipts": items,
        }
