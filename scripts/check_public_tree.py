#!/usr/bin/env python3
"""Pre-commit audit of the public (OSS) working tree.

Run before committing to the public spec-editor repository:

    .venv/bin/python scripts/check_public_tree.py [--fix-list]

It reports, without changing anything:

1. Files git would add/modify (tracked changes + untracked, ignoring
   ignored paths) that look like they must NOT be published: backups,
   generated results, local state, binaries, secrets-looking content.
2. Cyrillic text inside code files (the public repository is English-only;
   Russian is allowed only under Product/, which is private/ignored
   anyway, and in `-ru.yaml` localized methodology data).
3. Paths that should be ignored by .gitignore but are not.
4. Text that names a private plugin (its package, class, directory or
   bundle) or, in documentation, describes features the open-source core
   deliberately does not have.

Exit code 1 when anything is flagged, so it can gate a commit.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CODE_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".css", ".yaml", ".yml", ".json", ".sh", ".toml", ".conf"}
CYRILLIC = re.compile("[\\u0400-\\u04ff]")
SUSPICIOUS_NAMES = re.compile(
    r"(\.bak(-|$)|\.orig$|\.tmp$|\.DS_Store$|\.log$|\.sqlite$|\.db$|\.vsix$|\.tgz$|\.zip$)",
    re.IGNORECASE,
)
# Top-level (anchored) directories holding local state or generated output.
SUSPICIOUS_TOP_DIRS = (
    "test-results/",
    "packages/e2e/runs/",
    "packages/e2e/.fixture/",
    "tasks/",
    "journal/",
    "source/",
    ".spec-editor/",
    "packages/frontend/out/",
    "packages/vscode-extension/dist/",
    "plugins/",
)
# Directory names that are generated wherever they appear.
SUSPICIOUS_ANY_DIRS = ("node_modules/", ".next/", "__pycache__/", ".pytest_cache/")
SECRET_PATTERNS = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}|token\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}|BEGIN (RSA|OPENSSH) PRIVATE KEY)",
    re.IGNORECASE,
)
ALLOWED_CYRILLIC_PREFIXES = ("Product/",)
# Files whose Cyrillic is program data, not comments: the language-detection
# alphabet range and multilingual test fixtures (Russian methodology title,
# YAML repair samples). Reviewed 2026-09-20; extend only with a reason.
ALLOWED_CYRILLIC_FILES = frozenset({
    "src/main.py",
    "tests/test_init_methodology_domain.py",
    "tests/test_yaml_repair.py",
})
# Localised methodology data files are Russian by design.
ALLOWED_CYRILLIC_RE = re.compile(r"^data/methodologies/.*-ru\.ya?ml$")

# The public tree must not name any private plugin: package, class,
# directory or bundle. Extend the alternation when a new private plugin
# appears; the pattern is checked in every text file.
PRIVATE_PLUGIN_NAMES = re.compile(r"(spec_editor_cycle|cycle_plugin|CyclePlugin|plugins/cycle|spec-editor-cycle)")
# Documentation-only check: closed-loop concepts the core does not ship.
# Words with an open-source meaning of their own (a bug "source", the
# export "pipeline", draft->reviewed "promotion") are deliberately absent.
CLOSED_LOOP_TERMS = re.compile(
    r"(breakpoint|gate_decide|gates\.yaml|risk class|incident|promote_change|change request|blast radius|code index|closed loop|implementation team)",
    re.IGNORECASE,
)
DOC_SUFFIXES = {".md"}
DOC_FILES = frozenset({"local.example.yaml", "CHANGELOG.md", "README.md", ".env.example"})
# Documentation that legitimately uses one of the words in an open-source
# sense; reviewed 2026-09-20, extend only with a reason.
ALLOWED_TERM_FILES = frozenset({
    "docs/GUMROAD_PRODUCT_DESCRIPTION.md",  # gitignored marketing text
})
# This script carries the patterns themselves.
SELF = "scripts/check_public_tree.py"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False).stdout


def candidate_files() -> list[str]:
    """Tracked-modified + untracked (not ignored) paths, as git would stage with `git add -A`."""
    out = git("status", "--porcelain=v1", "--untracked-files=all")
    files: list[str] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        status, path = line[:2], line[3:]
        if "->" in path:
            path = path.split("->", 1)[1].strip()
        if status.strip() == "D":
            continue
        files.append(path)
    return files


def main() -> int:
    files = candidate_files()
    flagged: list[tuple[str, str]] = []

    for rel in files:
        p = ROOT / rel
        if SUSPICIOUS_NAMES.search(rel):
            flagged.append((rel, "suspicious name (backup/generated/binary)"))
        if any(rel.startswith(d) for d in SUSPICIOUS_TOP_DIRS) or any(
            f"/{d}" in f"/{rel}" for d in SUSPICIOUS_ANY_DIRS
        ):
            flagged.append((rel, "generated or local state directory"))
        if rel in ("local.yaml", ".env") or rel.endswith("/local.yaml"):
            flagged.append((rel, "local configuration must never be committed"))
        if not p.is_file():
            continue
        if p.stat().st_size > 2_000_000:
            flagged.append((rel, f"large file ({p.stat().st_size // 1024} KiB)"))
        if p.suffix.lower() in CODE_SUFFIXES or rel.endswith(("Makefile", "Dockerfile")):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if CYRILLIC.search(text) and not rel.startswith(ALLOWED_CYRILLIC_PREFIXES) and not ALLOWED_CYRILLIC_RE.match(rel) and rel not in ALLOWED_CYRILLIC_FILES:
                n = sum(1 for line in text.splitlines() if CYRILLIC.search(line))
                flagged.append((rel, f"Cyrillic in code ({n} line(s))"))
            if SECRET_PATTERNS.search(text):
                flagged.append((rel, "looks like a secret"))
            if rel != SELF and not rel.startswith(ALLOWED_CYRILLIC_PREFIXES) and PRIVATE_PLUGIN_NAMES.search(text):
                n = sum(1 for line in text.splitlines() if PRIVATE_PLUGIN_NAMES.search(line))
                flagged.append((rel, f"names a private plugin ({n} line(s))"))
        if (p.suffix.lower() in DOC_SUFFIXES or rel in DOC_FILES) and not rel.startswith(ALLOWED_CYRILLIC_PREFIXES) and rel not in ALLOWED_TERM_FILES:
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hits = [line for line in text.splitlines() if CLOSED_LOOP_TERMS.search(line)]
            if hits:
                flagged.append((rel, f"closed-loop term in docs ({len(hits)} line(s): {hits[0].strip()[:60]!r})"))
            if PRIVATE_PLUGIN_NAMES.search(text):
                n = sum(1 for line in text.splitlines() if PRIVATE_PLUGIN_NAMES.search(line))
                flagged.append((rel, f"names a private plugin ({n} line(s))"))

    if flagged:
        print(f"{len(flagged)} finding(s) in {len(files)} candidate file(s):\n")
        for rel, why in flagged:
            print(f"  {why:48s} {rel}")
        return 1
    print(f"OK: {len(files)} candidate file(s), nothing flagged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
