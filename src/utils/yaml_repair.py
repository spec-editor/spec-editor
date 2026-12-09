"""Lenient YAML loading for model output.

Models keep emitting ``key: value with: a colon`` despite prompt rules
(seen live on 2026-09-19 with both DeepSeek and Claude), which PyYAML
rejects with "mapping values are not allowed here". :func:`safe_load_lenient`
first tries a strict parse; on failure it double-quotes the *value* of every
``key: value`` / ``- key: value`` line whose value is a bare scalar
(not already quoted, not a flow collection, not a block indicator, not
another mapping) and tries once more. Anything else (indentation, structure)
is left alone — if the repaired text still fails, the ORIGINAL error is
raised so the caller's retry prompt stays truthful.
"""

from __future__ import annotations

import re

import yaml

_KV_LINE = re.compile(
    r"^(?P<indent>\s*(?:-\s+)?)(?P<key>[A-Za-z_][\w-]*):\s+(?P<value>.*?)\s*$"
)
_LEAVE_ALONE_PREFIX = ("'", '"', "[", "{", "|", ">", "&", "*", "!")


def _needs_quotes(value: str) -> bool:
    if not value or value.startswith(_LEAVE_ALONE_PREFIX):
        return False
    if value in ("null", "~", "true", "false") or re.fullmatch(r"-?\d+(\.\d+)?", value):
        return False
    # A bare scalar that PyYAML would choke on or misread.
    return (": " in value) or value.endswith(":") or (" #" in value)


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def repair_yaml_text(text: str) -> str:
    """Quote bare scalar values that contain YAML-special ``: `` / `` #``."""
    out: list[str] = []
    for line in text.splitlines():
        m = _KV_LINE.match(line)
        if m and _needs_quotes(m.group("value")):
            out.append(
                f"{m.group('indent')}{m.group('key')}: {_quote(m.group('value'))}"
            )
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def safe_load_lenient(text: str):
    """``yaml.safe_load`` with one deterministic repair attempt."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as original:
        repaired = repair_yaml_text(text)
        if repaired == text:
            raise
        try:
            return yaml.safe_load(repaired)
        except yaml.YAMLError:
            raise original from None
