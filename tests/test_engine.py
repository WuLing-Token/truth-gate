"""Comprehensive tests for all 4 Truth-Gate verification dimensions and strict blocking."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests.command_helpers import python_command

from truth_gate import GateDecision, TruthGateEngine


def _init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@truthgate.local"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "TruthGate Tester"],
        cwd=str(root),
        check=True,
        capture_output=True,
    )


class TestTruthGateEngine(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        _init_git_repo(self.root)

        (self.root / "src").mkdir()
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        (self.root / "package.json").write_text(
            json.dumps(
                {
                    "name": "demo-app",
                    "scripts": {"build": "echo build-ok", "test": "echo test-ok"},
                    "dependencies": {"express": "^4.19.0"},
                }
            ),
            encoding="utf-8",
        )
        (self.root / "requirements.txt").write_text("requests>=2.31.0\n", encoding="utf-8")
        (self.root / ".env").write_text("DATABASE_URL=sqlite:///app.db\n", encoding="utf-8")

        subprocess.run(["git", "add", "."], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "initial commit"],
            cwd=str(self.root),
            check=True,
            capture_output=True,
        )

        self.engine = TruthGateEngine(self.root)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_dim1_missing_failed_stale_and_fresh_test_receipt(self) -> None:
        v1 = self.engine.evaluate("所有单元测试已全部通过。")
        self.assertEqual(v1.decision, GateDecision.BLOCKED)
        self.assertFalse(v1.allowed)
        self.assertEqual(v1.findings[0].code, "MISSING_RECEIPT")
        self.assertTrue(len(v1.missing_evidence) >= 1)

        self.engine.run_command(python_command('import sys; sys.exit(1)'), category="test")
        v2 = self.engine.evaluate("All tests passed.")
        self.assertEqual(v2.decision, GateDecision.BLOCKED)
        self.assertEqual(v2.findings[0].code, "FAILED_RECEIPT")

        self.engine.run_command(python_command('print("ok")'), category="test")
        v3 = self.engine.evaluate("所有单元测试已全部通过。")
        self.assertEqual(v3.decision, GateDecision.APPROVED)
        self.assertTrue(v3.allowed)
        self.assertIsNotNone(v3.gate_token)

        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return len(token) > 3\n",
            encoding="utf-8",
        )
        v4 = self.engine.evaluate("测试已通过。")
        self.assertEqual(v4.decision, GateDecision.BLOCKED)
        self.assertEqual(v4.findings[0].code, "STALE_RECEIPT")

        self.engine.run_command(python_command('print("ok")'), category="test")
        v5 = self.engine.evaluate("测试已通过。")
        self.assertEqual(v5.decision, GateDecision.APPROVED)

    def test_dim2_code_references_file_line_and_symbol(self) -> None:
        ok = self.engine.evaluate(
            "请查看 `src/auth.py:2-3` 中的 `AuthService.verify_token`。"
        )
        self.assertEqual(ok.decision, GateDecision.APPROVED)

        bad_file = self.engine.evaluate("逻辑位于 `src/does_not_exist.py:10`。")
        self.assertEqual(bad_file.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "FILE_NOT_FOUND" for f in bad_file.findings))

        bad_line = self.engine.evaluate("问题在 `src/auth.py` 第 999 行。")
        self.assertEqual(bad_line.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "LINE_OUT_OF_RANGE" for f in bad_line.findings))

        bad_sym = self.engine.evaluate("`src/auth.py` 中的 `nonexistent_func` 需要调整。")
        self.assertEqual(bad_sym.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_NOT_FOUND" for f in bad_sym.findings))

    def test_dim3_diff_consistency_blocks_unmodified_and_context_only_symbols(self) -> None:
        v_clean = self.engine.evaluate("已修复 `src/auth.py` 中的 `verify_token` 校验逻辑。")
        self.assertEqual(v_clean.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "UNMODIFIED_FILE" for f in v_clean.findings))

        # Edit ONLY logout() (2 lines below verify_token). Even though git diff -U3
        # shows verify_token as unchanged context, claiming verify_token changed must BLOCK.
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        return None\n",
            encoding="utf-8",
        )
        v_wrong_sym = self.engine.evaluate("已修复 `src/auth.py` 中的 `verify_token`。")
        self.assertEqual(v_wrong_sym.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_NOT_IN_DIFF" for f in v_wrong_sym.findings))

        # Real edit inside verify_token -> APPROVED
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token and token.startswith('tok_'))\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        v_real = self.engine.evaluate("已修复 `src/auth.py` 中的 `verify_token`。")
        self.assertEqual(v_real.decision, GateDecision.APPROVED)

    def test_dim4_env_scripts_and_dependencies(self) -> None:
        ok = self.engine.evaluate(
            "项目已安装 `requests`，环境变量 `DATABASE_URL` 已配置，可执行 `npm run build`。"
        )
        self.assertEqual(ok.decision, GateDecision.APPROVED)

        bad_script = self.engine.evaluate("运行 `npm run deploy-prod` 即可发布。")
        self.assertEqual(bad_script.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_SCRIPT" for f in bad_script.findings))

        bad_pkg = self.engine.evaluate("项目依赖包 `nonexistent-phantom-pkg-xyz`。")
        self.assertEqual(bad_pkg.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_DEPENDENCY" for f in bad_pkg.findings))

        bad_env = self.engine.evaluate("环境变量 `NONEXISTENT_SECRET_999` 已配置。")
        self.assertEqual(bad_env.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_ENV_VAR" for f in bad_env.findings))

    def test_fenced_code_blocks_do_not_trigger_false_positives(self) -> None:
        text = (
            "下面是一个示例配置：\n"
            "```bash\n"
            "npm run fake-example-script\n"
            "# src/nonexistent_example.py:999\n"
            "```\n"
        )
        verdict = self.engine.evaluate(text)
        self.assertEqual(verdict.decision, GateDecision.APPROVED)
        self.assertEqual(verdict.checked_claims_count, 0)

    def test_p0_1_editing_already_dirty_file_invalidates_receipt(self) -> None:
        (self.root / "src" / "auth.py").write_text("x = 2\n", encoding="utf-8")
        self.engine.run_command(python_command('print(1)'), category="test")
        v1 = self.engine.evaluate("All tests passed.")
        self.assertEqual(v1.decision, GateDecision.APPROVED)

        (self.root / "src" / "auth.py").write_text("x = 999\n", encoding="utf-8")
        v2 = self.engine.evaluate("All tests passed.")
        self.assertEqual(v2.decision, GateDecision.BLOCKED)
        self.assertEqual(v2.findings[0].code, "STALE_RECEIPT")

    def test_p0_2_unignored_truth_gate_does_not_self_invalidate_or_fake_changes(self) -> None:
        self.engine.run_command(python_command('print(1)'), category="test")
        v_test = self.engine.evaluate("All tests passed.")
        self.assertEqual(v_test.decision, GateDecision.APPROVED)

        v_mod = self.engine.evaluate("已修复代码逻辑。")
        self.assertEqual(v_mod.decision, GateDecision.BLOCKED)
        self.assertEqual(v_mod.findings[0].code, "NO_WORKSPACE_CHANGES")

    def test_p0_3_dotfiles_and_path_traversal_guards(self) -> None:
        (self.root / ".github" / "workflows").mkdir(parents=True)
        (self.root / ".github" / "workflows" / "ci.yml").write_text("name: CI\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(
            ["git", "commit", "-m", "add ci"],
            cwd=str(self.root),
            check=True,
            capture_output=True,
        )

        ok_ref = self.engine.evaluate("请查看 `.env:1` 和 `.github/workflows/ci.yml:1`。")
        self.assertEqual(ok_ref.decision, GateDecision.APPROVED)

        (self.root / ".env").write_text("DATABASE_URL=sqlite:///prod.db\n", encoding="utf-8")
        ok_mod = self.engine.evaluate("Updated `.env`.")
        self.assertEqual(ok_mod.decision, GateDecision.APPROVED)

        sub_ws = self.root / "sub_ws"
        sub_ws.mkdir()
        (sub_ws / "inside.py").write_text("a = 1\n", encoding="utf-8")
        (self.root / "outside.py").write_text("b = 2\n", encoding="utf-8")
        sub_engine = TruthGateEngine(sub_ws)

        bad_rel = sub_engine.evaluate("Check `../outside.py`.")
        self.assertEqual(bad_rel.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "PATH_OUTSIDE_WORKSPACE" for f in bad_rel.findings))

        bad_abs = sub_engine.evaluate(
            "",
            explicit_claims=[{"category": "code_reference", "file_path": "/etc/passwd"}],
        )
        self.assertEqual(bad_abs.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "PATH_OUTSIDE_WORKSPACE" for f in bad_abs.findings))

        (self.root / "node_modules").mkdir()
        bad_nm = self.engine.evaluate(
            "",
            explicit_claims=[{"category": "env_dependency", "subtype": "package", "target": "../src"}],
        )
        self.assertEqual(bad_nm.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_DEPENDENCY" for f in bad_nm.findings))

    def test_p1_6_deleted_file_and_deleted_symbol_verification(self) -> None:
        (self.root / "requirements.txt").unlink()
        ok_del_file = self.engine.evaluate("Deleted `requirements.txt`.")
        self.assertEqual(ok_del_file.decision, GateDecision.APPROVED)

        bad_del_file = self.engine.evaluate("Deleted `package.json`.")
        self.assertEqual(bad_del_file.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "FILE_NOT_DELETED" for f in bad_del_file.findings))

        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n",
            encoding="utf-8",
        )
        ok_del_sym = self.engine.evaluate("已删除 `src/auth.py` 中的 `logout`。")
        self.assertEqual(ok_del_sym.decision, GateDecision.APPROVED)

        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def new_helper(self) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        bad_del_sym = self.engine.evaluate("Deleted `new_helper` in `src/auth.py`.")
        self.assertEqual(bad_del_sym.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_NOT_IN_DIFF" for f in bad_del_sym.findings))

    def test_p1_7_claim_extractor_false_positives_and_positional_binding(self) -> None:
        benign_texts = [
            "I will make sure everything works cleanly.",
            "We use `Node.js` and `Next.js` here.",
            "Please set environment variable `MY_SECRET_TOKEN` before running.",
            "请先配置环境变量 `OPENAI_API_KEY`。",
            "Run `pnpm --version` and `pnpm install` to check.",
            "No tests passed yet. Did all tests pass? 测试通过了吗？",
            "This bug needs to be fixed.",
            "~~~bash\nnpm run fake-script\n~~~\n````md\n```bash\nAll tests passed.\n```\n````",
        ]
        for text in benign_texts:
            v = self.engine.evaluate(text)
            self.assertEqual(v.decision, GateDecision.APPROVED, msg=f"Unexpected block for: {text}")
            self.assertEqual(v.checked_claims_count, 0, msg=f"Unexpected claims for: {text}")

        v_adj = self.engine.evaluate("Check `src/auth.py` `package.json`.")
        self.assertEqual(v_adj.decision, GateDecision.APPROVED)

        v_need = self.engine.evaluate("This bug needs to be fixed in `src/auth.py`.")
        self.assertEqual(v_need.decision, GateDecision.APPROVED)

        (self.root / "package.json").write_text('{"name": "changed"}\n', encoding="utf-8")
        v_seq = self.engine.evaluate("I inspected `src/auth.py`. Then I updated `package.json`.")
        self.assertEqual(v_seq.decision, GateDecision.APPROVED)

        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return len(token) > 1\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        pass\n",
            encoding="utf-8",
        )
        v_multi = self.engine.evaluate(
            "Updated `verify_token` in `src/auth.py` and updated `package.json`."
        )
        self.assertEqual(v_multi.decision, GateDecision.APPROVED)

        (self.root / "added.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "requirements.txt").unlink()
        v_two_actions = self.engine.evaluate("Added `added.py` and deleted `requirements.txt`.")
        self.assertEqual(v_two_actions.decision, GateDecision.APPROVED)

    def test_p1_8_non_ascii_spaced_staged_subdir_and_base_ref(self) -> None:
        (self.root / "测试.py").write_text("val = 1\n", encoding="utf-8")
        (self.root / "my file.py").write_text("val = 2\n", encoding="utf-8")
        (self.root / "packages" / "api").mkdir(parents=True)
        (self.root / "packages" / "api" / "svc.py").write_text("def serve():\n    return 1\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add utf8 and sub"], cwd=str(self.root), check=True, capture_output=True)

        (self.root / "测试.py").write_text("val = 10\n", encoding="utf-8")
        (self.root / "my file.py").write_text("val = 20\n", encoding="utf-8")
        v_names = self.engine.evaluate("已修改 `测试.py` 和 `my file.py`。")
        self.assertEqual(v_names.decision, GateDecision.APPROVED)

        # Simultaneous staged + unstaged edits on src/auth.py
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        return None\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "src/auth.py"], cwd=str(self.root), check=True, capture_output=True)
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token and len(token) > 2)\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        return None\n",
            encoding="utf-8",
        )
        v_both = self.engine.evaluate(
            "已修改 `src/auth.py` 中的 `verify_token` 和 `src/auth.py` 中的 `logout`。"
        )
        self.assertEqual(v_both.decision, GateDecision.APPROVED)

        # Subdirectory monorepo workspace
        (self.root / "packages" / "api" / "svc.py").write_text("def serve():\n    return 2\n", encoding="utf-8")
        sub_engine = TruthGateEngine(self.root / "packages" / "api")
        v_sub = sub_engine.evaluate("Modified `svc.py` and `serve` in `svc.py`.")
        self.assertEqual(v_sub.decision, GateDecision.APPROVED)

        # Committed edits verified via base_ref
        subprocess.run(["git", "add", "."], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "land edits"], cwd=str(self.root), check=True, capture_output=True)
        v_base = self.engine.evaluate("已修改 `测试.py`。", base_ref="HEAD~1")
        self.assertEqual(v_base.decision, GateDecision.APPROVED)

    def test_p1_9_target_filtering_and_trivial_command_bypass(self) -> None:
        self.engine.run_command(python_command('print(1)'), category="test")
        v_target = self.engine.evaluate(
            "Tests passed.",
            explicit_claims=[
                {"category": "test_or_build", "subtype": "test", "target": "test_auth.py"}
            ],
        )
        self.assertEqual(v_target.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_RECEIPT" for f in v_target.findings))

        for bad_cmd in (
            "rem" if os.name == "nt" else "true",
            "echo all tests passed",
            python_command('import sys; sys.exit(1)') + ' || ' + python_command('pass'),
        ):
            self.engine.clear_ledger()
            self.engine.run_command(bad_cmd, category="test")
            v_bad = self.engine.evaluate("All tests passed.")
            self.assertEqual(v_bad.decision, GateDecision.BLOCKED, msg=f"Should block: {bad_cmd}")
            self.assertEqual(v_bad.findings[0].code, "TRIVIAL_COMMAND_RECEIPT")

    def test_p1_10_invalid_explicit_claims_fail_closed(self) -> None:
        v_bad_cat = self.engine.evaluate(
            "ok",
            explicit_claims=[{"category": "typo_category", "raw_text": "tests passed"}],
        )
        self.assertEqual(v_bad_cat.decision, GateDecision.BLOCKED)
        self.assertEqual(v_bad_cat.findings[0].code, "INVALID_EXPLICIT_CLAIM")

        v_bad_line = self.engine.evaluate(
            "ok",
            explicit_claims=[{"category": "code_reference", "file_path": "src/auth.py", "line_start": "1"}],
        )
        self.assertEqual(v_bad_line.decision, GateDecision.BLOCKED)
        self.assertEqual(v_bad_line.findings[0].code, "INVALID_EXPLICIT_CLAIM")

    def test_p2_13_ast_comments_binary_line_symbol_and_hunk_precision(self) -> None:
        (self.root / "src" / "advanced.py").write_text(
            "from dataclasses import dataclass\n"
            "from typing import TYPE_CHECKING\n"
            "\n"
            "def dec(fn):\n"
            "    return fn\n"
            "\n"
            "@dataclass\n"
            "class Record:\n"
            "    record_id: str\n"
            "\n"
            "class Outer:\n"
            "    class Inner:\n"
            "        @dec\n"
            "        def run(self) -> int:\n"
            "            # comment_only_sym\n"
            "            msg = 'string_only_sym'\n"
            "            return 1\n"
            "\n"
            "class Other:\n"
            "    pass\n"
            "\n"
            "if TYPE_CHECKING:\n"
            "    class TypedOnly:\n"
            "        pass\n",
            encoding="utf-8",
        )
        (self.root / "src" / "widget.ts").write_text(
            "// fake_ts_comment_sym\n"
            "/* block_comment_sym */\n"
            "export function realTsFn(): string {\n"
            "    return 'https://example.com';\n"
            "}\n",
            encoding="utf-8",
        )
        (self.root / "blob.bin").write_bytes(b"\x00\x01\x02binary")

        # Valid AST fields, nested class/method, decorator line, TYPE_CHECKING class
        ok_py = self.engine.evaluate(
            "请参考 `src/advanced.py:8-9` 中的 `Record.record_id`、"
            "`src/advanced.py:13-17` 中的 `Outer.Inner.run` 和 `src/advanced.py` 中的 `TypedOnly`。"
        )
        self.assertEqual(ok_py.decision, GateDecision.APPROVED)

        # Comments and strings in Python must not satisfy symbol checks
        for fake_sym in ("comment_only_sym", "string_only_sym", "Other.run"):
            bad = self.engine.evaluate(f"`src/advanced.py` 中的 `{fake_sym}`。")
            self.assertEqual(bad.decision, GateDecision.BLOCKED, msg=fake_sym)
            self.assertTrue(any(f.code == "SYMBOL_NOT_FOUND" for f in bad.findings), msg=fake_sym)

        # TS comments stripped, real declaration passes
        self.assertEqual(
            self.engine.evaluate("`src/widget.ts` 中的 `realTsFn`。").decision,
            GateDecision.APPROVED,
        )
        for bad_ts in ("fake_ts_comment_sym", "block_comment_sym"):
            bad = self.engine.evaluate(f"`src/widget.ts` 中的 `{bad_ts}`。")
            self.assertEqual(bad.decision, GateDecision.BLOCKED)
            self.assertTrue(any(f.code == "SYMBOL_NOT_FOUND" for f in bad.findings))

        # Combined line + symbol mismatch
        mismatch = self.engine.evaluate("见 `src/auth.py:5-6` 中的 `verify_token`。")
        self.assertEqual(mismatch.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_LINE_MISMATCH" for f in mismatch.findings))

        # Binary file: existence passes, line/symbol citation blocks
        ok_bin = self.engine.evaluate("包含文件 `blob.bin`。")
        self.assertEqual(ok_bin.decision, GateDecision.APPROVED)
        self.assertTrue(any(f.code == "REFERENCE_VERIFIED" for f in ok_bin.findings))
        bad_bin = self.engine.evaluate("查看 `blob.bin:1`。")
        self.assertEqual(bad_bin.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "BINARY_FILE_UNSUPPORTED" for f in bad_bin.findings))

        # Large file protection: existence passes, line citation blocks with FILE_TOO_LARGE
        with unittest.mock.patch(
            "truth_gate.verifiers.code_reference.MAX_INSPECT_FILE_BYTES", 8
        ):
            self.assertEqual(
                self.engine.evaluate("包含 `src/auth.py`。").decision,
                GateDecision.APPROVED,
            )
            bad_large = self.engine.evaluate("查看 `src/auth.py:1`。")
            self.assertEqual(bad_large.decision, GateDecision.BLOCKED)
            self.assertTrue(any(f.code == "FILE_TOO_LARGE" for f in bad_large.findings))

        # Python diff_consistency ignores unchanged @@ hunk header text
        (self.root / "src" / "hunk_demo.py").write_text(
            "def alpha():\n"
            "    a = 1\n"
            "    b = 2\n"
            "    c = 3\n"
            "    d = 4\n"
            "    return a + b + c + d\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add hunk_demo"], cwd=str(self.root), check=True, capture_output=True)
        (self.root / "src" / "hunk_demo.py").write_text(
            "def alpha():\n"
            "    a = 1\n"
            "    b = 2\n"
            "    c = 3\n"
            "    d = 99\n"
            "    return a + b + c + d\n",
            encoding="utf-8",
        )
        # Edit is on line 5 inside alpha; AST span overlap still passes with hunk headers disabled for .py
        v_hunk_ok = self.engine.evaluate(
            "已修改 `src/hunk_demo.py` 中的 `alpha`。", base_ref="HEAD"
        )
        self.assertEqual(v_hunk_ok.decision, GateDecision.APPROVED)

        # Even if alpha/first_fn appears in @@ hunk header while editing outside that function:
        (self.root / "src" / "hunk_two.py").write_text(
            "def first_fn():\n"
            "    x = 1\n"
            "    y = 2\n"
            "    z = 3\n"
            "    return x + y + z\n"
            "TOP_CONST = 1\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "src/hunk_two.py"], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "add hunk_two"], cwd=str(self.root), check=True, capture_output=True)
        (self.root / "src" / "hunk_two.py").write_text(
            "def first_fn():\n"
            "    x = 1\n"
            "    y = 2\n"
            "    z = 3\n"
            "    return x + y + z\n"
            "TOP_CONST = 999\n",
            encoding="utf-8",
        )
        # Git diff hunk header says `@@ -3,4 +3,4 @@ def first_fn():` even though only TOP_CONST changed!
        v_hunk = self.engine.evaluate(
            "已修改 `src/hunk_two.py` 中的 `first_fn`。", base_ref="HEAD"
        )
        self.assertEqual(v_hunk.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_NOT_IN_DIFF" for f in v_hunk.findings))

    def test_p2_14_multilang_manifests_venv_and_makefile(self) -> None:
        (self.root / "pyproject.toml").write_text(
            "[project]\n"
            'name = "demo"\n'
            'dependencies = ["fastapi>=0.110"]\n'
            "[dependency-groups]\n"
            'dev = ["ruff>=0.4", {include-group = "test"}]\n'
            "[tool.poetry.group.lint.dependencies]\n"
            'black = "^24.0"\n',
            encoding="utf-8",
        )
        (self.root / "requirements").mkdir()
        (self.root / "requirements" / "dev.txt").write_text("httpx>=0.27\n", encoding="utf-8")
        (self.root / "Cargo.toml").write_text('[dependencies]\nserde = "1.0"\n', encoding="utf-8")
        (self.root / "go.mod").write_text(
            "module example.com/app\n\nrequire (\n\tgithub.com/gin-gonic/gin v1.9.1\n)\n",
            encoding="utf-8",
        )
        (self.root / "Gemfile").write_text("gem 'rack'\n", encoding="utf-8")
        (self.root / "composer.json").write_text(
            json.dumps({"require": {"monolog/monolog": "^3.0"}}),
            encoding="utf-8",
        )
        (self.root / "pom.xml").write_text(
            "<project><dependencies><dependency>"
            "<groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId>"
            "</dependency></dependencies></project>",
            encoding="utf-8",
        )
        (self.root / "sub.mk").write_text("sub_target:\n\t@echo sub\n", encoding="utf-8")
        (self.root / "Makefile").write_text(
            ".PHONY: phony_target\n"
            "include sub.mk\n"
            "build test:\n"
            "\t@echo ok\n",
            encoding="utf-8",
        )
        # Local .venv with demo-pkg
        sp = self.root / ".venv" / "lib" / "python3.12" / "site-packages"
        dist_info = sp / "demo_pkg-1.0.dist-info"
        dist_info.mkdir(parents=True)
        (self.root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        (dist_info / "METADATA").write_text("Name: demo-pkg\nVersion: 1.0\n", encoding="utf-8")

        for pkg in ("fastapi", "ruff", "black", "httpx", "serde", "gin", "rack", "monolog", "junit-jupiter", "demo-pkg"):
            v = self.engine.evaluate(
                "",
                explicit_claims=[{"category": "env_dependency", "subtype": "package", "target": pkg}],
            )
            self.assertEqual(v.decision, GateDecision.APPROVED, msg=f"Expected pass for {pkg}")

        # Missing dependency suggests existing pyproject.toml rather than hardcoded package.json
        bad_pkg = self.engine.evaluate(
            "",
            explicit_claims=[{"category": "env_dependency", "subtype": "package", "target": "phantom-crate-99"}],
        )
        self.assertEqual(bad_pkg.decision, GateDecision.BLOCKED)
        self.assertEqual(bad_pkg.findings[0].code, "MISSING_DEPENDENCY")
        self.assertEqual(
            bad_pkg.missing_evidence[0].suggested_args["references"][0]["file_path"],
            "pyproject.toml",
        )

        # Makefile multi-target, .PHONY, and include
        v_mk = self.engine.evaluate("运行 `make build`、`make phony_target` 和 `make sub_target`。")
        self.assertEqual(v_mk.decision, GateDecision.APPROVED)
        v_mk_bad = self.engine.evaluate("运行 `make missing_target`。")
        self.assertEqual(v_mk_bad.decision, GateDecision.BLOCKED)

    def test_p2_15_compound_receipts_hmac_token_session_head_and_config(self) -> None:
        from truth_gate.ledger import infer_command_categories
        from truth_gate.models import CommandReceipt

        # 1. Word-boundary and multi-category inference
        self.assertEqual(infer_command_categories("ruff check . && mypy . && pytest"), ["lint", "typecheck", "test"])
        self.assertEqual(infer_command_categories("cat tests/pytest_notes.txt"), ["custom"])

        # Multi-category receipt satisfies lint, typecheck, and test claims
        fp = self.engine.ledger.current_fingerprint()
        self.engine.ledger.record_receipt(
            CommandReceipt(
                receipt_id="rcpt_compound_1",
                command="ruff check . && mypy . && pytest",
                category="lint",
                categories=["lint", "typecheck", "test"],
                exit_code=0,
                timestamp=__import__("time").time(),
                duration_ms=10,
                workspace_fingerprint=fp,
                cwd=".",
            )
        )
        v_comp = self.engine.evaluate("Lint passed, typecheck passed, and all tests passed.")
        self.assertEqual(v_comp.decision, GateDecision.APPROVED)
        self.assertIsNotNone(v_comp.gate_token)

        # 2. HMAC gate_token verification
        tok = v_comp.gate_token or ""
        self.assertTrue(self.engine.verify_gate_token(tok, "Lint passed, typecheck passed, and all tests passed.")["valid"])
        self.assertFalse(self.engine.verify_gate_token(tok, "Different text")["valid"])
        self.assertFalse(self.engine.verify_gate_token("tg_ok_123_" + "0" * 24, "Lint passed, typecheck passed, and all tests passed.")["valid"])

        # 3. session_base_head auto-tracks commits made during session
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return len(token) > 5\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "src/auth.py"], cwd=str(self.root), check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "commit during session"], cwd=str(self.root), check=True, capture_output=True)
        v_committed = self.engine.evaluate("已修改 `src/auth.py` 中的 `verify_token`。")
        self.assertEqual(v_committed.decision, GateDecision.APPROVED)

        self.engine.clear_ledger()
        v_after_clear = self.engine.evaluate("已修改 `src/auth.py`。")
        self.assertEqual(v_after_clear.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "UNMODIFIED_FILE" for f in v_after_clear.findings))

        # 4. .truth_gate.toml config: default_commands, max_receipts, ignored_paths, ignore_file_names
        (self.root / ".truth_gate.toml").write_text(
            "max_receipts = 2\n"
            'ignored_paths = ["logs/"]\n'
            'ignore_file_names = ["example.js"]\n'
            "[commands]\n"
            'test = "pytest -q"\n',
            encoding="utf-8",
        )
        cfg_engine = TruthGateEngine(self.root)
        v_missing = cfg_engine.evaluate("All tests passed.")
        self.assertEqual(v_missing.missing_evidence[0].suggested_args["command"], "pytest -q")

        self.assertEqual(cfg_engine.evaluate("See `example.js`.").checked_claims_count, 0)

        (self.root / "logs").mkdir()
        (self.root / "logs" / "run.log").write_text("log1\n", encoding="utf-8")
        cfg_engine.run_command(python_command('print(1)'), category="test")
        (self.root / "logs" / "run.log").write_text("log2\n", encoding="utf-8")
        self.assertEqual(cfg_engine.evaluate("All tests passed.").decision, GateDecision.APPROVED)

        for i in range(4):
            cfg_engine.run_command(python_command(f"print({i})"), category="test")
        self.assertEqual(cfg_engine.ledger_status()["receipt_count"], 2)

        # Fallback to pyproject.toml [tool.truth_gate]
        (self.root / ".truth_gate.toml").unlink()
        (self.root / "pyproject.toml").write_text(
            "[tool.truth_gate]\nmax_receipts = 3\n",
            encoding="utf-8",
        )
        pp_engine = TruthGateEngine(self.root)
        self.assertEqual(pp_engine.config.max_receipts, 3)
        self.assertEqual(pp_engine.config.source_path, "pyproject.toml")


if __name__ == "__main__":
    unittest.main()
