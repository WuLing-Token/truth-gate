"""Dimension 2: File Path, Line Number, and Code Symbol Reference Verifier."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep

MAX_INSPECT_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB


def _resolve_safe_path(workspace_root: Path, rel_path: str) -> Path | None:
    root = workspace_root.resolve()
    cleaned = rel_path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    if not cleaned:
        return None
    p = Path(cleaned)
    candidate = p.resolve() if p.is_absolute() else (root / p).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def _node_span(node: ast.AST) -> tuple[int, int]:
    lineno = getattr(node, "lineno", 1)
    dec_lines = [getattr(d, "lineno", lineno) for d in getattr(node, "decorator_list", [])]
    start = min([lineno, *dec_lines]) if dec_lines else lineno
    end = getattr(node, "end_lineno", lineno) or lineno
    return (start, max(start, end))


def _extract_python_ast_info(
    source: str,
) -> tuple[bool, dict[str, list[tuple[int, int]]], set[str], dict[str, list[int]]]:
    """Parse Python AST for symbol definitions, defined classes, and real identifier lines."""
    symbols: dict[str, list[tuple[int, int]]] = {}
    defined_classes: set[str] = set()
    ast_identifiers: dict[str, list[int]] = {}

    try:
        tree = ast.parse(source)
    except SyntaxError:
        return False, symbols, defined_classes, ast_identifiers

    def record(name: str, span: tuple[int, int]) -> None:
        if not name:
            return
        bucket = symbols.setdefault(name, [])
        if span not in bucket:
            bucket.append(span)

    def record_assign_target(target: ast.AST, span: tuple[int, int], class_chain: list[str]) -> None:
        if isinstance(target, ast.Name):
            record(target.id, span)
            if class_chain:
                record(f"{class_chain[-1]}.{target.id}", span)
                record(f"{'.'.join(class_chain)}.{target.id}", span)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                record_assign_target(elt, span, class_chain)

    def walk_block(
        stmts: list[ast.stmt],
        class_chain: list[str],
        func_chain: list[str],
        inside_func: bool,
    ) -> None:
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                span = _node_span(node)
                record(node.name, span)
                if class_chain:
                    record(f"{class_chain[-1]}.{node.name}", span)
                    record(f"{'.'.join(class_chain)}.{node.name}", span)
                if func_chain:
                    record(f"{func_chain[-1]}.{node.name}", span)
                    record(f"{'.'.join(func_chain)}.{node.name}", span)
                walk_block(node.body, class_chain, [*func_chain, node.name], True)
            elif isinstance(node, ast.ClassDef):
                span = _node_span(node)
                record(node.name, span)
                defined_classes.add(node.name)
                if class_chain:
                    dotted = f"{'.'.join(class_chain)}.{node.name}"
                    record(dotted, span)
                    defined_classes.add(dotted)
                    record(f"{class_chain[-1]}.{node.name}", span)
                    defined_classes.add(f"{class_chain[-1]}.{node.name}")
                walk_block(node.body, [*class_chain, node.name], func_chain, False)
            elif isinstance(node, ast.Assign):
                if not inside_func:
                    span = _node_span(node)
                    for target in node.targets:
                        record_assign_target(target, span, class_chain)
            elif isinstance(node, ast.AnnAssign):
                if not inside_func:
                    span = _node_span(node)
                    record_assign_target(node.target, span, class_chain)
            elif isinstance(node, ast.Import):
                span = _node_span(node)
                for alias in node.names:
                    bound = alias.asname or alias.name.split(".")[0]
                    record(bound, span)
                    if not alias.asname and "." in alias.name:
                        record(alias.name, span)
            elif isinstance(node, ast.ImportFrom):
                span = _node_span(node)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    bound = alias.asname or alias.name
                    record(bound, span)
            elif isinstance(node, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                walk_block(node.body, class_chain, func_chain, inside_func)
                walk_block(node.orelse, class_chain, func_chain, inside_func)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                walk_block(node.body, class_chain, func_chain, inside_func)
            elif hasattr(ast, "TryStar") and isinstance(node, ast.TryStar):
                walk_block(node.body, class_chain, func_chain, inside_func)
                for handler in node.handlers:
                    walk_block(handler.body, class_chain, func_chain, inside_func)
                walk_block(node.orelse, class_chain, func_chain, inside_func)
                walk_block(node.finalbody, class_chain, func_chain, inside_func)
            elif isinstance(node, ast.Try):
                walk_block(node.body, class_chain, func_chain, inside_func)
                for handler in node.handlers:
                    walk_block(handler.body, class_chain, func_chain, inside_func)
                walk_block(node.orelse, class_chain, func_chain, inside_func)
                walk_block(node.finalbody, class_chain, func_chain, inside_func)
            elif hasattr(ast, "Match") and isinstance(node, ast.Match):
                for case in node.cases:
                    walk_block(case.body, class_chain, func_chain, inside_func)

    walk_block(tree.body, [], [], False)

    seen_id_lines: dict[str, set[int]] = {}
    for node in ast.walk(tree):
        ln = getattr(node, "lineno", None)
        if ln is None:
            continue
        if isinstance(node, ast.Name):
            seen_id_lines.setdefault(node.id, set()).add(ln)
        elif isinstance(node, ast.Attribute):
            seen_id_lines.setdefault(node.attr, set()).add(ln)
        elif isinstance(node, ast.arg):
            seen_id_lines.setdefault(node.arg, set()).add(ln)

    for name, lines_set in seen_id_lines.items():
        ast_identifiers[name] = sorted(lines_set)

    return True, symbols, defined_classes, ast_identifiers


def _extract_python_symbols(source: str) -> dict[str, list[tuple[int, int]]]:
    """Return mapping of symbol_name -> list of (start_line, end_line) using AST."""
    _, symbols, _, _ = _extract_python_ast_info(source)
    return symbols


def _strip_comments_preserving_lines(source: str, suffix: str = "") -> str:
    """Mask comments/literal text, retaining code and exact line coordinates."""
    ext = suffix.lower()
    use_c_comments = ext in {
        ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".java",
        ".kt", ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".php", ".css", ".scss",
        ".vue", ".svelte",
    }
    use_hash_comments = ext in {
        ".py", ".sh", ".bash", ".zsh", ".rb", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env",
    }
    use_sql_comments = ext == ".sql"
    use_html_comments = ext in {".html", ".xml", ".svg", ".vue", ".svelte"}

    if not (use_c_comments or use_hash_comments or use_sql_comments or use_html_comments):
        return source

    out: list[str] = []
    n = len(source)
    allow_backtick = ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".vue", ".svelte"}
    template_interpolation = allow_backtick and ext != ".go"

    def mask(text: str) -> None:
        out.extend("\n" if ch == "\n" else " " for ch in text)

    def scan_string(i: int) -> int:
        quote = source[i]
        width = 3 if ext == ".py" and source.startswith(quote * 3, i) else 1
        closing = quote * width
        mask(closing)
        i += width
        while i < n:
            if source.startswith(closing, i):
                mask(closing)
                return i + width
            if source[i] == "\\" and not (quote == "`" and ext == ".go"):
                mask(source[i:i + 2])
                i += 2
            elif quote == "`" and template_interpolation and source.startswith("${", i):
                mask("${")
                i = scan_code(i + 2, expression=True)
            else:
                mask(source[i])
                i += 1
        return i

    def scan_code(i: int, expression: bool = False) -> int:
        depth = 1
        while i < n:
            ch = source[i]
            if expression and ch == "}":
                depth -= 1
                if depth == 0:
                    mask(ch)
                    return i + 1
            elif expression and ch == "{":
                depth += 1

            if ch in ('"', "'") or (allow_backtick and ch == "`"):
                # Rust lifetimes ('a, 'static) are code, not character literals.
                lifetime = re.match(r"'[A-Za-z_]\w*", source[i:]) if ext == ".rs" and ch == "'" else None
                if not lifetime or source.startswith("'", i + lifetime.end()):
                    i = scan_string(i)
                    continue

            if (use_c_comments or use_sql_comments) and source.startswith("/*", i):
                end = source.find("*/", i + 2)
                end = n if end < 0 else end + 2
                mask(source[i:end])
                i = end
                continue

            if use_html_comments and source.startswith("<!--", i):
                end = source.find("-->", i + 4)
                end = n if end < 0 else end + 3
                mask(source[i:end])
                i = end
                continue

            if (
                (use_c_comments and source.startswith("//", i))
                or (use_sql_comments and source.startswith("--", i))
                or (use_hash_comments and ch == "#")
            ):
                end = source.find("\n", i)
                end = n if end < 0 else end
                mask(source[i:end])
                i = end
                continue

            out.append(ch)
            i += 1
        return i

    scan_code(0)

    return "".join(out)


def _find_generic_symbol_lines(
    source: str, symbol: str, suffix: str = "", *, definitions_only: bool = False
) -> list[int]:
    """Find definition or exact identifier lines for non-Python files (JS/TS/Go/Rust/etc.)."""
    cleaned = _strip_comments_preserving_lines(source, suffix=suffix)
    base_name = symbol.split(".")[-1]
    escaped = re.escape(base_name)
    decl_patterns = [
        re.compile(
            rf"\b(?:export\s+(?:default\s+)?)?(?:async\s+)?"
            rf"(?:function|class|interface|type|enum|struct|trait|impl|module|fn|def|defp|func)\s+"
            rf"(?:\([^)]*\)\s*)?{escaped}\b"
        ),
        re.compile(
            rf"\b(?:pub(?:\([^)]*\))?\s+)+(?:async\s+)?(?:fn|struct|enum|trait|type|const|static|mod)\s+{escaped}\b"
        ),
        re.compile(rf"\b(?:export\s+(?:default\s+)?)?(?:const|let|var)\s+{escaped}\b"),
        re.compile(
            rf"^\s*(?:(?:public|private|protected|internal|static|async|override|final)\s+)*{escaped}\s*\([^)]*\)\s*(?::[^{{;]+)?\s*\{{",
            re.M,
        ),
    ]
    lines = cleaned.splitlines()
    matched_lines: list[int] = []
    for idx, line in enumerate(lines, start=1):
        if any(p.search(line) for p in decl_patterns):
            matched_lines.append(idx)

    if matched_lines or definitions_only:
        return matched_lines

    # Fallback: exact word-boundary identifier match anywhere in comment-stripped source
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
        file_size = resolved.stat().st_size
    except OSError as exc:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="FILE_UNREADABLE",
                message=f"Could not stat '{claim.file_path}': {exc}",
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

    # Pure file existence check needs no content read
    if claim.line_start is None and not claim.symbol:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.PASS,
                code="REFERENCE_VERIFIED",
                message=f"Verified reference to '{claim.file_path}'.",
                claim=claim.to_dict(),
                evidence={
                    "file_path": claim.file_path,
                    "file_size": file_size,
                },
            ),
            None,
        )

    if file_size > MAX_INSPECT_FILE_BYTES:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="FILE_TOO_LARGE",
                message=(
                    f"Referenced file '{claim.file_path}' is too large to inspect lines/symbols "
                    f"({file_size} bytes > {MAX_INSPECT_FILE_BYTES} bytes)."
                ),
                claim=claim.to_dict(),
                evidence={"file_path": claim.file_path, "file_size": file_size},
            ),
            RemediationStep(
                code="FILE_TOO_LARGE",
                dimension="code_reference",
                action=f"Reference '{claim.file_path}' without line/symbol claims or split large file.",
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": claim.file_path}]},
            ),
        )

    try:
        with open(resolved, "rb") as fh:
            head_chunk = fh.read(8192)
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

    if b"\x00" in head_chunk:
        return (
            Finding(
                dimension="code_reference",
                status=FindingStatus.FAIL,
                code="BINARY_FILE_UNSUPPORTED",
                message=(
                    f"Referenced file '{claim.file_path}' appears to be binary; "
                    f"line/symbol citations are unsupported."
                ),
                claim=claim.to_dict(),
                evidence={"file_path": claim.file_path},
            ),
            RemediationStep(
                code="BINARY_FILE_UNSUPPORTED",
                dimension="code_reference",
                action=f"Remove line/symbol citations for binary file '{claim.file_path}'.",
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
            parse_ok, py_symbols, defined_classes, ast_identifiers = _extract_python_ast_info(content)
            if parse_ok:
                if claim.symbol in py_symbols:
                    symbol_found = True
                    matched_spans = py_symbols[claim.symbol]
                elif "." in claim.symbol:
                    prefix, leaf = claim.symbol.rsplit(".", 1)
                    prefix_root = prefix.split(".")[0]
                    if prefix in defined_classes or prefix_root in defined_classes:
                        symbol_found = False
                    elif leaf in py_symbols:
                        symbol_found = True
                        matched_spans = py_symbols[leaf]
                    elif leaf in ast_identifiers:
                        symbol_found = True
                        matched_spans = [(ln, ln) for ln in ast_identifiers[leaf][:5]]
                elif claim.symbol in ast_identifiers:
                    symbol_found = True
                    matched_spans = [(ln, ln) for ln in ast_identifiers[claim.symbol][:5]]
            else:
                generic_lines = _find_generic_symbol_lines(
                    content, claim.symbol, suffix=resolved.suffix
                )
                if generic_lines:
                    symbol_found = True
                    matched_spans = [(ln, ln) for ln in generic_lines[:5]]
        else:
            generic_lines = _find_generic_symbol_lines(
                content, claim.symbol, suffix=resolved.suffix
            )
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

        if claim.line_start is not None and matched_spans:
            line_end = claim.line_end if claim.line_end is not None else claim.line_start
            overlaps = any(
                not (line_end < span_start or claim.line_start > span_end)
                for span_start, span_end in matched_spans
            )
            if not overlaps:
                return (
                    Finding(
                        dimension="code_reference",
                        status=FindingStatus.FAIL,
                        code="SYMBOL_LINE_MISMATCH",
                        message=(
                            f"Symbol '{claim.symbol}' in '{claim.file_path}' does not overlap "
                            f"cited line(s) {claim.line_start}-{line_end} (actual spans: {matched_spans[:5]})."
                        ),
                        claim=claim.to_dict(),
                        evidence={
                            "file_path": claim.file_path,
                            "symbol": claim.symbol,
                            "claimed_start": claim.line_start,
                            "claimed_end": line_end,
                            "actual_spans": matched_spans[:5],
                        },
                    ),
                    RemediationStep(
                        code="SYMBOL_LINE_MISMATCH",
                        dimension="code_reference",
                        action=(
                            f"Correct the cited line range for '{claim.symbol}' in '{claim.file_path}' "
                            f"(found around lines {matched_spans[0][0]}-{matched_spans[0][1]})."
                        ),
                        suggested_tool="truth_gate_check_references",
                        suggested_args={
                            "references": [
                                {
                                    "file_path": claim.file_path,
                                    "symbol": claim.symbol,
                                    "line_start": matched_spans[0][0],
                                    "line_end": matched_spans[0][1],
                                }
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
