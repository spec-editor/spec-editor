"""Release check: p95 of the screen-load tools on blue and on the candidate.

    .venv/bin/python scripts/release_check_load_p95.py --blue <project> --candidate <project>

Prints one line per tool and side over the last 30 min; exits 1 when any p95
is over 2 s.

"""

from __future__ import annotations

import argparse
import sys

from src.journal.load_p95 import BUDGET_MS, WINDOW_MINUTES, load_tool_p95
from src.tracing import implements_module

implements_module("REQ-099")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--blue", required=True, help="project dir of the running (blue) server"
    )
    ap.add_argument("--candidate", required=True, help="project dir of the candidate")
    ap.add_argument("--window-minutes", type=int, default=WINDOW_MINUTES)
    args = ap.parse_args(argv)
    failed = False
    for side, path in (("blue", args.blue), ("candidate", args.candidate)):
        for tool, row in load_tool_p95(
            path, window_minutes=args.window_minutes
        ).items():
            p95 = "no calls" if row["p95_ms"] is None else f"{row['p95_ms']:.0f} ms"
            print(
                f"{side:9} {tool:17} p95 {p95} over {row['calls']} calls "
                f"({'ok' if row['ok'] else f'OVER {BUDGET_MS:.0f} ms'})"
            )
            failed = failed or not row["ok"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
