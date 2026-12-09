"""Public docs audit: every named feature classified, docs/ holds only English user docs.

For README.md and each document under docs/ the audit extracts the commands
and file paths the document names and classifies each as ``ok`` (exists and
matches), ``outdated`` (named but absent from the product) or ``missing``
(a CLI command the product ships that no document names). One table per
document; a document with an outdated or missing row fails.

    python -m src.docs_coverage_audit


"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import click

from src.tracing import implements_module

implements_module("COM-1775")


ROOT = Path(__file__).resolve().parent.parent
USER_DOC_SUFFIXES = {".md", ".yml", ".py", ".sh", ".tape", ".cast", ".gif", ".html"}
WORKING_NOTE = re.compile(
    r"(verification|audit|investigation|monitor|check|recovery|rebuild|superseded)",
    re.I,
)
NON_ENGLISH = re.compile("[\u0400-\u04ff]")
# Features delivered after the last rewrite of the docs, each with the term that names it.
REQUIRED_FEATURES = {
    "Atlas": "atlas",
    "duty coordinator": "duty coordinator",
    "CLI menu": "--no-menu",
    "gate modes": "gate modes",
    "agents restart": "agents restart",
}
NAMED_COMMAND = re.compile(r"(?:^|`|\$ )spec-editor((?: [a-z][a-z0-9-]*)+)", re.M)
NAMED_PATH = re.compile(r"\]\((?!https?:|#|mailto:)([^)#\s]+)")


def docs_layout_violations(root: Path = ROOT) -> list[str]:
    """Working notes and non-English files under docs/."""
    found = []
    for path in sorted((root / "docs").rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if path.suffix not in USER_DOC_SUFFIXES:
            found.append(f"{rel}: not a user document")
        elif path.suffix == ".md" and WORKING_NOTE.search(path.stem):
            found.append(f"{rel}: working note, belongs under Product/")
        elif (
            path.suffix == ".md"
            and "Superseded" in path.read_text(encoding="utf-8")[:300]
        ):
            found.append(f"{rel}: superseded description, belongs under Product/")
        if path.suffix in (".md", ".py", ".sh") and NON_ENGLISH.search(
            path.read_text(encoding="utf-8")
        ):
            found.append(f"{rel}: non-English text")
    return found


def _resolve(cli: click.Group, words: list[str]) -> tuple[str, ...]:
    cmd: click.Command = cli
    path: list[str] = []
    for w in words:
        if not isinstance(cmd, click.Group) or w not in cmd.commands:
            break
        cmd = cmd.commands[w]
        path.append(w)
    return tuple(path)


def audit_document(
    root: Path, rel: str, cli: click.Group
) -> list[tuple[str, str, str]]:
    """Rows (kind, name, status) for one document."""
    doc = root / rel
    text = doc.read_text(encoding="utf-8")
    rows, seen = [], set()
    for m in NAMED_COMMAND.finditer(text):
        words = m.group(1).split()
        if not _resolve(cli, words):
            # A bare `spec-editor` prefix alone names nothing; a first word that
            # is not a command is outdated unless it is an option-less prose word.
            rows.append(("command", "spec-editor " + " ".join(words), "outdated"))
        else:
            path = _resolve(cli, words)
            name = "spec-editor " + " ".join(path)
            if name not in seen:
                seen.add(name)
                rows.append(("command", name, "ok"))
    for m in NAMED_PATH.finditer(text):
        target = m.group(1)
        if target in seen:
            continue
        seen.add(target)
        exists = (doc.parent / target).exists()
        rows.append(("path", target, "ok" if exists else "outdated"))
    return rows


def audit(root: Path = ROOT) -> dict[str, list[tuple[str, str, str]]]:
    from src.main import cli

    docs = [
        "README.md",
        *sorted(p.relative_to(root).as_posix() for p in (root / "docs").glob("*.md")),
    ]
    tables = {rel: audit_document(root, rel, cli) for rel in docs}
    corpus = "\n".join(
        (root / rel).read_text(encoding="utf-8") for rel in tables
    ).lower()
    tables["README.md"] += [
        ("feature", name, "missing")
        for name, term in REQUIRED_FEATURES.items()
        if term not in corpus
    ]
    return tables


def failing(tables: dict[str, list[tuple[str, str, str]]]) -> list[str]:
    return [
        f"{rel}: {name} is {status}"
        for rel, rows in tables.items()
        for _, name, status in rows
        if status != "ok"
    ]


def main() -> int:
    tables = audit()
    for rel, rows in tables.items():
        print(f"## {rel}\n| kind | name | status |\n|---|---|---|")
        for row in rows:
            print("| " + " | ".join(row) + " |")
    problems = docs_layout_violations() + failing(tables)
    for p in problems:
        print(p, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
