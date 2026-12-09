"""Guard: code must not carry @implements on sources SRC-007/008/011/013."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = re.compile(r"@implements\b[^\n]*?\bSRC-0(?:07|08|11|13)\b")
SKIP_DIRS = {"node_modules", ".git", ".next", "__pycache__", ".venv"}
SUFFIXES = {".py", ".ts", ".tsx"}


def test_no_implements_on_removed_sources() -> None:
    offenders = []
    for base in ("src", "tests", "packages", "cloud-proxy"):
        for path in (ROOT / base).rglob("*"):
            if path.suffix not in SUFFIXES or SKIP_DIRS & set(path.parts):
                continue
            if path == Path(__file__).resolve():
                continue
            for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                if FORBIDDEN.search(line):
                    offenders.append(f"{path.relative_to(ROOT)}:{n}")
    assert not offenders, offenders
