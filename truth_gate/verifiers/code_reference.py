"""Dimension 2: File Path, Line Number, and Code Symbol Reference Verifier."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep


def _resolve_safe_path(workspace_root: Path, rel_path: str) -> Path | None:
    root = workspace_root.resolve()
    cleaned = rel_path.strip().lstrip("./")
    candidate = (root / cleaned).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _extract_python_symbols(source: str) -> dict[str, list[tuple[int, int]]]:
    """Return mapping of symbol_name -> list of (start_line, end_line) using AST."""
    symbols: dict[str, list[tuple[int, int]]] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return symbols

    def record(name: str, node: ast.AST) -> None:
        start = getattr(node, "lineno", 1)
        end = getattr(node, "end_lineno", start) or start
        symbols.setdefault(name, []).append((start, end))

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            record(node.name, node)
        elif isinstance(node, ast.ClassDef):
            record(node.name, node)
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    record(child.name, child)
                    record(f"{node.name}.{child.name}", child)
                elif isinstance(child, ast.Assign):
                    for target in child.targets:
                        if isinstance(target, ast.Name):
                            record(f"{node.name}.{target.id}", child)
                            record(target.id, child)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    record(target.id, node)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            record(node.target.id, node)

    return symbols


def _find_generic_symbol_lines(source: str, symbol: str) -> list[int]:
    """Find definition or exact identifier lines for non-Python files (JS/TS/Go/Rust/etc.)."""
    base_name = symbol.split(".")[-1]
    escaped = re.escape(base_name)
    decl_patterns = [
        re.compile(rf"\b(?:function|class|interface|type|enum|struct|trait|fn|def|func)\s+{escaped}\b"),
        re.compile(rf"\b(?:export\s+)?(?:const|let|var)\s+{escaped}\b"),
        re.compile(rf"^\s*(?:async\s+)?{escaped}\s*\([^)]*\)\s*\{{", re.M),
    ]
    lines = source.splitlines()
    matched_lines: list[int] = []
    for idx, line in enumerate(lines, start=1):
        if any(p.search(line) for p in decl_patterns):
            matched_lines.append(idx)

    if matched_lines:
        return matched_lines

    # Fallback: exact word-boundary identifier match anywhere in file
    token_re = re.compile(rf"\b{escaped}\b")
    for idx, line in enumerate(lines, start=1):
        if token_re.search(line):
            matched_lines.append(idx)
    return matched_lines


def verify_code_reference(
    claim: Claim,
    workspace_root: Path,
) -> Tuple[Finding, RemediationStep | None]:
    """Verify file existence, line range bounds, and symbol existence."""
    if not claim.file_path:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="INVALID_REFERENCE_CLAIM",
                message="Code reference claim is missing a file_path.",
                claim=claim.to_dict(),
            ),
            RemediationStep(
                code="INVALID_REFERENCE_CLAIM",
                dimension="code_reference",
                action="Specify a valid relative file_path for the code reference.",
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": []},
            ),
        )

    resolved = _resolve_safe_path(workspace_root, claim.file_path)
    if resolved is None:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="PATH_OUTSIDE_WORKSPACE",
                message=f"Referenced path '{claim.file_path}' escapes workspace_root.",
                claim=claim.to_dict(),
            ),
            RemediationStep(
                code="PATH_OUTSIDE_WORKSPACE",
                dimension="code_reference",
                action=f"Remove or correct path '{claim.file_path}' so it points inside the workspace.",
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": claim.file_path}]},
            ),
        )

    if not resolved.is_file():
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="FILE_NOT_FOUND",
                message=f"Referenced file '{claim.file_path}' does not exist in workspace.",
                claim=claim.to_dict(),
                evidence={"checked_path": str(resolved)},
            ),
            RemediationStep(
                code="FILE_NOT_FOUND",
                dimension="code_reference",
                action=(
                    f"Verify the actual file path in workspace; '{claim.file_path}' does not exist."
                ),
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": claim.file_path}]},
            ),
        )

    try:
        content = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="FILE_UNREADABLE",
                message=f"Could not read '{claim.file_path}': {exc}",
                claim=claim.to_dict(),
            ),
            RemediationStep(
                code="FILE_UNREADABLE",
                dimension="code_reference",
                action=f"Check file permissions for '{claim.file_path}'.",
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": claim.file_path}]},
            ),
        )

    lines = content.splitlines()
    total_lines = len(lines)

    # Check line number / range
    if claim.line_start is not None:
        line_end = claim.line_end if claim.line_end is not None else claim.line_start
        if claim.line_start < 1 or line_end < claim.line_start or line_end > total_lines:
            return (
                Finding(
                    dimension="code_reference",
                    status=FindingStatus.FAIL,
                    code="LINE_OUT_OF_RANGE",
                    message=(
                        f"Referenced line(s) {claim.line_start}-{line_end} in '{claim.file_path}' "
                        f"are out of bounds (file has {total_lines} lines)."
                    ),
                    claim=claim.to_dict(),
                    evidence={
                        "file_path": claim.file_path,
                        "total_lines": total_lines,
                        "claimed_start": claim.line_start,
                        "claimed_end": line_end,
                    },
                ),
                RemediationStep(
                    code="LINE_OUT_OF_RANGE",
                    dimension="code_reference",
                    action=(
                        f"Inspect '{claim.file_path}' (total {total_lines} lines) and correct "
                        f"the cited line numbers."
                    ),
                    suggested_tool="truth_gate_check_references",
                    suggested_args={"references": [{"file_path": claim.file_path}]},
                ),
            )

    # Check symbol existence if claimed
    if claim.symbol:
        symbol_found = False
        matched_spans: list[tuple[int, int]] = []

        if resolved.suffix == ".py":
            py_symbols = _extract_python_symbols(content)
            if claim.symbol in py_symbols:
                symbol_found = True
                matched_spans = py_symbols[claim.symbol]
            else:
                # Try leaf symbol name if dotted name was used
                leaf = claim.symbol.split(".")[-1]
                if leaf in py_symbols:
                    symbol_found = True
                    matched_spans = py_symbols[leaf]
                else:
                    # Fallback to generic identifier search for imported/used symbols
                    generic_lines = _find_generic_symbol_lines(content, claim.symbol)
                    if generic_lines:
                        symbol_found = True
                        matched_spans = [(ln, ln) for ln in generic_lines[:5]]
        else:
            generic_lines = _find_generic_symbol_lines(content, claim.symbol)
            if generic_lines:
                symbol_found = True
                matched_spans = [(ln, ln) for ln in generic_lines[:5]]

        if not symbol_found:
            return (
                Finding(
                    dimension="code_reference",
                    status=FindingStatus.FAIL,
                    code="SYMBOL_NOT_FOUND",
                    message=(
                        f"Symbol '{claim.symbol}' was not found in '{claim.file_path}'."
                    ),
                    claim=claim.to_dict(),
                    evidence={
                        "file_path": claim.file_path,
                        "symbol": claim.symbol,
                    },
                ),
                RemediationStep(
                    code="SYMBOL_NOT_FOUND",
                    dimension="code_reference",
                    action=(
                        f"Check actual symbol names in '{claim.file_path}'; "
                        f"'{claim.symbol}' does not exist there."
                    ),
                    suggested_tool="truth_gate_check_references",
                    suggested_args={
                        "references": [
                            {"file_path": claim.file_path, "symbol": claim.symbol}
                        ]
                    },
                ),
            )

        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.PASS,
                code="SYMBOL_VERIFIED",
                message=f"Verified symbol '{claim.symbol}' in '{claim.file_path}'.",
                claim=claim.to_dict(),
                evidence={
                    "file_path": claim.file_path,
                    "symbol": claim.symbol,
                    "spans": matched_spans[:5],
                    "total_lines": total_lines,
                },
            ),
            None,
        )

    return (
        Finding(
            dimension="code_reference",
            status=FindingStatus.PASS,
            code="REFERENCE_VERIFIED",
            message=f"Verified reference to '{claim.file_path}'.",
            claim=claim.to_dict(),
            evidence={
                "file_path": claim.file_path,
                "total_lines": total_lines,
                "line_start": claim.line_start,
                "line_end": claim.line_end,
            },
        ),
        None,
    )
