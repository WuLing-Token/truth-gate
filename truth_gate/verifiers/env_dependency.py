"""Dimension 4: Local Environment, Scripts, and Dependencies Verifier."""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import re
import shutil
import sys
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Tuple

from ..models import Claim, Finding, FindingStatus, RemediationStep


def _load_json_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_package_json(workspace_root: Path) -> dict:
    return _load_json_file(workspace_root / "package.json")


def _load_workspace_js_deps(workspace_root: Path) -> set[str]:
    js_deps: set[str] = set()
    root_resolved = workspace_root.resolve()
    root_pkg = _load_package_json(root_resolved)
    pkg_dicts: list[dict] = [root_pkg] if root_pkg else []

    raw_ws = root_pkg.get("workspaces") if isinstance(root_pkg, dict) else None
    patterns: list[str] = []
    if isinstance(raw_ws, list):
        patterns = [p for p in raw_ws if isinstance(p, str) and p.strip()]
    elif isinstance(raw_ws, dict) and isinstance(raw_ws.get("packages"), list):
        patterns = [p for p in raw_ws["packages"] if isinstance(p, str) and p.strip()]

    seen_dirs: set[Path] = {root_resolved}
    for pat in patterns:
        clean_pat = pat.strip().rstrip("/")
        if not clean_pat or clean_pat.startswith("!"):
            continue
        for match in sorted(root_resolved.glob(clean_pat))[:200]:
            try:
                res = match.resolve()
                res.relative_to(root_resolved)
            except (OSError, ValueError):
                continue
            if "node_modules" in res.parts or res in seen_dirs:
                continue
            if res.is_dir() and (res / "package.json").is_file():
                seen_dirs.add(res)
                sub_pkg = _load_json_file(res / "package.json")
                if sub_pkg:
                    pkg_dicts.append(sub_pkg)

    for pkg in pkg_dicts:
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            sec = pkg.get(section, {})
            if isinstance(sec, dict):
                js_deps.update(k.lower() for k in sec.keys())
    return js_deps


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

    project = data.get("project", {}) or {}
    for dep in project.get("dependencies", []) or []:
        if isinstance(dep, str):
            add_dep_spec(dep)
    for group in (project.get("optional-dependencies", {}) or {}).values():
        for dep in group or []:
            if isinstance(dep, str):
                add_dep_spec(dep)

    # PEP 735 dependency-groups
    dep_groups = data.get("dependency-groups", {}) or {}
    if isinstance(dep_groups, dict):
        for group in dep_groups.values():
            if isinstance(group, list):
                for dep in group:
                    if isinstance(dep, str):
                        add_dep_spec(dep)

    poetry = data.get("tool", {}).get("poetry", {}) or {}
    for section_name in ("dependencies", "dev-dependencies"):
        sec = poetry.get(section_name, {}) or {}
        if isinstance(sec, dict):
            for name in sec:
                if name.lower() != "python":
                    found.add(name.lower().replace("_", "-"))

    poetry_groups = poetry.get("group", {}) or {}
    if isinstance(poetry_groups, dict):
        for group_cfg in poetry_groups.values():
            if isinstance(group_cfg, dict):
                gdeps = group_cfg.get("dependencies", {}) or {}
                if isinstance(gdeps, dict):
                    for name in gdeps:
                        if name.lower() != "python":
                            found.add(name.lower().replace("_", "-"))

    return found


def _load_requirements_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    req_paths: list[Path] = []
    for fname in ("requirements.txt", "requirements-dev.txt", "requirements_dev.txt"):
        req_paths.append(workspace_root / fname)
    req_dir = workspace_root / "requirements"
    if req_dir.is_dir():
        req_paths.extend(sorted(req_dir.glob("*.txt")))

    for req_file in req_paths:
        if not req_file.is_file():
            continue
        try:
            for line in req_file.read_text(encoding="utf-8", errors="replace").splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or stripped.startswith("-"):
                    continue
                m = re.match(r"([A-Za-z0-9_.-]+)", stripped)
                if m:
                    found.add(m.group(1).lower().replace("_", "-"))
        except OSError:
            pass
    return found


def _load_workspace_venv_packages(workspace_root: Path) -> tuple[bool, set[str]]:
    """Inspect workspace-local virtualenv (.venv/venv/env) site-packages if present."""
    site_dirs: list[Path] = []
    has_venv = False
    for venv_name in (".venv", "venv", "env"):
        vdir = workspace_root / venv_name
        if not vdir.is_dir():
            continue
        candidates = list(vdir.glob("lib/python*/site-packages")) + list(vdir.glob("Lib/site-packages"))
        if (vdir / "pyvenv.cfg").is_file() or candidates:
            has_venv = True
            for sp in candidates:
                if sp.is_dir():
                    site_dirs.append(sp)

    if not has_venv:
        return False, set()

    pkgs: set[str] = set()
    for sp in site_dirs:
        try:
            entries = list(sp.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir() and entry.name.endswith(".dist-info"):
                meta = entry / "METADATA"
                if meta.is_file():
                    try:
                        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
                            if line.lower().startswith("name:"):
                                dist_name = line.split(":", 1)[1].strip().lower()
                                if dist_name:
                                    pkgs.add(dist_name)
                                    pkgs.add(dist_name.replace("_", "-"))
                                break
                            if not line.strip():
                                break
                    except OSError:
                        pass
                top_level = entry / "top_level.txt"
                if top_level.is_file():
                    try:
                        for tl in top_level.read_text(encoding="utf-8", errors="replace").splitlines():
                            tname = tl.strip().lower()
                            if tname:
                                pkgs.add(tname)
                                pkgs.add(tname.replace("_", "-"))
                    except OSError:
                        pass
            elif entry.is_dir() and (entry / "__init__.py").is_file():
                pkgs.add(entry.name.lower())
                pkgs.add(entry.name.lower().replace("_", "-"))
            elif entry.is_file() and entry.suffix == ".py":
                pkgs.add(entry.stem.lower())
                pkgs.add(entry.stem.lower().replace("_", "-"))

    return True, pkgs


def _load_cargo_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    cargo_toml = workspace_root / "Cargo.toml"
    if not cargo_toml.is_file():
        return found
    try:
        data = tomllib.loads(cargo_toml.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return found

    def collect_table(tbl: object) -> None:
        if isinstance(tbl, dict):
            for name in tbl.keys():
                if isinstance(name, str) and name.strip():
                    low = name.strip().lower()
                    found.add(low)
                    found.add(low.replace("_", "-"))

    for sec in ("dependencies", "dev-dependencies", "build-dependencies"):
        collect_table(data.get(sec))

    ws_sec = data.get("workspace")
    if isinstance(ws_sec, dict):
        collect_table(ws_sec.get("dependencies"))

    target_sec = data.get("target")
    if isinstance(target_sec, dict):
        for cfg in target_sec.values():
            if isinstance(cfg, dict):
                for sec in ("dependencies", "dev-dependencies", "build-dependencies"):
                    collect_table(cfg.get(sec))

    return found


def _load_go_modules(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    gomod = workspace_root / "go.mod"
    if not gomod.is_file():
        return found
    try:
        lines = gomod.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found

    def add_mod(mod_path: str) -> None:
        mod = mod_path.strip().strip('"').lower()
        if not mod:
            return
        found.add(mod)
        parts = [p for p in mod.split("/") if p]
        if parts:
            last = parts[-1]
            if re.match(r"^v\d+$", last) and len(parts) >= 2:
                found.add(parts[-2])
            else:
                found.add(last)

    in_require_block = False
    for line in lines:
        no_comment = line.split("//", 1)[0].strip()
        if not no_comment:
            continue
        if in_require_block:
            if no_comment.startswith(")"):
                in_require_block = False
                continue
            tok = no_comment.split()[0]
            add_mod(tok)
            continue
        if no_comment.startswith("require ("):
            in_require_block = True
            continue
        if no_comment.startswith("require "):
            rest = no_comment[len("require ") :].strip()
            if rest and not rest.startswith("("):
                add_mod(rest.split()[0])
    return found


def _load_gemfile_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    gemfile = workspace_root / "Gemfile"
    if not gemfile.is_file():
        return found
    try:
        text = gemfile.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return found
    for m in re.finditer(r"""^\s*gem\s+['"]([^'"]+)['"]""", text, re.M):
        found.add(m.group(1).strip().lower())
    return found


def _load_composer_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    data = _load_json_file(workspace_root / "composer.json")
    for sec in ("require", "require-dev"):
        table = data.get(sec)
        if isinstance(table, dict):
            for name in table.keys():
                if isinstance(name, str):
                    low = name.strip().lower()
                    if low != "php" and not low.startswith("ext-"):
                        found.add(low)
                        if "/" in low:
                            found.add(low.split("/", 1)[1])
    return found


def _load_jvm_packages(workspace_root: Path) -> set[str]:
    found: set[str] = set()
    pom = workspace_root / "pom.xml"
    if pom.is_file():
        try:
            root_el = ET.fromstring(pom.read_text(encoding="utf-8", errors="replace"))
            for elem in root_el.iter():
                if elem.tag.split("}")[-1] == "dependency":
                    group_id = ""
                    artifact_id = ""
                    for child in elem:
                        tag = child.tag.split("}")[-1]
                        if tag == "groupId" and child.text:
                            group_id = child.text.strip().lower()
                        elif tag == "artifactId" and child.text:
                            artifact_id = child.text.strip().lower()
                    if artifact_id:
                        found.add(artifact_id)
                        if group_id:
                            found.add(f"{group_id}:{artifact_id}")
        except (OSError, ET.ParseError):
            pass

    for gname in ("build.gradle", "build.gradle.kts"):
        gf = workspace_root / gname
        if not gf.is_file():
            continue
        try:
            text = gf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for m in re.finditer(
            r"""['"]([A-Za-z0-9_.-]+):([A-Za-z0-9_.-]+)(?::[^'"]+)?['"]""",
            text,
        ):
            grp = m.group(1).lower()
            art = m.group(2).lower()
            found.add(art)
            found.add(f"{grp}:{art}")

    return found


def _load_makefile_targets(workspace_root: Path) -> set[str]:
    root = workspace_root.resolve()
    targets: set[str] = set()
    visited: set[Path] = set()

    def parse_makefile(mf: Path) -> None:
        try:
            resolved = mf.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            return
        if resolved in visited or not resolved.is_file():
            return
        visited.add(resolved)

        try:
            lines = resolved.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return

        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue

            inc_m = re.match(r"^-?include\s+(.+)$", stripped)
            if inc_m:
                for inc_tok in inc_m.group(1).split():
                    if "$" not in inc_tok:
                        parse_makefile(root / inc_tok)
                continue

            if line.startswith(("\t", " ")):
                continue

            m = re.match(r"^([^:=\t#]+?)\s*:(?!=)(.*)$", line)
            if not m:
                continue
            lhs = m.group(1).strip()
            rhs = m.group(2).strip()
            if lhs == ".PHONY":
                for tok in rhs.split():
                    if re.match(r"^[A-Za-z0-9_.-]+$", tok) and not tok.startswith("."):
                        targets.add(tok)
                continue

            for tok in lhs.split():
                if re.match(r"^[A-Za-z0-9_.-]+$", tok) and not tok.startswith("."):
                    targets.add(tok)

    for name in ("Makefile", "makefile", "GNUmakefile"):
        parse_makefile(root / name)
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


def _first_existing_manifest(workspace_root: Path) -> str | None:
    for fname in (
        "pyproject.toml",
        "requirements.txt",
        "package.json",
        "Cargo.toml",
        "go.mod",
        "Gemfile",
        "composer.json",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
    ):
        if (workspace_root / fname).is_file():
            return fname
    return None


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
        check_cmd = f"where {target}" if os.name == "nt" else f"command -v {target}"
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
                suggested_args={"command": check_cmd, "category": "custom"},
            ),
        )

    # Default subtype == "package"
    norm_pkg = target.lower().replace("_", "-")
    low_target = target.lower()

    js_deps = _load_workspace_js_deps(workspace_root)
    py_manifest_deps = _load_pyproject_packages(workspace_root) | _load_requirements_packages(
        workspace_root
    )
    cargo_deps = _load_cargo_packages(workspace_root)
    go_deps = _load_go_modules(workspace_root)
    ruby_deps = _load_gemfile_packages(workspace_root)
    php_deps = _load_composer_packages(workspace_root)
    jvm_deps = _load_jvm_packages(workspace_root)

    py_import_name = target.replace("-", "_")
    is_py_stdlib = py_import_name in sys.stdlib_module_names
    has_venv, venv_pkgs = _load_workspace_venv_packages(workspace_root)
    in_local_venv = False
    py_importable = False

    if has_venv:
        in_local_venv = (
            norm_pkg in venv_pkgs
            or low_target in venv_pkgs
            or py_import_name.lower() in venv_pkgs
            or is_py_stdlib
        )
    else:
        if is_py_stdlib:
            py_importable = True
        elif re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", py_import_name):
            py_importable = importlib.util.find_spec(py_import_name) is not None
        if not py_importable:
            try:
                importlib.metadata.distribution(target)
                py_importable = True
            except (importlib.metadata.PackageNotFoundError, ValueError):
                pass

    node_modules_root = (workspace_root / "node_modules").resolve()
    node_mod_exists = False
    if node_modules_root.is_dir() and target and not Path(target).is_absolute():
        try:
            candidate_mod = (node_modules_root / target).resolve()
            candidate_mod.relative_to(node_modules_root)
            if candidate_mod != node_modules_root:
                node_mod_exists = candidate_mod.exists()
        except (ValueError, OSError):
            node_mod_exists = False

    in_other_manifests = (
        low_target in cargo_deps
        or norm_pkg in cargo_deps
        or low_target in go_deps
        or low_target in ruby_deps
        or low_target in php_deps
        or low_target in jvm_deps
    )

    if (
        low_target in js_deps
        or norm_pkg in py_manifest_deps
        or in_local_venv
        or py_importable
        or node_mod_exists
        or in_other_manifests
    ):
        return (
            Finding(
                dimension="env_dependency",
                status=FindingStatus.PASS,
                code="PACKAGE_VERIFIED",
                message=f"Verified package '{target}' exists in local manifests or runtime.",
                claim=claim.to_dict(),
                evidence={
                    "in_package_json": low_target in js_deps,
                    "in_python_manifests": norm_pkg in py_manifest_deps,
                    "in_local_venv": in_local_venv,
                    "python_importable": py_importable,
                    "in_node_modules": node_mod_exists,
                    "in_other_manifests": in_other_manifests,
                },
            ),
            None,
        )

    manifest = _first_existing_manifest(workspace_root)
    rem_tool = "truth_gate_check_references" if manifest else "truth_gate_ledger_status"
    rem_args = {"references": [{"file_path": manifest}]} if manifest else {}
    return (
        Finding(
            dimension="env_dependency",
            status=FindingStatus.FAIL,
            code="MISSING_DEPENDENCY",
            message=(
                f"Package '{target}' was not found in local project manifests "
                f"(package.json, pyproject.toml, requirements, Cargo.toml, go.mod, Gemfile, composer.json, pom/gradle), "
                f"node_modules, or Python runtime."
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
            suggested_tool=rem_tool,
            suggested_args=rem_args,
        ),
    )
