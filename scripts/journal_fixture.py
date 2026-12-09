#!/usr/bin/env python3
"""Rebuild a sampled journal fixture from a live ``runtime/events.db``.

Copies the database, keeps only the last ``--keep`` journal events (300,000 by
default) by sequence number and saves the sample next to the live element tree:

    python scripts/journal_fixture.py --copy runtime/events.db --out /tmp/fixture

If the journal has fewer events, all are retained. Sequence numbers, event
payloads, metadata, indexes and triggers are preserved. ``--keep`` changes the
sample size; ``--tree`` selects an element tree outside the source project.

The output directory is a project root: ``runtime/events.db`` (trimmed) and
the element tree (``aspects/``) copied beside it. The output must not exist.
The source database is opened read-only; only the copy is trimmed and compacted.
The database snapshot includes committed WAL events; the tree is copied
separately, so pause model edits if an identical point-in-time tree is needed.

@implements COM-1657
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

DEFAULT_KEEP = 300_000


def build_fixture(
    src_db: Path, out: Path, keep: int = DEFAULT_KEEP, tree: Path | None = None
) -> int:
    """Create a new sample under ``out``; return the number of events kept.

    All trimming happens on the copy. Publish the directory only after both
    the database and the element tree have been copied successfully.

    @implements COM-1657
    """
    if keep <= 0:
        raise ValueError("keep must be a positive number of events")
    src_db = Path(src_db).resolve()
    out = Path(out).absolute()
    if not src_db.is_file():
        raise FileNotFoundError(src_db)
    tree = (
        Path(tree) if tree is not None else src_db.parent.parent / "aspects"
    ).resolve()
    if not tree.is_dir():
        raise NotADirectoryError(tree)
    # A dangling symlink is an existing destination even though exists() is
    # false. Resolve aliases as well before checking for an existing target.
    resolved_out = out.resolve()
    if out.is_symlink() or resolved_out.exists():
        raise FileExistsError(f"output already exists: {out}")
    out = resolved_out
    if out.is_relative_to(tree):
        raise ValueError("output must be outside the source element tree")

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".journal-fixture-", dir=out.parent) as tmp:
        sample = Path(tmp) / "sample"
        runtime = sample / "runtime"
        runtime.mkdir(parents=True)
        dst_db = runtime / "events.db"
        # A plain file copy would miss committed events still in the WAL.
        with closing(sqlite3.connect(src_db.as_uri() + "?mode=ro", uri=True)) as src:
            with closing(sqlite3.connect(dst_db)) as dst:
                src.backup(dst, pages=256)
                with dst:
                    # The element-index deletion trigger filters by seq; its
                    # primary key starts with element_id. Index seq while trimming
                    # to avoid a full side-table scan for every deleted event.
                    dst.execute(
                        "CREATE INDEX fixture_element_seq ON journal_event_elements(seq)"
                    )
                    dst.execute(
                        "DELETE FROM journal_events WHERE seq < "
                        "(SELECT seq FROM journal_events ORDER BY seq DESC LIMIT 1 OFFSET ?)",
                        (keep - 1,),
                    )
                    dst.execute("DROP INDEX fixture_element_seq")
                    kept = dst.execute(
                        "SELECT COUNT(*) FROM journal_events"
                    ).fetchone()[0]
                dst.execute("VACUUM")
                # Leave a standalone database with no dependency on WAL sidecars.
                dst.execute("PRAGMA journal_mode=DELETE")
        shutil.copytree(tree, sample / "aspects")
        sample.rename(out)
    return kept


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--copy", required=True, type=Path, help="live runtime/events.db")
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("journal_fixture"),
        help="new output project root (default: journal_fixture)",
    )
    ap.add_argument(
        "--keep",
        type=int,
        default=DEFAULT_KEEP,
        help=f"maximum number of latest events to keep (default: {DEFAULT_KEEP:,})",
    )
    ap.add_argument(
        "--tree",
        type=Path,
        default=None,
        help="element tree (default: <project>/aspects)",
    )
    args = ap.parse_args(argv)
    try:
        kept = build_fixture(args.copy, args.out, args.keep, args.tree)
    except (OSError, ValueError, sqlite3.Error) as exc:
        ap.error(str(exc))
    print(f"kept {kept} events -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
