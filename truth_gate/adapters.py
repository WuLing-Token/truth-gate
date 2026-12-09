"""Host-specific adapter configuration generators for ChatGPT, Claude, Antigravity, and GrokBuild."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SUPPORTED_HOSTS = ("chatgpt", "claude", "antigravity", "grokbuild")

AGENT_RULE_TEXT = (
    "Before sending a final response that claims tests/builds passed, code was modified/fixed, "
    "or cites local file paths, line numbers, symbols, scripts, or dependencies, call "
    "`truth_gate_verify_response`. If it returns `BLOCKED`, do not reply yet—run the missing "
    "checks via `truth_gate_run_command` or correct the claims until it returns `APPROVED`.\n"
)


def _toml_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _double_quote_arg(value: str) -> str:
    """Safely double-quote a path argument for both POSIX shells and Windows CMD/PowerShell."""
    escaped = value.replace('"', '\\"')
    return f'"{escaped}"'


def build_adapter_files(
    host: str,
    workspace_root: str | Path,
    truth_gate_root: str | Path | None = None,
) -> dict[str, str]:
    """Return relative_path -> file_content mapping for the requested host adapter."""
    ws = str(Path(workspace_root).resolve())
    tg_path = Path(truth_gate_root).resolve() if truth_gate_root else Path(__file__).resolve().parent.parent
    tg = str(tg_path)

    stdio_entry = {
        "command": "python3",
        "args": ["-m", "truth_gate.mcp_server", "--workspace", ws],
        "env": {"PYTHONPATH": tg},
    }

    if host == "claude":
        mcp_json = json.dumps({"mcpServers": {"truth-gate": stdio_entry}}, indent=2) + "\n"
        stop_hook_file = tg_path / "adapters" / "claude" / "stop_hook.py"
        if stop_hook_file.is_file():
            # Self-bootstrapping wrapper avoids POSIX-only PYTHONPATH= prefix and quotes spaces safely
            hook_cmd = (
                f"python3 {_double_quote_arg(str(stop_hook_file))} "
                f"--workspace {_double_quote_arg(ws)}"
            )
        else:
            # Installed via pip/wheel: invoke the bundled module directly
            hook_cmd = f"python3 -m truth_gate.claude_hook --workspace {_double_quote_arg(ws)}"

        hooks_json = (
            json.dumps(
                {
                    "hooks": {
                        "Stop": [
                            {
                                "hooks": [
                                    {
                                        "type": "command",
                                        "command": hook_cmd,
                                    }
                                ]
                            }
                        ]
                    }
                },
                indent=2,
            )
            + "\n"
        )
        return {
            ".mcp.json": mcp_json,
            ".claude/truth-gate-hooks.json": hooks_json,
            ".claude/truth-gate-rule.md": "# Truth-Gate Rule (append to CLAUDE.md)\n\n" + AGENT_RULE_TEXT,
        }

    if host == "antigravity":
        mcp_cfg = json.dumps({"mcpServers": {"truth-gate": stdio_entry}}, indent=2) + "\n"
        return {
            ".agents/mcp_config.json": mcp_cfg,
            ".agents/truth-gate-rule.md": "# Truth-Gate Rule (Antigravity)\n\n" + AGENT_RULE_TEXT,
        }

    if host == "grokbuild":
        toml_cfg = (
            "# Append to ~/.grok/config.toml (GrokBuild CLI)\n"
            "[mcp_servers.truth-gate]\n"
            'command = "python3"\n'
            f'args = ["-m", "truth_gate.mcp_server", "--workspace", "{_toml_escape(ws)}"]\n'
            f'env = {{ PYTHONPATH = "{_toml_escape(tg)}" }}\n'
            "enabled = true\n"
            "startup_timeout_sec = 30\n"
            "tool_timeout_sec = 120\n"
        )
        ide_mcp = json.dumps({"mcpServers": {"truth-gate": stdio_entry}}, indent=2) + "\n"
        return {
            ".grok/truth-gate.config.toml": toml_cfg,
            ".cursor/mcp.json": ide_mcp,
        }

    if host == "chatgpt":
        codex_toml = (
            "# Append to ~/.codex/config.toml (ChatGPT / Codex CLI)\n"
            "[mcp_servers.truth-gate]\n"
            'command = "python3"\n'
            f'args = ["-m", "truth_gate.mcp_server", "--workspace", "{_toml_escape(ws)}"]\n'
            f'env = {{ PYTHONPATH = "{_toml_escape(tg)}" }}\n'
        )
        agents_md = "# Truth-Gate Rule (append to AGENTS.md)\n\n" + AGENT_RULE_TEXT
        return {
            ".codex/truth-gate.config.toml": codex_toml,
            ".codex/truth-gate-AGENTS.md": agents_md,
        }

    raise ValueError(f"Unsupported host: {host}. Expected one of {SUPPORTED_HOSTS}.")


def write_adapter_files(
    host: str,
    workspace_root: str | Path,
    truth_gate_root: str | Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write host adapter config files into workspace_root."""
    root = Path(workspace_root).resolve()
    targets = list(SUPPORTED_HOSTS) if host == "all" else [host]
    written: list[str] = []
    skipped: list[str] = []

    for h in targets:
        files = build_adapter_files(h, root, truth_gate_root=truth_gate_root)
        for rel_path, content in files.items():
            dest = root / rel_path
            if dest.exists() and not overwrite:
                skipped.append(rel_path)
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            written.append(rel_path)

    return {
        "host": host,
        "workspace_root": str(root),
        "written": written,
        "skipped": skipped,
    }
