"""Release check: wall time of the first sweep's projection reads on a candidate.

    .venv/bin/python scripts/release_check_first_sweep.py --candidate <project>

Reads every large projection the way a fresh process does and prints the time;
exits 1 when it is over 120 s. Run it after migrate_projection_tables, so the
reads build nothing and drop nothing.

@implements COM-2225
"""

from __future__ import annotations

import argparse
import sys
import time

from src.journal.projections import (
    LARGE_PROJECTION_KEYS,
    get_merged_projections,
    get_projection,
)

BUDGET_SECONDS = 120.0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--candidate", required=True, help="project dir of the candidate")
    ap.add_argument("--budget-seconds", type=float, default=BUDGET_SECONDS)
    args = ap.parse_args(argv)
    keys = sorted(LARGE_PROJECTION_KEYS & set(get_merged_projections()))
    started = time.perf_counter()
    for key in keys:
        get_projection(args.candidate, key)
    elapsed = time.perf_counter() - started
    ok = elapsed <= args.budget_seconds
    print(
        f"first sweep {elapsed:.1f} s over {len(keys)} projections "
        f"({'ok' if ok else f'OVER {args.budget_seconds:.0f} s'})"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
