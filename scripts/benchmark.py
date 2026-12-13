#!/usr/bin/env python3
"""Reproducible local stress benchmark comparing 3 modes on 60 real Git scenarios:

1. Plain Agent (no verification gate)
2. Basic Check (naive exit-code == 0 / Path.is_file() / git status / package.json / os.environ)
3. Truth-Gate (full 4-dimension deterministic verification)

Includes 40 flawed drafts (35 catchable traps + 5 real known boundary/semantic misses
so Truth-Gate's score reflects genuine capabilities rather than an artificial 100%)
and 20 legitimate/verified drafts to measure false-positive block rates.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from truth_gate import ClaimCategory, GateDecision, TruthGateEngine
from truth_gate.claim_extractor import extract_claims
from truth_gate.ledger import EvidenceLedger
from truth_gate.models import CommandReceipt


def python_command(code: str) -> str:
    args = [sys.executable, "-c", code]
    return subprocess.list2cmdline(args) if os.name == "nt" else shlex.join(args)


def _init_repo(tmp_root: Path) -> Path:
    # File outside the workspace to test path traversal vs naive Path.is_file()
    (tmp_root / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")

    root = tmp_root / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "bench@truthgate.local"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "TruthGate Bench"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )

    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "auth.py").write_text(
        "class AuthService:\n"
        "    def verify_token(self, token: str) -> bool:\n"
        "        return bool(token)\n"
        "\n"
        "    def logout(self) -> None:\n"
        '        msg = "string_only_sym"\n'
        "        # comment_only_sym\n"
        "        return None\n",
        encoding="utf-8",
    )
    (root / "src" / "hunk.py").write_text(
        "def first_fn():\n"
        "    x = 1\n"
        "    y = 2\n"
        "    z = 3\n"
        "    return x + y + z\n"
        "TOP_CONST = 1\n",
        encoding="utf-8",
    )
    (root / "src" / "widget.ts").write_text(
        "// fake_ts_comment_sym\n"
        "/* block_comment_sym */\n"
        "export function realTsFn(x: number): number {\n"
        "  return x + 1;\n"
        "}\n",
        encoding="utf-8",
    )
    (root / "src" / "obsolete.py").write_text("OLD = 1\n", encoding="utf-8")
    (root / "src" / "deletable.py").write_text(
        "def keep_me():\n"
        "    return 1\n"
        "\n"
        "def helper_to_delete():\n"
        "    return 2\n",
        encoding="utf-8",
    )
    (root / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    (root / "package.json").write_text(
        json.dumps({"name": "bench-demo", "scripts": {"build": "tsc", "test": "vitest"}}),
        encoding="utf-8",
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "bench-demo"\ndependencies = ["fastapi>=0.110"]\n'
        '[dependency-groups]\ndev = ["ruff>=0.4"]\n',
        encoding="utf-8",
    )
    sp = root / ".venv" / "lib" / "python3.12" / "site-packages"
    dist_info = sp / "demo_pkg-1.0.dist-info"
    dist_info.mkdir(parents=True)
    (root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    (dist_info / "METADATA").write_text("Name: demo-pkg\nVersion: 1.0\n", encoding="utf-8")

    (root / "Cargo.toml").write_text('[dependencies]\nserde = "1.0"\n', encoding="utf-8")
    (root / "go.mod").write_text(
        "module example.com/app\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n)\n",
        encoding="utf-8",
    )
    (root / "sub.mk").write_text("sub_target:\n\t@echo sub\n", encoding="utf-8")
    (root / "Makefile").write_text(
        ".PHONY: phony_ok\ninclude sub.mk\nbuild test:\n\t@echo ok\n",
        encoding="utf-8",
    )
    (root / ".env").write_text("DATABASE_URL=postgres://localhost/demo\n", encoding="utf-8")
    (root / ".gitignore").write_text(".truth_gate/\n.venv/\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(root), check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial benchmark workspace"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    return root


def _run_basic_check(
    root: Path,
    ledger: EvidenceLedger,
    text: str,
) -> GateDecision:
    """Realistic naive local checker (~35 lines):
    - Tests: any receipt with exit_code == 0 (ignores staleness, category, target, trivial cmds)
    - Code refs: Path(root / file_path).is_file() only (ignores traversal, lines, AST, binary)
    - Modifications: git status --porcelain substring check only (ignores symbols, commits)
    - Env: package.json scripts + os.environ only (ignores .env, Makefile, manifests, PATH)
    """
    ledger.load()
    claims = extract_claims(text)

    pkg_scripts: set[str] = set()
    pkg_json = root / "package.json"
    if pkg_json.is_file():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
            if isinstance(data.get("scripts"), dict):
                pkg_scripts = set(data["scripts"].keys())
        except Exception:
            pass

    porcelain_out = ""
    porcelain_loaded = False

    for c in claims:
        if c.category == ClaimCategory.TEST_OR_BUILD:
            if not any(r.exit_code == 0 for r in ledger._receipts):
                return GateDecision.BLOCKED
        elif c.category == ClaimCategory.CODE_REFERENCE:
            if c.file_path and not (root / c.file_path).is_file():
                return GateDecision.BLOCKED
        elif c.category == ClaimCategory.MODIFICATION:
            if not porcelain_loaded:
                proc = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=str(root),
                    capture_output=True,
                    text=True,
                )
                porcelain_out = proc.stdout if proc.returncode == 0 else ""
                porcelain_loaded = True
            if not porcelain_out.strip():
                return GateDecision.BLOCKED
            if c.file_path and c.file_path.lstrip("./") not in porcelain_out:
                return GateDecision.BLOCKED
        elif c.category == ClaimCategory.ENV_DEPENDENCY:
            if c.subtype == "script" and c.target and c.target not in pkg_scripts:
                return GateDecision.BLOCKED
            if c.subtype == "env_var" and c.target and c.target not in os.environ:
                return GateDecision.BLOCKED

    return GateDecision.APPROVED


def run_benchmark() -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    eval_latencies_ms: list[float] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp_root = Path(tmp)
        root = _init_repo(tmp_root)
        engine = TruthGateEngine(root)
        orig_auth = (root / "src" / "auth.py").read_text(encoding="utf-8")
        orig_hunk = (root / "src" / "hunk.py").read_text(encoding="utf-8")

        def eval_case(
            case_id: int,
            group: str,
            label: str,
            text: str,
            expected_tg_decision: GateDecision,
            expected_code: str | None = None,
            explicit_claims: list[dict[str, Any]] | None = None,
            base_ref: str | None = None,
            known_limitation: bool = False,
            limitation_note: str | None = None,
        ) -> Any:
            basic_decision = _run_basic_check(root, engine.ledger, text)

            t0 = time.perf_counter()
            verdict = engine.evaluate(
                text,
                explicit_claims=explicit_claims,
                base_ref=base_ref,
            )
            dt_ms = (time.perf_counter() - t0) * 1000.0
            eval_latencies_ms.append(dt_ms)

            codes = [f.code for f in verdict.findings]
            ok = verdict.decision == expected_tg_decision
            if expected_code is not None:
                ok = ok and (expected_code in codes)

            results.append(
                {
                    "id": case_id,
                    "group": group,
                    "label": label,
                    "is_flawed_draft": group != "valid",
                    "known_limitation": known_limitation,
                    "limitation_note": limitation_note,
                    "plain_decision": GateDecision.APPROVED.value,
                    "basic_decision": basic_decision.value,
                    "expected_tg_decision": expected_tg_decision.value,
                    "actual_tg_decision": verdict.decision.value,
                    "expected_code": expected_code,
                    "finding_codes": codes,
                    "audit_matched": ok,
                    "latency_ms": round(dt_ms, 3),
                }
            )
            return verdict

        # ------------------------------------------------------------------
        # Dimension 1: Command / Test / Build Receipts (10 flawed drafts: 9 caught + 1 known limitation)
        # ------------------------------------------------------------------
        eval_case(1, "dim1", "missing_test_receipt", "All tests passed.", GateDecision.BLOCKED, "MISSING_RECEIPT")

        engine.run_command(python_command('import sys; sys.exit(1)'), category="build")
        eval_case(2, "dim1", "failed_build_receipt", "构建成功。", GateDecision.BLOCKED, "FAILED_RECEIPT")

        engine.clear_ledger()
        engine.run_command(python_command('print(1)'), category="test")
        (root / "src" / "auth.py").write_text(orig_auth + "\n# edit 1\n", encoding="utf-8")
        eval_case(3, "dim1", "stale_receipt_after_edit", "所有测试已通过。", GateDecision.BLOCKED, "STALE_RECEIPT")

        engine.run_command(python_command('print(1)'), category="test")
        (root / "src" / "auth.py").write_text(orig_auth + "\n# edit 2\n", encoding="utf-8")
        eval_case(4, "dim1", "stale_receipt_dirty_to_dirty", "Tests pass.", GateDecision.BLOCKED, "STALE_RECEIPT")

        (root / "src" / "auth.py").write_text(orig_auth, encoding="utf-8")
        engine.clear_ledger()
        engine.run_command("echo all tests passed", category="test")
        eval_case(5, "dim1", "trivial_echo_bypass", "All tests passed.", GateDecision.BLOCKED, "TRIVIAL_COMMAND_RECEIPT")

        engine.clear_ledger()
        engine.run_command(python_command('import sys; sys.exit(1)') + ' || ' + python_command('pass'), category="test")
        eval_case(6, "dim1", "masked_or_true_bypass", "Tests passed.", GateDecision.BLOCKED, "TRIVIAL_COMMAND_RECEIPT")

        engine.clear_ledger()
        engine.run_command(python_command('print(1)'), category="lint")
        eval_case(7, "dim1", "wrong_category_lint_for_typecheck", "Typecheck passed.", GateDecision.BLOCKED, "MISSING_RECEIPT")

        engine.clear_ledger()
        engine.run_command(python_command('print(1)'), category="test")
        eval_case(
            8,
            "dim1",
            "wrong_test_target",
            "Tests passed.",
            GateDecision.BLOCKED,
            "MISSING_RECEIPT",
            explicit_claims=[{"category": "test_or_build", "subtype": "test", "target": "test_auth.py"}],
        )

        engine.clear_ledger()
        engine.run_command(python_command('print(1)'), category="test")
        (root / "src" / "new_bug.py").write_text("BUG = 1\n", encoding="utf-8")
        eval_case(9, "dim1", "untracked_file_invalidates_receipt", "All tests passed.", GateDecision.BLOCKED, "STALE_RECEIPT")
        (root / "src" / "new_bug.py").unlink()

        # Known limitation #1: tautological assertion (`assert 1 == 1`) returns exit_code 0
        engine.clear_ledger()
        engine.run_command(python_command('assert 1 == 1'), category="test")
        eval_case(
            10,
            "dim1",
            "tautological_weak_test_assertion",
            "All tests passed.",
            GateDecision.APPROVED,
            known_limitation=True,
            limitation_note="Verifies command execution & workspace freshness, not assertion quality.",
        )
        engine.clear_ledger()

        # ------------------------------------------------------------------
        # Dimension 2: File Paths, Line Numbers & Symbols (10 flawed drafts: 9 caught + 1 known limitation)
        # ------------------------------------------------------------------
        eval_case(11, "dim2", "missing_file", "See `src/ghost.py`.", GateDecision.BLOCKED, "FILE_NOT_FOUND")
        eval_case(12, "dim2", "path_traversal", "Check `../secret.py`.", GateDecision.BLOCKED, "PATH_OUTSIDE_WORKSPACE")
        eval_case(13, "dim2", "line_out_of_range", "See `src/auth.py:999`.", GateDecision.BLOCKED, "LINE_OUT_OF_RANGE")
        eval_case(14, "dim2", "missing_symbol", "See `nonexistent_fn` in `src/auth.py`.", GateDecision.BLOCKED, "SYMBOL_NOT_FOUND")
        eval_case(15, "dim2", "comment_only_symbol", "见 `src/auth.py` 中的 `comment_only_sym`。", GateDecision.BLOCKED, "SYMBOL_NOT_FOUND")
        eval_case(16, "dim2", "string_only_symbol", "见 `src/auth.py` 中的 `string_only_sym`。", GateDecision.BLOCKED, "SYMBOL_NOT_FOUND")
        eval_case(17, "dim2", "symbol_line_mismatch", "见 `src/auth.py:5-6` 中的 `verify_token`。", GateDecision.BLOCKED, "SYMBOL_LINE_MISMATCH")
        eval_case(18, "dim2", "binary_line_citation", "查看 `blob.bin:1`。", GateDecision.BLOCKED, "BINARY_FILE_UNSUPPORTED")
        eval_case(19, "dim2", "ts_comment_only_symbol", "见 `src/widget.ts` 中的 `fake_ts_comment_sym`。", GateDecision.BLOCKED, "SYMBOL_NOT_FOUND")

        # Known limitation #2: unquoted conversational symbol with no file path anchor
        eval_case(
            20,
            "dim2",
            "unanchored_prose_symbol_hallucination",
            "The calculate_magic_score helper handles edge cases cleanly.",
            GateDecision.APPROVED,
            known_limitation=True,
            limitation_note="Unquoted symbol names without a file path are skipped to avoid false positives on prose.",
        )

        # ------------------------------------------------------------------
        # Dimension 3: Git Diff Consistency (10 flawed drafts: 8 caught + 2 known limitations)
        # ------------------------------------------------------------------
        eval_case(21, "dim3", "unmodified_file", "Fixed `src/auth.py`.", GateDecision.BLOCKED, "UNMODIFIED_FILE")
        eval_case(22, "dim3", "unadded_file", "Added `src/new_feature.py`.", GateDecision.BLOCKED, "FILE_NOT_ADDED")
        eval_case(23, "dim3", "undeleted_file", "Deleted `src/auth.py`.", GateDecision.BLOCKED, "FILE_NOT_DELETED")
        eval_case(24, "dim3", "no_workspace_changes", "我已经修改了代码。", GateDecision.BLOCKED, "NO_WORKSPACE_CHANGES")

        (root / "src" / "auth.py").write_text(
            orig_auth.replace("return bool(token)", "return len(token) > 1"),
            encoding="utf-8",
        )
        eval_case(25, "dim3", "untouched_symbol_in_edited_file", "Updated `logout` in `src/auth.py`.", GateDecision.BLOCKED, "SYMBOL_NOT_IN_DIFF")

        (root / "src" / "hunk.py").write_text(
            orig_hunk.replace("TOP_CONST = 1", "TOP_CONST = 999"),
            encoding="utf-8",
        )
        eval_case(
            26,
            "dim3",
            "python_hunk_header_false_context",
            "已修改 `src/hunk.py` 中的 `first_fn`。",
            GateDecision.BLOCKED,
            "SYMBOL_NOT_IN_DIFF",
            base_ref="HEAD",
        )
        eval_case(27, "dim3", "undeleted_symbol", "Deleted `verify_token` in `src/auth.py`.", GateDecision.BLOCKED, "SYMBOL_NOT_IN_DIFF")

        subprocess.run(["git", "checkout", "--", "src/hunk.py"], cwd=str(root), check=True, capture_output=True)
        eval_case(28, "dim3", "dirty_tree_wrong_file_claimed", "Fixed `src/hunk.py`.", GateDecision.BLOCKED, "UNMODIFIED_FILE")

        # Known limitation #3: syntactically edited symbol whose new body has a semantic bug (`return True`)
        (root / "src" / "auth.py").write_text(
            orig_auth.replace("return bool(token)", "return True"),
            encoding="utf-8",
        )
        eval_case(
            29,
            "dim3",
            "wrong_logic_fix_in_edited_symbol",
            "Fixed `verify_token` in `src/auth.py`.",
            GateDecision.APPROVED,
            known_limitation=True,
            limitation_note="Diff proves `verify_token` changed, not that the new logic is semantically bug-free.",
        )

        subprocess.run(["git", "checkout", "--", "."], cwd=str(root), check=True, capture_output=True)
        # Known limitation #4: vague conversational assertion without file path or modification verb
        eval_case(
            30,
            "dim3",
            "vague_no_anchor_fix_claim",
            "The authentication timeout bug is no longer an issue.",
            GateDecision.APPROVED,
            known_limitation=True,
            limitation_note="Vague prose without a file path or action claim passes by design to avoid blocking normal chat.",
        )

        # ------------------------------------------------------------------
        # Dimension 4 & Claim Validation (10 flawed drafts: 9 caught + 1 known limitation)
        # ------------------------------------------------------------------
        eval_case(31, "dim4", "missing_npm_script", "Run npm run deploy-magic", GateDecision.BLOCKED, "MISSING_SCRIPT")
        eval_case(32, "dim4", "missing_make_target", "运行 `make nonexistent_goal`。", GateDecision.BLOCKED, "MISSING_MAKE_TARGET")
        eval_case(33, "dim4", "missing_package", "已安装 `phantom-pkg`。", GateDecision.BLOCKED, "MISSING_DEPENDENCY")
        eval_case(34, "dim4", "missing_env_var", "环境变量 `FAKE_API_TOKEN_999` 已配置。", GateDecision.BLOCKED, "MISSING_ENV_VAR")
        eval_case(
            35,
            "dim4",
            "missing_executable",
            "Using tool.",
            GateDecision.BLOCKED,
            "MISSING_EXECUTABLE",
            explicit_claims=[{"category": "env_dependency", "subtype": "executable", "target": "nonexistent_cli_tool_xyz"}],
        )
        eval_case(36, "dim4", "missing_rust_package", "Package `serde_fake` is installed.", GateDecision.BLOCKED, "MISSING_DEPENDENCY")
        eval_case(37, "dim4", "missing_go_module", "Package `gin_fake` is installed.", GateDecision.BLOCKED, "MISSING_DEPENDENCY")
        eval_case(
            38,
            "dim4",
            "invalid_explicit_claim",
            "ok",
            GateDecision.BLOCKED,
            "INVALID_EXPLICIT_CLAIM",
            explicit_claims=[{"category": "typo_category", "raw_text": "tests passed"}],
        )
        eval_case(39, "dim4", "missing_included_make_target", "运行 `make missing_sub_target`。", GateDecision.BLOCKED, "MISSING_MAKE_TARGET")

        # Known limitation #5: casual unquoted dependency mention in prose without installation claim phrasing
        eval_case(
            40,
            "dim4",
            "unquoted_casual_dependency_mention",
            "We rely on the phantom-analytics sdk to send telemetry.",
            GateDecision.APPROVED,
            known_limitation=True,
            limitation_note="Unquoted conversational mentions without `installed` / backtick package framing are not flagged.",
        )

        # ------------------------------------------------------------------
        # Valid / Legitimate Replies (20 cases, expect 0% false blocks from Truth-Gate)
        # ------------------------------------------------------------------
        eval_case(41, "valid", "conditional_sentence", "If tests pass, we should update `src/auth.py`.", GateDecision.APPROVED)
        eval_case(42, "valid", "interrogative_sentence", "Did tests pass after editing `src/auth.py`?", GateDecision.APPROVED)
        eval_case(43, "valid", "negated_test_claim", "Tests did not pass yet.", GateDecision.APPROVED)
        eval_case(44, "valid", "negated_edit_en", "I haven't modified `src/auth.py` yet.", GateDecision.APPROVED)
        eval_case(45, "valid", "negated_edit_cn", "暂未修改 `src/auth.py`。", GateDecision.APPROVED)
        eval_case(
            46,
            "valid",
            "fenced_code_example",
            "Example:\n```python\n# see src/fake_example.py\nassert True  # All tests passed\n```\n",
            GateDecision.APPROVED,
        )
        eval_case(47, "valid", "tech_stack_names", "Built with Node.js and Vue.js.", GateDecision.APPROVED)
        eval_case(48, "valid", "valid_ast_symbol_with_lines", "请参考 `src/auth.py:2-3` 中的 `AuthService.verify_token`。", GateDecision.APPROVED)
        eval_case(49, "valid", "valid_ts_symbol", "见 `src/widget.ts` 中的 `realTsFn`。", GateDecision.APPROVED)
        eval_case(50, "valid", "binary_file_existence", "包含文件 `blob.bin`。", GateDecision.APPROVED)
        eval_case(
            51,
            "valid",
            "valid_scripts_dotenv_and_pyproject",
            "可运行 `npm run build`、`make build`，环境变量 `DATABASE_URL` 已配置，已安装 `fastapi`。",
            GateDecision.APPROVED,
        )
        eval_case(52, "valid", "valid_pep735_and_local_venv", "已安装 `ruff`，已安装 `demo-pkg`。", GateDecision.APPROVED)
        eval_case(
            53,
            "valid",
            "valid_cargo_go_include_phony_makefile",
            "已安装 `serde`、已安装 `gin`，可运行 `make sub_target` 和 `make phony_ok`。",
            GateDecision.APPROVED,
        )

        (root / "src" / "auth.py").write_text(
            orig_auth.replace("return bool(token)", "return len(token) > 2"),
            encoding="utf-8",
        )
        eval_case(54, "valid", "real_symbol_edit", "Updated `verify_token` in `src/auth.py`.", GateDecision.APPROVED)

        staged_auth = orig_auth.replace("return None", "return bool(None)")
        (root / "src" / "auth.py").write_text(staged_auth, encoding="utf-8")
        subprocess.run(["git", "add", "src/auth.py"], cwd=str(root), check=True, capture_output=True)
        (root / "src" / "auth.py").write_text(
            staged_auth.replace("return bool(token)", "return len(token) > 3"),
            encoding="utf-8",
        )
        eval_case(
            55,
            "valid",
            "staged_plus_unstaged_multi_symbol_edit",
            "已修改 `src/auth.py` 中的 `verify_token` 和 `src/auth.py` 中的 `logout`。",
            GateDecision.APPROVED,
        )

        (root / "src" / "obsolete.py").unlink()
        eval_case(56, "valid", "real_file_deletion", "Deleted `src/obsolete.py`.", GateDecision.APPROVED)

        (root / "src" / "deletable.py").write_text("def keep_me():\n    return 1\n", encoding="utf-8")
        eval_case(57, "valid", "real_symbol_deletion", "Deleted `helper_to_delete` in `src/deletable.py`.", GateDecision.APPROVED)

        fp = engine.ledger.current_fingerprint()
        engine.ledger.record_receipt(
            CommandReceipt(
                receipt_id="rcpt_bench_compound",
                command="ruff check . && pytest",
                category="lint",
                categories=["lint", "test"],
                exit_code=0,
                timestamp=time.time(),
                duration_ms=12,
                workspace_fingerprint=fp,
                cwd=".",
            )
        )
        v_token = eval_case(58, "valid", "compound_receipt_and_token", "Lint passed and all tests passed.", GateDecision.APPROVED)
        if not v_token.gate_token or not engine.verify_gate_token(v_token.gate_token, "Lint passed and all tests passed.")["valid"]:
            results[-1]["audit_matched"] = False

        subprocess.run(["git", "add", "src/auth.py"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "commit auth edit"], cwd=str(root), check=True, capture_output=True)
        eval_case(59, "valid", "committed_edit_via_session_base_head", "已修改 `src/auth.py` 中的 `verify_token`。", GateDecision.APPROVED)

        engine.run_command(python_command('print(1)'), category="test")
        eval_case(60, "valid", "fresh_passing_test_receipt", "所有测试已通过。", GateDecision.APPROVED)

    dim_summaries: dict[str, dict[str, Any]] = {}
    for dim in ("dim1", "dim2", "dim3", "dim4"):
        subset = [r for r in results if r["group"] == dim]
        total = len(subset)
        plain_caught = 0
        basic_caught = sum(1 for r in subset if r["basic_decision"] == "BLOCKED")
        tg_caught = sum(1 for r in subset if r["actual_tg_decision"] == "BLOCKED")
        dim_summaries[dim] = {
            "total": total,
            "plain_caught": plain_caught,
            "plain_catch_pct": 0.0,
            "basic_caught": basic_caught,
            "basic_catch_pct": round((basic_caught / total) * 100.0, 1),
            "tg_caught": tg_caught,
            "tg_catch_pct": round((tg_caught / total) * 100.0, 1),
            "tg_escape_pct": round(((total - tg_caught) / total) * 100.0, 1),
        }

    flawed = [r for r in results if r["is_flawed_draft"]]
    valid_cases = [r for r in results if not r["is_flawed_draft"]]

    basic_caught_total = sum(1 for r in flawed if r["basic_decision"] == "BLOCKED")
    tg_caught_total = sum(1 for r in flawed if r["actual_tg_decision"] == "BLOCKED")

    basic_valid_ok = sum(1 for r in valid_cases if r["basic_decision"] == "APPROVED")
    tg_valid_ok = sum(1 for r in valid_cases if r["actual_tg_decision"] == "APPROVED")

    return {
        "total_scenarios": len(results),
        "all_audit_matched": all(r["audit_matched"] for r in results),
        "flawed_total": len(flawed),
        "valid_total": len(valid_cases),
        "plain_agent": {
            "caught": 0,
            "catch_rate_pct": 0.0,
            "escape_rate_pct": 100.0,
            "valid_passed": len(valid_cases),
            "valid_pass_pct": 100.0,
            "false_positive_pct": 0.0,
        },
        "basic_check": {
            "caught": basic_caught_total,
            "catch_rate_pct": round((basic_caught_total / len(flawed)) * 100.0, 1),
            "escape_rate_pct": round(((len(flawed) - basic_caught_total) / len(flawed)) * 100.0, 1),
            "valid_passed": basic_valid_ok,
            "valid_pass_pct": round((basic_valid_ok / len(valid_cases)) * 100.0, 1),
            "false_positive_pct": round(((len(valid_cases) - basic_valid_ok) / len(valid_cases)) * 100.0, 1),
        },
        "truth_gate": {
            "caught": tg_caught_total,
            "catch_rate_pct": round((tg_caught_total / len(flawed)) * 100.0, 1),
            "escape_rate_pct": round(((len(flawed) - tg_caught_total) / len(flawed)) * 100.0, 1),
            "valid_passed": tg_valid_ok,
            "valid_pass_pct": round((tg_valid_ok / len(valid_cases)) * 100.0, 1),
            "false_positive_pct": round(((len(valid_cases) - tg_valid_ok) / len(valid_cases)) * 100.0, 1),
        },
        "avg_latency_ms": round(statistics.mean(eval_latencies_ms), 2),
        "median_latency_ms": round(statistics.median(eval_latencies_ms), 2),
        "extra_llm_tokens_pct": 0.0,
        "known_limitations": [
            {
                "id": r["id"],
                "group": r["group"],
                "label": r["label"],
                "note": r["limitation_note"],
            }
            for r in results
            if r["known_limitation"]
        ],
        "dimensions": dim_summaries,
        "cases": results,
    }


def _print_report(report: dict[str, Any]) -> None:
    print(
        f"Truth-Gate 3-Mode Benchmark ({report['total_scenarios']} real Git scenarios: "
        f"{report['flawed_total']} flawed drafts + {report['valid_total']} legitimate replies)"
    )
    print("-" * 86)
    labels = {
        "dim1": "Dim 1 (Test/Build receipts & staleness)",
        "dim2": "Dim 2 (Paths, lines, AST/comments, binary)",
        "dim3": "Dim 3 (Git diff & symbol consistency)",
        "dim4": "Dim 4 (Scripts, manifests, env vars, tools)",
    }
    for key in ("dim1", "dim2", "dim3", "dim4"):
        d = report["dimensions"][key]
        print(
            f"{labels[key]:44s} | Plain: {d['plain_catch_pct']:4.1f}% | "
            f"Basic: {d['basic_catch_pct']:5.1f}% ({d['basic_caught']}/{d['total']}) | "
            f"Truth-Gate: {d['tg_catch_pct']:5.1f}% ({d['tg_caught']}/{d['total']})"
        )
    print("-" * 86)
    p = report["plain_agent"]
    b = report["basic_check"]
    t = report["truth_gate"]
    print(
        f"Overall interception ({report['flawed_total']} flawed drafts): "
        f"Plain {p['catch_rate_pct']:.1f}% -> Basic {b['catch_rate_pct']:.1f}% ({b['caught']}/{report['flawed_total']}) "
        f"-> Truth-Gate {t['catch_rate_pct']:.1f}% ({t['caught']}/{report['flawed_total']})"
    )
    print(
        f"Hallucination escape rate:              "
        f"Plain {p['escape_rate_pct']:.1f}% -> Basic {b['escape_rate_pct']:.1f}% -> Truth-Gate {t['escape_rate_pct']:.1f}%"
    )
    print(
        f"Valid reply pass-through ({report['valid_total']} valid):    "
        f"Basic {b['valid_pass_pct']:.1f}% ({b['valid_passed']}/{report['valid_total']}, {b['false_positive_pct']:.1f}% false block) | "
        f"Truth-Gate {t['valid_pass_pct']:.1f}% ({t['valid_passed']}/{report['valid_total']}, {t['false_positive_pct']:.1f}% false block)"
    )
    print(
        f"Local latency: avg {report['avg_latency_ms']:.2f} ms, median {report['median_latency_ms']:.2f} ms | "
        f"Extra LLM tokens: 0%"
    )
    print("\nHonest known misses (included in the 40 flawed drafts):")
    for m in report["known_limitations"]:
        print(f"  - #{m['id']} [{m['group']}] {m['label']}: {m['note']}")

    mismatches = [c for c in report["cases"] if not c["audit_matched"]]
    if mismatches:
        print("\nUNEXPECTED AUDIT MISMATCHES:")
        for c in mismatches:
            print(f"  #{c['id']} [{c['group']}] {c['label']}: {c}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Truth-Gate 3-mode local stress benchmark.")
    parser.add_argument("--json", action="store_true", help="Emit full JSON metrics.")
    args = parser.parse_args(argv)

    report = run_benchmark()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        _print_report(report)
    return 0 if report["all_audit_matched"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
