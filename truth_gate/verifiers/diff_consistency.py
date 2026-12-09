"""Dimension 3: Modification & Git Diff Consistency Verifier."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep
from .code_reference import _extract_python_symbols


@dataclass
class GitChangeSnapshot:
    is_git_repo: bool
    workspace_root: Path | None = None
    modified_files: set[str] = field(default_factory=set)
    added_files: set[str] = field(default_factory=set)
    deleted_files: set[str] = field(default_factory=set)
    diff_by_file: dict[str, str] = field(default_factory=dict)
    changed_lines_by_file: dict[str, set[int]] = field(default_factory=dict)

    @property
    def all_changed_files(self) -> set[str]:
        return self.modified_files | self.added_files | self.deleted_files


def _run_git(workspace_root: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workspace_root),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _normalize_rel_path(path_str: str) -> str:
    return path_str.strip().strip('"').lstrip("./").replace("\\", "/")


def _split_diff_by_file(diff_text: str) -> dict[str, str]:
    by_file: dict[str, list[str]] = {}
    current_file: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)", line)
            current_file = _normalize_rel_path(m.group(2)) if m else None
            if current_file:
                by_file.setdefault(current_file, []).append(line)
        elif current_file is not None:
            by_file[current_file].append(line)
    return {k: "\n".join(v) for k, v in by_file.items()}


def _extract_changed_line_numbers(file_diff: str) -> set[int]:
    """Parse unified diff hunks to return exact modified/added line numbers in the new file."""
    changed: set[int] = set()
    new_line = 0
    in_hunk = False
    for line in file_diff.splitlines():
        if line.startswith("@@"):
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                new_line = int(m.group(1))
                count = int(m.group(2)) if m.group(2) is not None else 1
                in_hunk = True
                if count == 0:
                    # Pure deletion anchored around new_line
                    changed.add(max(1, new_line))
            continue
        if not in_hunk:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            changed.add(new_line)
            new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            changed.add(max(1, new_line))
        elif line.startswith(" "):
            new_line += 1
    return changed


def _extract_changed_diff_lines(file_diff: str, is_new_file: bool = False) -> str:
    """Return only added/removed lines and @@ hunk headers, excluding unchanged context lines."""
    if is_new_file:
        return file_diff
    relevant: list[str] = []
    for line in file_diff.splitlines():
        if line.startswith("@@"):
            parts = line.split("@@", 2)
            if len(parts) == 3 and parts[2].strip():
                relevant.append(parts[2])
        elif line.startswith("+") and not line.startswith("+++"):
            relevant.append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            relevant.append(line[1:])
    return "\n".join(relevant)


def _symbol_overlaps_changed_lines(
    workspace_root: Path | None,
    target_file: str,
    symbol: str,
    changed_lines: set[int],
) -> bool:
    """For Python files, verify via AST whether any changed line falls inside the symbol's span."""
    if not workspace_root or not changed_lines:
        return False
    fpath = workspace_root / target_file
    if fpath.suffix != ".py" or not fpath.is_file():
        return False
    try:
        source = fpath.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    py_symbols = _extract_python_symbols(source)
    spans = py_symbols.get(symbol) or py_symbols.get(symbol.split(".")[-1]) or []
    for start, end in spans:
        if any(start <= ln <= end for ln in changed_lines):
            return True
    return False


def get_git_change_snapshot(
    workspace_root: Path,
    base_ref: str | None = None,
) -> GitChangeSnapshot:
    """Collect working-tree, staged, and optional base_ref..HEAD changes."""
    root = workspace_root.resolve()
    if not (root / ".git").exists():
        return GitChangeSnapshot(is_git_repo=False, workspace_root=root)

    snap = GitChangeSnapshot(is_git_repo=True, workspace_root=root)

    # 1. Working tree & index status
    rc, status_out = _run_git(root, ["status", "--porcelain", "-uall"])
    if rc == 0:
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            xy = line[:2]
            raw_path = line[3:].strip()
            if " -> " in raw_path:
                raw_path = raw_path.split(" -> ", 1)[1]
            norm = _normalize_rel_path(raw_path)
            if norm.startswith(".truth_gate/"):
                continue
            if xy == "??" or "A" in xy:
                snap.added_files.add(norm)
            elif "D" in xy:
                snap.deleted_files.add(norm)
            else:
                snap.modified_files.add(norm)

    # 2. Diff contents (unstaged + staged)
    diff_chunks: list[str] = []
    for diff_args in (["diff", "-U3"], ["diff", "--cached", "-U3"]):
        drc, dout = _run_git(root, diff_args)
        if drc == 0 and dout.strip():
            diff_chunks.append(dout)

    # 3. Optional base_ref comparison (e.g., HEAD~1 when changes were just committed)
    if base_ref:
        ns_rc, ns_out = _run_git(root, ["diff", "--name-status", f"{base_ref}..HEAD"])
        if ns_rc == 0:
            for line in ns_out.splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                code = parts[0]
                norm = _normalize_rel_path(parts[-1])
                if norm.startswith(".truth_gate/"):
                    continue
                if code.startswith("A"):
                    snap.added_files.add(norm)
                elif code.startswith("D"):
                    snap.deleted_files.add(norm)
                else:
                    snap.modified_files.add(norm)
        drc, dout = _run_git(root, ["diff", "-U3", f"{base_ref}..HEAD"])
        if drc == 0 and dout.strip():
            diff_chunks.append(dout)

    combined_diff = "\n".join(diff_chunks)
    snap.diff_by_file = _split_diff_by_file(combined_diff)
    for fname, fdiff in snap.diff_by_file.items():
        snap.changed_lines_by_file[fname] = _extract_changed_line_numbers(fdiff)

    # For untracked new files, include their content as added diff context
    for added in snap.added_files:
        if added not in snap.diff_by_file:
            fpath = root / added
            if fpath.is_file():
                try:
                    content = fpath.read_text(encoding="utf-8", errors="replace")
                    snap.diff_by_file[added] = content
                    snap.changed_lines_by_file[added] = set(range(1, len(content.splitlines()) + 1))
                except OSError:
                    pass

    return snap


def verify_diff_consistency(
    claim: Claim,
    snapshot: GitChangeSnapshot,
) -> Tuple[Finding, RemediationStep | None]:
    """Verify claimed modifications/fixes against actual git status & diff."""
    if not snapshot.is_git_repo:
        return (
            Finding(
                dimension="diff_consistency",
                status=FindingStatus.FAIL,
                code="NOT_A_GIT_REPO",
                message=(
                    "Cannot verify modification claim because workspace is not a Git repository."
                ),
                claim=claim.to_dict(),
            ),
            RemediationStep(
                code="NOT_A_GIT_REPO",
                dimension="diff_consistency",
                action="Initialize a Git repository or provide verifiable git diff context before claiming landed modifications.",
                suggested_tool="truth_gate_ledger_status",
                suggested_args={},
            ),
        )

    # Case 1: General workspace modification claim (no specific file named)
    if not claim.file_path:
        if not snapshot.all_changed_files:
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="NO_WORKSPACE_CHANGES",
                    message=(
                        f"Claimed modification ({claim.raw_text!r}), but git working tree "
                        f"has zero changes."
                    ),
                    claim=claim.to_dict(),
                    evidence={"changed_files": []},
                ),
                RemediationStep(
                    code="NO_WORKSPACE_CHANGES",
                    dimension="diff_consistency",
                    action=(
                        "Apply the actual code edits to the workspace (or pass base_ref if already committed) "
                        "before claiming modifications were made."
                    ),
                    suggested_tool="truth_gate_ledger_status",
                    suggested_args={},
                ),
            )
        return (
            Finding(
                dimension="diff_consistency",
                status=FindingStatus.PASS,
                code="WORKSPACE_CHANGES_VERIFIED",
                message=f"Verified {len(snapshot.all_changed_files)} changed file(s) in git workspace.",
                claim=claim.to_dict(),
                evidence={"changed_files": sorted(snapshot.all_changed_files)[:20]},
            ),
            None,
        )

    # Case 2: Specific file modification claim
    target_file = _normalize_rel_path(claim.file_path)
    action = (claim.action or "modified").lower()

    if action == "deleted":
        if target_file not in snapshot.deleted_files:
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="FILE_NOT_DELETED",
                    message=f"Claimed '{target_file}' was deleted, but git does not show it as deleted.",
                    claim=claim.to_dict(),
                    evidence={"deleted_files": sorted(snapshot.deleted_files)},
                ),
                RemediationStep(
                    code="FILE_NOT_DELETED",
                    dimension="diff_consistency",
                    action=f"Actually remove '{target_file}' or revise your response to reflect current git status.",
                    suggested_tool="truth_gate_ledger_status",
                    suggested_args={},
                ),
            )
    elif action == "added":
        if target_file not in (snapshot.added_files | snapshot.modified_files):
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="FILE_NOT_ADDED",
                    message=f"Claimed '{target_file}' was added/created, but git shows no addition or change for it.",
                    claim=claim.to_dict(),
                    evidence={"changed_files": sorted(snapshot.all_changed_files)},
                ),
                RemediationStep(
                    code="FILE_NOT_ADDED",
                    dimension="diff_consistency",
                    action=f"Create '{target_file}' on disk or correct the filename in your response.",
                    suggested_tool="truth_gate_ledger_status",
                    suggested_args={},
                ),
            )
    else:
        if target_file not in snapshot.all_changed_files:
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="UNMODIFIED_FILE",
                    message=(
                        f"Claimed '{target_file}' was {action}, but git diff shows it is untouched."
                    ),
                    claim=claim.to_dict(),
                    evidence={
                        "claimed_file": target_file,
                        "actual_changed_files": sorted(snapshot.all_changed_files),
                    },
                ),
                RemediationStep(
                    code="UNMODIFIED_FILE",
                    dimension="diff_consistency",
                    action=(
                        f"Apply the intended edit to '{target_file}' (or pass base_ref if committed) "
                        f"before claiming it was {action}."
                    ),
                    suggested_tool="truth_gate_ledger_status",
                    suggested_args={},
                ),
            )

    # Case 3: Symbol-level check via Python AST line-span overlap + changed diff lines/hunk headers
    if claim.symbol:
        raw_diff = snapshot.diff_by_file.get(target_file, "")
        is_new = target_file in snapshot.added_files and not raw_diff.startswith("diff --git ")
        changed_only = _extract_changed_diff_lines(raw_diff, is_new_file=is_new)
        leaf_symbol = claim.symbol.split(".")[-1]
        in_changed_diff = bool(re.search(rf"\b{re.escape(leaf_symbol)}\b", changed_only))
        in_ast_span = _symbol_overlaps_changed_lines(
            snapshot.workspace_root,
            target_file,
            claim.symbol,
            snapshot.changed_lines_by_file.get(target_file, set()),
        )
        if not (in_changed_diff or in_ast_span):
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="SYMBOL_NOT_IN_DIFF",
                    message=(
                        f"Claimed symbol '{claim.symbol}' in '{target_file}' was {action}, "
                        f"but '{leaf_symbol}' does not overlap any changed diff lines."
                    ),
                    claim=claim.to_dict(),
                    evidence={"claimed_file": target_file, "claimed_symbol": claim.symbol},
                ),
                RemediationStep(
                    code="SYMBOL_NOT_IN_DIFF",
                    dimension="diff_consistency",
                    action=(
                        f"Verify that your edit in '{target_file}' actually modified '{claim.symbol}'."
                    ),
                    suggested_tool="truth_gate_ledger_status",
                    suggested_args={},
                ),
            )

    return (
        Finding(
            dimension="diff_consistency",
            status=FindingStatus.PASS,
            code="DIFF_VERIFIED",
            message=f"Verified git diff matches claimed {action} on '{target_file}'.",
            claim=claim.to_dict(),
            evidence={
                "file": target_file,
                "action": action,
                "symbol": claim.symbol,
            },
        ),
        None,
    )
