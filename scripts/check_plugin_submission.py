#!/usr/bin/env python3
"""Offline Claude directory pre-submission check for the plugin folder.

@implements COM-2052
@implements COM-2157

Usage: check_plugin_submission.py [PLUGIN_ROOT]   (default: repository root)

Checks the manifest fields, http://localhost URLs, pinned launchers in
.mcp.json, and binaries, minified code or files over 256 KiB in the plugin
files (.claude-plugin/, .mcp.json and the skills folder). Prints one finding
per line; exits 1 on any finding, 0 otherwise.
"""

import json
import re
import sys
from pathlib import Path

MAX_BYTES = 256 * 1024
MINIFIED_LINE = 1000
REQUIRED_FIELDS = (
    "name",
    "version",
    "description",
    "license",
    "homepage",
    "repository",
)
LAUNCHERS = ("npx", "uvx")
PYTHON_PIN = re.compile(
    r"[a-z0-9][a-z0-9._-]*(?:\[[a-z0-9,._-]+\])?=="
    r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc)[0-9]+)?"
    r"(?:\.post[0-9]+)?(?:\.dev[0-9]+)?(?:\+[a-z0-9._-]+)?",
    re.IGNORECASE,
)
NPM_PIN = re.compile(
    r"(?:@[a-z0-9._-]+/)?[a-z0-9._-]+@[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[a-z0-9.-]+)?(?:\+[a-z0-9.-]+)?",
    re.IGNORECASE,
)


def plugin_files(root: Path, manifest: dict) -> list[Path]:
    paths = [root / ".claude-plugin", root / ".mcp.json"]
    skills = manifest.get("skills")
    if isinstance(skills, str):
        paths.append(root / skills)
    files: list[Path] = []
    for p in paths:
        if p.is_dir():
            files += [f for f in sorted(p.rglob("*")) if f.is_file()]
        elif p.is_file():
            files.append(p)
    return files


def unpinned_launcher(command: str, args: list[str]) -> bool:
    name = Path(command).name
    if name not in LAUNCHERS:
        return True
    if name == "uvx":
        for i, arg in enumerate(args):
            if arg == "--from":
                spec = args[i + 1] if i + 1 < len(args) else ""
                return PYTHON_PIN.fullmatch(spec) is None
            if arg.startswith("--from="):
                return PYTHON_PIN.fullmatch(arg.removeprefix("--from=")) is None
        spec = next((a for a in args if not a.startswith("-")), "")
        return PYTHON_PIN.fullmatch(spec) is None
    spec = next((a for a in args if not a.startswith("-")), "")
    return NPM_PIN.fullmatch(spec) is None


def check(root: Path) -> list[str]:
    findings: list[str] = []
    manifest_path = root / ".claude-plugin" / "plugin.json"
    manifest: dict = {}
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError):
        findings.append(f"{manifest_path.name}: manifest missing or not valid JSON")
    for field in REQUIRED_FIELDS:
        value = manifest.get(field) if isinstance(manifest, dict) else None
        if not isinstance(value, str) or not value.strip():
            findings.append(f"plugin.json: missing manifest field '{field}'")
    if not isinstance(manifest, dict):
        manifest = {}

    for f in plugin_files(root, manifest):
        rel = f.relative_to(root)
        data = f.read_bytes()
        if len(data) > MAX_BYTES:
            findings.append(f"{rel}: file over 256 KiB")
        if b"\0" in data:
            findings.append(f"{rel}: binary file")
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            findings.append(f"{rel}: binary file")
            continue
        if any(len(line) > MINIFIED_LINE for line in text.splitlines()):
            findings.append(f"{rel}: minified code")
        if re.search(r"http://localhost", text, re.IGNORECASE):
            findings.append(f"{rel}: http://localhost URL")

    mcp = root / ".mcp.json"
    if not mcp.is_file():
        findings.append(".mcp.json: missing pinned launcher configuration")
    else:
        try:
            config = json.loads(mcp.read_text())
        except (OSError, ValueError):
            config = None
            findings.append(".mcp.json: not valid JSON")
        servers = config.get("mcpServers") if isinstance(config, dict) else None
        if not isinstance(servers, dict) or not servers:
            findings.append(".mcp.json: mcpServers must be a non-empty object")
            servers = {}
        for sid, cfg in servers.items():
            if not isinstance(cfg, dict):
                findings.append(f".mcp.json: server '{sid}' must be an object")
                continue
            command, args = cfg.get("command"), cfg.get("args")
            if (
                not isinstance(command, str)
                or not isinstance(args, list)
                or not all(isinstance(a, str) for a in args)
                or unpinned_launcher(command, args)
            ):
                findings.append(f".mcp.json: server '{sid}' launcher is not pinned")
    return findings


def main(argv: list[str]) -> int:
    root = Path(argv[1]) if len(argv) > 1 else Path(__file__).resolve().parent.parent
    findings = check(root)
    for line in findings:
        print(line)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
