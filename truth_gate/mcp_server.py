"""Pure-stdlib Model Context Protocol (MCP) server for Truth-Gate.

Supports two zero-dependency transports:
- stdio (default): newline-delimited JSON-RPC 2.0 (Claude Code/Desktop, Antigravity, GrokBuild, Codex CLI)
- http: Streamable HTTP JSON-RPC 2.0 at POST /mcp + GET /health (ChatGPT Connectors, Antigravity serverUrl)
"""

from __future__ import annotations

import argparse
import hmac
import ipaddress
import json
import os
import sys
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import __version__ as SERVER_VERSION
from .engine import TruthGateEngine

SERVER_NAME = "truth-gate"
SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
PROTOCOL_VERSION = DEFAULT_PROTOCOL_VERSION
DEFAULT_MAX_BODY_BYTES = 2 * 1024 * 1024


class _InvalidToolParamsError(ValueError):
    """Raised when tool call arguments fail JSON-RPC parameter validation."""


def _parse_int_arg(
    args: dict[str, Any],
    key: str,
    default: int,
    min_val: int = 0,
    max_val: int | None = None,
) -> int:
    val = args.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise _InvalidToolParamsError(f"Parameter '{key}' must be an integer.")
    if val < min_val or (max_val is not None and val > max_val):
        bound_msg = f"[{min_val}, {max_val}]" if max_val is not None else f">= {min_val}"
        raise _InvalidToolParamsError(f"Parameter '{key}' must be in range {bound_msg}.")
    return val


def _parse_optional_int_arg(
    args: dict[str, Any],
    key: str,
    min_val: int = 0,
    max_val: int | None = None,
) -> int | None:
    val = args.get(key)
    if val is None:
        return None
    return _parse_int_arg(args, key, 0, min_val=min_val, max_val=max_val)


def _is_loopback_host(host: str) -> bool:
    h = host.strip().strip("[]").lower()
    if not h:
        return False
    if h in {"localhost", "localhost.localdomain"}:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _is_loopback_origin(origin: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(origin)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    return _is_loopback_host(parsed.hostname)


def _is_origin_allowed(
    origin: str,
    allowed_origins: list[str] | tuple[str, ...] | None,
) -> bool:
    if allowed_origins is not None and "*" in allowed_origins:
        return True
    if _is_loopback_origin(origin):
        return True
    if allowed_origins:
        return origin in allowed_origins
    return False


def _is_loopback_host_header(host_header: str) -> bool:
    if not host_header:
        return False
    try:
        parsed = urllib.parse.urlsplit(f"//{host_header.strip()}")
    except ValueError:
        return False
    return bool(parsed.hostname and _is_loopback_host(parsed.hostname))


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
        "outputSchema": {
            "type": "object",
            "properties": {
                "receipt_id": {"type": "string"},
                "command": {"type": "string"},
                "category": {"type": "string"},
                "categories": {"type": "array", "items": {"type": "string"}},
                "exit_code": {"type": "integer"},
                "timestamp": {"type": "number"},
                "duration_ms": {"type": "integer"},
                "workspace_fingerprint": {"type": "string"},
                "workspace_changed_during_run": {"type": "boolean"},
                "cwd": {"type": "string"},
                "stdout_tail": {"type": "string"},
                "stderr_tail": {"type": "string"},
            },
            "required": [
                "receipt_id",
                "command",
                "category",
                "exit_code",
                "timestamp",
                "workspace_fingerprint",
            ],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "decision": {"type": "string", "enum": ["APPROVED", "BLOCKED"]},
                "allowed": {"type": "boolean"},
                "policy": {"type": "string"},
                "summary": {"type": "string"},
                "workspace_fingerprint": {"type": "string"},
                "checked_claims_count": {"type": "integer"},
                "passed_count": {"type": "integer"},
                "failed_count": {"type": "integer"},
                "findings": {"type": "array", "items": {"type": "object"}},
                "missing_evidence": {"type": "array", "items": {"type": "object"}},
                "gate_token": {"type": ["string", "null"]},
            },
            "required": [
                "decision",
                "allowed",
                "policy",
                "summary",
                "workspace_fingerprint",
                "checked_claims_count",
                "passed_count",
                "failed_count",
                "findings",
                "missing_evidence",
            ],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "all_verified": {"type": "boolean"},
                "checked": {"type": "integer"},
                "findings": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["all_verified", "checked", "findings"],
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
        "outputSchema": {
            "type": "object",
            "properties": {
                "workspace_root": {"type": "string"},
                "workspace_fingerprint": {"type": "string"},
                "receipt_count": {"type": "integer"},
                "receipts": {"type": "array", "items": {"type": "object"}},
                "git": {"type": "object"},
                "config_source": {"type": ["string", "null"]},
            },
            "required": [
                "workspace_root",
                "workspace_fingerprint",
                "receipt_count",
                "receipts",
                "git",
            ],
        },
    },
    {
        "name": "truth_gate_clear_ledger",
        "description": "Clear all recorded receipts from the current session evidence ledger.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "cleared_receipts": {"type": "integer"},
            },
            "required": ["cleared_receipts"],
        },
    },
]


class TruthGateMCPServer:
    """JSON-RPC 2.0 MCP Server wrapping TruthGateEngine."""

    def __init__(
        self,
        workspace_root: str | Path,
        block_as_error: bool | None = None,
    ) -> None:
        self.engine = TruthGateEngine(workspace_root=workspace_root)
        if block_as_error is not None:
            self.block_as_error = bool(block_as_error)
        elif "TRUTH_GATE_BLOCK_AS_ERROR" in os.environ:
            self.block_as_error = os.environ["TRUTH_GATE_BLOCK_AS_ERROR"].strip().lower() not in {
                "0",
                "false",
                "no",
                "off",
            }
        else:
            self.block_as_error = self.engine.config.block_as_error

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 request and return a response dict (or None for notifications)."""
        if not isinstance(message, dict):
            return self._error(None, -32600, "Invalid Request: expected JSON object")

        req_id = message.get("id")
        if "jsonrpc" in message and message.get("jsonrpc") != "2.0":
            return self._error(req_id, -32600, "Invalid Request: jsonrpc must be '2.0'")

        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self._error(req_id, -32600, "Invalid Request: method must be a non-empty string")

        raw_params = message.get("params")
        if raw_params is None:
            params: dict[str, Any] = {}
        elif isinstance(raw_params, dict):
            params = raw_params
        else:
            if req_id is None:
                return None
            return self._error(req_id, -32602, "Invalid params: expected JSON object")

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            client_version = params.get("protocolVersion")
            if isinstance(client_version, str) and client_version in SUPPORTED_PROTOCOL_VERSIONS:
                negotiated_version = client_version
            else:
                negotiated_version = DEFAULT_PROTOCOL_VERSION
            return self._ok(
                req_id,
                {
                    "protocolVersion": negotiated_version,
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
        if not isinstance(tool_name, str) or not tool_name:
            return self._error(req_id, -32602, "Invalid params: tool name must be a non-empty string")

        raw_args = params.get("arguments")
        if raw_args is None:
            args: dict[str, Any] = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return self._error(req_id, -32602, "Invalid params: arguments must be a JSON object")

        try:
            if tool_name == "truth_gate_run_command":
                cmd = args.get("command")
                if not isinstance(cmd, str) or not cmd.strip():
                    raise _InvalidToolParamsError(
                        "Invalid or missing 'command': expected non-empty string."
                    )
                category = args.get("category")
                if category is not None and (
                    not isinstance(category, str)
                    or category not in {"test", "build", "lint", "typecheck", "custom"}
                ):
                    raise _InvalidToolParamsError(
                        "Invalid 'category': must be one of test, build, lint, typecheck, custom."
                    )
                cwd = args.get("cwd")
                if cwd is not None and not isinstance(cwd, str):
                    raise _InvalidToolParamsError("Invalid 'cwd': expected string.")
                timeout_seconds = _parse_int_arg(
                    args, "timeout_seconds", 120, min_val=1, max_val=3600
                )
                result = self.engine.run_command(
                    command=cmd,
                    category=category,
                    timeout_seconds=timeout_seconds,
                    cwd=cwd,
                )
                return self._tool_result(req_id, result, is_error=False)

            if tool_name == "truth_gate_verify_response":
                if "candidate_response" not in args or not isinstance(
                    args["candidate_response"], str
                ):
                    raise _InvalidToolParamsError(
                        "Invalid or missing 'candidate_response': expected string."
                    )
                explicit_claims = args.get("explicit_claims")
                if explicit_claims is not None and not isinstance(explicit_claims, list):
                    raise _InvalidToolParamsError(
                        "Invalid 'explicit_claims': expected list of claim objects."
                    )
                base_ref = args.get("base_ref")
                if base_ref is not None and not isinstance(base_ref, str):
                    raise _InvalidToolParamsError("Invalid 'base_ref': expected string.")
                max_age = _parse_optional_int_arg(
                    args,
                    "max_receipt_age_seconds",
                    min_val=0,
                    max_val=86400 * 30,
                )
                verdict = self.engine.evaluate(
                    candidate_response=args["candidate_response"],
                    explicit_claims=explicit_claims,
                    base_ref=base_ref,
                    max_receipt_age_seconds=max_age,
                )
                return self._tool_result(
                    req_id,
                    verdict.to_dict(),
                    is_error=(not verdict.allowed) and self.block_as_error,
                )

            if tool_name == "truth_gate_check_references":
                if "references" not in args or not isinstance(args.get("references"), list):
                    raise _InvalidToolParamsError(
                        "Invalid or missing 'references': expected list of reference objects."
                    )
                for idx, ref in enumerate(args["references"]):
                    if not isinstance(ref, dict) or not isinstance(ref.get("file_path"), str):
                        raise _InvalidToolParamsError(
                            f"Invalid references[{idx}]: expected object with string 'file_path'."
                        )
                result = self.engine.check_references(args["references"])
                return self._tool_result(
                    req_id,
                    result,
                    is_error=(not result["all_verified"]) and self.block_as_error,
                )

            if tool_name == "truth_gate_ledger_status":
                max_age = _parse_optional_int_arg(
                    args,
                    "max_age_seconds",
                    min_val=0,
                    max_val=86400 * 30,
                )
                result = self.engine.ledger_status(max_age_seconds=max_age)
                return self._tool_result(req_id, result, is_error=False)

            if tool_name == "truth_gate_clear_ledger":
                result = self.engine.clear_ledger()
                return self._tool_result(req_id, result, is_error=False)

            return self._error(req_id, -32602, f"Unknown tool: {tool_name}")

        except (_InvalidToolParamsError, KeyError) as exc:
            return self._error(req_id, -32602, f"Invalid params: {exc}")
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

            try:
                response = self.handle_payload(payload)
            except Exception as exc:  # noqa: BLE001
                req_id = payload.get("id") if isinstance(payload, dict) else None
                response = self._error(req_id, -32603, f"Internal error: {exc}")

            if response is not None:
                sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
                sys.stdout.flush()

    def create_http_server(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
        allowed_origins: list[str] | tuple[str, ...] | None = None,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ) -> ThreadingHTTPServer:
        """Build a Streamable HTTP JSON-RPC 2.0 server (for ChatGPT Connectors / remote MCP)."""
        if not _is_loopback_host(host) and not auth_token:
            raise ValueError(
                "Refusing to bind HTTP MCP server to a non-loopback host without auth_token."
            )
        if max_body_bytes <= 0:
            raise ValueError("max_body_bytes must be positive.")

        mcp_server = self
        bound_loopback = _is_loopback_host(host)
        cors_allowlist = list(allowed_origins) if allowed_origins is not None else None
        active_sessions: set[str] = set()
        sessions_lock = threading.Lock()

        def _contains_initialize(p: Any) -> bool:
            if isinstance(p, dict):
                return p.get("method") == "initialize"
            if isinstance(p, list):
                return any(isinstance(item, dict) and item.get("method") == "initialize" for item in p)
            return False

        def _has_initialize_success(resp: Any) -> bool:
            if isinstance(resp, dict):
                res = resp.get("result")
                return isinstance(res, dict) and "serverInfo" in res
            if isinstance(resp, list):
                return any(
                    isinstance(item, dict)
                    and isinstance(item.get("result"), dict)
                    and "serverInfo" in item["result"]
                    for item in resp
                )
            return False

        class MCPHttpHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_cors_headers(self) -> None:
                if cors_allowlist is not None and "*" in cors_allowlist:
                    self.send_header("Access-Control-Allow-Origin", "*")
                else:
                    origin = self.headers.get("Origin")
                    if origin and _is_origin_allowed(origin, cors_allowlist):
                        self.send_header("Access-Control-Allow-Origin", origin)
                        self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
                self.send_header(
                    "Access-Control-Allow-Headers",
                    "Content-Type, Authorization, Mcp-Session-Id, MCP-Protocol-Version",
                )
                self.send_header("Access-Control-Expose-Headers", "Mcp-Session-Id")

            def _send_json(
                self,
                status: int,
                body: Any,
                extra_headers: dict[str, str] | None = None,
            ) -> None:
                raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self._send_cors_headers()
                if extra_headers:
                    for hk, hv in extra_headers.items():
                        self.send_header(hk, hv)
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

            def _check_host_and_origin(self) -> bool:
                if not auth_token and bound_loopback:
                    host_hdr = self.headers.get("Host", "")
                    if host_hdr and not _is_loopback_host_header(host_hdr):
                        self._send_json(403, {"error": "Forbidden: invalid Host header"})
                        return False
                origin = self.headers.get("Origin")
                if origin and not _is_origin_allowed(origin, cors_allowlist):
                    self._send_json(403, {"error": "Forbidden: Origin not allowed"})
                    return False
                return True

            def do_OPTIONS(self) -> None:  # noqa: N802
                if not self._check_host_and_origin():
                    return
                self.send_response(204)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                if not self._check_host_and_origin():
                    return
                req_path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                if req_path == "/health":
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
                if req_path in ("/mcp", ""):
                    self._send_json(
                        405,
                        {"error": "Method not allowed; use POST /mcp"},
                        extra_headers={"Allow": "POST, DELETE, OPTIONS"},
                    )
                    return
                self._send_json(404, {"error": "Not found"})

            def do_DELETE(self) -> None:  # noqa: N802
                if not self._check_host_and_origin():
                    return
                req_path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                if req_path not in ("/mcp", ""):
                    self._send_json(404, {"error": "Not found"})
                    return
                if not self._check_auth():
                    self._send_json(401, {"error": "Unauthorized"})
                    return
                sid = (self.headers.get("Mcp-Session-Id") or "").strip()
                if not sid:
                    self._send_json(400, {"error": "Missing Mcp-Session-Id header"})
                    return
                with sessions_lock:
                    existed = sid in active_sessions
                    active_sessions.discard(sid)
                if not existed:
                    self._send_json(404, {"error": "Session not found"})
                    return
                self.send_response(204)
                self._send_cors_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:  # noqa: N802
                if not self._check_host_and_origin():
                    return
                req_path = urllib.parse.urlsplit(self.path).path.rstrip("/")
                if req_path not in ("/mcp", ""):
                    self._send_json(404, {"error": "Not found; use POST /mcp"})
                    return
                if not self._check_auth():
                    self._send_json(401, {"error": "Unauthorized"})
                    return

                te = self.headers.get("Transfer-Encoding", "").lower()
                if "chunked" in te and "Content-Length" not in self.headers:
                    self._send_json(
                        411,
                        {"error": "Length Required: chunked encoding is not supported"},
                    )
                    return

                if "Content-Length" not in self.headers:
                    self._send_json(400, {"error": "Missing Content-Length"})
                    return

                try:
                    length = int(self.headers.get("Content-Length", ""))
                except ValueError:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return

                if length < 0:
                    self._send_json(400, {"error": "Invalid Content-Length"})
                    return
                if length > max_body_bytes:
                    self._send_json(
                        413,
                        {"error": f"Payload too large (max {max_body_bytes} bytes)"},
                    )
                    return

                raw_body = self.rfile.read(length).decode("utf-8", errors="replace")
                try:
                    payload = json.loads(raw_body)
                except json.JSONDecodeError as exc:
                    self._send_json(400, mcp_server._error(None, -32700, f"Parse error: {exc}"))
                    return

                is_init_req = _contains_initialize(payload)
                req_sid = self.headers.get("Mcp-Session-Id")
                if req_sid is not None and not is_init_req:
                    with sessions_lock:
                        valid_sid = req_sid.strip() in active_sessions
                    if not valid_sid:
                        self._send_json(404, {"error": "Session not found"})
                        return

                try:
                    response = mcp_server.handle_payload(payload)
                except Exception as exc:  # noqa: BLE001
                    self._send_json(
                        500,
                        mcp_server._error(None, -32603, f"Internal error: {exc}"),
                    )
                    return

                if response is None:
                    self.send_response(202)
                    self._send_cors_headers()
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                extra_hdrs: dict[str, str] | None = None
                if is_init_req and _has_initialize_success(response):
                    new_sid = uuid.uuid4().hex
                    with sessions_lock:
                        active_sessions.add(new_sid)
                    extra_hdrs = {"Mcp-Session-Id": new_sid}
                self._send_json(200, response, extra_headers=extra_hdrs)

        return ThreadingHTTPServer((host, port), MCPHttpHandler)

    def serve_http(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        auth_token: str | None = None,
        allowed_origins: list[str] | tuple[str, ...] | None = None,
        max_body_bytes: int = DEFAULT_MAX_BODY_BYTES,
    ) -> None:
        httpd = self.create_http_server(
            host=host,
            port=port,
            auth_token=auth_token,
            allowed_origins=allowed_origins,
            max_body_bytes=max_body_bytes,
        )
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
    parser.add_argument(
        "--cors-origin",
        action="append",
        default=None,
        help="Allowed CORS Origin in HTTP mode (repeatable; defaults to loopback origins only).",
    )
    parser.add_argument(
        "--max-body-bytes",
        type=int,
        default=DEFAULT_MAX_BODY_BYTES,
        help="Maximum HTTP request body size in bytes (default: 2097152).",
    )
    parser.add_argument(
        "--no-block-as-error",
        action="store_true",
        help="Return isError=False even when verification decision is BLOCKED.",
    )
    args = parser.parse_args(argv)
    server = TruthGateMCPServer(
        workspace_root=args.workspace,
        block_as_error=(False if args.no_block_as_error else None),
    )
    if args.transport == "http":
        server.serve_http(
            host=args.host,
            port=args.port,
            auth_token=args.auth_token,
            allowed_origins=args.cors_origin,
            max_body_bytes=args.max_body_bytes,
        )
    else:
        server.serve_stdio()


if __name__ == "__main__":
    main()
