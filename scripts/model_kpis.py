#!/usr/bin/env python3
"""Compatibility wrapper around ``spec-editor stats kpis`` (``src.journal.kpis``).

Usage::

    .venv/bin/python scripts/model_kpis.py --since-hours 24
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.journal.kpis import (  # noqa: E402, F401
    _format_table,
    _iter_kpi_events,
    _open_storage,
    collect_all_kpis,
    collect_hermes_adaptives_kpis,
    collect_hygiene_kpis,
    collect_learning_loop_kpis,
    collect_trace_closure_kpis,
    format_all_kpis,
    format_hermes_adaptives_table,
    format_hygiene_table,
    format_learning_loop_table,
    format_trace_closure_table,
)
from src.journal.kpis import (  # noqa: E402
    collect_model_kpis as _collect_model_kpis,
)


def collect_model_kpis(
    project_path: Path,
    *,
    since_hours: float = 24.0,
) -> list[dict]:
    """Delegate to ``src.journal.kpis.collect_model_kpis`` using module ``_iter_kpi_events``."""
    return _collect_model_kpis(
        project_path, since_hours=since_hours, events_iter=_iter_kpi_events
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Per-model coding KPI summary (alias for `spec-editor stats kpis`)"
    )
    parser.add_argument("--project-path", default=".", help="Project root (default: .)")
    parser.add_argument(
        "--since-hours",
        type=float,
        default=24.0,
        help="Lookback window in hours (default: 24)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON output instead of Markdown table",
    )
    args = parser.parse_args(argv)

    project = Path(args.project_path).resolve()
    storage = _open_storage(project)
    payload = {
        "since_hours": args.since_hours,
        "models": collect_model_kpis(project, since_hours=args.since_hours),
        "learning_loop": collect_learning_loop_kpis(
            project, since_hours=args.since_hours
        ),
        "hermes_adaptives": collect_hermes_adaptives_kpis(
            project, since_hours=args.since_hours, storage=storage
        ),
        "hygiene": collect_hygiene_kpis(
            project, since_hours=args.since_hours, storage=storage
        ),
        "trace_closure": collect_trace_closure_kpis(
            project, since_hours=args.since_hours, storage=storage
        ),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(format_all_kpis(payload, project_path=project))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
