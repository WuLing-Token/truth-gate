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

# Negation guard: avoid triggering test-pass claims on statements like "tests have not passed" or "测试未通过"
NEGATION_PREFIX_RE = re.compile(
    r"(?:未|没有|没|尚未|未能|暂未|not|haven't|hasn't|didn't|failed\s+to|failing|fail)\s*$",
    re.I,
)

# Dimension 2: File paths, line numbers, and symbol references
KNOWN_EXTS = (
    r"py|js|jsx|ts|tsx|mjs|cjs|json|yaml|yml|toml|md|txt|sh|bash|zsh|"
    r"go|rs|java|kt|c|cc|cpp|h|hpp|cs|rb|php|sql|html|css|scss|vue|svelte|ini|cfg|env"
)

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
# `src/app.py` 中的 `verify_token` / `verify_token` in `src/app.py` / src/app.py::verify_token
FILE_SYMBOL_CN_RE = re.compile(
    rf"`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))`?\s*(?:中|里)?(?:的)?(?:函数|方法|类|变量|常量|符号)?\s*`([A-Za-z_][\w.]*)`"
)
FILE_SYMBOL_EN_RE = re.compile(
    rf"(?:function|method|class|symbol|def)?\s*`([A-Za-z_][\w.]*)`\s+(?:in|inside|from|of)\s+`?((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))`?",
    re.I,
)
FILE_DOUBLE_COLON_SYMBOL_RE = re.compile(
    rf"(?<![\w/:.-])((?:\.?\.?/)?(?:[\w.-]+/)*[\w.-]+\.(?:{KNOWN_EXTS}))::([A-Za-z_][\w.]*)"
)

# Dimension 3: Modification / fix claims
MOD_ACTION_PATTERNS = [
    ("deleted", re.compile(r"(?:已删除|删除了|移除了|\bdeleted\b|\bremoved\b)", re.I)),
    ("added", re.compile(r"(?:已新增|新增了|已创建|创建了|添加了|\badded\b|\bcreated\b|\bintroduced\b)", re.I)),
    ("fixed", re.compile(r"(?:已修复|修复了|解决了|\bfixed\b|\bresolved\b|\bpatched\b)", re.I)),
    ("modified", re.compile(r"(?:已修改|修改了|已更新|更新了|已重构|重构了|改动了|\bmodified\b|\bupdated\b|\bchanged\b|\brefactored\b|\bedited\b|\bimplemented\b)", re.I)),
]

# Dimension 4: Local environment, scripts & dependencies
NPM_SCRIPT_RE = re.compile(r"(?:npm\s+run|pnpm\s+run|pnpm|yarn)\s+([A-Za-z0-9_:-]+)")
MAKE_TARGET_RE = re.compile(r"\bmake\s+([A-Za-z0-9_.-]+)")
PACKAGE_CN_RE = re.compile(
    r"(?:已安装|安装了|依赖包|依赖项|依赖|使用包|安装了包)\s*`([A-Za-z0-9_@./-]+)`"
)
PACKAGE_EN_RE = re.compile(
    r"(?:package|dependency|library|module)\s+`([A-Za-z0-9_@./-]+)`\s+(?:is\s+installed|exists|is\s+in|is\s+available)",
    re.I,
)
ENV_VAR_CN_RE = re.compile(
    r"(?:环境变量)\s*`?([A-Z][A-Z0-9_]{2,})`?(?:\s*(?:已配置|已设置|存在))?"
)
ENV_VAR_CN_POST_RE = re.compile(
    r"`([A-Z][A-Z0-9_]{2,})`\s*(?:环境变量)?(?:已配置|已设置|已定义|存在)"
)
ENV_VAR_EN_RE = re.compile(
    r"(?:env(?:ironment)?\s+var(?:iable)?)\s+`?([A-Z][A-Z0-9_]{2,})`?",
    re.I,
)


def _is_negated(text: str, match_start: int) -> bool:
    prefix = text[max(0, match_start - 16) : match_start]
    return bool(NEGATION_PREFIX_RE.search(prefix))


def _split_sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"[\n。！？!?;；]+", text) if s.strip()]


def extract_claims(
    candidate_response: str,
    explicit_claims: list[dict[str, Any]] | None = None,
) -> list[Claim]:
    """Extract verifiable claims across all 4 dimensions from response text + explicit claims."""
    claims: list[Claim] = []
    seen_keys: set[tuple[Any, ...]] = set()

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
    for item in explicit_claims or []:
        cat_raw = str(item.get("category", "")).strip().lower()
        try:
            cat = ClaimCategory(cat_raw)
        except ValueError:
            continue
        add_claim(
            Claim(
                category=cat,
                raw_text=str(item.get("raw_text", item.get("text", "explicit claim"))),
                subtype=str(item.get("subtype", "")),
                file_path=item.get("file_path"),
                line_start=item.get("line_start"),
                line_end=item.get("line_end"),
                symbol=item.get("symbol"),
                target=item.get("target"),
                action=item.get("action"),
                source="explicit",
            )
        )

    text = candidate_response or ""
    if not text.strip():
        return claims

    # 1. Test / Build / Lint / Typecheck claims
    for subtype, patterns in (
        ("test", TEST_CLAIM_PATTERNS),
        ("build", BUILD_CLAIM_PATTERNS),
        ("lint", LINT_CLAIM_PATTERNS),
        ("typecheck", TYPECHECK_CLAIM_PATTERNS),
    ):
        for pat in patterns:
            for m in pat.finditer(text):
                if _is_negated(text, m.start()):
                    continue
                add_claim(
                    Claim(
                        category=ClaimCategory.TEST_OR_BUILD,
                        subtype=subtype,
                        raw_text=m.group(0),
                    )
                )

    # 2. Code references (file, line, symbol)
    referenced_files: set[str] = set()

    for m in FILE_WITH_LINE_RE.finditer(text):
        fpath, start_s, end_s = m.group(1), m.group(2), m.group(3)
        referenced_files.add(fpath)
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
        referenced_files.add(fpath)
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
        referenced_files.add(fpath)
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
        fpath, sym = m.group(1), m.group(2)
        referenced_files.add(fpath)
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for m in FILE_SYMBOL_CN_RE.finditer(text):
        fpath, sym = m.group(1), m.group(2)
        referenced_files.add(fpath)
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for m in FILE_SYMBOL_EN_RE.finditer(text):
        sym, fpath = m.group(1), m.group(2)
        referenced_files.add(fpath)
        add_claim(
            Claim(
                category=ClaimCategory.CODE_REFERENCE,
                subtype="symbol",
                file_path=fpath,
                symbol=sym,
                raw_text=m.group(0),
            )
        )

    for pat in (BACKTICK_FILE_RE, SLASH_FILE_RE):
        for m in pat.finditer(text):
            fpath = m.group(1)
            # Skip URLs
            prefix = text[max(0, m.start() - 8) : m.start()]
            if "://" in prefix:
                continue
            referenced_files.add(fpath)
            add_claim(
                Claim(
                    category=ClaimCategory.CODE_REFERENCE,
                    subtype="file",
                    file_path=fpath,
                    raw_text=m.group(0),
                )
            )

    # 3. Modification claims (sentence-scoped binding to mentioned files/symbols)
    for sentence in _split_sentences(text):
        detected_action: str | None = None
        for action_name, pat in MOD_ACTION_PATTERNS:
            m = pat.search(sentence)
            if m and not _is_negated(sentence, m.start()):
                detected_action = action_name
                break
        if not detected_action:
            continue

        # Find files mentioned in this sentence
        sent_files: list[str] = []
        for pat in (FILE_WITH_LINE_RE, BACKTICK_FILE_RE, SLASH_FILE_RE):
            for fm in pat.finditer(sentence):
                fp = fm.group(1)
                if fp not in sent_files:
                    sent_files.append(fp)

        # Find symbol mentioned in this sentence (if paired with a file)
        sent_symbols: list[str] = []
        for pat in (FILE_DOUBLE_COLON_SYMBOL_RE, FILE_SYMBOL_CN_RE):
            for sm in pat.finditer(sentence):
                sent_symbols.append(sm.group(2))
        for sm in FILE_SYMBOL_EN_RE.finditer(sentence):
            sent_symbols.append(sm.group(1))

        if sent_files:
            for fp in sent_files:
                add_claim(
                    Claim(
                        category=ClaimCategory.MODIFICATION,
                        subtype="file_change",
                        file_path=fp,
                        symbol=sent_symbols[0] if sent_symbols else None,
                        action=detected_action,
                        raw_text=sentence,
                    )
                )
        else:
            # General modification claim without naming a specific file
            add_claim(
                Claim(
                    category=ClaimCategory.MODIFICATION,
                    subtype="workspace_change",
                    action=detected_action,
                    raw_text=sentence,
                )
            )

    # 4. Local environment, scripts, and dependencies
    for m in NPM_SCRIPT_RE.finditer(text):
        script = m.group(1)
        if script not in {"install", "add", "remove", "init", "i", "ci", "exec", "dlx"}:
            add_claim(
                Claim(
                    category=ClaimCategory.ENV_DEPENDENCY,
                    subtype="npm_script",
                    target=script,
                    raw_text=m.group(0),
                )
            )

    for m in MAKE_TARGET_RE.finditer(text):
        add_claim(
            Claim(
                category=ClaimCategory.ENV_DEPENDENCY,
                subtype="make_target",
                target=m.group(1),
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

    for pat in (ENV_VAR_CN_RE, ENV_VAR_CN_POST_RE, ENV_VAR_EN_RE):
        for m in pat.finditer(text):
            add_claim(
                Claim(
                    category=ClaimCategory.ENV_DEPENDENCY,
                    subtype="env_var",
                    target=m.group(1),
                    raw_text=m.group(0),
                )
            )

    return claims
