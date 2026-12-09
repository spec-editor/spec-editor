"""Operator: copy (or re-copy) the Atlas + open Rust crates from Droid/spec-editor-viz into spec-editor2 — TWO sets (SRC-537, A6a).

Map agreed with the visualization session on 2026-10-18 16:45 (Codex tasks 9 and 10 done; the viz repository
now mirrors our layout, both sets copy 1:1 with no local edits):
  set 1  crates/viz-core, crates/viz-source-spec-editor, crates/tracestorage, crates/se-model-index, crates/se-core-py
         -> <repo>/crates/ next to our crates/tracestorage
  set 2  plugins/atlas (contains crates/viz-speech; no Cargo workspace of its own any more) -> <repo>/plugins/atlas
Not copied: private-adapters/ (private native adapters), standalone/, docs/core/,
tools/core/, .github/, Codex's root Cargo.toml / Cargo.lock (ours: Cargo.toml = docs/core/workspace-fragment.toml of the
commit; Cargo.lock = Codex's lock as the base, then `cargo build` without `cargo update`).
Ours inside plugins/atlas, never touched: plugin.py, PROVENANCE.md, playwright.config.ts, src/sources/bridge.test.ts,
tests/plugin/atlas-host-sse.spec.ts, .local/.

Steps (--apply): 1 remove the previous two-set copy (--previous2), keeping our files,
and set aside stray root crates when no previous copy is specified;
2 git archive both sets; 3 write root Cargo.toml from the fragment and Cargo.lock from Codex (backups kept);
4 PROVENANCE.md; 5 .local inputs; 6 npm ci, npm run build:plugin, freshness check. Dry run by default.

    .venv/bin/python ~/.spec-editor/operator/atlas_copy2.py HEAD --previous2 402ca5d            # dry run
    .venv/bin/python ~/.spec-editor/operator/atlas_copy2.py HEAD --previous2 402ca5d --apply
"""

import argparse
import datetime as dt
import pathlib
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path("~/Documents/Droid/spec-editor2").expanduser()
VIZ = Path("~/Documents/Droid/spec-editor-viz").expanduser()
BACKUPS = Path("~/.spec-editor/operator/backups").expanduser()
ATLAS = REPO / "plugins" / "atlas"
ROOT_CRATES = [
    "crates/viz-core",
    "crates/viz-source-spec-editor",
    "crates/tracestorage",  # task 17: se-journal-index -> tracestorage
    "crates/se-model-index",
    "crates/se-core-py",
]
SET2 = "plugins/atlas"
NOT_COPIED = [
    "private-adapters",
    "standalone",
    "docs/core",
    "tools/core",
    ".github",
    "Cargo.toml",
    "Cargo.lock",
    ".gitignore",
    "LICENSE",
    "NOTICE",
    "README.md",
]
OURS_ATLAS = [
    "plugin.py",
    "PROVENANCE.md",
    "playwright.config.ts",
    "src/sources/bridge.test.ts",
    "tests/plugin/atlas-host-sse.spec.ts",
    "tests/test_plugin_load.py",
    ".local",
]
LOCAL_INPUTS = ["embedding-real.snapshot.json", "embedding-real.details.json"]

ap = argparse.ArgumentParser(allow_abbrev=False)
ap.add_argument("hash")
ap.add_argument(
    "--previous2",
    help="hash of the two-set copy currently in place (e.g. 402ca5d): its files are deleted first",
)
ap.add_argument("--apply", action="store_true")
a = ap.parse_args()
ts = f"{dt.datetime.now():%Y%m%d-%H%M}"


def git(*args: str, binary: bool = False):
    r = subprocess.run(["git", "-C", str(VIZ), *args], check=True, capture_output=True)
    return r.stdout if binary else r.stdout.decode()


def is_ours(rel: str) -> bool:
    return any(rel == o or rel.startswith(o + "/") for o in OURS_ATLAS)


full = git("rev-parse", a.hash).strip()
tree = git("ls-tree", "-r", "--name-only", full).splitlines()
set1 = [f for f in tree if any(f == c or f.startswith(c + "/") for c in ROOT_CRATES)]
set2 = [f for f in tree if f.startswith(SET2 + "/")]
clash = [f for f in set2 if is_ours(f[len(SET2) + 1 :])]
print("source", VIZ, "commit", full)
print(
    f"set 1: {len(set1)} files under crates/   set 2: {len(set2)} files under plugins/atlas/"
)
if clash:
    print("REFUSING: the commit carries files we own:", clash)
    sys.exit(2)
fragment = git("show", f"{full}:docs/core/workspace-fragment.toml")
lock = git("show", f"{full}:Cargo.lock")

prev2: list[str] = []
if a.previous2:
    p2 = git("rev-parse", a.previous2).strip()
    prev2 = [
        f
        for f in git("ls-tree", "-r", "--name-only", p2).splitlines()
        if (
            any(f == c or f.startswith(c + "/") for c in ROOT_CRATES)
            or f.startswith(SET2 + "/")
        )
        and not (f.startswith(SET2 + "/") and is_ours(f[len(SET2) + 1 :]))
    ]
    print(
        f" - delete {len(prev2)} files of the previous two-set copy {a.previous2} (crates/ + plugins/atlas, ours kept)"
    )
stray_root = [] if a.previous2 else [c for c in ROOT_CRATES if (REPO / c).exists()]
print("plan:")
print(
    f" - set aside stray root crates {stray_root} -> {BACKUPS}/root-crates.pre-copy-{ts}"
    if stray_root
    else " - no stray root crates"
)
print(f" - git archive {a.hash} {' '.join(ROOT_CRATES)} | tar -x -C {REPO}")
print(f" - git archive {a.hash} {SET2} | tar -x -C {REPO}")
print(
    f" - Cargo.toml <- docs/core/workspace-fragment.toml ({len(fragment.splitlines())} lines), Cargo.lock <- Codex lock ({lock.count('[[package]]')} packages); backups in {BACKUPS}"
)
print(" - PROVENANCE.md, .local inputs")
# copy guard (@implements COM-1664): runs before any deletion or extraction; a mismatch leaves the tree untouched.
# The pinned const is read from the Codex revision's crates schema (SRC-BUG-663), never from plugins/atlas/docs.
import tempfile

sys.path.insert(0, str(REPO))
from src.mcp.atlas_snapshot import check_bundle_version

with tempfile.TemporaryDirectory() as _tmp:
    _schema = Path(_tmp) / "snapshot.schema.json"
    # operator 20.10 14:44: crates/viz-core/schema/snapshot.schema.json is OUR generated file, absent from every Codex revision;
    # read it from the revision when present, else from the live tree (kept by the copy as "ours"). SRC-BUG-676.
    try:
        _schema.write_text(
            git("show", f"{full}:crates/viz-core/schema/snapshot.schema.json"),
            encoding="utf-8",
        )
    except subprocess.CalledProcessError:
        _schema.write_text(
            (REPO / "crates/viz-core/schema/snapshot.schema.json").read_text(
                encoding="utf-8"
            ),
            encoding="utf-8",
        )
    try:
        _const = check_bundle_version(ATLAS, _schema)
    except ValueError as e:
        print(e)
        sys.exit(1)
print("copy guard: crates schema const", _const)
if not a.apply:
    print("dry run; add --apply")
    sys.exit(0)

import time as _time

_copied_at = (
    _time.time()
)  # before the first deletion: the bundle must be built after this moment
BACKUPS.mkdir(parents=True, exist_ok=True)
# 1. previous set
removed = 0
for rel in prev2:
    p = REPO / rel
    if p.is_file():
        p.unlink()
        removed += 1
for d in sorted({str(pathlib.Path(f).parent) for f in prev2}, key=len, reverse=True):
    dp = REPO / d
    if dp.is_dir() and not any(dp.iterdir()):
        dp.rmdir()
print("removed", removed, "previous entries")
if stray_root:
    aside = BACKUPS / f"root-crates.pre-copy-{ts}"
    aside.mkdir(parents=True)
    for c in stray_root:
        shutil.move(str(REPO / c), str(aside / Path(c).name))
# 2. archives
for paths in (ROOT_CRATES, [SET2]):
    data = git("archive", full, *paths, binary=True)
    r = subprocess.run(["tar", "-x", "-C", str(REPO)], input=data)
    if r.returncode:
        print("tar failed", r.returncode)
        sys.exit(1)
# 3. root cargo files
# 19.10 (a8652b2): the fragment lacks serde's "rc" feature (Codex root manifest has it; viz-source-spec-editor needs it)
# and crates/tracestorage needs Codex's .cargo/config.toml (LIBSQLITE3_FLAGS); both reported for Codex task 19.
fragment = fragment.replace(
    'serde = { version = "1", features = ["derive"] }',
    'serde = { version = "1", features = ["derive", "rc"] }  # operator: "rc" as in the Codex root manifest',
)
try:
    cargo_cfg = (
        git("show", f"{full}:.cargo/config.toml")
        + "# copied from spec-editor-viz "
        + full[:7]
        + " (.cargo/config.toml) by atlas_copy2.py\n"
    )
except Exception:
    cargo_cfg = None
for name, content in (
    ("Cargo.toml", fragment),
    ("Cargo.lock", lock),
    (".cargo/config.toml", cargo_cfg),
):
    if content is None:
        continue
    p = REPO / name
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copy2(p, BACKUPS / f"root-{name.replace('/', '_')}.pre-copy-{ts}")
    p.write_text(content, encoding="utf-8")
# 4. provenance
(ATLAS / "PROVENANCE.md").write_text(
    f"""# Provenance of plugins/atlas and the open Rust crates

<!-- @implements COM-1526 -->

Copied by the operator from `{VIZ}` (repository Droid/spec-editor-viz) at commit `{full}`
on {dt.datetime.now():%Y-%m-%d %H:%M} local time with `git archive` (committed files only), in two sets, both 1:1:

Accepted snapshot schemaVersion: {_const}

1. `crates/viz-core`, `crates/viz-source-spec-editor`, `crates/tracestorage`, `crates/se-model-index`, `crates/se-core-py`
   -> `crates/` of this repository, next to `crates/tracestorage`.
2. `plugins/atlas` (with `plugins/atlas/crates/viz-speech`) -> `plugins/atlas`.

Not copied: `private-adapters/` (paid plugin code; arrives later in the plugin's own tree), `standalone/`, `docs/core/`,
`tools/core/`, `.github/`, the source repository's root `Cargo.toml`, `Cargo.lock`, `.gitignore`, `LICENSE`, `NOTICE`, `README.md`.

Root `Cargo.toml` of this repository = `docs/core/workspace-fragment.toml` of the same commit (members: `crates/tracestorage`
+ the five crates above + `plugins/atlas/crates/viz-speech`; resolver 3; workspace package edition 2024, `tracestorage`
keeps its explicit edition). Root `Cargo.lock`: the source repository's lock at this commit as the base; the differences are
cargo's own (`cargo build`, no `cargo update`): packages of the excluded `viz-host` dropped, dependencies of `tracestorage` added.

No local edits inside the copied files. Files owned by spec-editor2 inside `plugins/atlas` (never overwritten by a re-copy):
{", ".join(f"`{o}`" for o in OURS_ATLAS)}.

Re-copy: `~/.spec-editor/operator/atlas_copy2.py <new hash> --apply` (the previous two-set copy is replaced by deleting the
file set of the previous commit first; pass `--previous2 <old>`).
""",
    encoding="utf-8",
)
# 5. local inputs
(ATLAS / ".local").mkdir(exist_ok=True)
for name in LOCAL_INPUTS:
    src = VIZ / ".local" / name
    if src.is_file():
        shutil.copy2(src, ATLAS / ".local" / name)
    else:
        print("missing local input:", src)
# 6. @implements COM-1665: rebuild after every applied copy, before reporting success.
from src.atlas_bundle import rebuild_atlas_bundle

try:
    rebuild_atlas_bundle(ATLAS, copied_at=_copied_at)
except subprocess.CalledProcessError as error:
    print("FAILED:", " ".join(error.cmd), "exit", error.returncode, file=sys.stderr)
    sys.exit(error.returncode)
except (OSError, ValueError) as error:
    print("FAILED:", error, file=sys.stderr)
    sys.exit(1)
n1 = sum(1 for c in ROOT_CRATES for _ in (REPO / c).rglob("*") if _.is_file())
n2 = sum(
    1
    for _ in ATLAS.rglob("*")
    if _.is_file()
    and "node_modules" not in _.parts
    and "dist" not in _.parts
    and "target" not in _.parts
)
print(
    "done: set 1", n1, "files; set 2", n2, "files (excluding node_modules/dist/target)"
)
for o in OURS_ATLAS:
    print(" ours", o, "present" if (ATLAS / o).exists() else "MISSING")
