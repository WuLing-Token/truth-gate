"""Regression coverage for evidence-gate review findings, using real subprocesses."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tests.command_helpers import python_command, shell_command
from truth_gate import GateDecision, TruthGateEngine
from truth_gate.claude_hook import main as hook_main


class TestReviewRegressions(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write(".gitignore", ".truth_gate/\n__pycache__/\n")
        self.write("app.py", "VALUE = 1\n")
        self.git("init", "-q")
        self.commit()
        self.engine = TruthGateEngine(self.root)

    def write(self, path: str, source: str) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")

    def git(self, *args: str) -> None:
        subprocess.run(["git", *args], cwd=self.root, capture_output=True, check=True)

    def commit(self) -> None:
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        self.engine = TruthGateEngine(self.root)

    def test_real_failed_test_pipeline_is_not_success_evidence(self) -> None:
        self.write("test_bad.py", "import unittest\nclass Broken(unittest.TestCase):\n def test_bad(self): self.fail('real failure')\n")
        command = shell_command(sys.executable, "-m", "unittest", "test_bad") + " | " + python_command("import sys; sys.stdin.read()")
        receipt = self.engine.run_command(command)
        self.assertEqual(receipt["exit_code"], 0)
        self.assertIn("FAILED (failures=1)", receipt["stderr_tail"])
        verdict = self.engine.evaluate("All tests passed.")
        self.assertEqual(verdict.decision, GateDecision.BLOCKED)
        self.assertEqual(verdict.findings[0].code, "TRIVIAL_COMMAND_RECEIPT")

    def test_failure_overriding_lists_and_or_are_blocked(self) -> None:
        separator = " & " if os.name == "nt" else "; "
        failed = python_command("raise SystemExit(1)")
        succeeded = python_command("pass")
        for command in (failed + separator + succeeded, failed + " || " + succeeded):
            with self.subTest(command=command):
                receipt = self.engine.run_command(command, category="test")
                self.assertEqual(receipt["exit_code"], 0)
                self.assertFalse(self.engine.evaluate("All tests passed.").allowed)

    def test_successful_and_chain_and_descriptor_redirection_still_work(self) -> None:
        command = python_command("print('first; with | punctuation')") + " 2>&1 && " + python_command("print('second')")
        receipt = self.engine.run_command(command, category="test")
        self.assertEqual(receipt["exit_code"], 0)
        self.assertFalse(receipt["workspace_changed_during_run"])
        self.assertTrue(self.engine.evaluate("All tests passed.").allowed)

    def test_edits_during_run_remain_invalid_after_reload_and_revert(self) -> None:
        self.write("runner.py", "from pathlib import Path\nimport time\nassert Path('app.py').read_text().strip() == 'VALUE = 1'\nPath('.truth_gate/ready').write_text('ready')\nwhile not Path('.truth_gate/go').exists():\n time.sleep(0.01)\n")
        self.commit()
        (self.root / ".truth_gate").mkdir(exist_ok=True)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.engine.run_command, shell_command(sys.executable, "runner.py"), category="test", timeout_seconds=10)
            try:
                deadline = time.monotonic() + 5
                while not (self.root / ".truth_gate/ready").exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue((self.root / ".truth_gate/ready").exists())
                self.write("app.py", "VALUE = 999\n")
            finally:
                self.write(".truth_gate/go", "go")
            receipt = future.result(timeout=15)
        self.assertEqual(receipt["exit_code"], 0)
        self.assertTrue(receipt["workspace_changed_during_run"])
        reloaded = TruthGateEngine(self.root)
        verdict = reloaded.evaluate("All tests passed.")
        self.assertEqual(verdict.findings[0].code, "WORKSPACE_CHANGED_DURING_RUN")
        self.assertFalse(reloaded.ledger_status()["receipts"][-1]["fresh"])
        self.write("app.py", "VALUE = 1\n")
        self.assertFalse(reloaded.evaluate("All tests passed.").allowed)
        reloaded.run_command(python_command("assert 1 == 1"), category="test")
        self.assertTrue(reloaded.evaluate("All tests passed.").allowed)

    def test_removed_call_is_not_a_deleted_definition(self) -> None:
        self.write("app.py", "def obsolete():\n return 1\ndef caller():\n return obsolete()\n")
        self.commit()
        self.write("app.py", "def obsolete():\n return 1\ndef caller():\n return 0\n")
        verdict = self.engine.evaluate("Deleted `obsolete` in `app.py`.")
        self.assertFalse(verdict.allowed)
        self.assertIn("SYMBOL_NOT_IN_DIFF", [f.code for f in verdict.findings])
        self.write("app.py", "def caller():\n return obsolete()\n")
        self.assertTrue(self.engine.evaluate("Deleted `obsolete` in `app.py`.").allowed)

    def test_qualified_definition_deletion_with_same_name_elsewhere(self) -> None:
        self.write("app.py", "class A:\n def run(self): pass\nclass B:\n def run(self): pass\n")
        self.commit()
        self.write("app.py", "class A:\n pass\nclass B:\n def run(self): pass\n")
        self.assertTrue(self.engine.evaluate("Deleted `A.run` in `app.py`.").allowed)
        self.assertFalse(self.engine.evaluate("Deleted `B.run` in `app.py`.").allowed)

    def test_committed_deletion_uses_session_base_in_subdirectory(self) -> None:
        self.write("pkg/service.py", "def obsolete():\n return 1\ndef keep():\n return 2\n")
        self.commit()
        engine = TruthGateEngine(self.root / "pkg")
        self.write("pkg/service.py", "def keep():\n return 2\n")
        self.commit()
        self.assertTrue(engine.evaluate("Deleted `obsolete` in `service.py`.").allowed)

    def test_js_deletion_requires_definition_not_a_removed_call(self) -> None:
        self.write("app.js", "function obsolete() {}\nobsolete();\n")
        self.commit()
        self.write("app.js", "function obsolete() {}\n")
        self.assertFalse(self.engine.evaluate("Deleted `obsolete` in `app.js`.").allowed)
        self.write("app.js", "obsolete();\n")
        self.assertTrue(self.engine.evaluate("Deleted `obsolete` in `app.js`.").allowed)

    def test_js_strings_and_template_text_are_not_symbols(self) -> None:
        self.write("app.js", 'const msg = "function fake_double() {}";\nconst single = \'fake_single\';\nconst tmpl = `function fake_template() {}\nignored_name`;\nfunction real_handler() { return "https://example.invalid"; }\n')
        for symbol in ("fake_double", "fake_single", "fake_template", "ignored_name"):
            with self.subTest(symbol=symbol):
                result = self.engine.check_references([{"file_path": "app.js", "symbol": symbol}])
                self.assertFalse(result["all_verified"])
        result = self.engine.check_references([{"file_path": "app.js", "symbol": "real_handler", "line_start": 5}])
        self.assertTrue(result["all_verified"])

    def test_template_expressions_preserve_code_and_mask_nested_text(self) -> None:
        self.write("app.ts", 'const tmpl = `fake_text ${(() => { const nested = `fake_nested ${real_call()}`; return {x: nested}; })()}`;\n')
        for symbol, expected in (("real_call", True), ("nested", True), ("fake_text", False), ("fake_nested", False)):
            with self.subTest(symbol=symbol):
                result = self.engine.check_references([{"file_path": "app.ts", "symbol": symbol}])
                self.assertEqual(result["all_verified"], expected)

    def test_stop_continuation_rechecks_and_allows_only_fresh_evidence(self) -> None:
        def stop(active: bool) -> str:
            output = io.StringIO()
            payload = {"last_assistant_message": "All tests passed.", "stop_hook_active": active}
            with patch("sys.stdin", io.StringIO(json.dumps(payload))), contextlib.redirect_stdout(output):
                self.assertEqual(hook_main(["--workspace", str(self.root)]), 0)
            return output.getvalue()
        for active in (False, True, True):
            self.assertEqual(json.loads(stop(active))["decision"], "block")
        self.engine.run_command(python_command("print('ok')"), category="test")
        self.assertEqual(stop(True), "")

    def test_timeout_stops_child_before_it_can_write(self) -> None:
        self.write("child.py", "from pathlib import Path\nimport time\ntime.sleep(2)\nPath('.truth_gate/survived').write_text('bad')\n")
        (self.root / ".truth_gate").mkdir(exist_ok=True)
        command = python_command("import subprocess, sys, time; subprocess.Popen([sys.executable, 'child.py']); time.sleep(10)")
        receipt = self.engine.run_command(command, timeout_seconds=1)
        self.assertEqual(receipt["exit_code"], 124)
        time.sleep(2.1)
        self.assertFalse((self.root / ".truth_gate/survived").exists())

    def test_non_utf8_output_does_not_lose_execution_receipt(self) -> None:
        receipt = self.engine.run_command(python_command("import sys; sys.stdout.buffer.write(bytes([255])); sys.exit(1)"), category="test")
        self.assertEqual(receipt["exit_code"], 1)
        self.assertTrue(receipt["stdout_tail"])
        self.assertFalse(self.engine.evaluate("All tests passed.").allowed)


if __name__ == "__main__":
    unittest.main()
