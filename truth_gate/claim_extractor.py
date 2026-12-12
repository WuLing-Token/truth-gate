"""Bilingual (Chinese + English) claim extractor for Truth-Gate."""

from __future__ import annotations

import re
from typing import Any

from .models import Claim, ClaimCategory

# Dimension 1: Test / Build / Lint / Typecheck claims
TEST_CLAIM_PATTERNS = [
    re.compile(r"(?:所有|全部|单元|集成|回归)?测试(?:都|均|已经|已)?(?:全部)?通过", re.I),
    re.compile(r"(?:跑通|通过)了(?:所有|全部)?测试", re.I),
    re.compile(r"\b(?:all\s+)?(?:unit\s+|integration\s+)?tests?\s+(?:passed|pass|succeeded|are\s+passing|green)\b", re.I),
    re.compile(r"\b(?:pytest|unittest|jest|vitest|cargo\s+test|go\s+test|npm\s+test)\b.{0,30}\b(?:passed|succeeded|ok|0\s+failed)\b", re.I),
]

BUILD_CLAIM_PATTERNS = [
    re.compile(r"(?:构建|编译|打包)(?:已经|已)?(?:成功|通过|完成无误)", re.I),
    re.compile(r"\b(?:build|compilation|compile)\s+(?:succeeded|passed|is\s+green|completed\s+without\s+errors?)\b", re.I),
    re.compile(r"\b(?:compiled|built)\s+cleanly\b", re.I),
]

LINT_CLAIM_PATTERNS = [
    re.compile(r"(?:lint|代码检查|静态检查)(?:已经|已)?(?:通过|无报错|零警告)", re.I),
    re.compile(r"\b(?:lint|linter|eslint|ruff|flake8|pylint|clippy)\s+(?:passed|clean|succeeded|has\s+no\s+errors?)\b", re.I),
    re.compile(r"\bno\s+lint(?:ing)?\s+errors?\b", re.I),
]

TYPECHECK_CLAIM_PATTERNS = [
    re.compile(r"类型检查(?:已经|已)?(?:通过|无报错)", re.I),
    re.compile(r"\b(?:type\s*check|typecheck|mypy|pyright|tsc)\s+(?:passed|clean|succeeded|has\s+no\s+errors?)\b", re.I),
]

# Negation & non-assertive context guards
CLAUSE_DELIM_RE = re.compile(r"[\n。！？!?;；,，]")

NEGATION_PREFIX_RE = re.compile(
    r"(?:"
    r"\b(?:no|not|never|haven't|hasn't|hadn't|didn't|don't|doesn't|won't|wouldn't|can't|cannot|couldn't|without|failed\s+to|failing\s+to?|fail(?:s|ed)?\s+to)"
    r"(?:\s+(?:been|be|yet|all|still|actually|successfully))*"
    r"|"
    r"(?:未|没有|没|尚未|未能|暂未|并未|并非|不是|不曾|无法|不能)(?:成功|完全|全部)?"
    r")\s*$",
    re.I,
)

NON_ASSERTIVE_PREFIX_RE = re.compile(
    r"(?:"
    r"\b(?:if|whether|unless|until|when|once|before|ensure(?:\s+that)?|make\s+sure(?:\s+that)?|"
    r"verify\s+(?:that|if)|check\s+(?:that|if)|please|"
    r"should(?:\s+be)?|must(?:\s+be)?|needs?\s+to(?:\s+be)?|have\s+to(?:\s+be)?|has\s+to(?:\s+be)?|"
    r"will(?:\s+be)?|would(?:\s+be)?|could(?:\s+be)?|can(?:\s+be)?|may(?:\s+be)?|might(?:\s+be)?|"
    r"to\s+be|going\s+to(?:\s+be)?|plan(?:ning)?\s+to|want\s+to|try(?:ing)?\s+to)"
    r"|"
    r"(?:如果|若|倘若|只要|除非|直到|请先|请|需要|需|应该|应当|必须|务必|确保|计划|准备|打算|建议|可以|将会|将|待|是否|能否)"
    r")\s*$",
    re.I,
)

# Dimension 2: File paths, line numbers, and symbol references
KNOWN_EXTS = (
    r"py|js|jsx|ts|tsx|mjs|cjs|json|yaml|yml|toml|md|txt|sh|bash|zsh|"
    r"go|rs|java|kt|kts|gradle|c|cc|cpp|h|hpp|cs|rb|php|sql|html|xml|svg|"
    r"css|scss|vue|svelte|ini|cfg|env|mk|lock|"
    r"bin|dat|wasm|png|jpg|jpeg|gif|webp|ico|pdf|zip|tar|gz"
)

FILENAME_LIKE_RE = re.compile(rf"^[\w.-]+\.(?:{KNOWN_EXTS})$", re.I)

NON_FILE_TECH_NAMES = {
    "node.js",
    "next.js",
    "nuxt.js",
    "vue.js",
    "react.js",
    "express.js",
    "nest.js",
    "three.js",
    "d3.js",
    "chart.js",
    "svelte.js",
    "solid.js",
    "alpine.js",
    "ember.js",
    "meteor.js",
    "electron.js",
    "deno.js",
    "bun.js",
    "bun.sh",
    "asp.net",
    "socket.io",
    "vite.js",
    "webpack.js",
    "rollup.js",
    "esbuild.js",
    "lodash.js",
    "moment.js",
    "day.js",
    "rx.js",
    "pdf.js",
    "video.js",
    "highlight.js",
    "prism.js",
    "marked.js",
    "reveal.js",
    "ethers.js",
    "web3.js",
}

# Matches paths like src/app.py:42-50 or ./truth_gate/engine.py:12
FILE_WITH_LINE_RE = re.compile(
    rf"(?<![\w/:.-])((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS})):(\d+)(?:-(\d+))?(?!\w)"
)

# Matches Chinese style: `src/app.py` 第 42 行 or src/app.py 第42-50行
FILE_CN_LINE_RE = re.compile(
    rf"`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))`?\s*(?:的|中)?第\s*(\d+)(?:\s*[-~到至]\s*(\d+))?\s*行"
)

# Matches English style: line 42 of `src/app.py` or lines 10-20 in src/app.py
EN_LINE_OF_FILE_RE = re.compile(
    rf"\blines?\s+(\d+)(?:\s*[-–]\s*(\d+))?\s+(?:of|in)\s+`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))`?",
    re.I,
)

# Matches standalone file paths (must contain a slash or be inside backticks to reduce noise)
BACKTICK_FILE_RE = re.compile(
    rf"`((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))`"
)
SLASH_FILE_RE = re.compile(
    rf"(?<![\w/:.-])((?:\.?\.?/)?(?:[\w.-]+/)+[\w.-]+\.(?:{KNOWN_EXTS}))(?![\w:])"
)

# Matches symbol references attached to a file, e.g.:
# `src/app.py` 中的 `verify_token` / `src/auth.py:2-3` 中的 `AuthService.verify_token`
# `verify_token` in `src/app.py` / src/app.py::verify_token
FILE_SYMBOL_CN_RE = re.compile(
    rf"`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))(?::(\d+)(?:-(\d+))?)?`?\s*"
    rf"(?:中|里|的|函数|方法|类|变量|常量|符号|接口|结构体)[中里的函数方法类变量常量符号接口结构体\s]*"
    rf"`([A-Za-z_][\w.]*)`"
)
FILE_SYMBOL_EN_RE = re.compile(
    rf"(?:function|method|class|symbol|def)?\s*`([A-Za-z_][\w.]*)`\s+(?:in|inside|from|of)\s+"
    rf"`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))(?::(\d+)(?:-(\d+))?)?`?",
    re.I,
)
FILE_DOUBLE_COLON_SYMBOL_RE = re.compile(
    rf"(?<![\w/:.-])((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))(?::(\d+)(?:-(\d+))?)?::([A-Za-z_][\w.]*)"
)

# Dimension 3: Modification / fix claims
MOD_ACTION_PATTERNS = [
    ("deleted", re.compile(r"(?:已删除|删除了|移除了|\bdeleted\b|\bremoved\b)", re.I)),
    ("added", re.compile(r"(?:已新增|新增了|已创建|创建了|添加了|\badded\b|\bcreated\b|\bintroduced\b)", re.I)),
    ("fixed", re.compile(r"(?:已修复|修复了|解决了|\bfixed\b|\bresolved\b|\bpatched\b)", re.I)),
    ("modified", re.compile(r"(?:已修改|修改了|已更新|更新了|已重构|重构了|改动了|\bmodified\b|\bupdated\b|\bchanged\b|\brefactored\b|\bedited\b|\bimplemented\b)", re.I)),
]

# Dimension 4: Local environment, scripts & dependencies
NPM_SCRIPT_RUN_RE = re.compile(r"\b(?:npm|pnpm|yarn|bun)\s+run\s+([A-Za-z0-9_][A-Za-z0-9_:-]*)")
NPM_SCRIPT_SHORTHAND_RE = re.compile(r"\b(?:pnpm|yarn)\s+([A-Za-z0-9_][A-Za-z0-9_:-]*)")
NPM_BUILTIN_SUBCOMMANDS = {
    "install",
    "i",
    "ci",
    "add",
    "remove",
    "rm",
    "uninstall",
    "un",
    "init",
    "create",
    "exec",
    "dlx",
    "x",
    "run",
    "update",
    "up",
    "upgrade",
    "outdated",
    "audit",
    "fund",
    "info",
    "view",
    "show",
    "list",
    "ls",
    "why",
    "explain",
    "config",
    "set",
    "get",
    "cache",
    "store",
    "env",
    "global",
    "workspaces",
    "workspace",
    "link",
    "unlink",
    "publish",
    "pack",
    "login",
    "logout",
    "whoami",
    "version",
    "help",
    "prune",
    "dedupe",
    "rebuild",
    "doctor",
    "ping",
    "patch",
    "import",
    "fetch",
    "deploy",
    "self-update",
}

MAKE_TARGET_BACKTICK_RE = re.compile(r"`make\s+([A-Za-z0-9_][A-Za-z0-9_.-]*)(?:\s[^`]*)?`")
MAKE_TARGET_CMD_RE = re.compile(
    r"(?:运行|执行|\brun\b|\bexecute\b)\s+`?make\s+([A-Za-z0-9_][A-Za-z0-9_.-]*)`?",
    re.I,
)
MAKE_PROSE_STOPWORDS = {
    "sure",
    "it",
    "a",
    "an",
    "the",
    "sense",
    "changes",
    "progress",
    "use",
    "way",
    "up",
    "out",
}

PACKAGE_CN_RE = re.compile(
    r"(?:已安装|安装了|依赖包|依赖项|依赖|使用包|安装了包)\s*`([A-Za-z0-9_@./-]+)`"
)
PACKAGE_EN_RE = re.compile(
    r"(?:package|dependency|library|module)\s+`([A-Za-z0-9_@./-]+)`\s+(?:is\s+installed|exists|is\s+in|is\s+available)",
    re.I,
)
ENV_VAR_CN_RE = re.compile(
    r"(?:环境变量)\s*`?([A-Z][A-Z0-9_]{2,})`?\s*(?:已配置|已设置|已定义|已生效|已提供|已存在|存在|可用)"
)
ENV_VAR_CN_POST_RE = re.compile(
    r"`([A-Z][A-Z0-9_]{2,})`\s*(?:环境变量)?\s*(?:已配置|已设置|已定义|已生效|存在)"
)
ENV_VAR_EN_RE = re.compile(
    r"(?:env(?:ironment)?\s+var(?:iable)?)\s+`?([A-Z][A-Z0-9_]{2,})`?\s+"
    r"(?:is\s+(?:set|configured|defined|present|available|exported)|exists)\b",
    re.I,
)
ENV_VAR_EN_POST_RE = re.compile(
    r"`([A-Z][A-Z0-9_]{2,})`\s+(?:env(?:ironment)?\s+var(?:iable)?\s+)?"
    r"(?:is\s+(?:set|configured|defined|present|available|exported)|exists)\b",
    re.I,
)

SENTENCE_SPLIT_CAPTURE_RE = re.compile(
    r"(\n+|[。！？!?;；]+|(?<!\be\.g)(?<!\bi\.e)(?<!\betc)\.\s+)"
)


def _strip_fenced_code_blocks(text: str) -> str:
    """Strip Markdown fenced code blocks (```, ````, ~~~, including unclosed fences)."""
    if not text:
        return ""
    kept: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in text.splitlines():
        stripped = line.lstrip()
        if not in_fence:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                ch = stripped[0]
                run_len = 0
                while run_len < len(stripped) and stripped[run_len] == ch:
                    run_len += 1
                info = stripped[run_len:]
                if ch == "`" and "`" in info:
                    kept.append(line)
                    continue
                in_fence = True
                fence_char = ch
                fence_len = run_len
                continue
            kept.append(line)
        else:
            if stripped.startswith(fence_char):
                run_len = 0
                while run_len < len(stripped) and stripped[run_len] == fence_char:
                    run_len += 1
                if run_len >= fence_len and not stripped[run_len:].strip():
                    in_fence = False
                    fence_char = ""
                    fence_len = 0
            continue

    return "\n".join(kept)


def _clause_prefix(text: str, match_start: int, window: int = 36) -> str:
    raw = text[max(0, match_start - window) : match_start]
    matches = list(CLAUSE_DELIM_RE.finditer(raw))
    if matches:
        return raw[matches[-1].end() :]
    return raw


def _is_negated(text: str, match_start: int) -> bool:
    prefix = _clause_prefix(text, match_start)
    return bool(NEGATION_PREFIX_RE.search(prefix))


def _is_non_assertive(text: str, match_start: int) -> bool:
    prefix = _clause_prefix(text, match_start)
    return bool(NON_ASSERTIVE_PREFIX_RE.search(prefix))


def _is_non_file_tech_name(
    fpath: str,
    extra_ignored: set[str] | None = None,
) -> bool:
    low = fpath.lower()
    if "/" not in fpath and low in NON_FILE_TECH_NAMES:
        return True
    if extra_ignored and low in extra_ignored:
        return True
    return False


def _split_sentences_with_flags(text: str) -> list[tuple[str, bool]]:
    parts = SENTENCE_SPLIT_CAPTURE_RE.split(text)
    result: list[tuple[str, bool]] = []
    idx = 0
    while idx < len(parts):
        chunk = parts[idx].strip()
        delim = parts[idx + 1] if idx + 1 < len(parts) else ""
        idx += 2
        if chunk:
            is_question = "?" in delim or "？" in delim or chunk.endswith(("?", "？"))
            result.append((chunk, is_question))
    return result


def _split_sentences(text: str) -> list[str]:
    return [s for s, _ in _split_sentences_with_flags(text)]


def parse_explicit_claims(
    explicit_claims: list[dict[str, Any]] | None,
) -> tuple[list[Claim], list[dict[str, Any]]]:
    """Validate and parse explicit structured claims (fail-closed error collection)."""
    valid: list[Claim] = []
    errors: list[dict[str, Any]] = []

    if explicit_claims is None:
        return valid, errors
    if not isinstance(explicit_claims, list):
        errors.append(
            {
                "index": 0,
                "error": "explicit_claims must be a list of claim objects.",
                "raw": explicit_claims,
            }
        )
        return valid, errors

    for idx, item in enumerate(explicit_claims):
        if not isinstance(item, dict):
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}] must be an object, got {type(item).__name__}.",
                    "raw": item,
                }
            )
            continue

        cat_raw = item.get("category")
        if not isinstance(cat_raw, str):
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}] has missing or non-string category: {cat_raw!r}.",
                    "raw": item,
                }
            )
            continue

        try:
            cat = ClaimCategory(cat_raw.strip().lower())
        except ValueError:
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}] has unknown category: {cat_raw!r}.",
                    "raw": item,
                }
            )
            continue

        line_start = item.get("line_start")
        line_end = item.get("line_end")
        if line_start is not None and (isinstance(line_start, bool) or not isinstance(line_start, int)):
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}].line_start must be an integer.",
                    "raw": item,
                }
            )
            continue
        if line_end is not None and (isinstance(line_end, bool) or not isinstance(line_end, int)):
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}].line_end must be an integer.",
                    "raw": item,
                }
            )
            continue

        bad_str_field = None
        for str_key in ("subtype", "file_path", "symbol", "target", "action"):
            val = item.get(str_key)
            if val is not None and not isinstance(val, str):
                bad_str_field = str_key
                break
        if bad_str_field is not None:
            errors.append(
                {
                    "index": idx,
                    "error": f"explicit_claims[{idx}].{bad_str_field} must be a string.",
                    "raw": item,
                }
            )
            continue

        valid.append(
            Claim(
                category=cat,
                raw_text=str(item.get("raw_text", item.get("text", "explicit claim"))),
                subtype=str(item.get("subtype") or ""),
                file_path=item.get("file_path"),
                line_start=line_start,
                line_end=line_end,
                symbol=item.get("symbol"),
                target=item.get("target"),
                action=item.get("action"),
                source="explicit",
            )
        )

    return valid, errors


def merge_claims(explicit: list[Claim], extracted: list[Claim]) -> list[Claim]:
    """Combine claim lists while preserving order and deduplicating identical keys."""
    merged: list[Claim] = []
    seen_keys: set[tuple[Any, ...]] = set()
    for c in [*explicit, *extracted]:
        key = (
            c.category.value,
            c.subtype,
            c.file_path,
            c.line_start,
            c.line_end,
            c.symbol,
            c.target,
            c.action,
        )
        if key not in seen_keys:
            seen_keys.add(key)
            merged.append(c)
    return merged


def extract_claims(
    candidate_response: str,
    explicit_claims: list[dict[str, Any]] | None = None,
    extra_ignore_file_names: set[str] | list[str] | tuple[str, ...] | None = None,
) -> list[Claim]:
    """Extract verifiable claims across all 4 dimensions from response text + explicit claims."""
    claims: list[Claim] = []
    seen_keys: set[tuple[Any, ...]] = set()
    extra_ignored_set = {
        str(x).strip().lower() for x in (extra_ignore_file_names or ()) if str(x).strip()
    }

    def add_claim(c: Claim) -> None:
        key = (
            c.category.value,
            c.subtype,
            c.file_path,
            c.line_start,
            c.line_end,
            c.symbol,
            c.target,
            c.action,
        )
        if key not in seen_keys:
            seen_keys.add(key)
            claims.append(c)

    # 0. Explicit structured claims provided by host/agent
    parsed_explicit, _ = parse_explicit_claims(explicit_claims)
    for c in parsed_explicit:
        add_claim(c)

    # Strip fenced code blocks so illustrative snippets don't create false-positive claims
    text = _strip_fenced_code_blocks(candidate_response or "")
    if not text.strip():
        return claims

    sentences_with_flags = _split_sentences_with_flags(text)

    # 1. Test / Build / Lint / Typecheck claims
    for sentence, is_question in sentences_with_flags:
        if is_question:
            continue
        for subtype, patterns in (
            ("test", TEST_CLAIM_PATTERNS),
            ("build", BUILD_CLAIM_PATTERNS),
            ("lint", LINT_CLAIM_PATTERNS),
            ("typecheck", TYPECHECK_CLAIM_PATTERNS),
        ):
            for pat in patterns:
                for m in pat.finditer(sentence):
                    if _is_negated(sentence, m.start()) or _is_non_assertive(sentence, m.start()):
                        continue
                    add_claim(
                        Claim(
                            category=ClaimCategory.TEST_OR_BUILD,
                            subtype=subtype,
                            raw_text=m.group(0),
                        )
                    )

    # 2. Code references (file, line, symbol)
    for m in FILE_WITH_LINE_RE.finditer(text):
        fpath, start_s, end_s = m.group(1), m.group(2), m.group(3)
        if _is_non_file_tech_name(fpath, extra_ignored_set):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="line",
                file_path=fpath,
                line_start=int(start_s),
                line_end=int(end_s) if end_s else int(start_s),
                raw_text=m.group(0),
            )
        )

    for m in FILE_CN_LINE_RE.finditer(text):
        fpath, start_s, end_s = m.group(1), m.group(2), m.group(3)
        if _is_non_file_tech_name(fpath, extra_ignored_set):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="line",
                file_path=fpath,
                line_start=int(start_s),
                line_end=int(end_s) if end_s else int(start_s),
                raw_text=m.group(0),
            )
        )

    for m in EN_LINE_OF_FILE_RE.finditer(text):
        start_s, end_s, fpath = m.group(1), m.group(2), m.group(3)
        if _is_non_file_tech_name(fpath, extra_ignored_set):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="line",
                file_path=fpath,
                line_start=int(start_s),
                line_end=int(end_s) if end_s else int(start_s),
                raw_text=m.group(0),
            )
        )

    for m in FILE_DOUBLE_COLON_SYMBOL_RE.finditer(text):
        fpath, start_s, end_s, sym = m.group(1), m.group(2), m.group(3), m.group(4)
        if _is_non_file_tech_name(fpath, extra_ignored_set) or FILENAME_LIKE_RE.match(sym):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                line_start=int(start_s) if start_s else None,
                line_end=(int(end_s) if end_s else int(start_s)) if start_s else None,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for m in FILE_SYMBOL_CN_RE.finditer(text):
        fpath, start_s, end_s, sym = m.group(1), m.group(2), m.group(3), m.group(4)
        if _is_non_file_tech_name(fpath, extra_ignored_set) or FILENAME_LIKE_RE.match(sym):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                line_start=int(start_s) if start_s else None,
                line_end=(int(end_s) if end_s else int(start_s)) if start_s else None,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for m in FILE_SYMBOL_EN_RE.finditer(text):
        sym, fpath, start_s, end_s = m.group(1), m.group(2), m.group(3), m.group(4)
        if _is_non_file_tech_name(fpath, extra_ignored_set) or FILENAME_LIKE_RE.match(sym):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                line_start=int(start_s) if start_s else None,
                line_end=(int(end_s) if end_s else int(start_s)) if start_s else None,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for pat in (BACKTICK_FILE_RE, SLASH_FILE_RE):
        for m in pat.finditer(text):
            fpath = m.group(1)
            if _is_non_file_tech_name(fpath, extra_ignored_set):
                continue
            prefix = text[max(0, m.start() - 8) : m.start()]
            if "://" in prefix:
                continue
            add_claim(
                Claim(
                    category=ClaimCategory.CODE_REFERENCE,
                    subtype="file",
                    file_path=fpath,
                    raw_text=m.group(0),
                )
            )

    # 3. Modification claims (sentence-scoped positional binding to files/symbols)
    for sentence, is_question in sentences_with_flags:
        if is_question:
            continue

        action_hits: list[tuple[int, str]] = []
        for action_name, pat in MOD_ACTION_PATTERNS:
            for m in pat.finditer(sentence):
                if not _is_negated(sentence, m.start()) and not _is_non_assertive(sentence, m.start()):
                    action_hits.append((m.start(), action_name))
        if not action_hits:
            continue
        action_hits.sort(key=lambda x: x[0])

        file_positions: dict[str, int] = {}

        def record_file(fp: str, pos: int) -> None:
            if _is_non_file_tech_name(fp, extra_ignored_set):
                return
            if fp not in file_positions or pos < file_positions[fp]:
                file_positions[fp] = pos

        for pat in (FILE_WITH_LINE_RE, FILE_CN_LINE_RE, BACKTICK_FILE_RE, SLASH_FILE_RE):
            for fm in pat.finditer(sentence):
                prefix = sentence[max(0, fm.start() - 8) : fm.start()]
                if "://" in prefix:
                    continue
                record_file(fm.group(1), fm.start())

        for fm in EN_LINE_OF_FILE_RE.finditer(sentence):
            record_file(fm.group(3), fm.start())

        file_to_symbols: dict[str, list[str]] = {}
        for pat in (FILE_DOUBLE_COLON_SYMBOL_RE, FILE_SYMBOL_CN_RE):
            for sm in pat.finditer(sentence):
                fp, sym = sm.group(1), sm.group(4)
                if _is_non_file_tech_name(fp, extra_ignored_set) or FILENAME_LIKE_RE.match(sym):
                    continue
                record_file(fp, sm.start())
                syms = file_to_symbols.setdefault(fp, [])
                if sym not in syms:
                    syms.append(sym)
        for sm in FILE_SYMBOL_EN_RE.finditer(sentence):
            sym, fp = sm.group(1), sm.group(2)
            if _is_non_file_tech_name(fp, extra_ignored_set) or FILENAME_LIKE_RE.match(sym):
                continue
            record_file(fp, sm.start())
            syms = file_to_symbols.setdefault(fp, [])
            if sym not in syms:
                syms.append(sym)

        if file_positions:
            for fp, fpos in sorted(file_positions.items(), key=lambda x: x[1]):
                preceding = [a for a in action_hits if a[0] <= fpos]
                if preceding:
                    chosen_action = preceding[-1][1]
                else:
                    chosen_action = min(action_hits, key=lambda a: abs(a[0] - fpos))[1]

                bound_syms = file_to_symbols.get(fp)
                if bound_syms:
                    for sym in bound_syms:
                        add_claim(
                            Claim(
                                category=ClaimCategory.MODIFICATION,
                                subtype="file_change",
                                file_path=fp,
                                symbol=sym,
                                action=chosen_action,
                                raw_text=sentence,
                            )
                        )
                else:
                    add_claim(
                        Claim(
                            category=ClaimCategory.MODIFICATION,
                            subtype="file_change",
                            file_path=fp,
                            symbol=None,
                            action=chosen_action,
                            raw_text=sentence,
                        )
                    )
        else:
            add_claim(
                Claim(
                    category=ClaimCategory.MODIFICATION,
                    subtype="workspace_change",
                    action=action_hits[0][1],
                    raw_text=sentence,
                )
            )

    # 4. Local environment, scripts, and dependencies
    for m in NPM_SCRIPT_RUN_RE.finditer(text):
        script = m.group(1)
        add_claim(
            Claim(
                category=ClaimCategory.ENV_DEPENDENCY,
                subtype="npm_script",
                target=script,
                raw_text=m.group(0),
            )
        )

    for m in NPM_SCRIPT_SHORTHAND_RE.finditer(text):
        script = m.group(1)
        if script.lower() not in NPM_BUILTIN_SUBCOMMANDS:
            add_claim(
                Claim(
                    category=ClaimCategory.ENV_DEPENDENCY,
                    subtype="npm_script",
                    target=script,
                    raw_text=m.group(0),
                )
            )

    for m in MAKE_TARGET_BACKTICK_RE.finditer(text):
        add_claim(
            Claim(
                category=ClaimCategory.ENV_DEPENDENCY,
                subtype="make_target",
                target=m.group(1),
                raw_text=m.group(0),
            )
        )

    for m in MAKE_TARGET_CMD_RE.finditer(text):
        target = m.group(1)
        if target.lower() in MAKE_PROSE_STOPWORDS and "`" not in m.group(0):
            continue
        add_claim(
            Claim(
                category=ClaimCategory.ENV_DEPENDENCY,
                subtype="make_target",
                target=target,
                raw_text=m.group(0),
            )
        )

    for pat in (PACKAGE_CN_RE, PACKAGE_EN_RE):
        for m in pat.finditer(text):
            add_claim(
                Claim(
                    category=ClaimCategory.ENV_DEPENDENCY,
                    subtype="package",
                    target=m.group(1),
                    raw_text=m.group(0),
                )
            )

    for pat in (ENV_VAR_CN_RE, ENV_VAR_CN_POST_RE, ENV_VAR_EN_RE, ENV_VAR_EN_POST_RE):
        for m in pat.finditer(text):
            if _is_negated(text, m.start()) or _is_non_assertive(text, m.start()):
                continue
            add_claim(
                Claim(
                    category=ClaimCategory.ENV_DEPENDENCY,
                    subtype="env_var",
                    target=m.group(1),
                    raw_text=m.group(0),
                )
            )

    return claims
