"""Pure-stdlib Model Context Protocol (MCP) server for Truth-Gate.

Supports two zero-dependency transports:
- stdio (default): newline-delimited JSON-RPC 2.0 (Claude Code/Desktop, Antigravity, GrokBuild, Codex CLI)
- http: Streamable HTTP JSON-RPC 2.0 at POST /mcp + GET /health (ChatGPT Connectors, Antigravity serverUrl)
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .engine import TruthGateEngine

SERVER_NAME = "truth-gate"
SERVER_VERSION = "0.2.1"
PROTOCOL_VERSION = "2024-11-05"

TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "truth_gate_run_command",
        "description": (
            "Execute a local verification command (test, build, lint, typecheck, or custom) "
            "inside the workspace and record a workspace-fingerprinted receipt in the session ledger. "
            "Use this to obtain fresh exit-code-0 proof required by truth_gate_verify_response."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command to execute inside the workspace.",
                },
                "category": {
                    "type": "string",
                    "enum": ["test", "build", "lint", "typecheck", "custom"],
                    "description": "Optional verification category; auto-inferred if omitted.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional subdirectory relative to workspace root.",
                },
                "timeout_seconds": {
                    "type": "integer",
                    "default": 120,
                    "description": "Command timeout in seconds.",
                },
            },
            "required": ["command"],
        },
    },
    {
        "name": "truth_gate_verify_response",
        "description": (
            "STRICT BLOCKING GATE: Verify a candidate agent response before sending it to the user. "
            "Checks (1) test/build/lint/typecheck receipts and freshness against workspace edits, "
            "(2) referenced file paths, line ranges, and symbols, (3) modification claims against git diff, "
            "and (4) local dependencies, scripts, and environment variables. Returns APPROVED with a "
            "gate_token, or BLOCKED with a missing_evidence remediation checklist."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidate_response": {
                    "type": "string",
                    "description": "The full draft response text to verify before delivering to the user.",
                },
                "explicit_claims": {
                    "type": "array",
                    "description": "Optional list of structured claims to verify in addition to auto-extracted claims.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "category": {
                                "type": "string",
                                "enum": [
                                    "test_or_build",
                                    "code_reference",
                                    "modification",
                                    "env_dependency",
                                ],
                            },
                            "subtype": {"type": "string"},
                            "raw_text": {"type": "string"},
                            "file_path": {"type": "string"},
                            "line_start": {"type": "integer"},
                            "line_end": {"type": "integer"},
                            "symbol": {"type": "string"},
                            "target": {"type": "string"},
                            "action": {"type": "string"},
                        },
                        "required": ["category"],
                    },
                },
                "base_ref": {
                    "type": "string",
                    "description": "Optional git ref (e.g. 'HEAD~1') if changes were already committed.",
                },
                "max_receipt_age_seconds": {
                    "type": "integer",
                    "default": 1800,
                    "description": "Maximum allowed age for command receipts in seconds.",
                },
            },
            "required": ["candidate_response"],
        },
    },
    {
        "name": "truth_gate_check_references",
        "description": (
            "Pre-flight verifier for file paths, line numbers/ranges, and code symbols in the workspace."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "references": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "file_path": {"type": "string"},
                            "line_start": {"type": "integer"},
                            "line_end": {"type": "integer"},
                            "symbol": {"type": "string"},
                        },
                        "required": ["file_path"],
                    },
                }
            },
            "required": ["references"],
        },
    },
    {
        "name": "truth_gate_ledger_status",
        "description": (
            "Inspect current session command receipts (FRESH vs STALE), workspace fingerprint, "
            "and current git changed files."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_age_seconds": {
                    "type": "integer",
                    "default": 1800,
                }
            },
        },
    },
    {
        "name": "truth_gate_clear_ledger",
        "description": "Clear all recorded receipts from the current session evidence ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]


class TruthGateMCPServer:
    """JSON-RPC 2.0 MCP Server wrapping TruthGateEngine."""

    def __init__(self, workspace_root: str | Path) -> None:
        self.engine = TruthGateEngine(workspace_root=workspace_root)

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request: expected JSON object")

        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        if method and method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion", PROTOCOL_VERSION)
            return self._ok(
                req_id,
                {
                    "protocolVersion": client_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            )

        if method == "ping":
            return self._ok(req_id, {})

        if method == "tools/list":
            return self._ok(req_id, {"tools": TOOLS_SPEC})

        if method == "tools/call":
            return self._handle_tool_call(req_id, params)

        if req_id is None:
            return None

        return self._error(req_id, -32601, f"Method not found: {method}")

    def handle_payload(self, payload: Any) -> dict[str, Any] | list[dict[str, Any]] | None:
        """Process either a single JSON-RPC object or a JSON-RPC 2.0 batch array."""
        if isinstance(payload, list):
            if not payload:
                return self._error(None, -32600, "Invalid Request: empty batch")
            responses: list[dict[str, Any]] = []
            for item in payload:
                resp = self.handle_request(item)
                if resp is not None:
                    responses.append(resp)
            return responses if responses else None
        return self.handle_request(payload)

    def _handle_tool_call(
        self, req_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        tool_name = params.get("name")
        args = params.get("arguments") or {}

        try:
            if tool_name == "truth_gate_run_command":
                result = self.engine.run_command(
                    command=str(args["command"]),
                    category=args.get("category"),
                    timeout_seconds=int(args.get("timeout_seconds", 120)),
                    cwd=args.get("cwd"),
                )
                return self._tool_result(req_id, result, is_error=False)

            if tool_name == "truth_gate_verify_response":
                verdict = self.engine.evaluate(
                    candidate_response=str(args["candidate_response"]),
                    explicit_claims=args.get("explicit_claims"),
                    base_ref=args.get("base_ref"),
                    max_receipt_age_seconds=int(args.get("max_receipt_age_seconds", 1800)),
                )
                return self._tool_result(
                    req_id,
                    verdict.to_dict(),
                    is_error=not verdict.allowed,
                )

            if tool_name == "truth_gate_check_references":
                result = self.engine.check_references(args.get("references", []))
                return self._tool_result(
                    req_id,
                    result,
                    is_error=not result["all_verified"],
                )

            if tool_name == "truth_gate_ledger_status":
                result = self.engine.ledger_status(
                    max_age_seconds=int(args.get("max_age_seconds", 1800))
                )
                return self._tool_result(req_id, result, is_error=False)

            if tool_name == "truth_gate_clear_ledger":
                result = self.engine.clear_ledger()
                return self._tool_result(req_id, result, is_error=False)

            return self._error(req_id, -32602, f"Unknown tool: {tool_name}")

        except KeyError as exc:
            return self._error(req_id, -32602, f"Missing required parameter: {exc}")
        except Exception as exc:  # noqa: BLE001
            return self._tool_result(
                req_id,
                {"error": str(exc), "tool": tool_name},
                is_error=True,
            )

    @staticmethod
    def _ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _tool_result(
        req_id: Any, payload: dict[str, Any], is_error: bool = False
    ) -> dict[str, Any]:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False, indent=2),
                    }
                ],
                "structuredContent": payload,
                "isError": is_error,
            },
        }

    def serve_stdio(self) -> None:
        """Run the stdio JSON-RPC loop until EOF."""
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError as exc:
                err = self._error(None, -32700, f"Parse error: {exc}")
                sys.stdout.write(json.dumps(err, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            response = self.handle_payload(payload)
            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    def create_http_server(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
    ) -> ThreadingHTTPServer:
        """Build a Streamable HTTP JSON-RPC 2.0 server (for ChatGPT Connectors / remote MCP)."""
        mcp_server = self

        class MCPHttpHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors_headers(self) -> None:
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, Authorization, Mcp-Session-Id, MCP-Protocol-Version",
                )

            def _send_json(self, status: int, body: Any) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._send_cors_headers()
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                if not auth_token:
                    return True
                header = self.headers.get("Authorization", "")
                expected = f"Bearer {auth_token}"
                return hmac.compare_digest(header, expected)

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if self.path.rstrip("/") == "/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "server": SERVER_NAME,
                            "version": SERVER_VERSION,
                            "transport": "streamable-http",
                        },
                    )
                    return
                self._send_json(404, {"error": "Not found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path.rstrip("/") not in ("/mcp", ""):
                    self._send_json(404, {"error": "Not found; use POST /mcp"})
                    return
                if not self._check_auth():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return

                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    payload = json.loads(raw_body)
                except json.JSONDecodeError as exc:
                    self._send_json(400, mcp_server._error(None, -32700, f"Parse error: {exc}"))
                    return

                response = mcp_server.handle_payload(payload)
                if response is None:
                    self.send_response(202)
                    self._send_cors_headers()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self._send_json(200, response)

        return ThreadingHTTPServer((host, port), MCPHttpHandler)

    def serve_http(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
    ) -> None:
        httpd = self.create_http_server(host=host, port=port, auth_token=auth_token)
        try:
            httpd.serve_forever()
        finally:
            httpd.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Truth-Gate MCP Server (stdio / Streamable HTTP)")
    parser.add_argument(
        "--workspace",
        default=os.environ.get("TRUTH_GATE_WORKSPACE", os.getcwd()),
        help="Target workspace directory (defaults to $TRUTH_GATE_WORKSPACE or cwd).",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="MCP transport mode: stdio (default) or http (for ChatGPT Connectors / remote HTTP MCP).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind host (default: 127.0.0.1).")
    parser.add_argument("--port", type=int, default=8765, help="HTTP bind port (default: 8765).")
    parser.add_argument(
        "--auth-token",
        default=os.environ.get("TRUTH_GATE_AUTH_TOKEN"),
        help="Optional Bearer token required on POST /mcp in HTTP mode.",
    )
    args = parser.parse_args(argv)
    server = TruthGateMCPServer(workspace_root=args.workspace)
    if args.transport == "http":
        server.serve_http(host=args.host, port=args.port, auth_token=args.auth_token)
    else:
        server.serve_stdio()


if __name__ == "__main__":
    main()
