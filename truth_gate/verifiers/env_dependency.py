"""Dimension 4: Local Environment, Scripts, and Dependencies Verifier."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep


def _load_package_json(workspace_root: Path) -> dict:
    pkg_file = workspace_root / "package.json"
    if not pkg_file.is_file():
        return {}
    try:
        return json.loads(pkg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _load_pyproject_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    pp = workspace_root / "pyproject.toml"
    if not pp.is_file():
        return found
    try:
        data = tomllib.loads(pp.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return found

    def add_dep_spec(spec: str) -> None:
        m = re.match(r"\s*([A-Za-z0-9_.-]+)", spec)
        if m:
            found.add(m.group(1).lower().replace("_", "-"))

    project = data.get("project", {})
    for dep in project.get("dependencies", []) or []:
        if isinstance(dep, str):
            add_dep_spec(dep)
    for group in (project.get("optional-dependencies", {}) or {}).values():
        for dep in group or []:
            if isinstance(dep, str):
                add_dep_spec(dep)

    poetry_deps = data.get("tool", {}).get("poetry", {}).get("dependencies", {}) or {}
    for name in poetry_deps:
        if name.lower() != "python":
            found.add(name.lower().replace("_", "-"))

    return found


def _load_requirements_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    for fname in ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt"):
        req_file = workspace_root / fname
        if not req_file.is_file():
            continue
        try:
            for line in req_file.read_text(encoding="utf-8").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                    continue
                m = re.match(r"([A-Za-z0-9_.-]+)", stripped)
                if m:
                    found.add(m.group(1).lower().replace("_", "-"))
        except OSError:
            pass
    return found


def _load_makefile_targets(workspace_root: Path) -> set[str]:
    targets: set[str] = set()
    for name in ("Makefile", "makefile", "GNUmakefile"):
        mf = workspace_root / name
        if not mf.is_file():
            continue
        try:
            for line in mf.read_text(encoding="utf-8", errors="replace").splitlines():
                m = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?!=)", line)
                if m and not m.group(1).startswith("."):
                    targets.add(m.group(1))
        except OSError:
            pass
    return targets


def _load_dotenv_keys(workspace_root: Path) -> set[str]:
    keys: set[str] = set()
    for fname in (".env", ".env.local"):
        env_file = workspace_root / fname
        if not env_file.is_file():
            continue
        try:
            for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if stripped.startswith("export "):
                    stripped = stripped[7:].strip()
                if "=" in stripped:
                    key = stripped.split("=", 1)[0].strip()
                    if key:
                        keys.add(key)
        except OSError:
            pass
    return keys


def verify_env_dependency(
    claim: Claim,
    workspace_root: Path,
) -> Tuple[Finding, RemediationStep | None]:
    """Verify claimed scripts, packages, CLI tools, or environment variables locally."""
    subtype = (claim.subtype or "").lower()
    target = (claim.target or "").strip()

    if not target:
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.FAIL,
                code="INVALID_ENV_CLAIM",
                message="Environment/dependency claim is missing a target name.",
                claim=claim.to_dict(),
            ),
            RemediationStep(
                code="INVALID_ENV_CLAIM",
                dimension="env_dependency",
                action="Specify the exact script, package, or environment variable name.",
                suggested_tool="truth_gate_ledger_status",
                suggested_args={},
            ),
        )

    if subtype == "npm_script":
        pkg = _load_package_json(workspace_root)
        scripts = pkg.get("scripts", {}) if isinstance(pkg, dict) else {}
        if target in scripts:
            return (
                Finding(
                    dimension="env_dependency",
                    status=FindingStatus.PASS,
                    code="SCRIPT_VERIFIED",
                    message=f"Verified npm script '{target}' exists in package.json.",
                    claim=claim.to_dict(),
                    evidence={"script": target, "command": scripts[target]},
                ),
                None,
            )
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.FAIL,
                code="MISSING_SCRIPT",
                message=f"npm script '{target}' does not exist in package.json.",
                claim=claim.to_dict(),
                evidence={"available_scripts": sorted(scripts.keys())},
            ),
            RemediationStep(
                code="MISSING_SCRIPT",
                dimension="env_dependency",
                action=(
                    f"Check package.json scripts (available: {sorted(scripts.keys())}); "
                    f"do not reference nonexistent script '{target}'."
                ),
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": "package.json"}]},
            ),
        )

    if subtype == "make_target":
        targets = _load_makefile_targets(workspace_root)
        if target in targets:
            return (
                Finding(
                    dimension="env_dependency",
                    status=FindingStatus.PASS,
                    code="MAKE_TARGET_VERIFIED",
                    message=f"Verified Makefile target '{target}' exists.",
                    claim=claim.to_dict(),
                    evidence={"target": target},
                ),
                None,
            )
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.FAIL,
                code="MISSING_MAKE_TARGET",
                message=f"Makefile target '{target}' does not exist.",
                claim=claim.to_dict(),
                evidence={"available_targets": sorted(targets)},
            ),
            RemediationStep(
                code="MISSING_MAKE_TARGET",
                dimension="env_dependency",
                action=f"Check Makefile targets (available: {sorted(targets)}) and fix target '{target}'.",
                suggested_tool="truth_gate_check_references",
                suggested_args={"references": [{"file_path": "Makefile"}]},
            ),
        )

    if subtype == "env_var":
        in_os = target in os.environ
        dotenv_keys = _load_dotenv_keys(workspace_root)
        in_dotenv = target in dotenv_keys
        if in_os or in_dotenv:
            return (
                Finding(
                    dimension="env_dependency",
                    status=FindingStatus.PASS,
                    code="ENV_VAR_VERIFIED",
                    message=f"Verified environment variable '{target}' is defined locally.",
                    claim=claim.to_dict(),
                    evidence={"in_process_env": in_os, "in_dotenv": in_dotenv},
                ),
                None,
            )
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.FAIL,
                code="MISSING_ENV_VAR",
                message=f"Environment variable '{target}' is not set in process env or .env.",
                claim=claim.to_dict(),
                evidence={"in_process_env": False, "in_dotenv": False},
            ),
            RemediationStep(
                code="MISSING_ENV_VAR",
                dimension="env_dependency",
                action=f"Verify whether '{target}' is actually configured before stating it is set.",
                suggested_tool="truth_gate_ledger_status",
                suggested_args={},
            ),
        )

    if subtype == "executable":
        located = shutil.which(target)
        if located:
            return (
                Finding(
                    dimension="env_dependency",
                    status=FindingStatus.PASS,
                    code="EXECUTABLE_VERIFIED",
                    message=f"Verified CLI executable '{target}' exists on PATH.",
                    claim=claim.to_dict(),
                    evidence={"path": located},
                ),
                None,
            )
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.FAIL,
                code="MISSING_EXECUTABLE",
                message=f"CLI executable '{target}' was not found on PATH.",
                claim=claim.to_dict(),
                evidence={"executable": target},
            ),
            RemediationStep(
                code="MISSING_EXECUTABLE",
                dimension="env_dependency",
                action=f"Install '{target}' or avoid claiming it is available in this environment.",
                suggested_tool="truth_gate_run_command",
                suggested_args={"command": f"which {target}", "category": "custom"},
            ),
        )

    # Default subtype == "package"
    norm_pkg = target.lower().replace("_", "-")
    pkg_json = _load_package_json(workspace_root)
    js_deps = set()
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        sec = pkg_json.get(section, {})
        if isinstance(sec, dict):
            js_deps.update(k.lower() for k in sec.keys())

    py_manifest_deps = _load_pyproject_packages(workspace_root) | _load_requirements_packages(
        workspace_root
    )
    py_import_name = target.replace("-", "_")
    py_importable = False
    if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", py_import_name):
        py_importable = importlib.util.find_spec(py_import_name) is not None

    node_mod_exists = (workspace_root / "node_modules" / target).exists()

    if (
        target.lower() in js_deps
        or norm_pkg in py_manifest_deps
        or py_importable
        or node_mod_exists
    ):
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.PASS,
                code="PACKAGE_VERIFIED",
                message=f"Verified package '{target}' exists in local manifests or runtime.",
                claim=claim.to_dict(),
                evidence={
                    "in_package_json": target.lower() in js_deps,
                    "in_python_manifests": norm_pkg in py_manifest_deps,
                    "python_importable": py_importable,
                    "in_node_modules": node_mod_exists,
                },
            ),
            None,
        )

    return (
        Finding(
            dimension="env_dependency",
            status=FindingStatus.FAIL,
            code="MISSING_DEPENDENCY",
            message=(
                f"Package '{target}' was not found in package.json, pyproject.toml, "
                f"requirements.txt, node_modules, or Python runtime."
            ),
            claim=claim.to_dict(),
            evidence={"package": target},
        ),
        RemediationStep(
            code="MISSING_DEPENDENCY",
            dimension="env_dependency",
            action=(
                f"Install or declare '{target}' in the project, or remove the unverified "
                f"claim about '{target}'."
            ),
            suggested_tool="truth_gate_check_references",
            suggested_args={"references": [{"file_path": "package.json"}]},
        ),
    )
