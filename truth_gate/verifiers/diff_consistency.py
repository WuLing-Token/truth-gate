"""Dimension 3: Modification & Git Diff Consistency Verifier."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep
from .code_reference import _extract_python_ast_info, _extract_python_symbols, _find_generic_symbol_lines


@dataclass
class GitChangeSnapshot:
    is_git_repo: bool
    workspace_root: Path | None = None
    modified_files: set[str] = field(default_factory=set)
    added_files: set[str] = field(default_factory=set)
    deleted_files: set[str] = field(default_factory=set)
    diff_by_file: dict[str, str] = field(default_factory=dict)
    changed_lines_by_file: dict[str, set[int]] = field(default_factory=dict)
    base_ref: str = "HEAD"

    @property
    def all_changed_files(self) -> set[str]:
        return self.modified_files | self.added_files | self.deleted_files


def _run_git(workspace_root: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=str(workspace_root),
            capture_output=True,
            text=True,
            timeout=15,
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


def _normalize_rel_path(path_str: str) -> str:
    cleaned = path_str.strip()
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1]
    cleaned = cleaned.replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _strip_diff_header_path(raw_path: str, prefix: str = "") -> str | None:
    cleaned = raw_path.rstrip("\r\n")
    if "\t" in cleaned:
        cleaned = cleaned.split("\t", 1)[0]
    cleaned = cleaned.strip()
    if cleaned == "/dev/null":
        return None
    if len(cleaned) >= 2 and cleaned[0] == '"' and cleaned[-1] == '"':
        cleaned = cleaned[1:-1]
    if prefix and cleaned.startswith(prefix):
        cleaned = cleaned[len(prefix) :]
    return _normalize_rel_path(cleaned)


def _parse_diff_git_header(line: str) -> str | None:
    m_quoted = re.match(r'^diff --git (?:"a/(.+?)"|a/(.+?)) (?:"b/(.+)"|b/(.+))$', line)
    if m_quoted:
        b_path = m_quoted.group(3) or m_quoted.group(4)
        if b_path:
            return _normalize_rel_path(b_path)

    rest = line[len("diff --git ") :]
    if rest.startswith("a/") and (len(rest) - 1) % 2 == 0:
        mid = (len(rest) - 1) // 2
        if rest[mid : mid + 3] == " b/" and rest[2:mid] == rest[mid + 3 :]:
            return _normalize_rel_path(rest[mid + 3 :])

    m = re.match(r"^diff --git a/(.+?) b/(.+)$", line)
    if m:
        return _normalize_rel_path(m.group(2))
    return None


def _split_diff_by_file(diff_text: str) -> dict[str, str]:
    by_file: dict[str, list[str]] = {}
    sections: list[list[str]] = []
    current_lines: list[str] | None = None

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if current_lines is not None:
                sections.append(current_lines)
            current_lines = [line]
        elif current_lines is not None:
            current_lines.append(line)

    if current_lines is not None:
        sections.append(current_lines)

    for sec in sections:
        fallback_path = _parse_diff_git_header(sec[0])
        rename_to_path: str | None = None
        plus_path: str | None = None
        minus_path: str | None = None

        for line in sec[1:]:
            if line.startswith("@@"):
                break
            if line.startswith("rename to "):
                rename_to_path = _strip_diff_header_path(line[len("rename to ") :])
            elif line.startswith("+++ "):
                plus_path = _strip_diff_header_path(line[4:], prefix="b/")
            elif line.startswith("--- "):
                minus_path = _strip_diff_header_path(line[4:], prefix="a/")

        final_path = rename_to_path or plus_path or minus_path or fallback_path
        if final_path:
            by_file.setdefault(final_path, []).extend(sec)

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


def _extract_changed_diff_lines(
    file_diff: str,
    is_new_file: bool = False,
    include_hunk_headers: bool = True,
) -> str:
    """Return only added/removed lines and optional @@ hunk headers, excluding unchanged context."""
    if is_new_file:
        return file_diff
    relevant: list[str] = []
    for line in file_diff.splitlines():
        if line.startswith("@@"):
            if include_hunk_headers:
                parts = line.split("@@", 2)
                if len(parts) == 3 and parts[2].strip():
                    relevant.append(parts[2])
        elif line.startswith("+") and not line.startswith("+++"):
            relevant.append(line[1:])
        elif line.startswith("-") and not line.startswith("---"):
            relevant.append(line[1:])
    return "\n".join(relevant)


def _extract_removed_diff_lines(file_diff: str) -> str:
    """Return only removed lines from a unified diff."""
    removed: list[str] = []
    for line in file_diff.splitlines():
        if line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
    return "\n".join(removed)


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
    ignored_paths: tuple[str, ...] = (),
) -> GitChangeSnapshot:
    """Collect working-tree, staged, and optional base_ref changes."""
    import fnmatch

    root = workspace_root.resolve()
    git_root = _git_toplevel(root)
    if git_root is None:
        return GitChangeSnapshot(is_git_repo=False, workspace_root=root)

    snap = GitChangeSnapshot(is_git_repo=True, workspace_root=root, base_ref=base_ref or "HEAD")

    try:
        rel_ws = root.relative_to(git_root).as_posix()
        ws_prefix = "" if rel_ws in ("", ".") else rel_ws.rstrip("/") + "/"
    except ValueError:
        ws_prefix = ""

    norm_ignored = tuple(_normalize_rel_path(p).rstrip("/") for p in ignored_paths if p)

    def _to_workspace_rel(repo_path: str) -> str | None:
        norm = _normalize_rel_path(repo_path)
        if not norm:
            return None
        if ws_prefix:
            if not norm.startswith(ws_prefix):
                return None
            norm = norm[len(ws_prefix) :]
        norm = norm.rstrip("/")
        if not norm or norm == ".truth_gate" or norm.startswith(".truth_gate/"):
            return None
        for pat in norm_ignored:
            if not pat:
                continue
            if norm == pat or norm.startswith(pat + "/"):
                return None
            if any(ch in pat for ch in "*?[") and fnmatch.fnmatch(norm, pat):
                return None
        return norm

    # 1. Working tree & index status (NUL-delimited with unquoted UTF-8 paths)
    rc, status_out = _run_git(root, ["status", "--porcelain", "-z", "-uall", "--", "."])
    if rc == 0:
        tokens = status_out.split("\x00")
        i = 0
        while i < len(tokens):
            entry = tokens[i]
            i += 1
            if not entry or len(entry) < 4:
                continue
            xy = entry[:2]
            raw_path = entry[3:]
            orig_path = ""
            if ("R" in xy or "C" in xy) and i < len(tokens):
                orig_path = tokens[i]
                i += 1

            norm = _to_workspace_rel(raw_path)
            if xy == "AD":
                continue
            if "R" in xy:
                if orig_path:
                    orig_norm = _to_workspace_rel(orig_path)
                    if orig_norm:
                        snap.deleted_files.add(orig_norm)
                if "D" not in xy and norm:
                    snap.added_files.add(norm)
            elif xy == "??" or "A" in xy or "C" in xy:
                if norm:
                    snap.added_files.add(norm)
            elif "D" in xy:
                if norm:
                    snap.deleted_files.add(norm)
            else:
                if norm:
                    snap.modified_files.add(norm)

    # 2. Diff contents in consistent working-tree line coordinates
    head_rc, _ = _run_git(root, ["rev-parse", "--verify", "HEAD"])
    has_head = head_rc == 0

    diff_chunks: list[str] = []
    if base_ref:
        ns_rc, ns_out = _run_git(
            root, ["diff", "--name-status", "-z", base_ref, "--", "."]
        )
        if ns_rc == 0:
            tokens = ns_out.split("\x00")
            i = 0
            while i < len(tokens):
                code = tokens[i]
                i += 1
                if not code:
                    continue
                if code.startswith(("R", "C")):
                    if i + 1 >= len(tokens):
                        break
                    old_p = tokens[i]
                    new_p = tokens[i + 1]
                    i += 2
                    new_norm = _to_workspace_rel(new_p)
                    if new_norm:
                        snap.added_files.add(new_norm)
                    if code.startswith("R"):
                        old_norm = _to_workspace_rel(old_p)
                        if old_norm:
                            snap.deleted_files.add(old_norm)
                else:
                    if i >= len(tokens):
                        break
                    p = tokens[i]
                    i += 1
                    norm = _to_workspace_rel(p)
                    if not norm:
                        continue
                    if code.startswith("A"):
                        snap.added_files.add(norm)
                    elif code.startswith("D"):
                        snap.deleted_files.add(norm)
                    else:
                        snap.modified_files.add(norm)

        drc, dout = _run_git(root, ["diff", "-U3", base_ref, "--", "."])
        if drc == 0 and dout.strip():
            diff_chunks.append(dout)
    elif has_head:
        drc, dout = _run_git(root, ["diff", "-U3", "HEAD", "--", "."])
        if drc == 0 and dout.strip():
            diff_chunks.append(dout)
    else:
        drc, dout = _run_git(root, ["diff", "--cached", "-U3", "--", "."])
        if drc == 0 and dout.strip():
            diff_chunks.append(dout)

    combined_diff = "\n".join(diff_chunks)
    raw_by_file = _split_diff_by_file(combined_diff)
    for repo_fname, fdiff in raw_by_file.items():
        ws_fname = _to_workspace_rel(repo_fname)
        if ws_fname:
            snap.diff_by_file[ws_fname] = fdiff
            snap.changed_lines_by_file[ws_fname] = _extract_changed_line_numbers(fdiff)

    # For untracked new files, include their content as added diff context
    for added in snap.added_files:
        if added not in snap.diff_by_file:
            fpath = root / added
            if fpath.is_file():
                try:
                    content = fpath.read_text(encoding="utf-8", errors="replace")
                    snap.diff_by_file[added] = content
                    snap.changed_lines_by_file[added] = set(
                        range(1, len(content.splitlines()) + 1)
                    )
                except OSError:
                    pass

    return snap


def _symbol_was_deleted(snapshot: GitChangeSnapshot, target_file: str, symbol: str) -> bool:
    """Require a definition in the baseline and its absence in the current file."""
    root = snapshot.workspace_root
    if root is None:
        return False
    git_root = _git_toplevel(root)
    if git_root is None:
        return False
    target = (root / target_file).resolve()
    try:
        target.relative_to(root)
        repo_path = target.relative_to(git_root).as_posix()
    except ValueError:
        return False
    rc, before = _run_git(root, ["show", f"{snapshot.base_ref}:{repo_path}"])
    if rc != 0:
        return False
    try:
        after = target.read_text(encoding="utf-8") if target.exists() else ""
    except (OSError, UnicodeError):
        return False
    if target.suffix == ".py":
        before_ok, before_symbols, _, _ = _extract_python_ast_info(before)
        after_ok, after_symbols, _, _ = _extract_python_ast_info(after)
        return before_ok and after_ok and symbol in before_symbols and symbol not in after_symbols
    return bool(_find_generic_symbol_lines(before, symbol, target.suffix, definitions_only=True)) and not bool(
        _find_generic_symbol_lines(after, symbol, target.suffix, definitions_only=True)
    )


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
        if claim.symbol:
            if target_file not in snapshot.all_changed_files:
                return (
                    Finding(
                        dimension="diff_consistency",
                        status=FindingStatus.FAIL,
                        code="UNMODIFIED_FILE",
                        message=(
                            f"Claimed symbol '{claim.symbol}' in '{target_file}' was deleted, "
                            f"but git diff shows '{target_file}' is untouched."
                        ),
                        claim=claim.to_dict(),
                        evidence={
                            "claimed_file": target_file,
                            "claimed_symbol": claim.symbol,
                            "actual_changed_files": sorted(snapshot.all_changed_files),
                        },
                    ),
                    RemediationStep(
                        code="UNMODIFIED_FILE",
                        dimension="diff_consistency",
                        action=(
                            f"Actually delete '{claim.symbol}' in '{target_file}' (or pass base_ref if committed) "
                            f"before claiming it was deleted."
                        ),
                        suggested_tool="truth_gate_ledger_status",
                        suggested_args={},
                    ),
                )
        elif target_file not in snapshot.deleted_files:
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
        leaf_symbol = claim.symbol.split(".")[-1]
        sym_pattern = rf"\b{re.escape(leaf_symbol)}\b"
        if action == "deleted":
            symbol_in_diff = _symbol_was_deleted(snapshot, target_file, claim.symbol)
        else:
            use_hunk_headers = not (
                target_file.endswith(".py")
                and snapshot.workspace_root is not None
                and (snapshot.workspace_root / target_file).is_file()
            )
            changed_only = _extract_changed_diff_lines(
                raw_diff,
                is_new_file=is_new,
                include_hunk_headers=use_hunk_headers,
            )
            in_changed_diff = bool(re.search(sym_pattern, changed_only))
            in_ast_span = _symbol_overlaps_changed_lines(
                snapshot.workspace_root,
                target_file,
                claim.symbol,
                snapshot.changed_lines_by_file.get(target_file, set()),
            )
            symbol_in_diff = in_changed_diff or in_ast_span

        if not symbol_in_diff:
            return (
                Finding(
                    dimension="diff_consistency",
                    status=FindingStatus.FAIL,
                    code="SYMBOL_NOT_IN_DIFF",
                    message=(
                        f"Claimed symbol '{claim.symbol}' in '{target_file}' was {action}, "
                        + (
                            "but its definition was not proven present in the baseline and absent now."
                            if action == "deleted"
                            else f"but '{leaf_symbol}' does not overlap any changed diff lines."
                        )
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
