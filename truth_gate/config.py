"""Project configuration loader for Truth-Gate (.truth_gate.toml / pyproject.toml)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_REMEDIATION_COMMANDS: dict[str, str] = {
    "test": "pytest  # or your project's test command",
    "build": "npm run build  # or your project's build command",
    "lint": "ruff check .  # or your project's lint command",
    "typecheck": "mypy .  # or tsc --noEmit",
}


@dataclass
class TruthGateConfig:
    """Resolved workspace configuration for TruthGateEngine and MCP server."""

    max_receipt_age_seconds: int = 1800
    max_receipts: int = 200
    default_commands: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_REMEDIATION_COMMANDS)
    )
    ignored_paths: list[str] = field(default_factory=list)
    ignore_file_names: list[str] = field(default_factory=list)
    track_session_base_head: bool = True
    block_as_error: bool = True
    source_path: str | None = None


def _coerce_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        if isinstance(item, str):
            val = item.strip()
            if val:
                out.append(val)
    return out


def _parse_config_mapping(data: dict[str, Any], source_path: str) -> TruthGateConfig:
    cfg = TruthGateConfig(source_path=source_path)

    raw_age = data.get("max_receipt_age_seconds")
    if isinstance(raw_age, int) and not isinstance(raw_age, bool):
        cfg.max_receipt_age_seconds = max(0, raw_age)

    raw_max_receipts = data.get("max_receipts")
    if isinstance(raw_max_receipts, int) and not isinstance(raw_max_receipts, bool):
        cfg.max_receipts = max(1, raw_max_receipts)

    for table_key in ("default_commands", "commands"):
        cmd_table = data.get(table_key)
        if isinstance(cmd_table, dict):
            for k, v in cmd_table.items():
                if isinstance(k, str) and isinstance(v, str) and v.strip():
                    cfg.default_commands[k.strip().lower()] = v.strip()

    if "ignored_paths" in data:
        cfg.ignored_paths = _coerce_str_list(data.get("ignored_paths"))

    if "ignore_file_names" in data:
        cfg.ignore_file_names = _coerce_str_list(data.get("ignore_file_names"))

    raw_track = data.get("track_session_base_head")
    if isinstance(raw_track, bool):
        cfg.track_session_base_head = raw_track

    raw_block = data.get("block_as_error")
    if isinstance(raw_block, bool):
        cfg.block_as_error = raw_block

    return cfg


def load_config(workspace_root: str | Path) -> TruthGateConfig:
    """Load Truth-Gate config from .truth_gate.toml or pyproject.toml [tool.truth_gate]."""
    root = Path(workspace_root).resolve()

    tg_toml = root / ".truth_gate.toml"
    if tg_toml.is_file():
        try:
            data = tomllib.loads(tg_toml.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return _parse_config_mapping(data, ".truth_gate.toml")
        except (OSError, tomllib.TOMLDecodeError):
            return TruthGateConfig()

    pp_toml = root / "pyproject.toml"
    if pp_toml.is_file():
        try:
            data = tomllib.loads(pp_toml.read_text(encoding="utf-8"))
            tool_cfg = data.get("tool", {}).get("truth_gate")
            if isinstance(tool_cfg, dict):
                return _parse_config_mapping(tool_cfg, "pyproject.toml")
        except (OSError, tomllib.TOMLDecodeError):
            return TruthGateConfig()

    return TruthGateConfig()
