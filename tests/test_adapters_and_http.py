"""Tests for Streamable HTTP MCP transport, host adapters, and Claude Stop hook."""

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

from truth_gate.adapters import SUPPORTED_HOSTS, write_adapter_files
from truth_gate.mcp_server import TruthGateMCPServer


class TestAdaptersAndHTTPTransport(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        (self.workspace / "main.py").write_text("def run():\n    return True\n", encoding="utf-8")
        self.repo_root = Path(__file__).resolve().parent.parent

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_http_transport_health_auth_and_jsonrpc(self) -> None:
        server = TruthGateMCPServer(self.workspace)
        httpd = server.create_http_server(host="127.0.0.1", port=0, auth_token="secret123")
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        try:
            # 1. GET /health
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["transport"], "streamable-http")

            # 2. POST /mcp without Bearer token -> 401
            unauth_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(unauth_req, timeout=5)
            self.assertEqual(ctx.exception.code, 401)

            # 3. POST /mcp with Bearer token -> tools/call BLOCKED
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

    def test_init_adapters_for_all_four_hosts(self) -> None:
        result = write_adapter_files("all", self.workspace, truth_gate_root=self.repo_root)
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
        for rel in expected:
            self.assertTrue((self.workspace / rel).is_file(), f"Missing {rel}")
        self.assertEqual(set(SUPPORTED_HOSTS), {"chatgpt", "claude", "antigravity", "grokbuild"})

    def test_claude_stop_hook_blocks_unverified_claim(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.repo_root)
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


if __name__ == "__main__":
    unittest.main()
