#!/usr/bin/env python3
"""Rewrite moved or split test paths in acceptance criteria in one guarded batch.

    .venv/bin/python scripts/retarget_moved_test_paths.py [--apply] [--split-map FILE] [--batch-id ID] [OLD=NEW ...]

Dry run by default (COM-701); --apply writes, unless over the confirmed threshold.

Supports both one-to-one file/directory moves (``OLD=NEW``, keeping the file
name) and one-to-many test-level splits (``OLD_FILE::TEST=NEW_FILE`` or
``--split-map`` mapping ``{old_file: {test_name: new_file}}``) under a shared
``batch_id``. Every ``deterministic`` criterion of every element under
``aspects/`` whose command names an old path or split test gets that path
replaced by the new one; the rest of the command and ``expected`` stay as they
are. Each rewrite is journaled (element, criterion id, old, new, and optional
``batch_id``). The batch is not complete while any criterion still names an old
path: exit code 1 then.

A -k selection that becomes ambiguous at a moved directory is pinned to the
moved test's file::test id and journaled like any other rewrite.
"""

from __future__ import annotations

import argparse
import ast
import re
import shlex
import sys
import uuid
from collections.abc import Mapping
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.journal.writer import JournalWriter  # noqa: E402
from src.tracing import implements, implements_module  # noqa: E402

implements_module("COM-689", "COM-388", "COM-2931")

EVENT_KIND = "model/criterion-test-path-rewritten"
_FRONT = re.compile(r"\A---\n(.*?\n)---\n", re.S)
_K_ARG = re.compile(r"""(?<=\s)-k[ =]+(["']?)([A-Za-z_]\w*)\1""")
_K_EXPR = re.compile(r"""(?:^|\s)-k(?:[ =]+)(?:"([^"]+)"|'([^']+)'|([^\s#;|&]+))""")
_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)", re.M)

_PYTEST_VALUE_FLAGS = frozenset(
    {
        "-k",
        "-m",
        "-c",
        "-o",
        "-n",
        "-p",
        "-W",
        "-r",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--maxfail",
        "--timeout",
        "--timeout-method",
        "--durations",
        "--durations-min",
        "--dist",
        "--tx",
        "--color",
        "--override-ini",
        "--log-level",
        "--log-cli-level",
        "--log-file",
        "--reruns",
        "--reruns-delay",
        "--cov",
        "--cov-report",
        "--cov-config",
        "--cov-fail-under",
        "--junitxml",
        "--capture",
        "--tb",
        "--import-mode",
        "--ignore",
        "--ignore-glob",
        "--deselect",
        "--asyncio-mode",
    }
)


def _norm_rel_path(raw: str) -> str:
    cleaned = str(raw).strip().rstrip("/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


@implements("COM-689")
def build_path_map(moves: Mapping[str, str]) -> dict[str, str]:
    """Validate a one-to-one move map: the test file or folder name is kept."""
    out: dict[str, str] = {}
    for old, new in moves.items():
        old_clean, new_clean = _norm_rel_path(old), _norm_rel_path(new)
        if Path(old_clean).name != Path(new_clean).name:
            raise ValueError(f"{old_clean} -> {new_clean}: test name must be kept")
        out[old_clean] = new_clean
    return out


@implements("COM-2931")
def build_split_map(
    moves: Mapping[str, Mapping[str, str]] | Mapping[str, str],
) -> dict[str, dict[str, str]]:
    """Validate and normalize a one-to-many split map ``{old_file: {selector: new_file}}``.

    Accepts either nested ``{old_file: {test_selector: new_file_or_node}}`` or
    flat ``{"old_file::test_selector": "new_file_or_node"}`` mappings. When the
    target includes ``::selector``, the test selector name must be unchanged.
    """
    out: dict[str, dict[str, str]] = {}

    def _record(old_file: str, selector: str, raw_target: str, label: str) -> None:
        sel = str(selector).strip()
        if not old_file or not sel:
            raise ValueError(f"{label}: old file and test selector are required")
        target = str(raw_target).strip()
        if "::" in target:
            raw_new_file, new_sel = target.split("::", 1)
            if new_sel.strip() != sel:
                raise ValueError(f"{label} -> {target}: test name must be kept")
            new_file = _norm_rel_path(raw_new_file)
        else:
            new_file = _norm_rel_path(target)
        if not new_file:
            raise ValueError(f"{label} -> {target}: empty target path")
        existing = out.setdefault(old_file, {}).get(sel)
        if existing is not None and existing != new_file:
            raise ValueError(
                f"{old_file}::{sel}: conflicting targets {existing} vs {new_file}"
            )
        out[old_file][sel] = new_file

    for key, value in moves.items():
        if isinstance(value, Mapping):
            old_file = _norm_rel_path(key)
            if "::" in old_file:
                raise ValueError(
                    f"{key!r}: nested split map outer key must be a file path"
                )
            for sel, target in value.items():
                _record(old_file, str(sel), str(target), f"{old_file}::{sel}")
        elif isinstance(value, str):
            if "::" not in key:
                raise ValueError(
                    f"{key!r}: flat split map key must have form 'old_file::test_name'"
                )
            raw_old_file, sel = str(key).split("::", 1)
            _record(_norm_rel_path(raw_old_file), sel, value, str(key))
        else:
            raise TypeError(f"Unsupported split map value for {key!r}: {type(value)!r}")
    return out


def _path_re(old: str) -> re.Pattern[str]:
    # whole path segment: tests/delivery must not match tests/delivery_x
    return re.compile(r"(?<![\w./-])" + re.escape(old) + r"(?![\w-]|\.(?!\.*\W))")


def _split_shell_comment(command: str) -> tuple[str, str]:
    """Split ``command`` into ``(executable_part, trailing_comment)`` respecting quotes."""
    quote: str | None = None
    escaped = False
    for idx, ch in enumerate(command):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch == "#" and (idx == 0 or command[idx - 1].isspace()):
            return command[:idx], command[idx:]
    return command, ""


def _split_shell_segments(code: str) -> list[tuple[str, str]]:
    """Split shell command ``code`` into ``(segment, separator)`` pairs outside quotes."""
    segments: list[tuple[str, str]] = []
    quote: str | None = None
    escaped = False
    start = 0
    idx = 0
    n = len(code)
    while idx < n:
        ch = code[idx]
        if escaped:
            escaped = False
            idx += 1
            continue
        if ch == "\\" and quote != "'":
            escaped = True
            idx += 1
            continue
        if quote is not None:
            if ch == quote:
                quote = None
            idx += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            idx += 1
            continue
        if code[idx : idx + 2] in ("&&", "||"):
            segments.append((code[start:idx], code[idx : idx + 2]))
            idx += 2
            start = idx
            continue
        if ch == ";":
            segments.append((code[start:idx], ";"))
            idx += 1
            start = idx
            continue
        idx += 1
    segments.append((code[start:], ""))
    return segments


def _pin_k(
    command: str, old: str, new: str, root: Path
) -> tuple[str, tuple[str, str] | None]:
    """Pin a -k selection that hits same-named tests in several files under ``new``.

    Pinned to the file::test of the moved test: the file named like the old one
    holding a test named exactly like the -k term, if that is a single one.
    """
    m = _K_ARG.search(command)
    base = root / new
    if not m or not base.exists():
        return command, None
    term = m.group(2).lower()
    files = [base] if base.is_file() else sorted(base.rglob("test*.py"))
    found: dict[str, list[str]] = {}
    for f in files:
        names = _DEF.findall(f.read_text(encoding="utf-8"))
        names = [n for n in names if term in n.lower()]
        if names:
            found[f.relative_to(root).as_posix()] = names
    if len(found) < 2:
        return command, None
    # the file name survives the move, so it tells which file holds the moved test
    exact = [
        (f, n)
        for f, ns in found.items()
        for n in ns
        if n.lower() == term
        and (Path(f).name == Path(old).name or Path(old).suffix != ".py")
    ]
    if len(exact) != 1:
        return command, None
    target = f"{exact[0][0]}::{exact[0][1]}"
    pinned = command.replace(m.group(0), "").replace(new, target, 1)
    return re.sub(r"\s{2,}", " ", pinned).strip(), (m.group(0).strip(), target)


def _lookup_split_node(node: str, file_moves: Mapping[str, str]) -> str | None:
    """Resolve ``node`` (e.g. ``test_x[p]`` or ``TestCls::test_x``) in ``file_moves``."""
    base = node.split("[", 1)[0]
    if base in file_moves:
        return file_moves[base]
    if "::" in base:
        cls_name, method_name = base.split("::", 1)[0], base.rsplit("::", 1)[-1]
        if cls_name in file_moves:
            return file_moves[cls_name]
        if method_name in file_moves:
            return file_moves[method_name]
    return None


def _eval_k_expr(expr: str, candidate: str) -> bool:
    """Evaluate a pytest ``-k`` boolean expression against ``candidate``."""
    cand_low = candidate.lower()
    try:
        parsed = ast.parse(expr, mode="eval")
    except SyntaxError:
        tokens = [
            tok.lower()
            for tok in re.findall(r"[\w.\-]+", expr)
            if tok.lower() not in {"and", "or", "not"}
        ]
        return bool(tokens) and any(tok in cand_low for tok in tokens)

    def _eval(node: ast.AST) -> bool:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(_eval(v) for v in node.values)
            if isinstance(node.op, ast.Or):
                return any(_eval(v) for v in node.values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not _eval(node.operand)
        if isinstance(node, ast.Name):
            return node.id.lower() in cand_low
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value.lower() in cand_low
        raise ValueError("unsupported -k AST node")

    try:
        return _eval(parsed)
    except ValueError:
        tokens = [
            tok.lower()
            for tok in re.findall(r"[\w.\-]+", expr)
            if tok.lower() not in {"and", "or", "not"}
        ]
        return bool(tokens) and any(tok in cand_low for tok in tokens)


def _matching_split_files(
    k_exprs: list[str], file_moves: Mapping[str, str]
) -> list[str]:
    """Ordered unique destination files whose tests match all ``-k`` expressions."""
    matched: list[str] = []
    for selector, dest in file_moves.items():
        if all(_eval_k_expr(expr, selector) for expr in k_exprs):
            matched.append(dest)
    return list(dict.fromkeys(matched))


@implements("COM-2931")
def rewrite_split_command(
    command: str,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str],
) -> tuple[str, list[tuple[str, str]]]:
    """Rewrite ``command`` for one-to-many test-level split moves."""
    norm_split = build_split_map(split_map)
    if not norm_split:
        return command, []

    code_part, comment_part = _split_shell_comment(command)
    hits: list[tuple[str, str]] = []
    rebuilt_segments: list[str] = []

    sorted_files = sorted(norm_split, key=len, reverse=True)
    for segment, sep in _split_shell_segments(code_part):
        seg = segment
        for old_file in sorted_files:
            file_moves = norm_split[old_file]
            if not file_moves:
                continue
            node_re = re.compile(
                r"(?<![\w./-])" + re.escape(old_file) + r"::([^\s'\"`;|&]+)"
            )

            def _replace_node(
                match: re.Match[str],
                _old_file: str = old_file,
                _moves: Mapping[str, str] = file_moves,
            ) -> str:
                node = match.group(1)
                dest = _lookup_split_node(node, _moves)
                if dest is None:
                    return match.group(0)
                old_ref = f"{_old_file}::{node}"
                new_ref = f"{dest}::{node}"
                hits.append((old_ref, new_ref))
                return new_ref

            seg = node_re.sub(_replace_node, seg)

            bare_re = re.compile(
                r"(?<![\w./-])" + re.escape(old_file) + r"(?![\w-]|\.(?!\.*\W)|::)"
            )
            if bare_re.search(seg):
                k_exprs = [
                    next(g for g in m.groups() if g is not None)
                    for m in _K_EXPR.finditer(seg)
                ]
                dest_files = (
                    _matching_split_files(k_exprs, file_moves)
                    if k_exprs
                    else list(dict.fromkeys(file_moves.values()))
                )
                if not dest_files and file_moves:
                    parents = {Path(d).parent.as_posix() for d in file_moves.values()}
                    if len(parents) == 1:
                        common_dir = next(iter(parents))
                        if common_dir and common_dir != ".":
                            dest_files = [common_dir]
                if dest_files:
                    replacement = " ".join(dest_files)
                    seg = bare_re.sub(lambda _m, r=replacement: r, seg)
                    for dest in dest_files:
                        hits.append((old_file, dest))
        rebuilt_segments.append(seg + sep)

    return "".join(rebuilt_segments) + comment_part, hits


@implements("COM-689", "COM-2931")
def rewrite_command(
    command: str,
    path_map: Mapping[str, str],
    root: Path | None = None,
    *,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str] | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    """Return ``command`` with old paths/split tests replaced and ``(old, new)`` hits.

    With ``root``, a -k selection made ambiguous by a directory move is pinned to
    the moved test's ``file::test`` id; that replacement is one more ``(old, new)``
    pair. With ``split_map``, one-to-many test-level split moves are rewritten too.
    """
    code_part, comment_part = _split_shell_comment(command)
    hits: list[tuple[str, str]] = []

    if split_map:
        code_part, split_hits = rewrite_split_command(code_part, split_map)
        hits.extend(split_hits)

    # longest first, so tests/a/b is not clobbered by tests/a
    for old in sorted(path_map, key=len, reverse=True):
        new = path_map[old]
        pattern = _path_re(old)
        if pattern.search(code_part):
            code_part = pattern.sub(lambda _m, n=new: n, code_part)
            hits.append((old, new))
            if root is not None:
                code_part, pin = _pin_k(code_part, old, new, root)
                if pin:
                    hits.append(pin)
    return code_part + comment_part, hits


@implements("COM-689", "COM-2931")
def retarget(
    path_map: Mapping[str, str],
    root: Path = ROOT,
    journal: JournalWriter | None = None,
    *,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str] | None = None,
    batch_id: str | None = None,
) -> list[dict[str, str]]:
    """Rewrite every deterministic criterion in ``root/aspects``; journal each."""
    norm_split = build_split_map(split_map) if split_map else None
    effective_batch_id = batch_id or (
        f"split-batch-{uuid.uuid4().hex[:12]}" if norm_split else None
    )
    aspects_dir = root / "aspects"
    if not aspects_dir.exists():
        return []

    done: list[dict[str, str]] = []
    for md in sorted(aspects_dir.rglob("*.md")):
        text = md.read_text(encoding="utf-8")
        m = _FRONT.match(text)
        if not m:
            continue
        meta = yaml.safe_load(m.group(1))
        if not isinstance(meta, dict):
            continue
        changed = False
        for crit in meta.get("acceptance") or []:
            if crit.get("kind") != "deterministic" or not crit.get("command"):
                continue
            new_cmd, hits = rewrite_command(
                crit["command"], path_map, root, split_map=norm_split
            )
            if not hits:
                continue
            crit["command"] = new_cmd
            changed = True
            for old, new in hits:
                rec: dict[str, str] = {
                    "element": str(meta.get("id", md.stem)),
                    "criterion": str(crit["id"]),
                    "old": old,
                    "new": new,
                }
                if effective_batch_id is not None:
                    rec["batch_id"] = effective_batch_id
                done.append(rec)
        if changed:
            front = yaml.safe_dump(meta, allow_unicode=True)
            md.write_text(f"---\n{front}---\n{text[m.end() :]}", encoding="utf-8")
    if journal is not None:
        for rec in done:
            journal.append(EVENT_KIND, dict(rec), elements=[rec["element"]])
    return done


@implements("COM-689", "COM-2931")
def leftover(
    path_map: Mapping[str, str],
    root: Path = ROOT,
    *,
    split_map: Mapping[str, Mapping[str, str]] | Mapping[str, str] | None = None,
) -> list[str]:
    """``element#criterion`` of criteria that still name an old path."""
    norm_split = build_split_map(split_map) if split_map else None
    aspects_dir = root / "aspects"
    if not aspects_dir.exists():
        return []

    left: list[str] = []
    for md in sorted(aspects_dir.rglob("*.md")):
        m = _FRONT.match(md.read_text(encoding="utf-8"))
        meta = yaml.safe_load(m.group(1)) if m else None
        if not isinstance(meta, dict):
            continue
        for crit in meta.get("acceptance") or []:
            if crit.get("kind") != "deterministic":
                continue
            cmd = crit.get("command") or ""
            code_part, _ = _split_shell_comment(cmd)
            still_old = bool(
                rewrite_command(code_part, path_map, split_map=norm_split)[1]
            )
            if not still_old and norm_split:
                still_old = any(
                    _path_re(old_file).search(code_part) for old_file in norm_split
                )
            if still_old:
                left.append(f"{meta.get('id', md.stem)}#{crit['id']}")
    return left


def _pytest_paths_in_command(command: str, root: Path) -> list[tuple[str, Path]]:
    """Extract ``(raw_path, resolved_cwd)`` pairs passed to pytest in ``command``."""
    code_part, _ = _split_shell_comment(command)
    found: list[tuple[str, Path]] = []
    cwd = root

    for segment, _ in _split_shell_segments(code_part):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = segment.split()
        if not tokens:
            continue

        # Strip leading ENV=VAL assignments
        idx = 0
        while idx < len(tokens) and re.match(r"^[A-Za-z_]\w*=", tokens[idx]):
            idx += 1
        tokens = tokens[idx:]
        if not tokens:
            continue

        if tokens[0] == "cd" and len(tokens) >= 2:
            cwd = cwd / tokens[1]
            continue

        # Detect pytest invocation: `pytest ...`, `.../pytest ...`, `python -m pytest ...`, `uv run pytest ...`
        args_start: int | None = None
        head_name = Path(tokens[0]).name
        if head_name == "pytest" or head_name.startswith("pytest-"):
            args_start = 1
        else:
            for pos in range(len(tokens) - 1):
                if tokens[pos] == "-m" and tokens[pos + 1] == "pytest":
                    args_start = pos + 2
                    break
                if (
                    tokens[pos] == "run"
                    and Path(tokens[pos + 1]).name == "pytest"
                ):
                    args_start = pos + 2
                    break
        if args_start is None:
            continue

        pos = args_start
        pyargs = False
        while pos < len(tokens):
            tok = tokens[pos]
            if tok == "--pyargs":
                pyargs = True
                break
            if tok == "--":
                pos += 1
                continue
            if tok in _PYTEST_VALUE_FLAGS:
                pos += 2
                continue
            if tok.startswith("-"):
                pos += 1
                continue
            path_part = tok.split("::", 1)[0]
            is_test_path = (
                path_part.endswith(".py")
                or path_part == "tests"
                or path_part.startswith(("tests/", "plugins/", "src/", "packages/", "crates/"))
            )
            if (
                path_part
                and is_test_path
                and not any(ch in path_part for ch in ("$", "*", "?", "{"))
                and not path_part.startswith(("/", "~"))
            ):
                found.append((path_part, cwd))
            pos += 1
        if pyargs:
            continue
    return found


@implements("COM-2931")
def missing_criterion_test_paths(root: Path = ROOT) -> list[dict[str, str]]:
    """Return deterministic criteria in ``root/aspects`` naming nonexistent test paths."""
    aspects_dir = Path(root) / "aspects"
    if not aspects_dir.exists():
        return []

    root_path = Path(root)
    missing: list[dict[str, str]] = []
    for md in sorted(aspects_dir.rglob("*.md")):
        m = _FRONT.match(md.read_text(encoding="utf-8"))
        meta = yaml.safe_load(m.group(1)) if m else None
        if not isinstance(meta, dict):
            continue
        status = str(meta.get("status") or "")
        if status in {"deprecated", "rejected"}:
            continue
        elem_id = str(meta.get("id", md.stem))
        for crit in meta.get("acceptance") or []:
            if crit.get("kind") != "deterministic" or not crit.get("command"):
                continue
            cmd = str(crit["command"])
            expected = str(crit.get("expected") or "")
            if status in {"draft", "reviewed", "blocked"} and (
                "(new)" in cmd.lower() or "(new)" in expected.lower()
            ):
                continue
            for raw_path, seg_cwd in _pytest_paths_in_command(cmd, root_path):
                if not (seg_cwd / raw_path).exists() and not (
                    root_path / raw_path
                ).exists():
                    missing.append(
                        {
                            "element": elem_id,
                            "criterion": str(crit.get("id", "")),
                            "path": raw_path,
                            "command": cmd,
                        }
                    )
    return missing


def main(argv: list[str]) -> int:
    from guard_bulk_criteria_operation import (
        DEFAULT_MAX_CONFIRMED,
        BulkOperationRefused,
        guard_bulk_criteria_operation,
    )

    parser = argparse.ArgumentParser(
        description="Retarget moved or split test paths in model acceptance criteria."
    )
    parser.add_argument("--apply", action="store_true", help="Write changes to aspects/")
    parser.add_argument(
        "--split-map",
        type=Path,
        default=None,
        help="JSON or YAML file with one-to-many test split mappings",
    )
    parser.add_argument(
        "--batch-id",
        type=str,
        default=None,
        help="Shared batch identifier for journaled retarget records",
    )
    parser.add_argument(
        "--max-confirmed",
        type=int,
        default=DEFAULT_MAX_CONFIRMED,
        help="Refuse --apply when more than N confirmed elements would be touched",
    )
    parser.add_argument(
        "moves",
        nargs="*",
        help="OLD=NEW file moves or OLD_FILE::TEST=NEW_FILE split moves",
    )
    args = parser.parse_args(argv)

    raw_path_moves: dict[str, str] = {}
    raw_split_moves: dict[str, dict[str, str]] = {}

    if args.split_map is not None:
        loaded = yaml.safe_load(args.split_map.read_text(encoding="utf-8")) or {}
        raw_split_moves = build_split_map(loaded)

    for entry in args.moves:
        if "=" not in entry:
            continue
        lhs, rhs = entry.split("=", 1)
        if "::" in lhs:
            parsed = build_split_map({lhs: rhs})
            for old_f, mapping in parsed.items():
                raw_split_moves.setdefault(old_f, {}).update(mapping)
        else:
            raw_path_moves[lhs] = rhs

    path_map = build_path_map(raw_path_moves)
    split_map = raw_split_moves or None

    try:
        report = guard_bulk_criteria_operation(
            path_map,
            ROOT,
            apply=args.apply,
            max_confirmed=args.max_confirmed,
            journal=JournalWriter(ROOT),
            split_map=split_map,
            batch_id=args.batch_id,
        )
    except BulkOperationRefused as exc:
        print(f"refused: {exc}")
        return 2
    print(
        f"{'applied' if args.apply else 'dry run (pass --apply to write)'}: {report['counts']}"
    )
    done = report["applied"]
    for r in done:
        print(f"{r['element']}#{r['criterion']}: {r['old']} -> {r['new']}")
    left = leftover(path_map, ROOT, split_map=split_map) if args.apply else []
    for item in left:
        print(f"{item}: still names an old path")
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
