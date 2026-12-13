"""End-to-end stdio JSON-RPC 2.0 tests for Truth-Gate MCP Server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.command_helpers import python_command


class TestTruthGateMCPServer(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self._tmp.name)
        (self.workspace / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
        self.repo_root = Path(__file__).resolve().parent.parent

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_stdio_mcp_handshake_and_strict_gate_flow(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.repo_root)

        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "truth_gate.mcp_server",
                "--workspace",
                str(self.workspace),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

        def rpc(msg: dict) -> dict | None:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            if "id" not in msg:
                return None
            line = proc.stdout.readline()
            return json.loads(line)

        try:
            # 1. initialize
            init_resp = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.0"},
                    },
                }
            )
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "truth-gate")

            # 2. notifications/initialized (no response expected)
            rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})

            # 3. tools/list
            list_resp = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            tool_names = [t["name"] for t in list_resp["result"]["tools"]]
            self.assertIn("truth_gate_verify_response", tool_names)
            self.assertIn("truth_gate_run_command", tool_names)
            self.assertEqual(len(tool_names), 5)

            # 4. Call verify_response BEFORE running tests -> BLOCKED (isError=True)
            blocked = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_gate_verify_response",
                        "arguments": {
                            "candidate_response": "测试已通过，入口在 `app.py:1` 的 `greet`。"
                        },
                    },
                }
            )
            self.assertTrue(blocked["result"]["isError"])
            sc = blocked["result"]["structuredContent"]
            self.assertEqual(sc["decision"], "BLOCKED")

            # 5. Run test via truth_gate_run_command -> exit 0
            run_resp = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_gate_run_command",
                        "arguments": {
                            "command": python_command('print(123)'),
                            "category": "test",
                        },
                    },
                }
            )
            self.assertFalse(run_resp["result"]["isError"])
            self.assertEqual(run_resp["result"]["structuredContent"]["exit_code"], 0)

            # 6. Retry verify_response -> APPROVED with gate_token
            approved = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_gate_verify_response",
                        "arguments": {
                            "candidate_response": "测试已通过，入口在 `app.py:1` 的 `greet`。"
                        },
                    },
                }
            )
            self.assertFalse(approved["result"]["isError"])
            sc2 = approved["result"]["structuredContent"]
            self.assertEqual(sc2["decision"], "APPROVED")
            self.assertTrue(sc2["gate_token"].startswith("tg_ok_"))

            # 7. Malformed params / arguments / null integer args return -32602 without crashing stdio
            bad_params = rpc({"jsonrpc": "2.0", "id": 6, "method": "initialize", "params": [1]})
            self.assertEqual(bad_params["error"]["code"], -32602)

            bad_args = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {"name": "truth_gate_run_command", "arguments": [1]},
                }
            )
            self.assertEqual(bad_args["error"]["code"], -32602)

            null_timeout = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "truth_gate_run_command",
                        "arguments": {"command": python_command('print(1)'), "timeout_seconds": None},
                    },
                }
            )
            self.assertFalse(null_timeout["result"]["isError"])

            ping_after = rpc({"jsonrpc": "2.0", "id": 9, "method": "ping"})
            self.assertEqual(ping_after["result"], {})
        finally:
            proc.stdin.close()
            proc.stdout.close()
            proc.stderr.close()
            proc.wait(timeout=5)

    def test_p2_12_protocol_negotiation_output_schema_and_block_as_error_flag(self) -> None:
        from truth_gate.mcp_server import DEFAULT_PROTOCOL_VERSION, TruthGateMCPServer

        srv = TruthGateMCPServer(self.workspace, block_as_error=False)

        init_supported = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        self.assertEqual(init_supported["result"]["protocolVersion"], "2025-06-18")

        init_unknown = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {"protocolVersion": "1999-01-01"},
            }
        )
        self.assertEqual(init_unknown["result"]["protocolVersion"], DEFAULT_PROTOCOL_VERSION)

        tools_resp = srv.handle_request({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        tools = tools_resp["result"]["tools"]
        self.assertEqual(len(tools), 5)
        for tool in tools:
            self.assertIn("outputSchema", tool)
            self.assertEqual(tool["outputSchema"]["type"], "object")

        blocked = srv.handle_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "truth_gate_verify_response",
                    "arguments": {"candidate_response": "All tests passed."},
                },
            }
        )
        self.assertFalse(blocked["result"]["isError"])
        self.assertEqual(blocked["result"]["structuredContent"]["decision"], "BLOCKED")


if __name__ == "__main__":
    unittest.main()
