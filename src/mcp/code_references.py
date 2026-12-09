"""Pure extraction of code-location references from an element's text.

A reference is a file path (``src/mcp/validator.py``) or a function/class
name written the way engineers write it in prose (``def foo``, ``class Foo``,
``foo()``, `` `bar_baz` ``). No filesystem access, no LLM: a plain regex scan
over the text handed to it, used by the COM-441 requirement-form check to
decide whether a modules/implementation element points at any place in the
code at all.


"""

from __future__ import annotations

import re

from src.tracing import implements_module

implements_module("COM-441")


#: A path-like token: at least one ``/`` and a recognizable code/config file
#: extension, e.g. ``src/mcp/validator.py`` or ``data/methodologies/_kernel.yaml``.
_PATH_RE = re.compile(
    r"[\w.\-]+(?:/[\w.\-]+)+\.(?:py|ts|tsx|js|jsx|go|java|rb|rs|c|h|cpp|hpp|"
    r"yaml|yml|json|md)\b"
)

#: A named function or class, the way it is written in prose: ``def foo``,
#: ``class Bar``, ``foo()``, or a name in inline code (`` `foo_bar` ``).
_SYMBOL_RE = re.compile(
    r"\b(?:def|class)\s+(\w+)"
    r"|\b(\w+)\s*\("
    r"|`(\w+)`"
)


def extract_code_references(text: str) -> list[str]:
    """Every code-location reference found in ``text``, in the order found.

    Returns file paths and function/class names; an empty list means the
    text names no place in the code at all.
    """
    if not text:
        return []
    references: list[str] = []
    for match in _PATH_RE.finditer(text):
        references.append(match.group(0))
    for match in _SYMBOL_RE.finditer(text):
        name = match.group(1) or match.group(2) or match.group(3)
        if name:
            references.append(name)
    return references
