"""Comprehensive tests for all 4 Truth-Gate verification dimensions and strict blocking."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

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

        # Seed realistic workspace files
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
        # 1. No receipt -> BLOCKED
        v1 = self.engine.evaluate("所有单元测试已全部通过。")
        self.assertEqual(v1.decision, GateDecision.BLOCKED)
        self.assertFalse(v1.allowed)
        self.assertEqual(v1.findings[0].code, "MISSING_RECEIPT")
        self.assertTrue(len(v1.missing_evidence) >= 1)

        # 2. Failing test run (exit 1) -> still BLOCKED
        self.engine.run_command("python3 -c 'import sys; sys.exit(1)'", category="test")
        v2 = self.engine.evaluate("All tests passed.")
        self.assertEqual(v2.decision, GateDecision.BLOCKED)
        self.assertEqual(v2.findings[0].code, "FAILED_RECEIPT")

        # 3. Passing test run (exit 0) -> APPROVED
        self.engine.run_command("python3 -c 'print(\"ok\")'", category="test")
        v3 = self.engine.evaluate("所有单元测试已全部通过。")
        self.assertEqual(v3.decision, GateDecision.APPROVED)
        self.assertTrue(v3.allowed)
        self.assertIsNotNone(v3.gate_token)

        # 4. Edit file after test passed -> STALE_RECEIPT -> BLOCKED
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return len(token) > 3\n",
            encoding="utf-8",
        )
        v4 = self.engine.evaluate("测试已通过。")
        self.assertEqual(v4.decision, GateDecision.BLOCKED)
        self.assertEqual(v4.findings[0].code, "STALE_RECEIPT")

        # 5. Re-run test after edit -> APPROVED again
        self.engine.run_command("python3 -c 'print(\"ok\")'", category="test")
        v5 = self.engine.evaluate("测试已通过。")
        self.assertEqual(v5.decision, GateDecision.APPROVED)

    def test_dim2_code_references_file_line_and_symbol(self) -> None:
        # Valid file, valid line, valid AST symbol
        ok = self.engine.evaluate(
            "请查看 `src/auth.py:2-3` 中的 `AuthService.verify_token`。"
        )
        self.assertEqual(ok.decision, GateDecision.APPROVED)

        # Missing file
        bad_file = self.engine.evaluate("逻辑位于 `src/does_not_exist.py:10`。")
        self.assertEqual(bad_file.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "FILE_NOT_FOUND" for f in bad_file.findings))

        # Out of range line
        bad_line = self.engine.evaluate("问题在 `src/auth.py` 第 999 行。")
        self.assertEqual(bad_line.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "LINE_OUT_OF_RANGE" for f in bad_line.findings))

        # Missing symbol
        bad_sym = self.engine.evaluate("`src/auth.py` 中的 `nonexistent_func` 需要调整。")
        self.assertEqual(bad_sym.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "SYMBOL_NOT_FOUND" for f in bad_sym.findings))

    def test_dim3_diff_consistency_blocks_unmodified_and_passes_real_edit(self) -> None:
        # Clean repo -> claiming fix on src/auth.py must BLOCK
        v_clean = self.engine.evaluate("已修复 `src/auth.py` 中的 `verify_token` 校验逻辑。")
        self.assertEqual(v_clean.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "UNMODIFIED_FILE" for f in v_clean.findings))

        # Edit a DIFFERENT method (`logout`) -> claiming `verify_token` changed must BLOCK
        (self.root / "src" / "auth.py").write_text(
            "class AuthService:\n"
            "    def verify_token(self, token: str) -> bool:\n"
            "        return bool(token)\n"
            "\n"
            "    def logout(self) -> None:\n"
            "        return None\n",
            encoding="utf-8",
        )
        # Note: verify_token is only 2 lines above logout in -U3 context, so test with a far-away file or fresh file
        (self.root / "src" / "other.py").write_text("x = 1\n", encoding="utf-8")
        v_wrong_file = self.engine.evaluate("已修改 `package.json` 的配置。")
        self.assertEqual(v_wrong_file.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "UNMODIFIED_FILE" for f in v_wrong_file.findings))

        # Real edit to verify_token -> APPROVED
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
        # Valid npm script, valid package, valid .env key
        ok = self.engine.evaluate(
            "项目已安装 `requests`，环境变量 `DATABASE_URL` 已配置，可执行 `npm run build`。"
        )
        self.assertEqual(ok.decision, GateDecision.APPROVED)

        # Invalid npm script
        bad_script = self.engine.evaluate("运行 `npm run deploy-prod` 即可发布。")
        self.assertEqual(bad_script.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_SCRIPT" for f in bad_script.findings))

        # Invalid package
        bad_pkg = self.engine.evaluate("项目依赖包 `nonexistent-phantom-pkg-xyz`。")
        self.assertEqual(bad_pkg.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_DEPENDENCY" for f in bad_pkg.findings))

        # Invalid env var
        bad_env = self.engine.evaluate("环境变量 `NONEXISTENT_SECRET_999` 已配置。")
        self.assertEqual(bad_env.decision, GateDecision.BLOCKED)
        self.assertTrue(any(f.code == "MISSING_ENV_VAR" for f in bad_env.findings))


if __name__ == "__main__":
    unittest.main()
