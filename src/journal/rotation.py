"""One-time split of monthly journal files into daily files and their indexes.

``journal/<YYYY-MM>.jsonl`` is cut by each event's ``ts`` day into
``journal/<YYYY-MM-DD>.jsonl`` (lines kept verbatim, merged with an existing
day file by ``seq``), the per-day index under ``journal/.index/`` is built,
and the monthly file and its index are removed. Only the explicit ``migrate``
command calls this. Until then the journal keeps its monthly layout: while any
monthly file exists, writer and readers use monthly files only (:func:`journal_files`).


"""

from __future__ import annotations

import json
import re
from pathlib import Path

from src.journal.index import index_path, load_or_build_index
from src.storage.atomic_write import atomic_write_text
from src.tracing import implements, implements_module

implements_module("COM-383")


_MONTHLY_RE = re.compile(r"^\d{4}-\d{2}\.jsonl$")
_DAILY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")


def monthly_files(journal_dir: Path) -> list[Path]:
    """Monthly files of the journal (empty once the journal is daily)."""
    return [p for p in journal_files(journal_dir) if _MONTHLY_RE.match(p.name)]


def _own_monthly(journal_dir: Path) -> list[Path]:
    if not journal_dir.is_dir():
        return []
    return sorted(
        p for p in journal_dir.iterdir() if p.is_file() and _MONTHLY_RE.match(p.name)
    )


@implements("REQ-069")
def journal_files(journal_dir: Path) -> list[Path]:
    """Files the journal is read/written through: monthly while any exists, else daily."""
    monthly = _own_monthly(journal_dir)
    if monthly:
        return monthly
    if not journal_dir.is_dir():
        return []
    return sorted(
        p for p in journal_dir.iterdir() if p.is_file() and _DAILY_RE.match(p.name)
    )


@implements("COM-2136", "COM-2137", "REQ-010")
def migration_files(journal_dir: Path) -> list[Path]:
    """All dated history inputs, including mixed layouts and archived files.

    Only explicit migration uses these files; normal readers use the store.



    """
    return sorted(
        p
        for p in journal_dir.rglob("*.jsonl")
        if p.is_file() and (_MONTHLY_RE.match(p.name) or _DAILY_RE.match(p.name))
    )


def file_key_for_ts(journal_dir: Path, ts: str) -> str:
    """``YYYY-MM`` under the monthly layout, ``YYYY-MM-DD`` under the daily one."""
    return ts[:7] if monthly_files(journal_dir) else ts[:10]


def _seqs(files: list[Path]) -> set[int]:
    seqs: set[int] = set()
    for f in files:
        for raw in f.read_text(encoding="utf-8").splitlines():
            try:
                seqs.add(int(json.loads(raw)["seq"]))
            except (ValueError, KeyError, TypeError):
                continue
    return seqs


def split_monthly_journal(project_path: str | Path) -> dict[str, int]:
    """Split every monthly file into day files + indexes; return counts.

    Each monthly file is moved to ``journal/archive/`` only after its events
    (count and last ``seq``) are found in the day files; a ``journal/rotated_daily``
    event is journaled once all files are done. On a mismatch the monthly file
    stays in place, the journal remains monthly and ``ValueError`` is raised.
    """
    journal_dir = Path(project_path) / "journal"
    files = monthly_files(journal_dir)
    days: set[str] = set()
    events = 0
    for monthly in files:
        by_day: dict[str, list[tuple[int, str]]] = {}
        for raw in monthly.read_text(encoding="utf-8").splitlines():
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
                by_day.setdefault(obj["ts"][:10], []).append((int(obj["seq"]), raw))
            except (ValueError, KeyError, TypeError):
                continue  # corrupt line: readers skip it too
        for day, lines in by_day.items():
            day_file = journal_dir / f"{day}.jsonl"
            merged = dict(lines)
            if day_file.is_file():
                for raw in day_file.read_text(encoding="utf-8").splitlines():
                    if raw.strip():
                        merged.setdefault(int(json.loads(raw)["seq"]), raw)
            body = "\n".join(merged[s] for s in sorted(merged)) + "\n"
            atomic_write_text(day_file, body)
            load_or_build_index(journal_dir, day_file)
            days.add(day)
            events += len(lines)
        source_seqs = _seqs([monthly])
        day_seqs = _seqs([journal_dir / f"{d}.jsonl" for d in by_day])
        if not source_seqs <= day_seqs or (
            source_seqs and max(source_seqs) > max(day_seqs)
        ):
            raise ValueError(
                f"journal rotation mismatch for {monthly.name}: monthly file kept"
            )
        archive = journal_dir / "archive"
        archive.mkdir(exist_ok=True)
        monthly.replace(archive / monthly.name)
        index_path(journal_dir, monthly).unlink(missing_ok=True)
    if files:
        from src.journal.writer import JournalWriter

        JournalWriter(project_path, check_continuity=False).append(
            "journal/rotated_daily", {"events": events, "days": len(days)}
        )
    return {"files": len(files), "days": len(days), "events": events}
