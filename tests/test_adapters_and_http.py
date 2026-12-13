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

from tests.command_helpers import python_command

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
            # 1. GET /health (no Origin -> no wildcard ACAO by default)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertIsNone(resp.headers.get("Access-Control-Allow-Origin"))
            self.assertEqual(health["status"], "ok")
            self.assertEqual(health["transport"], "streamable-http")

            # 2. OPTIONS /mcp CORS preflight from loopback Origin -> 204 + reflected Origin
            opt_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                headers={"Origin": "http://localhost:3000"},
                method="OPTIONS",
            )
            with urllib.request.urlopen(opt_req, timeout=5) as resp:
                self.assertEqual(resp.status, 204)
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "http://localhost:3000")
                self.assertEqual(resp.headers.get("Vary"), "Origin")
                self.assertIn("POST", resp.headers.get("Access-Control-Allow-Methods", ""))

            # 2b. Untrusted Origin -> 403 Forbidden
            bad_origin_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                headers={"Origin": "https://evil.example"},
                method="OPTIONS",
            )
            with self.assertRaises(urllib.error.HTTPError) as bad_ctx:
                urllib.request.urlopen(bad_origin_req, timeout=5)
            self.assertEqual(bad_ctx.exception.code, 403)
            bad_ctx.exception.close()

            # 2c. GET /mcp -> 405 Method Not Allowed
            get_mcp_req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", method="GET")
            with self.assertRaises(urllib.error.HTTPError) as get_ctx:
                urllib.request.urlopen(get_mcp_req, timeout=5)
            self.assertEqual(get_ctx.exception.code, 405)
            self.assertIn("POST", get_ctx.exception.headers.get("Allow", ""))
            get_ctx.exception.close()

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
            ctx.exception.close()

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

    def test_http_security_non_loopback_wildcard_rebinding_and_body_limits(self) -> None:
        import http.client

        server = TruthGateMCPServer(self.workspace)
        with self.assertRaises(ValueError):
            server.create_http_server(host="0.0.0.0", port=0)

        # Explicit allowed_origins=["*"] + small max_body_bytes, no auth (loopback only)
        httpd = server.create_http_server(
            host="127.0.0.1",
            port=0,
            allowed_origins=["*"],
            max_body_bytes=64,
        )
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")

            # DNS rebinding guard when unauthenticated
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/health", headers={"Host": "evil.example:8765"})
            r_host = conn.getresponse()
            r_host.read()
            self.assertEqual(r_host.status, 403)
            conn.close()

            # Negative Content-Length -> 400
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.putrequest("POST", "/mcp")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", "-1")
            conn.endheaders()
            r_neg = conn.getresponse()
            r_neg.read()
            self.assertEqual(r_neg.status, 400)
            conn.close()

            # Oversized body -> 413
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            big_payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {"pad": "x" * 100}})
            conn.request(
                "POST",
                "/mcp",
                body=big_payload.encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            r_big = conn.getresponse()
            r_big.read()
            self.assertEqual(r_big.status, 413)
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

    def test_http_concurrent_run_command_preserves_all_receipts(self) -> None:
        server = TruthGateMCPServer(self.workspace)
        httpd = server.create_http_server(host="127.0.0.1", port=0, auth_token="conc-secret")
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/mcp",
                    data=json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": idx,
                            "method": "tools/call",
                            "params": {
                                "name": "truth_gate_run_command",
                                "arguments": {
                                    "command": python_command(f"print({idx})"),
                                    "category": "test",
                                },
                            },
                        }
                    ).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": "Bearer conc-secret",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                assert not body["result"]["isError"]
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        try:
            workers = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for w in workers:
                w.start()
            for w in workers:
                w.join(timeout=15)

            self.assertEqual(errors, [])
            status = server.engine.ledger_status()
            self.assertEqual(status["receipt_count"], 6)
            ledger_data = json.loads((self.workspace / ".truth_gate" / "ledger.json").read_text(encoding="utf-8"))
            self.assertEqual(len(ledger_data["receipts"]), 6)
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
        expected_python = "python" if os.name == "nt" else "python3"
        self.assertIn(f"{expected_python} -m truth_gate.claude_hook", pip_cmd)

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

    def test_claude_hook_workspace_precedence_nondict_and_transcript_fallback(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.repo_root)
        hook_script = self.repo_root / "adapters" / "claude" / "stop_hook.py"

        # 1. Non-dict JSON input ([]) should not crash
        proc_list = subprocess.run(
            [sys.executable, str(hook_script), "--workspace", str(self.workspace)],
            input="[]",
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(proc_list.stdout.strip(), "")

        # 2. Explicit --workspace overrides payload cwd
        other_cwd = self.workspace / "other_cwd"
        other_cwd.mkdir()
        TruthGateEngine(self.workspace).run_command(python_command('print(1)'), category="test")

        proc_ws = subprocess.run(
            [sys.executable, str(hook_script), "--workspace", str(self.workspace)],
            input=json.dumps({"cwd": str(other_cwd), "last_assistant_message": "All tests passed."}),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        self.assertEqual(proc_ws.stdout.strip(), "")

        # 3. Transcript JSONL fallback when last_assistant_message is absent
        other_transcript = other_cwd / "transcript.jsonl"
        other_transcript.write_text(
            json.dumps({"type": "user", "message": {"content": "run tests"}})
            + "\n"
            + json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [{"type": "text", "text": "All unit tests passed."}]
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        proc_tr = subprocess.run(
            [sys.executable, str(hook_script), "--workspace", str(other_cwd)],
            input=json.dumps({"transcript_path": str(other_transcript)}),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        out_tr = json.loads(proc_tr.stdout)
        self.assertEqual(out_tr["decision"], "block")
        self.assertIn("MISSING_RECEIPT", out_tr["reason"])

    def test_command_timeout_records_failed_receipt_124_and_kills_children(self) -> None:
        import time

        engine = TruthGateEngine(self.workspace)
        started = time.monotonic()
        receipt = engine.run_command(
            python_command('import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"]); time.sleep(10)'),
            category="test",
            timeout_seconds=1,
        )
        elapsed = time.monotonic() - started
        self.assertEqual(receipt["exit_code"], 124)
        self.assertIn("timed out", receipt["stderr_tail"].lower())
        self.assertLess(elapsed, 5.0)

        verdict = engine.evaluate("All tests passed.")
        self.assertEqual(verdict.decision, GateDecision.BLOCKED)
        self.assertEqual(verdict.findings[0].code, "FAILED_RECEIPT")

    def test_p2_12_http_streamable_session_lifecycle(self) -> None:
        server = TruthGateMCPServer(self.workspace)
        httpd = server.create_http_server(host="127.0.0.1", port=0, auth_token="sess-tok")
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()

        try:
            # 1. initialize returns Mcp-Session-Id header
            init_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-06-18"},
                    }
                ).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": "Bearer sess-tok"},
                method="POST",
            )
            with urllib.request.urlopen(init_req, timeout=5) as resp:
                sid = resp.headers.get("Mcp-Session-Id")
                init_body = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(bool(sid))
            self.assertEqual(init_body["result"]["protocolVersion"], "2025-06-18")

            # 2. Subsequent POST with active Mcp-Session-Id succeeds
            ping_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer sess-tok",
                    "Mcp-Session-Id": sid,
                },
                method="POST",
            )
            with urllib.request.urlopen(ping_req, timeout=5) as resp:
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["result"], {})

            # 3. Stateless POST without Mcp-Session-Id still succeeds
            stateless_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": "Bearer sess-tok"},
                method="POST",
            )
            with urllib.request.urlopen(stateless_req, timeout=5) as resp:
                self.assertEqual(json.loads(resp.read().decode("utf-8"))["result"], {})

            # 4. DELETE /mcp terminates session -> 204
            del_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                headers={"Authorization": "Bearer sess-tok", "Mcp-Session-Id": sid},
                method="DELETE",
            )
            with urllib.request.urlopen(del_req, timeout=5) as resp:
                self.assertEqual(resp.status, 204)

            # 5. Reusing terminated session -> 404
            stale_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/mcp",
                data=json.dumps({"jsonrpc": "2.0", "id": 4, "method": "ping"}).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer sess-tok",
                    "Mcp-Session-Id": sid,
                },
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(stale_req, timeout=5)
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=3)

    def test_p2_16_adapters_python_auto_pip_utf8_and_cli_subcommands(self) -> None:
        import contextlib
        import io
        from truth_gate.adapters import _double_quote_arg
        from truth_gate.cli import main as cli_main

        # Adapter python="auto", pip-mode omits PYTHONPATH, UTF-8 preserved, next_steps returned
        utf8_ws = self.workspace / "项目 $test"
        utf8_ws.mkdir()
        fake_pip_root = self.workspace / "pip_site"
        fake_pip_root.mkdir()
        files = build_adapter_files(
            "claude",
            utf8_ws,
            truth_gate_root=fake_pip_root,
            python_executable="auto",
        )
        mcp_cfg = json.loads(files[".mcp.json"])["mcpServers"]["truth-gate"]
        self.assertEqual(mcp_cfg["command"], sys.executable)
        self.assertNotIn("env", mcp_cfg)
        self.assertIn("项目 $test", files[".mcp.json"])

        if os.name != "nt":
            quoted = _double_quote_arg("/tmp/a$b`c")
            self.assertIn("\\$b", quoted)
            self.assertIn("\\`c", quoted)

        res_init = write_adapter_files("all", utf8_ws, truth_gate_root=self.repo_root, python_executable="auto")
        self.assertIn("next_steps", res_init)
        self.assertTrue(any(".truth_gate/" in step for step in res_init["next_steps"]))

        # CLI end-to-end subcommands
        sub_dir = self.workspace / "sub"
        sub_dir.mkdir()

        def run_cli(*cli_args: str) -> tuple[int, str]:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main(["--workspace", str(self.workspace), *cli_args])
            return rc, buf.getvalue()

        # run --cwd --timeout
        rc_run, out_run = run_cli("run", "--cwd", "sub", "--timeout", "10", "--category", "test", python_command('print(42)'))
        self.assertEqual(rc_run, 0)
        self.assertEqual(json.loads(out_run)["cwd"], "sub")

        # verify --text --max-age -> captures HMAC gate_token
        rc_ver, out_ver = run_cli("verify", "--text", "All tests passed.", "--max-age", "60")
        self.assertEqual(rc_ver, 0)
        verdict_json = json.loads(out_ver)
        token = verdict_json["gate_token"]
        self.assertTrue(token.startswith("tg_ok_"))

        # verify-token valid & invalid
        rc_tok_ok, out_tok_ok = run_cli("verify-token", "--token", token, "--text", "All tests passed.")
        self.assertEqual(rc_tok_ok, 0)
        self.assertTrue(json.loads(out_tok_ok)["valid"])

        rc_tok_bad, _ = run_cli("verify-token", "--token", token, "--text", "Tampered")
        self.assertEqual(rc_tok_bad, 2)

        # check valid & invalid
        rc_chk_ok, out_chk_ok = run_cli("check", "main.py:1::run")
        self.assertEqual(rc_chk_ok, 0)
        self.assertTrue(json.loads(out_chk_ok)["all_verified"])

        rc_chk_bad, _ = run_cli("check", "main.py:999")
        self.assertEqual(rc_chk_bad, 2)

        # status & clear
        rc_stat, out_stat = run_cli("status", "--max-age", "60")
        self.assertEqual(rc_stat, 0)
        self.assertEqual(json.loads(out_stat)["receipt_count"], 1)

        rc_clr, out_clr = run_cli("clear")
        self.assertEqual(rc_clr, 0)
        self.assertEqual(json.loads(out_clr)["cleared_receipts"], 1)


if __name__ == "__main__":
    unittest.main()
