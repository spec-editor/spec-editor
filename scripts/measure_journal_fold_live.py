"""Live measurement of the server start-up on a 1 GB journal that has a snapshot.

Builds a project in a temp directory with a ~1 GB fixture journal, persists the
projection snapshots once, then starts a real server process and checks:

* ``/capabilities`` answers HTTP 200 within 60 s of process start;
* over three consecutive restarts, the ``journal_fold`` start-up phase reported
  in the journal (``server/starting``) stays under 30 s each time.

    .venv/bin/python scripts/measure_journal_fold_live.py [--bytes N] [--keep]

Exit code 0 when every check passed, 1 otherwise.

@implements COM-990
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
from http.client import HTTPConnection
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

BIND_BUDGET_S = 60.0
FOLD_BUDGET_MS = 30_000
RESTARTS = 3
FIXTURE_BYTES = 1 << 30


def build_fixture(project: Path, size_bytes: int) -> int:
    """Create a project whose journal is about ``size_bytes``; return the rows."""
    from src.journal import store
    from src.journal.models import JournalEvent, now_ts

    (project / "aspects").mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "data" / "methodologies" / "waterfall.yaml",
        project / "methodology.yaml",
    )
    (project / "project.yaml").write_text("key: journal-fold-live\n", encoding="utf-8")
    conn = store.connect(project)
    if conn is None:
        raise RuntimeError("journal store unavailable")
    template = JournalEvent(
        seq=1,
        ts=now_ts(),
        kind="element/changed",
        elements=["COM-1"],
        payload={"pad": "x" * 1000},
    )
    rows = max(1, size_bytes // len(template.model_dump_json()))
    start = (store.last_seq(project) or 0) + 1
    conn.execute("BEGIN")
    for lo in range(start, start + rows, 50_000):
        conn.executemany(
            "INSERT INTO journal_events (seq, ts, data) VALUES (?, ?, ?)",
            (
                (
                    s,
                    template.ts,
                    template.model_copy(update={"seq": s}).model_dump_json(),
                )
                for s in range(lo, min(lo + 50_000, start + rows))
            ),
        )
    conn.execute("COMMIT")
    conn.close()
    return rows


def wait_capabilities(port: int) -> tuple[int | None, float]:
    """Poll /capabilities until it answers; return (status, seconds waited)."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < BIND_BUDGET_S:
        try:
            c = HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/capabilities")
            r = c.getresponse()
            r.read()
            c.close()
            return r.status, time.monotonic() - t0
        except OSError:
            time.sleep(0.3)
    return None, time.monotonic() - t0


def fold_durations_ms(project: Path, min_seq: int) -> list[float]:
    from src.journal.reader import JournalReader

    return [
        float(e.payload["duration_s"]) * 1000
        for e in JournalReader(project).iter_events(
            kinds=["server/starting"], min_seq=min_seq
        )
        if e.payload.get("phase") == "journal_fold"
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--bytes", type=int, default=FIXTURE_BYTES)
    parser.add_argument("--keep", action="store_true", help="keep the temp project")
    args = parser.parse_args()

    from src.journal import store
    from src.mcp.server import restore_projections_on_start
    from tests.installation_isolation import allocate_worker_port, start_mcp_http

    root = Path(tempfile.mkdtemp(prefix="journal-fold-live-"))
    project = root / "proj"
    failures: list[str] = []
    try:
        rows = build_fixture(project, args.bytes)
        print(f"fixture: {rows} events, ~{args.bytes >> 20} MB at {project}")
        restore_projections_on_start(project)  # persists the snapshots

        for n in range(1, RESTARTS + 1):
            before = store.last_seq(project) or 0
            port = allocate_worker_port()
            proc = start_mcp_http(project, port)
            try:
                status, waited = wait_capabilities(port)
                folds = fold_durations_ms(project, before + 1)
            finally:
                proc.terminate()
                proc.wait(timeout=15)
            fold = max(folds) if folds else None
            print(
                f"restart {n}: /capabilities={status} after {waited:.1f}s, "
                f"journal_fold={fold} ms"
            )
            if status != 200:
                failures.append(f"restart {n}: no 200 within {BIND_BUDGET_S}s")
            if fold is None:
                failures.append(f"restart {n}: no journal_fold report")
            elif fold >= FOLD_BUDGET_MS:
                failures.append(f"restart {n}: journal_fold {fold} ms >= budget")
    finally:
        if args.keep:
            print(f"kept {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    for line in failures:
        print("FAIL:", line)
    print("OK" if not failures else "FAILED")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
