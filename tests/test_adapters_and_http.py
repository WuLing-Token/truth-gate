"""Tests for Streamable HTTP MCP transport, host adapters, timeout receipts, and Claude Stop hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from truth_gate import GateDecision, TruthGateEngine
from truth_gate.adapters import SUPPORTED_HOSTS, build_adapter_files, write_adapter_files
from truth_gate.mcp_server import TruthGateMCPServer


class TestAdaptersAndHTTPTransport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        (self.workspace / "main.py").write_text("def run():\n    return True\n", encoding="utf-8")
        self.repo_root = Path(__file__).resolve().parent.parent

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_http_transport_health_auth_cors_batch_and_jsonrpc(self) -> None:
        server = TruthGateMCPServer(self.workspace)
        httpd = server.create_http_server(host="127.0.0.1", port=0, auth_token="secret123")
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        try:
            # 1. GET /health
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["transport"], "streamable-http")

            # 2. OPTIONS /mcp CORS preflight -> 204
            opt_req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", method="OPTIONS")
            with urllib.request.urlopen(opt_req, timeout=5) as resp:
                self.assertEqual(resp.status, 204)
                self.assertIn("POST", resp.headers.get("Access-Control-Allow-Methods", ""))

            # 3. POST /mcp without Bearer token -> 401
            unauth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(unauth_req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # 4. POST /mcp JSON-RPC batch array -> returns list of 2 responses
            batch_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps(
                    [
                        {"jsonrpc": "2.0", "id": 10, "method": "ping"},
                        {"jsonrpc": "2.0", "method": "notifications/initialized"},
                        {"jsonrpc": "2.0", "id": 11, "method": "tools/list"},
                    ]
                ).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret123",
                },
                method="POST",
            )
            with urllib.request.urlopen(batch_req, timeout=5) as resp:
                batch_body = json.loads(resp.read().decode("utf-8"))
            self.assertIsInstance(batch_body, list)
            self.assertEqual(len(batch_body), 2)
            self.assertEqual(batch_body[0]["id"], 10)
            self.assertEqual(batch_body[1]["id"], 11)

            # 5. POST /mcp with Bearer token -> tools/call BLOCKED
            auth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "truth_gate_verify_response",
                            "arguments": {"candidate_response": "All tests passed."},
                        },
                    }
                ).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer secret123",
                },
                method="POST",
            )
            with urllib.request.urlopen(auth_req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(body["result"]["isError"])
            self.assertEqual(body["result"]["structuredContent"]["decision"], "BLOCKED")
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

    def test_init_adapters_for_all_four_hosts_and_spaced_paths(self) -> None:
        spaced_ws = self.workspace / "My Project Dir"
        spaced_ws.mkdir()
        result = write_adapter_files("all", spaced_ws, truth_gate_root=self.repo_root)
        self.assertEqual(result["skipped"], [])
        expected = {
            ".mcp.json",
            ".claude/truth-gate-hooks.json",
            ".claude/truth-gate-rule.md",
            ".agents/mcp_config.json",
            ".agents/truth-gate-rule.md",
            ".grok/truth-gate.config.toml",
            ".cursor/mcp.json",
            ".codex/truth-gate.config.toml",
            ".codex/truth-gate-AGENTS.md",
        }
        self.assertTrue(expected.issubset(set(result["written"])))
        self.assertEqual(set(SUPPORTED_HOSTS), {"chatgpt", "claude", "antigravity", "grokbuild"})

        # Verify Claude hook command properly quotes spaced workspace path and has no POSIX-only PYTHONPATH= prefix
        hooks_cfg = json.loads((spaced_ws / ".claude/truth-gate-hooks.json").read_text(encoding="utf-8"))
        cmd = hooks_cfg["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertNotIn("PYTHONPATH=", cmd)
        self.assertIn(f'"{spaced_ws.resolve()}"', cmd)

        # Verify wheel/pip fallback when adapters/claude/stop_hook.py is absent
        fake_root = self.workspace / "site_packages_root"
        fake_root.mkdir()
        files = build_adapter_files("claude", spaced_ws, truth_gate_root=fake_root)
        pip_cmd = json.loads(files[".claude/truth-gate-hooks.json"])["hooks"]["Stop"][0]["hooks"][0]["command"]
        self.assertIn("python3 -m truth_gate.claude_hook", pip_cmd)

    def test_claude_stop_hook_runs_without_pythonpath_and_blocks(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        hook_script = self.repo_root / "adapters" / "claude" / "stop_hook.py"

        payload = json.dumps(
            {
                "cwd": str(self.workspace),
                "stop_hook_active": False,
                "last_assistant_message": "All unit tests passed for `main.py`.",
            }
        )
        proc = subprocess.run(
            [sys.executable, str(hook_script), "--workspace", str(self.workspace)],
            input=payload,
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        out = json.loads(proc.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("MISSING_RECEIPT", out["reason"])

    def test_command_timeout_records_failed_receipt_124(self) -> None:
        engine = TruthGateEngine(self.workspace)
        receipt = engine.run_command(
            "python3 -c 'import time; time.sleep(3)'",
            category="test",
            timeout_seconds=1,
        )
        self.assertEqual(receipt["exit_code"], 124)
        self.assertIn("timed out", receipt["stderr_tail"].lower())

        verdict = engine.evaluate("All tests passed.")
        self.assertEqual(verdict.decision, GateDecision.BLOCKED)
        self.assertEqual(verdict.findings[0].code, "FAILED_RECEIPT")


if __name__ == "__main__":
    unittest.main()
