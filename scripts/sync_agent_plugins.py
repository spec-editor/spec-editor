#!/usr/bin/env python3
"""Synchronize skills and version pins across agent plugin packages.

Keeps ``plugin-skills/`` and ``VERSION`` as the single source of truth for:
- Root Claude Code plugin (``.claude-plugin/plugin.json``, ``.mcp.json``)
- Directory Claude Code plugin (``packages/claude-plugin/``)
- Community Directory Claude Code plugin (``packages/claude-directory-plugin/``)
- Antigravity plugin (``packages/antigravity-plugin/``)
- DeepSeek Harness plugin (``packages/dsh-plugin/``)

Usage::

    python scripts/sync_agent_plugins.py [--project-path .] [--check]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

_PIN_PATTERN = re.compile(r"spec-editor==[^\s'\"]+")


@dataclass(frozen=True)
class SyncResult:
    changed: tuple[Path, ...]

    @property
    def in_sync(self) -> bool:
        return not self.changed


def _read_versions(project: Path) -> tuple[str, str]:
    raw = (project / "VERSION").read_text(encoding="utf-8").strip()
    parts = raw.split(".")
    if len(parts) == 2 and all(p.isdigit() for p in parts):
        semver = f"{parts[0]}.{parts[1]}.0"
    else:
        semver = raw
    return raw, semver


def _sync_text(path: Path, new_text: str, *, check: bool, changed: list[Path]) -> None:
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    if current == new_text:
        return
    changed.append(path)
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new_text, encoding="utf-8")


def _sync_bytes(path: Path, data: bytes, *, check: bool, changed: list[Path]) -> None:
    current = path.read_bytes() if path.is_file() else None
    if current == data:
        return
    changed.append(path)
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _sync_skills_dir(
    src_dir: Path, dst_dir: Path, *, check: bool, changed: list[Path]
) -> None:
    src_files = {
        p.relative_to(src_dir): p.read_bytes()
        for p in sorted(src_dir.rglob("*"))
        if p.is_file()
    }
    dst_files = (
        {p.relative_to(dst_dir) for p in sorted(dst_dir.rglob("*")) if p.is_file()}
        if dst_dir.is_dir()
        else set()
    )
    for rel, data in src_files.items():
        _sync_bytes(dst_dir / rel, data, check=check, changed=changed)
    for stale_rel in sorted(dst_files - set(src_files)):
        stale_path = dst_dir / stale_rel
        changed.append(stale_path)
        if not check:
            stale_path.unlink()
            for parent in stale_path.parents:
                if parent == dst_dir or not parent.is_dir():
                    break
                if not any(parent.iterdir()):
                    parent.rmdir()


def _sync_json_version(
    path: Path, version: str, *, check: bool, changed: list[Path]
) -> None:
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != version:
        data["version"] = version
        _sync_text(
            path, json.dumps(data, indent=2) + "\n", check=check, changed=changed
        )


def _sync_mcp_pin(
    path: Path, pin_version: str, *, check: bool, changed: list[Path]
) -> None:
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    updated = _PIN_PATTERN.sub(f"spec-editor=={pin_version}", text)
    if updated != text:
        _sync_text(path, updated, check=check, changed=changed)


def sync_agent_plugins(project_path: Path, *, check: bool = False) -> SyncResult:
    """Sync skill bundles and version pins across all three plugin packages."""
    project = Path(project_path).resolve()
    pin_version, semver = _read_versions(project)
    changed: list[Path] = []

    skills_src = project / "plugin-skills"
    if not skills_src.is_dir():
        raise FileNotFoundError(f"Canonical skills folder not found: {skills_src}")

    for rel_dst in (
        Path("packages/claude-plugin/skills"),
        Path("packages/claude-directory-plugin/skills"),
        Path("packages/antigravity-plugin/skills"),
        Path("packages/dsh-plugin/skills"),
    ):
        _sync_skills_dir(skills_src, project / rel_dst, check=check, changed=changed)

    # Claude Code root plugin
    _sync_json_version(
        project / ".claude-plugin/plugin.json", semver, check=check, changed=changed
    )
    _sync_mcp_pin(project / ".mcp.json", pin_version, check=check, changed=changed)

    # Claude Code directory plugin (packages/claude-plugin)
    _sync_json_version(
        project / "packages/claude-plugin/.claude-plugin/plugin.json",
        semver,
        check=check,
        changed=changed,
    )
    _sync_mcp_pin(
        project / "packages/claude-plugin/pyproject.toml",
        pin_version,
        check=check,
        changed=changed,
    )

    # Claude Code community directory plugin (packages/claude-directory-plugin)
    _sync_json_version(
        project / "packages/claude-directory-plugin/.claude-plugin/plugin.json",
        semver,
        check=check,
        changed=changed,
    )

    # Antigravity plugin
    agy_manifest = project / "packages/antigravity-plugin/plugin.json"
    if agy_manifest.is_file():
        agy_data = json.loads(agy_manifest.read_text(encoding="utf-8"))
        if "version" in agy_data and agy_data.get("version") != semver:
            agy_data["version"] = semver
            _sync_text(
                agy_manifest,
                json.dumps(agy_data, indent=2) + "\n",
                check=check,
                changed=changed,
            )
    _sync_mcp_pin(
        project / "packages/antigravity-plugin/mcp_config.json",
        pin_version,
        check=check,
        changed=changed,
    )

    # DeepSeek Harness plugin
    _sync_json_version(
        project / "packages/dsh-plugin/package.json",
        semver,
        check=check,
        changed=changed,
    )
    dsh_patch = project / "packages/dsh-plugin/cordis.patch.yml"
    if dsh_patch.is_file():
        text = dsh_patch.read_text(encoding="utf-8")
        # Ensure YAML parses cleanly before rewriting version pins.
        yaml.safe_load(text)
        updated = _PIN_PATTERN.sub(f"spec-editor=={pin_version}", text)
        _sync_text(dsh_patch, updated, check=check, changed=changed)

    return SyncResult(changed=tuple(changed))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync skills and version pins across agent plugins."
    )
    parser.add_argument(
        "--project-path", default=".", help="Repository root (default: .)"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero if any plugin file is out of sync",
    )
    args = parser.parse_args(argv)

    result = sync_agent_plugins(Path(args.project_path), check=args.check)
    if args.check:
        if not result.in_sync:
            for p in result.changed:
                print(f"OUT OF SYNC: {p}", file=sys.stderr)
            return 1
        print("Agent plugins are in sync.")
        return 0
    if result.changed:
        for p in result.changed:
            print(f"SYNCED: {p}")
    else:
        print("Agent plugins already up to date.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
