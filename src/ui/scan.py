"""Static scan of the interface label sources for language consistency.



``src/ui/checks.py`` answers the question "do these labels mix languages?";
this module is what asks it about *this* repository, so the answer can be a
build result instead of a call somebody has to remember to make. It reads the
declarative label sources — every ``ui-presentation.json`` under the packages
and plugins of the monorepo, which is where ``config/uiPresentation.ts`` says
a view's captions live — and runs :func:`ui_language_consistency` over them.

Two things are stripped before a label is classified, because neither is an
interface word:

- ``{placeholder}`` substitutions (``«{source}» did not answer within {seconds} s.``),
  which carry a value, not a caption;
- the terms the label source itself declares under ``technicalTerms``: names
  of things in the model or in the tooling (``implements``, ``tested_by``,
  ``list_all_elements``), which are spelled the same in every interface
  language. The list lives next to the labels so it is reviewed with them.

Deterministic and offline: it reads committed files and nothing else, so CI
and a laptop give the same verdict. Fails closed — a label source that does
not parse, or no label source at all, is a non-zero exit rather than a scan
that quietly checks nothing.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from src.tracing import implements_module
from src.ui.checks import LanguageViolation, ui_language_consistency

implements_module("REQ-055")


__all__ = [
    "LABEL_SOURCE_NAME",
    "SCAN_ROOTS",
    "ScanError",
    "collect_labels",
    "find_label_sources",
    "main",
    "normalize_label",
    "scan",
]

#: The declarative label source of a package: its presentation config.
LABEL_SOURCE_NAME = "ui-presentation.json"

#: Where label sources are looked for, relative to the repository root.
SCAN_ROOTS = ("packages", "plugins")

_SKIP_DIRS = frozenset(
    {"node_modules", "out", "dist", "build", "coverage", ".next", ".git"}
)

_PLACEHOLDER = re.compile(r"\{[^{}]*\}")

#: How many labels of one violation the CLI prints before summarizing.
_SAMPLE_LABELS = 10


class ScanError(RuntimeError):
    """A label source could not be read — the scan cannot judge the tree."""


def find_label_sources(root: Path) -> list[Path]:
    """Every presentation config under ``root``, in a stable order."""
    found: list[Path] = []
    for scan_root in SCAN_ROOTS:
        base = root / scan_root
        if not base.is_dir():
            continue
        for path in base.rglob(LABEL_SOURCE_NAME):
            if _SKIP_DIRS.isdisjoint(path.parts):
                found.append(path)
    return sorted(found)


def normalize_label(text: str, technical_terms: tuple[str, ...] = ()) -> str:
    """Drop placeholders and declared technical terms from a label."""
    cleaned = _PLACEHOLDER.sub(" ", text)
    for term in technical_terms:
        if not term:
            continue
        cleaned = re.sub(
            rf"(?<![0-9A-Za-z_]){re.escape(term)}(?![0-9A-Za-z_])",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def collect_labels(root: Path) -> dict[str, list[dict[str, str]]]:
    """Read every label source under ``root`` into ``screen -> labels``.

    A screen is one section of one label source (``<path>:strings``,
    ``<path>:legends/traceMap``): the shared string table has to be
    single-language as a whole, and each legend is read as its own screen.
    The label's key travels along as its ``control``, so two sources naming
    the same control in different languages are reported as comparable
    controls labelled inconsistently.
    """
    labels_by_screen: dict[str, list[dict[str, str]]] = {}
    for path in find_label_sources(root):
        data = _load(path)
        name = path.relative_to(root).as_posix()
        terms = _technical_terms(path, data)
        for screen, labels in _sections(path, name, data):
            labels_by_screen[screen] = [
                {"control": control, "label": normalize_label(text, terms)}
                for control, text in labels
            ]
    return labels_by_screen


def scan(root: Path) -> list[LanguageViolation]:
    """Language violations across the label sources of the tree at ``root``."""
    labels_by_screen = collect_labels(root)
    if not labels_by_screen:
        raise ScanError(
            f"no interface label source found: expected at least one "
            f"{LABEL_SOURCE_NAME} under {'/, '.join(SCAN_ROOTS)}/"
        )
    return ui_language_consistency(labels_by_screen)


def main(argv: list[str] | None = None) -> int:
    """Run the scan over ``argv[0]`` (default: the current directory)."""
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(args[0] if args else ".").resolve()

    try:
        violations = scan(root)
    except ScanError as exc:
        print(f"UI language scan: {exc}", file=sys.stderr)
        return 2

    sources = find_label_sources(root)
    if violations:
        print(
            f"UI language scan: {len(violations)} violation(s) of REQ-055 "
            f"across {len(sources)} label source(s)",
            file=sys.stderr,
        )
        for violation in violations:
            screens = ", ".join(violation.screens)
            print(f"  [{violation.kind}] {screens}", file=sys.stderr)
            print(f"    {violation.message}", file=sys.stderr)
            # A mixed screen names every label it holds; print a bounded
            # sample, so the log stays readable on a screen with a long
            # string table.
            for label in violation.labels[:_SAMPLE_LABELS]:
                print(f"      · {label!r}", file=sys.stderr)
            hidden = len(violation.labels) - _SAMPLE_LABELS
            if hidden > 0:
                print(f"      · … and {hidden} more label(s)", file=sys.stderr)
        return 1

    labels = sum(len(items) for items in collect_labels(root).values())
    print(
        f"UI language scan: {labels} labels in {len(sources)} label source(s), "
        f"one interface language per screen, no comparable controls disagreeing"
    )
    return 0


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ScanError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ScanError(f"{path}: expected an object at the top level")
    return data


def _technical_terms(path: Path, data: dict[str, Any]) -> tuple[str, ...]:
    raw = data.get("technicalTerms", [])
    if not isinstance(raw, list) or any(not isinstance(term, str) for term in raw):
        raise ScanError(f"{path}: technicalTerms must be a list of strings")
    # Longest first, so a term that contains another is stripped whole.
    return tuple(
        sorted((term.strip() for term in raw if term.strip()), key=len, reverse=True)
    )


def _sections(
    path: Path, name: str, data: dict[str, Any]
) -> list[tuple[str, list[tuple[str, str]]]]:
    """The screens of one label source: the string table and each legend."""
    sections: list[tuple[str, list[tuple[str, str]]]] = []

    strings = data.get("strings", {})
    if not isinstance(strings, dict):
        raise ScanError(f"{path}: strings must be an object")
    sections.append(
        (
            f"{name}:strings",
            [(key, value) for key, value in strings.items() if isinstance(value, str)],
        )
    )

    legends = data.get("legends", {})
    if not isinstance(legends, dict):
        raise ScanError(f"{path}: legends must be an object")
    for view, legend in sorted(legends.items()):
        entries = legend.get("entries", []) if isinstance(legend, dict) else []
        if not isinstance(entries, list):
            raise ScanError(f"{path}: legends.{view}.entries must be a list")
        sections.append(
            (
                f"{name}:legends/{view}",
                [
                    (str(entry.get("key", "")), entry["label"])
                    for entry in entries
                    if isinstance(entry, dict) and isinstance(entry.get("label"), str)
                ],
            )
        )
    return sections


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main())
