"""Session Evidence Ledger with workspace fingerprinting and anti-staleness checks."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import secrets
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import CommandReceipt
from .windows_process import WindowsCommandJob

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

_READ_ONLY_CMD_HEADS = {
    "cat",
    "less",
    "more",
    "head",
    "tail",
    "echo",
    "printf",
    "grep",
    "rg",
    "ag",
    "ls",
    "dir",
    "find",
    "stat",
    "file",
    "wc",
    "sed",
    "awk",
    "bat",
}

_CATEGORY_PATTERNS: tuple[tuple[str, tuple[re.Pattern[str], ...]], ...] = (
    (
        "test",
        (
            re.compile(r"\b(?:pytest|unittest|vitest|jest|mocha|rspec|phpunit)\b", re.I),
            re.compile(r"\b(?:go|cargo|dotnet|swift|flutter|bun|deno)\s+test\b", re.I),
            re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?test(?::[A-Za-z0-9_-]+)?\b", re.I),
            re.compile(r"(?:(?:\./)?gradlew|\bmvn|\bgradle)\s+test\b", re.I),
            re.compile(r"\bmake\s+test\b", re.I),
        ),
    ),
    (
        "typecheck",
        (
            re.compile(r"\b(?:mypy|pyright|tsc|typecheck|type-check)\b", re.I),
            re.compile(r"\bflow\s+check\b", re.I),
            re.compile(r"\bcargo\s+check\b", re.I),
            re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?type[-_]?check(?::[A-Za-z0-9_-]+)?\b", re.I),
            re.compile(r"\bmake\s+type[-_]?check\b", re.I),
        ),
    ),
    (
        "lint",
        (
            re.compile(r"\b(?:ruff|flake8|pylint|eslint|biome|clippy|golangci-lint)\b", re.I),
            re.compile(r"\bgo\s+vet\b", re.I),
            re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?lint(?::[A-Za-z0-9_-]+)?\b", re.I),
            re.compile(r"\bmake\s+lint\b", re.I),
        ),
    ),
    (
        "build",
        (
            re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?build(?::[A-Za-z0-9_-]+)?\b", re.I),
            re.compile(r"\b(?:vite|cargo|go|dotnet|gradle)\s+build\b", re.I),
            re.compile(r"\./gradlew\s+build\b", re.I),
            re.compile(r"\bwebpack\b", re.I),
            re.compile(r"\bmvn\s+(?:package|compile)\b", re.I),
            re.compile(r"\bpython3?\s+-m\s+build\b", re.I),
            re.compile(r"\bmake\s+build\b", re.I),
            re.compile(r"(?:\bgcc\b|\bclang\b|(?:^|[\s/])g\+\+(?=\s|$))", re.I),
        ),
    ),
)


def _normalize_git_rel_path(path_str: str) -> str:
    cleaned = path_str.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _run_git(cwd: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _git_toplevel(workspace_root: Path) -> Path | None:
    rc, out = _run_git(workspace_root, ["rev-parse", "--show-toplevel"])
    if rc != 0:
        return None
    top = out.strip()
    if not top:
        return None
    return Path(top).resolve()


def _matches_ignored_rel(rel_path: str, ignored_patterns: tuple[str, ...]) -> bool:
    if not ignored_patterns:
        return False
    norm = _normalize_git_rel_path(rel_path).rstrip("/")
    for raw_pat in ignored_patterns:
        pat = _normalize_git_rel_path(raw_pat).rstrip("/")
        if not pat:
            continue
        if norm == pat or norm.startswith(pat + "/"):
            return True
        if any(ch in pat for ch in "*?[") and fnmatch.fnmatch(norm, pat):
            return True
    return False


def _is_ignored_truth_gate_path(
    git_root: Path,
    workspace_root: Path,
    repo_rel_path: str,
    extra_ignored: tuple[Path, ...],
    ignored_rel_paths: tuple[str, ...] = (),
) -> bool:
    norm = _normalize_git_rel_path(repo_rel_path).rstrip("/")
    if norm == ".truth_gate" or norm.startswith(".truth_gate/"):
        return True

    target = (git_root / norm).resolve()
    try:
        rel_ws = target.relative_to(workspace_root).as_posix()
        if rel_ws == ".truth_gate" or rel_ws.startswith(".truth_gate/"):
            return True
        if _matches_ignored_rel(rel_ws, ignored_rel_paths):
            return True
    except ValueError:
        pass

    if _matches_ignored_rel(norm, ignored_rel_paths):
        return True

    for ignored_path in extra_ignored:
        try:
            ign_res = ignored_path.resolve()
        except OSError:
            continue
        if target == ign_res or target.is_relative_to(ign_res):
            return True
    return False


def compute_workspace_fingerprint(
    workspace_root: Path,
    extra_ignored_paths: tuple[Path, ...] = (),
    ignored_paths: tuple[str, ...] = (),
) -> str:
    """Compute a deterministic fingerprint of the workspace's current file state.

    Uses Git HEAD + status + content hashes of dirty/untracked files when inside a
    Git repository; falls back to walking source file mtimes/sizes otherwise.
    Any edit after a command run changes this fingerprint and invalidates stale receipts.
    """
    hasher = hashlib.sha256()
    root = workspace_root.resolve()

    git_root = _git_toplevel(root)
    if git_root is not None:
        rc_head, raw_head = _run_git(root, ["rev-parse", "--verify", "HEAD"])
        head = raw_head.strip() if rc_head == 0 and raw_head.strip() else "UNBORN"
        hasher.update(f"HEAD:{head}\n".encode("utf-8"))

        rc_status, raw_status = _run_git(
            root, ["status", "--porcelain", "-z", "-uall", "--", "."]
        )
        if rc_status == 0:
            tokens = raw_status.split("\x00")
            parsed_entries: list[tuple[str, str, str]] = []
            i = 0
            while i < len(tokens):
                entry = tokens[i]
                i += 1
                if not entry or len(entry) < 4:
                    continue
                xy = entry[:2]
                rel_path = entry[3:]
                orig_path = ""
                if ("R" in xy or "C" in xy) and i < len(tokens):
                    orig_path = tokens[i]
                    i += 1
                if _is_ignored_truth_gate_path(
                    git_root,
                    root,
                    rel_path,
                    extra_ignored_paths,
                    ignored_rel_paths=ignored_paths,
                ):
                    continue
                norm_path = _normalize_git_rel_path(rel_path)
                norm_orig = _normalize_git_rel_path(orig_path) if orig_path else ""
                parsed_entries.append((xy, norm_path, norm_orig))

            parsed_entries.sort()
            for xy, norm_path, norm_orig in parsed_entries:
                hasher.update(f"STATUS:{xy}:{norm_path}:{norm_orig}\n".encode("utf-8"))
                target = git_root / norm_path
                if target.is_file():
                    try:
                        data = target.read_bytes()
                        file_hash = hashlib.sha256(data).hexdigest()
                        hasher.update(f"FILE:{norm_path}:{file_hash}\n".encode("utf-8"))
                    except OSError:
                        hasher.update(f"FILE:{norm_path}:UNREADABLE\n".encode("utf-8"))
                else:
                    hasher.update(f"MISSING:{norm_path}\n".encode("utf-8"))
        return hasher.hexdigest()[:24]

    ignored_resolved: set[Path] = set()
    for p in extra_ignored_paths:
        try:
            ignored_resolved.add(p.resolve())
        except OSError:
            pass

    entries: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        kept_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in IGNORED_DIRS:
                continue
            dpath = Path(dirpath) / d
            if dpath.resolve() in ignored_resolved:
                continue
            drel = dpath.relative_to(root).as_posix()
            if _matches_ignored_rel(drel, ignored_paths):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            full = Path(dirpath) / fname
            try:
                if full.resolve() in ignored_resolved:
                    continue
            except OSError:
                pass
            rel = full.relative_to(root).as_posix()
            if _matches_ignored_rel(rel, ignored_paths):
                continue
            try:
                st = full.stat()
                entries.append(f"{rel}:{st.st_size}:{st.st_mtime_ns}")
            except OSError:
                entries.append(f"{rel}:ERR")
    hasher.update("\n".join(entries).encode("utf-8"))
    return hasher.hexdigest()[:24]


@contextmanager
def _file_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _strip_quoted_tokens(command: str) -> str:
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
            out.append(" _Q_ ")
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
            out.append(" _Q_ ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def infer_command_categories(command: str) -> list[str]:
    """Classify a (possibly compound) shell command into verification categories."""
    unquoted = _strip_quoted_tokens(command)
    segments = [seg.strip() for seg in re.split(r"&&|\|\||;|\|", unquoted) if seg.strip()]
    env_assign_re = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)+")

    found: list[str] = []
    for seg in segments:
        cleaned = env_assign_re.sub("", seg).lstrip("({ \t")
        if not cleaned:
            continue
        first_tok = cleaned.split(None, 1)[0]
        cmd_head = first_tok.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        if cmd_head in _READ_ONLY_CMD_HEADS:
            continue
        for cat, patterns in _CATEGORY_PATTERNS:
            if any(p.search(cleaned) for p in patterns):
                if cat not in found:
                    found.append(cat)

    return found or ["custom"]


def infer_command_category(command: str) -> str:
    """Classify a shell command into its primary verification category."""
    return infer_command_categories(command)[0]


class EvidenceLedger:
    """Stores, loads, and validates command execution receipts for a workspace."""

    def __init__(
        self,
        workspace_root: str | Path,
        ledger_path: str | Path | None = None,
        max_receipts: int = 200,
        ignored_paths: tuple[str, ...] | list[str] = (),
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        if ledger_path is not None:
            self.ledger_path = Path(ledger_path).resolve()
        else:
            self.ledger_path = self.workspace_root / ".truth_gate" / "ledger.json"
        self.max_receipts = max(1, int(max_receipts))
        self.ignored_paths = tuple(str(p) for p in ignored_paths if p)
        self._lock_path = self.ledger_path.with_suffix(".lock")
        self._lock = threading.RLock()
        self._receipts: list[CommandReceipt] = []
        self._session_secret: str | None = None
        self._session_base_head: str | None = None
        self.load()
        if self._session_base_head is None:
            self._session_base_head = self.current_git_head()

    def current_git_head(self) -> str | None:
        if _git_toplevel(self.workspace_root) is None:
            return None
        rc, out = _run_git(self.workspace_root, ["rev-parse", "--verify", "HEAD"])
        head = out.strip()
        return head if rc == 0 and head else None

    def is_ancestor(self, ancestor: str, descendant: str = "HEAD") -> bool:
        rc, _ = _run_git(
            self.workspace_root,
            ["merge-base", "--is-ancestor", ancestor, descendant],
        )
        return rc == 0

    @property
    def session_secret(self) -> str | None:
        with self._lock:
            return self._session_secret

    @property
    def session_base_head(self) -> str | None:
        with self._lock:
            return self._session_base_head

    def get_or_create_session_secret(self) -> str:
        with self._lock:
            if self._session_secret:
                return self._session_secret
            with _file_lock(self._lock_path):
                self._load_unlocked()
                if not self._session_secret:
                    self._session_secret = secrets.token_hex(32)
                    self._save_unlocked()
                return self._session_secret

    def _load_unlocked(self) -> None:
        if not self.ledger_path.is_file():
            self._receipts = []
            self._session_secret = None
            return
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
            self._receipts = [
                CommandReceipt.from_dict(item) for item in raw.get("receipts", [])
            ]
            raw_secret = raw.get("session_secret")
            if isinstance(raw_secret, str) and raw_secret:
                self._session_secret = raw_secret
            raw_base = raw.get("session_base_head")
            if isinstance(raw_base, str) and raw_base:
                self._session_base_head = raw_base
        except (OSError, ValueError, KeyError, TypeError):
            self._receipts = []

    def _save_unlocked(self) -> None:
        if len(self._receipts) > self.max_receipts:
            self._receipts = self._receipts[-self.max_receipts :]

        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "version": 2,
            "workspace_root": str(self.workspace_root),
            "receipts": [r.to_dict() for r in self._receipts],
        }
        if self._session_base_head is not None:
            payload["session_base_head"] = self._session_base_head
        if self._session_secret is not None:
            payload["session_secret"] = self._session_secret

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.ledger_path.parent),
                prefix=".ledger.",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = tf.name
                json.dump(payload, tf, ensure_ascii=False, indent=2)
                tf.flush()
                os.fsync(tf.fileno())
            os.replace(tmp_path, self.ledger_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def load(self) -> None:
        with self._lock:
            if self.ledger_path.is_file() or self._lock_path.is_file():
                with _file_lock(self._lock_path):
                    self._load_unlocked()
            else:
                self._receipts = []

    def save(self) -> None:
        with self._lock:
            with _file_lock(self._lock_path):
                self._save_unlocked()

    def clear(self) -> int:
        with self._lock:
            with _file_lock(self._lock_path):
                self._load_unlocked()
                count = len(self._receipts)
                self._receipts = []
                self._session_base_head = self.current_git_head()
                self._save_unlocked()
                return count

    @property
    def receipts(self) -> list[CommandReceipt]:
        with self._lock:
            return list(self._receipts)

    def current_fingerprint(self) -> str:
        return compute_workspace_fingerprint(
            self.workspace_root,
            extra_ignored_paths=(self.ledger_path, self._lock_path),
            ignored_paths=self.ignored_paths,
        )

    def run_and_record(
        self,
        command: str,
        category: str | None = None,
        timeout_seconds: int = 120,
        cwd: str | None = None,
    ) -> CommandReceipt:
        """Execute a verification command locally and seal its receipt in the ledger."""
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, int)
            or not (1 <= timeout_seconds <= 3600)
        ):
            raise ValueError("timeout_seconds must be an integer between 1 and 3600")

        exec_cwd = (
            (self.workspace_root / cwd).resolve()
            if cwd
            else self.workspace_root
        )
        try:
            exec_cwd.relative_to(self.workspace_root)
        except ValueError as exc:
            raise ValueError("cwd must remain within workspace_root") from exc
        if not exec_cwd.is_dir():
            raise ValueError(f"cwd does not exist or is not a directory: {exec_cwd}")

        inferred = infer_command_categories(command)
        if category:
            resolved_category = category
            resolved_categories = [category] + [
                c for c in inferred if c != category and c != "custom"
            ]
        else:
            resolved_category = inferred[0]
            resolved_categories = inferred

        fingerprint_before = self.current_fingerprint()
        started = time.monotonic()
        job = WindowsCommandJob() if os.name == "nt" else None
        try:
            start = job.start if job else subprocess.Popen
            proc = start(
                command,
                shell=True,
                cwd=str(exec_cwd),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=(os.name != "nt"),
            )
        except BaseException:
            if job:
                job.close()
            raise
        try:
            stdout_full, stderr_full = proc.communicate(timeout=timeout_seconds)
            exit_code = proc.returncode if proc.returncode is not None else 1
            stdout_tail = stdout_full[-1500:] if stdout_full else ""
            stderr_tail = stderr_full[-1500:] if stderr_full else ""
        except subprocess.TimeoutExpired:
            exit_code = 124
            if os.name != "nt":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError:
                    proc.kill()
            else:
                job.terminate()
            try:
                raw_out, raw_err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                raw_out, raw_err = "", ""
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=1)
                except subprocess.SubprocessError:
                    pass
            stdout_tail = (raw_out or "")[-1500:]
            stderr_tail = (
                (raw_err or "") + f"\nCommand timed out after {timeout_seconds}s."
            ).strip()[-1500:]
        finally:
            if job:
                job.close()

        duration_ms = int((time.monotonic() - started) * 1000)
        fingerprint = self.current_fingerprint()

        receipt = CommandReceipt(
            receipt_id=f"rcpt_{uuid.uuid4().hex[:12]}",
            command=command,
            category=resolved_category,
            categories=resolved_categories,
            exit_code=exit_code,
            timestamp=time.time(),
            duration_ms=duration_ms,
            workspace_fingerprint=fingerprint,
            workspace_changed_during_run=fingerprint_before != fingerprint,
            cwd=exec_cwd.relative_to(self.workspace_root).as_posix()
            if exec_cwd != self.workspace_root
            else ".",
            stdout_tail=stdout_tail,
            stderr_tail=stderr_tail,
        )
        with self._lock:
            with _file_lock(self._lock_path):
                self._load_unlocked()
                self._receipts.append(receipt)
                self._save_unlocked()
        return receipt

    def record_receipt(self, receipt: CommandReceipt) -> CommandReceipt:
        """Record an already constructed receipt (useful for programmatic integration)."""
        with self._lock:
            with _file_lock(self._lock_path):
                self._load_unlocked()
                self._receipts.append(receipt)
                self._save_unlocked()
        return receipt

    def status_summary(self, max_age_seconds: int = 1800) -> dict[str, Any]:
        """Summarize all receipts and whether each is FRESH or STALE."""
        now = time.time()
        current_fp = self.current_fingerprint()
        receipts_snapshot = self.receipts
        items = []
        for r in receipts_snapshot:
            age = round(now - r.timestamp, 1)
            fp_match = r.workspace_fingerprint == current_fp
            within_ttl = age <= max_age_seconds
            fresh = fp_match and within_ttl and not r.workspace_changed_during_run
            items.append(
                {
                    "receipt_id": r.receipt_id,
                    "command": r.command,
                    "category": r.category,
                    "categories": list(r.categories),
                    "exit_code": r.exit_code,
                    "age_seconds": age,
                    "fresh": fresh,
                    "stale_reason": (
                        None
                        if fresh
                        else (
                            "workspace_changed_during_run"
                            if r.workspace_changed_during_run
                            else "workspace_modified_after_run"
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
