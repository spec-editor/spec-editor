"""Write criterion-result.json for the runner Test step.

@implements REQ-321
@implements REQ-408 -- the failure text is built from the FULL job output.

Usage: record_criterion_result.py EXIT_CODE RUN_ID COMMAND < full_output
The output is read as bytes and decoded with errors="replace", so output that
starts or ends inside a multi-byte character never raises.
"""

from __future__ import annotations

import json
import re
import sys

FAILURE_TEXT_LIMIT = 4000
_BLOCK_LINES = 14
_SUMMARY_LINES = 6
_PW_TITLE = re.compile(r"^\s+\d+\) ")
_PY_TITLE = re.compile(r"^_{3,} .+ _{3,}$")
_PY_KEEP = re.compile(r"^(>|E\s|\S+:\d+: )")
_PATH_LIST = re.compile(
    r"^\s*(attachments?:|Error Context:|Trace:|Screenshot:|-\s+\S*test-results[/\\]|\S*test-results[/\\])",
    re.I,
)


def _blocks(lines: list[str]) -> tuple[list[tuple[str, list[str]]], list[str]]:
    blocks: list[tuple[str, list[str]]] = []
    current: tuple[str, list[str]] | None = None
    for line in lines:
        if _PW_TITLE.match(line) or _PY_TITLE.match(line):
            current = (line, [])
            blocks.append(current)
        elif current is not None:
            current[1].append(line)
    return blocks, lines[-_SUMMARY_LINES:]


def _block_text(title: str, body: list[str], max_lines: int) -> str:
    if _PY_TITLE.match(title):
        kept = [line for line in body if _PY_KEEP.match(line)]
    else:
        kept = []
        for line in body:
            if _PATH_LIST.match(line):
                break
            if line.strip():
                kept.append(line)
    return "\n".join([title, *kept[:max_lines]])


def build_failure_text(output: str, limit: int = FAILURE_TEXT_LIMIT) -> str:
    """Each failing test's title and first error lines, within ``limit`` characters."""
    if len(output) <= limit:
        return output
    blocks, summary = _blocks(output.splitlines())
    if not blocks:
        return output[-limit:]
    tail = "\n".join(summary)
    budget = max(limit - len(tail) - 1, 0)
    for max_lines in range(_BLOCK_LINES, -1, -1):
        parts = [_block_text(title, body, max_lines) for title, body in blocks]
        text = "\n".join(parts)
        if len(text) <= budget:
            break
    else:
        share = max(budget // len(parts), 1)
        text = "\n".join(part[:share] for part in parts)
    return (text[:budget] + "\n" + tail)[:limit]


def build_result(exit_code: int, run_id: str, command: str, output: bytes) -> dict:
    return {
        "exit_code": exit_code,
        "run_id": run_id,
        "command": command,
        "output_tail": build_failure_text(output.decode("utf-8", errors="replace")),
    }


def main(argv: list[str]) -> int:
    result = build_result(int(argv[1]), argv[2], argv[3], sys.stdin.buffer.read())
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
