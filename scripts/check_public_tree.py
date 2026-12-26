#!/usr/bin/env python3
"""Pre-commit audit of the public (OSS) working tree.

@implements COM-642

Run before committing to the public spec-editor repository:

    .venv/bin/python scripts/check_public_tree.py [--files PATH ...]

It reports, without changing anything:

1. Files git would add/modify (tracked changes + untracked, ignoring
   ignored paths) that look like they must NOT be published: backups,
   generated results, local state, binaries, secrets-looking content.
2. Cyrillic text (per line) in any published file: code, tests and their
   fixtures, plugins/atlas, docs, data, examples and root *.md, outside the
   one ALLOWED_CYRILLIC allowlist.
3. Paths that should be ignored by .gitignore but are not.
4. Text that names a private plugin (its package, class, directory or
   bundle) or, in documentation, describes features the open-source core
   deliberately does not have.
5. Every name of the paid plugin, current and former, in any public file
   (file:line), and src/ modules whose imports and calls belong to the
   plugin (execution data, task queues, deploy, account pool/limits),
   printed with the module path and the indicator.

@implements COM-385 (build output such as packages/frontend/tmp is ignored)
@implements COM-1778
@implements COM-1958 (backup and scratch files *.bak, *.bak_*, *.orig, *~, *.py-E are flagged)
@implements COM-642
@implements REQ-094 (one Cyrillic check over every published file, one allowlist)
@implements COM-1526 (plugins/atlas/ is a public plugin tree; its voice
locales may hold Cyrillic)

Exit code 1 when anything is flagged, so it can gate a commit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config.project_runtime_paths import PIPELINE_RUNTIME_STATE_FILES
from src.tracing import implements

CODE_SUFFIXES = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".css",
    ".yaml",
    ".yml",
    ".json",
    ".sh",
    ".toml",
    ".conf",
}
# @implements COM-642 -- include Cyrillic letters beyond the Russian alphabet.
CYRILLIC = re.compile(
    "[\u0400-\u052f\u1c80-\u1c8f\u2de0-\u2dff\ua640-\ua69f\U0001e030-\U0001e08f]"
)
BACKUP_NAMES = re.compile(r"(\.bak([-_].*)?$|\.orig$|~$|\.py-E$)")
SUSPICIOUS_NAMES = re.compile(
    r"(\.bak([-_]|$)|\.orig$|\.py-E$|~$|\.tmp$|\.DS_Store$|\.log$|\.sqlite$|\.db$|\.vsix$|\.tgz$|\.zip$)",
    re.IGNORECASE,
)
# Published test data whose name only looks generated: the files-browser fixture is
# a sample log the workspace files panel shows (tests/test_mcp_server.py, s21 e2e).
ALLOWED_SUSPICIOUS_FILES = ("tests/fixtures/files_browser/logs/run.log",)
# Top-level (anchored) directories holding local state or generated output.
SUSPICIOUS_TOP_DIRS = (
    "test-results/",
    "packages/e2e/runs/",
    "packages/e2e/.fixture/",
    "tasks/",
    "journal/",
    "source/",
    ".spec-editor/",
    "packages/frontend/out/",
    "packages/vscode-extension/dist/",
    "plugins/",
    "plugins/atlas/",
)
# Plugin trees shipped in the public repository (nested, with PROVENANCE.md).
PUBLIC_PLUGIN_PREFIXES = ("plugins/atlas/", "plugins/bonus/")
# Directory names that are generated wherever they appear.
SUSPICIOUS_ANY_DIRS = ("node_modules/", ".next/", "__pycache__/", ".pytest_cache/")
SECRET_PATTERNS = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|api[_-]?key\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}|token\s*[:=]\s*['\"][A-Za-z0-9_\-]{20,}|BEGIN (RSA|OPENSSH) PRIVATE KEY)",
    re.IGNORECASE,
)
# COM-1958: fixtures are published test data and must be English.
FIXTURE_PREFIX = "tests/agents/fixtures/"
ALLOWED_CYRILLIC_PREFIXES = ("Product/", "plugins/atlas/src/voice/locales/")
# The single Cyrillic allowlist: deliberately multilingual artefacts only.
ALLOWED_CYRILLIC_GLOBS = (
    "data/methodologies/*-ru.yaml",
    "data/prompts/ru.yaml",
    "packages/e2e/tests/s19-workspace-stand.spec.ts",
    # Cyrillic detection patterns of language checks
    "data/single_goal_check.py",
    "data/failure_attribution.py",
    "data/description_code_check.py",
    "data/task_code_instructions.py",
    "packages/frontend/src/components/__tests__/interfaceLanguage.test.ts",
)
CYRILLIC_SCAN_DIRS = (
    "src",
    "tests",
    "scripts",
    "packages",
    "plugins/atlas",
    "plugins/bonus",
    "crates",
    "docs",
    "data",
    "examples",
)
# Build, cache and generated directories; hidden directories are local state.
CYRILLIC_SKIP_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "__pycache__",
        "dist",
        "dist-plugin",
        "build",
        "out",
        "journal",
        "runtime",
        "logs",
        "target",
        "test-results",
        "test-results-plugin",
        "playwright-report",
    }
)

# The public tree must not name any private plugin: package, class,
# directory or bundle. Extend the alternation when a new private plugin
# appears; the pattern is checked in every text file.
PRIVATE_PLUGIN_NAMES = re.compile(
    r"(spec_editor_cycle|cycle_plugin|CyclePlugin|plugins/cycle|spec-editor-cycle)"
)
# Documentation-only check: closed-loop concepts the core does not ship.
# Words with an open-source meaning of their own (a bug "source", the
# export "pipeline", draft->reviewed "promotion") are deliberately absent.
CLOSED_LOOP_TERMS = re.compile(
    r"(breakpoint|gate_decide|gates\.yaml|risk class|incident|promote_change|change request|blast radius|code index|closed loop|implementation team)",
    re.IGNORECASE,
)
# COM-385: every name of the paid plugin, current and former, is banned in
# every tracked file of the public tree (code, comments, docs, CLI text, UI
# catalog). Violations are printed with file and line.
BANNED_PLUGIN_NAMES = re.compile(
    r"(?i:autonomic)"
    r"|(?i:spec[-_ ]editor[-_ ]pro)\b"
    # The former product word; "DeepSeek V4 Pro" names a third-party model.
    r"|(?<![Vv]\d )\b(?:Pro|PRO)\b"
    # Lowercase identifiers (profile, tier, extra, make target); a model id
    # such as "deepseek-v4-pro" or "gemini-2.5-pro" stays allowed.
    r"|(?<![\w.-])pro(?![\w-])"
    r"|(?<=[a-z])-pro\b"
)
DOC_SUFFIXES = {".md"}
DOC_FILES = frozenset(
    {"local.example.yaml", "CHANGELOG.md", "README.md", ".env.example"}
)
# Documentation that legitimately uses one of the words in an open-source
# sense; reviewed 2026-09-20, extend only with a reason.
ALLOWED_TERM_FILES = frozenset(
    {
        "docs/GUMROAD_PRODUCT_DESCRIPTION.md",  # gitignored marketing text
    }
)
# This script carries the patterns themselves.
SELF = "scripts/check_public_tree.py"

# COM-385: modules in src/ must not use plugin-only runtime concerns (execution
# data, task queues, deploy, account pool/limits) regardless of naming.
# Detected via imports and attribute/name usage, not just filenames, so a
# module written under any name still trips the audit if it touches these.
PLUGIN_PLACEMENT_SIGNALS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "execution data (logs/hosts/incidents/deployments)",
        re.compile(
            r"\b(import\s+(docker|kubernetes|paramiko|fabric)\b|from\s+(docker|kubernetes|paramiko|fabric)\b"
            r"|\bincident_log\b|\bdeploy_log\b|\bstand_status\b|\bblue_green\b"
            r"|\bread_log\b|\bread_host_stand\b|\bresolve_test_host\b"
            r"|\bprobe_host_programs\b|\bopen_journal_incidents\b|\brecord_deployment\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "task queue",
        re.compile(
            r"\b(import\s+(celery|rq)\b|from\s+(celery|rq)\b|\btask_queue\b|\bTaskQueue\b|\bJobQueue\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "deploy",
        re.compile(
            r"\bdeploy(_[a-z_]*)?\s*\(|\brun_deploy\b|\bblue_green\b|\bDeployTarget\b",
            re.IGNORECASE,
        ),
    ),
    # Owner 2026-10-24: the account pool does not have to live in the plugin; it may move to
    # the open core when the architecture needs it. A provider's own error code for a
    # rate-limit answer (ProviderErrorCode.RATE_LIMIT, src/providers is core since 01.10)
    # is not pool logic, so the bare `rate_limit` token is no longer a signal.
    (
        "account pool / rate limits",
        re.compile(
            r"\b(account_pool|AccountPool|RateLimiter|api_key_pool"
            r"|record_account_limit|park_limited_account|AccountLimits)\b",
            re.IGNORECASE,
        ),
    ),
)
PLUGIN_MODULE_ROOT = "src/"

# COM-388: pipeline-logic packages live in plugins/cycle, not in src/.
# Owner boundary decision 2026-10-01 (COM-637..639): src/delegation, src/providers
# and src/llm STAY in the core and reach the pipeline through extension points;
# only the pipeline's own packages move (operator 2026-10-01 19:25, Q-1287:
# the old list flagged 226 legitimate callers of src.providers/src.llm).
PIPELINE_DIRS = (
    "delivery",
    "engine",
    "attribution",
    "model_router",
    "skills_memory",
    "stats_priors",
    "ops",
)
_DIRS_ALT = "|".join(PIPELINE_DIRS)
# A caller still addressing a moved module by its old src/ path.
OLD_PATH_RE = re.compile(
    rf"(\bsrc\.({_DIRS_ALT})\b|\bsrc/({_DIRS_ALT})\b|\bfrom\s+src\s+import\s+({_DIRS_ALT})\b)"
)
CALLER_ROOTS = ("scripts", "tests", "src")
# A src/ module importing the plugin.
PLUGIN_IMPORT_RE = re.compile(
    r"^\s*(from|import)\s+(plugins\b|spec_editor_cycle\b)", re.MULTILINE
)


def placement_findings() -> list[tuple[str, str]]:
    """Leftover pipeline dirs, old-path callers, src/ importing the plugin.

    @implements COM-388
    @implements COM-2015.audit_changed_files_at_task_done
    """
    found: list[tuple[str, str]] = []
    for name in PIPELINE_DIRS:
        d = ROOT / "src" / name
        if d.exists():
            found.append((f"src/{name}", "pipeline-logic directory left in src/"))
    for root in CALLER_ROOTS:
        base = ROOT / root
        if not base.is_dir():
            continue
        for f in base.rglob("*"):
            if (
                f.suffix not in (".py", ".sh")
                or "__pycache__" in f.parts
                or not f.is_file()
            ):
                continue
            rel = f.relative_to(ROOT).as_posix()
            if rel == SELF:
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
            if OLD_PATH_RE.search(text) and not rel.startswith(
                tuple(f"src/{n}/" for n in PIPELINE_DIRS)
            ):
                found.append((rel, "caller uses a moved module's old src/ path"))
            if rel.startswith("src/") and f.suffix == ".py":
                for match in PLUGIN_IMPORT_RE.finditer(text):
                    line = text.count("\n", 0, match.start(1)) + 1
                    found.append((f"{rel}:{line}", "src/ module imports the plugin"))
    return found


def _resolve_file(rel: str) -> Path:
    """Resolve ``rel`` under ``ROOT``, falling back to ``cwd`` for external paths."""
    p = ROOT / rel
    if p.is_file() or Path(rel).is_absolute():
        return p
    cwd_p = Path.cwd() / rel
    return cwd_p if cwd_p.is_file() else p


def _split_finding_location(location: str) -> tuple[str, int]:
    """Split ``'path:line'`` into ``(path, line)``; default line is 1."""
    path, sep, tail = location.rpartition(":")
    if sep and tail.isdigit():
        line = int(tail)
        if line >= 1:
            return path, line
    return location, 1


@implements(
    "COM-2674",
    note="rule-format JSON list of {file, line, rule} for check_public_tree.",
)
def format_rule_findings(flagged: list[tuple[str, str]]) -> list[dict[str, object]]:
    """Convert ``(location, reason)`` findings to rule-format ``{file, line, rule}`` dicts."""
    out: list[dict[str, object]] = []
    for location, why in flagged:
        file_path, line = _split_finding_location(location)
        out.append({"file": file_path, "line": line, "rule": str(why or "public_tree")})
    return out


def _parse_args(argv: list[str]) -> tuple[bool, bool, str | None, list[str] | None]:
    """Return ``(snapshot, json_mode, export_dir, requested_files)``."""
    snapshot = "--snapshot" in argv
    export_dir = None
    if snapshot and "--export" in argv:
        idx = argv.index("--export")
        if idx + 1 < len(argv):
            export_dir = argv[idx + 1]
    json_mode = "--json" in argv
    if "--files" in argv:
        idx = argv.index("--files")
        requested = [a for a in argv[idx + 1 :] if a != "--json"]
        return snapshot, json_mode, export_dir, requested
    if json_mode:
        positional = [a for a in argv if a != "--json" and not a.startswith("-")]
        return snapshot, json_mode, export_dir, positional if positional else None
    return snapshot, json_mode, export_dir, None


def plugin_test_findings(files: list[str]) -> list[tuple[str, str]]:
    """Test files under tests/ that import the plugin package (parsed, not grepped).

    @implements COM-640
    """
    import ast

    found: list[tuple[str, str]] = []
    for rel in files:
        if not (rel.startswith("tests/") and rel.endswith(".py")):
            continue
        try:
            tree = ast.parse(
                _resolve_file(rel).read_text(encoding="utf-8", errors="replace")
            )
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module or ""]
            else:
                continue
            if any(n.split(".")[0] == "spec_editor_cycle" for n in names):
                found.append(
                    (f"{rel}:{node.lineno}", "plugin test outside plugins/cycle/tests")
                )
                break
    return found


def audit_crates_plugin_names(files: list[str]) -> list[tuple[str, str]]:
    """Every file under crates/ is checked, data files included; no exception.

    @implements COM-1682
    """
    found: list[tuple[str, str]] = []
    for rel in files:
        if not rel.startswith("crates/"):
            continue
        try:
            text = _resolve_file(rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if PRIVATE_PLUGIN_NAMES.search(line):
                found.append(
                    (f"{rel}:{number}", "names a private plugin under crates/")
                )
    return found


def plugin_mention_findings(files: list[str]) -> list[tuple[str, str]]:
    """Non-Python files of the public tree that name the plugin.

    @implements COM-641
    """
    found: list[tuple[str, str]] = []
    for rel in files:
        if rel.endswith(".py"):
            continue
        try:
            text = _resolve_file(rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        n = sum(1 for line in text.splitlines() if PRIVATE_PLUGIN_NAMES.search(line))
        if n:
            found.append((rel, f"non-code file names the plugin ({n} line(s))"))
    return found


def banned_name_findings(files: list[str]) -> list[tuple[str, str]]:
    """Every line of a public-tree file that names the plugin (file:line).

    @implements COM-385
    """
    found: list[tuple[str, str]] = []
    for rel in files:
        if rel == SELF or rel.startswith(ALLOWED_CYRILLIC_PREFIXES):
            continue
        try:
            text = _resolve_file(rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for no, line in enumerate(text.splitlines(), 1):
            if BANNED_PLUGIN_NAMES.search(line):
                found.append((f"{rel}:{no}", "banned plugin name"))
    return found


def classify_plugin_placement(text: str) -> str | None:
    """Return "<signal>: <matched indicator>" for a plugin-only concern, else None.

    @implements COM-385
    """
    for label, pattern in PLUGIN_PLACEMENT_SIGNALS:
        m = pattern.search(text)
        if m:
            return f"{label}: {m.group(0).strip()!r}"
    return None


def translation_findings() -> list[tuple[str, str]]:
    """@implements COM-1544 — every supported language has complete artefacts."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from src.config.translation_parity import (
        SUPPORTED_LANGUAGES,
        methodology_differences,
        methodology_file,
        prompt_differences,
    )

    found: list[tuple[str, str]] = []
    prompts = ROOT / "data" / "prompts"
    methods = ROOT / "data" / "methodologies"
    for lang in SUPPORTED_LANGUAGES:
        path = prompts / f"{lang}.yaml"
        rel = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            found.append((rel, "translation missing"))
        elif lang != "en":
            found.extend(
                (rel, f"prompt parity: {d}")
                for d in prompt_differences(prompts / "en.yaml", path)
            )
        path = methods / methodology_file(lang)
        rel = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            found.append((rel, "translation missing"))
        elif lang != "en":
            found.extend(
                (rel, f"methodology structure: {d}")
                for d in methodology_differences(methods / "software.yaml", path)
            )
    return found


def git(*args: str) -> str:
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
        ).stdout
    except OSError:
        return ""


CODE_DIRS = ("src", "tests", "scripts")
SKIPPED_DIR_NAMES = frozenset({"__pycache__", "node_modules", "build", "dist"})
# COM-1778: exclude generated build output even if git already tracks it.
BUILD_OUTPUT_PREFIXES = (
    "packages/frontend/tmp/",
    "packages/frontend/.next-",
    "packages/e2e/runs/",
    "plugins/atlas/dist-plugin/",
)


def walk_code_files() -> list[str]:
    """Every .py file under src/, tests/ and scripts/, found without git.

    @implements COM-642 -- no directory or file exemptions for Python code.
    """
    found: list[str] = []
    for top in CODE_DIRS:
        base = ROOT / top
        if not base.is_dir():
            continue
        for d, dirs, names in os.walk(base):
            for name in names:
                if name.endswith(".py"):
                    found.append(Path(d, name).relative_to(ROOT).as_posix())
    return found


def cyrillic_files() -> list[str]:
    """Every published file to scan for Cyrillic, found without git."""
    found = [
        p.name
        for p in sorted(ROOT.glob("*.md"))
        if not p.name.startswith(".") and p.is_file()
    ]
    for top in CYRILLIC_SCAN_DIRS:
        for d, dirs, names in os.walk(ROOT / top):
            dirs[:] = sorted(
                x for x in dirs if x not in CYRILLIC_SKIP_DIRS and not x.startswith(".")
            )
            for name in sorted(names):
                found.append(Path(d, name).relative_to(ROOT).as_posix())
    # COM-642: code is scanned whatever its directory is named; the code
    # package src/journal is not the skipped journal state directory.
    found = sorted(set(found) | set(walk_code_files()))
    return [f for f in found if not f.startswith(BUILD_OUTPUT_PREFIXES)]


def cyrillic_findings(files: list[str] | None = None) -> list[tuple[str, str]]:
    """Per-line Cyrillic as (path:line, text) pairs; Python code has no allowlist.

    @implements REQ-094
    @implements COM-642
    """
    import fnmatch

    found: list[tuple[str, str]] = []
    for rel in cyrillic_files() if files is None else files:
        python_code = rel.endswith(".py") and rel.startswith(
            tuple(f"{top}/" for top in CODE_DIRS)
        )
        if not python_code and (
            rel.startswith(ALLOWED_CYRILLIC_PREFIXES)
            or any(fnmatch.fnmatch(rel, g) for g in ALLOWED_CYRILLIC_GLOBS)
        ):
            continue
        try:
            text = _resolve_file(rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for no, line in enumerate(text.splitlines(), 1):
            if CYRILLIC.search(line):
                found.append((f"{rel}:{no}", f"Cyrillic: {line.strip()[:60]}"))
    return found


def flag_backup_files(files: list[str]) -> list[tuple[str, str]]:
    """Backup and scratch files (*.bak, *.bak_*, *.orig, *~, *.py-E) by path.

    Takes the tracked and untracked (not ignored) paths.

    @implements COM-1958
    """
    return [
        (rel, "backup or scratch file")
        for rel in sorted(set(files))
        if BACKUP_NAMES.search(rel)
    ]


def candidate_files() -> list[str]:
    """Full-run candidates are exactly the files selected for publication."""
    return public_tree_files()


PRIVATE_PREFIXES = ("Product/", "plugins/")
# @implements COM-2105: the private parts are never audited, with or without
# .git and whether or not .gitignore lists them (a runner snapshot holds them
# as ordinary files).
PRIVATE_PARTS = ("aspects/", "methodology.yaml", "plugins/cycle/")


def _private(rel: str) -> bool:
    """A private path: product documents and every plugin but the public ones.

    @implements COM-608
    """
    return rel.startswith(PRIVATE_PREFIXES) and not rel.startswith(
        PUBLIC_PLUGIN_PREFIXES
    )


def _ignore_regex(pattern: str) -> re.Pattern[str]:
    """One .gitignore glob as a regex: * and ? stay in a segment, ** crosses."""
    out = ""
    for token in re.findall(r"\*\*/|\*\*|\[[^\]]+\]|.", pattern):
        if token == "**/":
            out += "(?:.*/)?"
        elif token == "**":
            out += ".*"
        elif token == "*":
            out += "[^/]*"
        elif token == "?":
            out += "[^/]"
        elif len(token) > 1:
            body = token[1:-1].replace("\\", "\\\\")
            out += "[" + ("^" + body[1:] if body.startswith("!") else body) + "]"
        else:
            out += re.escape(token)
    return re.compile(out)


def _ignore_rules(directory: Path, base: str) -> list[tuple]:
    """(base, regex, anchored, directory only, negated) of one .gitignore."""
    gitignore = directory / ".gitignore"
    if not gitignore.is_file():
        return []
    rules = []
    for line in gitignore.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line.removeprefix("!")
        dir_only = pattern.endswith("/")
        pattern = pattern.rstrip("/")
        anchored = "/" in pattern
        regex = _ignore_regex(pattern.lstrip("/"))
        rules.append((base, regex, anchored, dir_only, negated))
    return rules


def _ignored(rel: str, is_dir: bool, rules: list[tuple]) -> bool:
    """The last matching rule decides, as in git."""
    for base, regex, anchored, dir_only, negated in reversed(rules):
        if dir_only and not is_dir:
            continue
        target = rel[len(base) :] if anchored else rel.rsplit("/", 1)[-1]
        if regex.fullmatch(target):
            return not negated
    return False


@implements("COM-608", "COM-2864")
def _walk_files() -> list[str]:
    """File list by walking ROOT under the .gitignore rules, for a tree without git.

    Negated and nested rules are honoured; an ignored directory is not entered.
    """
    found: list[str] = []
    inherited: dict[str, list[tuple]] = {"": []}
    for d, dirs, names in os.walk(ROOT):
        path = Path(d)
        base = "" if path == ROOT else path.relative_to(ROOT).as_posix() + "/"
        rules = inherited[base] + _ignore_rules(path, base)
        kept = [x for x in dirs if x != ".git" and not _ignored(base + x, True, rules)]
        dirs[:] = kept
        inherited.update({f"{base}{x}/": rules for x in kept})
        found.extend(
            base + name
            for name in names
            if (path / name).is_file()
            and not _ignored(base + name, False, rules)
            and not _is_runtime_state_file(base + name)
        )
    return found


@implements("COM-2105", "COM-2864")
def _is_runtime_state_file(rel: str) -> bool:
    """Pipeline state at the project root is outside the public tree."""
    import fnmatch

    return "/" not in rel and any(
        fnmatch.fnmatchcase(rel, pattern) for pattern in PIPELINE_RUNTIME_STATE_FILES
    )


@implements("COM-608", "COM-2856", "COM-2864", "COM-3201")
def public_tree_files() -> list[str]:
    """Existing, non-ignored files of the working tree outside private paths.

    Uses a .gitignore-aware walk when git is unavailable.
    """
    out = git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
    files = [f for f in out.split("\0") if f] or _walk_files()
    return sorted(
        f
        for f in files
        if (ROOT / f).is_file()
        and not _private(f)
        and not f.startswith(PRIVATE_PARTS + BUILD_OUTPUT_PREFIXES)
        and not _is_runtime_state_file(f)
    )


@implements("COM-3201", "COM-3201.publish_open_sdk_web")
def publish_open_sdk_web(root: Path = ROOT) -> dict[str, object]:
    """Validate and return manifest metadata for the public @spec-editor/sdk-web package."""
    pkg_json_path = root / "packages" / "sdk-web" / "package.json"
    if not pkg_json_path.is_file():
        raise FileNotFoundError(f"Missing open SDK package manifest: {pkg_json_path}")
    manifest = json.loads(pkg_json_path.read_text(encoding="utf-8"))
    if manifest.get("private") is not False:
        raise ValueError("packages/sdk-web/package.json must set private: false")
    if manifest.get("license") not in ("MIT", "Apache-2.0"):
        raise ValueError(
            "packages/sdk-web/package.json must declare MIT or Apache-2.0 license"
        )
    return manifest


def snapshot_findings(snapshot: list[str], public: list[str]) -> list[tuple[str, str]]:
    """Compare a publication snapshot with the public tree.

    @implements COM-608
    """
    found = [(f, "private path in snapshot") for f in snapshot if _private(f)]
    found += [
        (f, "public file missing from snapshot") for f in public if f not in snapshot
    ]
    found += [
        (f, "file outside the public tree in snapshot")
        for f in snapshot
        if f not in public and not _private(f)
    ]
    return found


@implements("COM-608", "COM-2856")
def snapshot_main(export_dir: str | None) -> int:
    """Build the publication snapshot, verify it and optionally export it.

    @implements COM-608
    """
    public = public_tree_files()
    if not public:
        print("snapshot is empty: no files found in the public tree", file=sys.stderr)
        return 1
    found = snapshot_findings(list(public), public)
    if found:
        for rel, why in found:
            print(f"  {why:48s} {rel}")
        return 1
    if export_dir:
        dest = Path(export_dir)
        for rel in public:
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, target)
        from scripts.check_publication_snapshot import verify_export_imports

        verify_export_imports(dest, ROOT)
    print(f"OK: snapshot of {len(public)} file(s).")
    return 0


LANGUAGES = ("en", "es", "pt", "fr", "de", "ru", "tr", "id", "zh", "ko")
_PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def _yaml_load(path: Path):
    import yaml

    return yaml.safe_load(path.read_text(encoding="utf-8"))


def key_paths(node, prefix: str = "") -> set[str]:
    """Nested key set of a mapping; list items are indexed by their name/id."""
    out: set[str] = set()
    if isinstance(node, dict):
        for k, v in node.items():
            out.add(f"{prefix}{k}")
            out |= key_paths(v, f"{prefix}{k}.")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            tag = v.get("name") or v.get("id") if isinstance(v, dict) else None
            out |= key_paths(v, f"{prefix}[{tag if tag is not None else i}].")
    return out


def prompt_findings(
    lang: str, ref: dict, data: dict, rel: str
) -> list[tuple[str, str]]:
    """Key-set and placeholder differences of one prompt file against en.yaml."""
    found: list[tuple[str, str]] = []
    ref_keys, keys = key_paths(ref), key_paths(data)
    for k in sorted(ref_keys - keys):
        found.append((rel, f"missing key {k}"))
    for k in sorted(keys - ref_keys):
        found.append((rel, f"extra key {k}"))

    def walk(r, d, path):
        if isinstance(r, dict) and isinstance(d, dict):
            for k in r.keys() & d.keys():
                walk(r[k], d[k], f"{path}{k}.")
        elif isinstance(r, str) and isinstance(d, str):
            if sorted(_PLACEHOLDER.findall(r)) != sorted(_PLACEHOLDER.findall(d)):
                found.append((rel, f"placeholders differ at {path[:-1]}"))

    walk(ref, data, "")
    return found


def methodology_findings(ref: Path, path: Path, rel: str) -> list[tuple[str, str]]:
    """@implements COM-1544 — name each structural or value difference with its file."""
    from src.config.translation_parity import methodology_differences

    return [(rel, difference) for difference in methodology_differences(ref, path)]


def check_translation_completeness() -> list[tuple[str, str]]:
    """Every language has complete artefacts.

    @implements COM-1544
    @implements COM-1545
    @implements COM-2015.audit_changed_files_at_task_done
    """
    found: list[tuple[str, str]] = []
    prompts = ROOT / "data" / "prompts"
    meth = ROOT / "data" / "methodologies"
    missing = [
        (path.relative_to(ROOT).as_posix(), "missing translation reference")
        for path in (
            prompts / "en.yaml",
            meth / "software.yaml",
            meth / "_kernel.yaml",
        )
        if not path.is_file()
    ]
    if missing:
        return missing
    ref_prompts = _yaml_load(prompts / "en.yaml")
    ref_meth = meth / "software.yaml"
    for lang in LANGUAGES:
        p = prompts / f"{lang}.yaml"
        m = meth / ("software.yaml" if lang == "en" else f"software-{lang}.yaml")
        for path, check in (
            (p, lambda p, r: prompt_findings(lang, ref_prompts, _yaml_load(p), r)),
            (m, lambda p, r: methodology_findings(ref_meth, p, r)),
        ):
            rel = path.relative_to(ROOT).as_posix()
            if not path.is_file():
                found.append((rel, "missing translated file"))
            elif lang != "en" or path != p:
                found.extend(check(path, rel))
    # _kernel.yaml: a translated variant, where one exists, keeps its structure.
    ref_kernel = meth / "_kernel.yaml"
    for lang in LANGUAGES[1:]:
        k = meth / f"_kernel-{lang}.yaml"
        if k.is_file():
            rel = k.relative_to(ROOT).as_posix()
            found.extend(methodology_findings(ref_kernel, k, rel))
    # Each other canonical methodology has its own language counterparts.
    for ref in sorted(meth.glob("*.yaml")):
        base, _, lang = ref.stem.rpartition("-")
        if ref.stem in ("software", "_kernel") or (base and lang in LANGUAGES):
            continue
        for lang in LANGUAGES[1:]:
            path = meth / f"{ref.stem}-{lang}.yaml"
            rel = path.relative_to(ROOT).as_posix()
            if not path.is_file():
                found.append((rel, "missing translated file"))
            else:
                found.extend(methodology_findings(ref, path, rel))
    return found


def translation_artefacts(rel: str) -> list[str]:
    """All language versions of the translated artefact ``rel`` belongs to."""
    prompts = [f"data/prompts/{lang}.yaml" for lang in LANGUAGES]
    meth = [
        "data/methodologies/"
        + ("software.yaml" if lang == "en" else f"software-{lang}.yaml")
        for lang in LANGUAGES
    ]
    for group in (prompts, meth):
        if rel in group:
            return group
    return []


def check_changed_translations(files: list[str]) -> list[tuple[str, str]]:
    """@implements COM-1544 — audit only changed files plus their language counterparts."""
    scope = {c for rel in files for c in translation_artefacts(rel)}
    if not scope:
        return []
    return [f for f in check_translation_completeness() if f[0] in scope]


@implements("COM-2674", note="CLI entrypoint supporting --json rule-format output.")
def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    snapshot, json_mode, export, raw_requested = _parse_args(args)
    if snapshot:
        return snapshot_main(export)
    # A task may have committed its edits already. Explicit inputs must be
    # inspected even when git status is clean, including non-Python files.
    scoped = raw_requested is not None
    requested = (
        {
            rel
            for rel in raw_requested
            if not _private(rel)
            and not rel.startswith(PRIVATE_PARTS + BUILD_OUTPUT_PREFIXES)
        }
        if raw_requested is not None
        else None
    )
    files = sorted(requested) if scoped else candidate_files()
    flagged: list[tuple[str, str]] = []

    for rel in files:
        p = _resolve_file(rel)
        if SUSPICIOUS_NAMES.search(rel) and rel not in ALLOWED_SUSPICIOUS_FILES:
            flagged.append((rel, "suspicious name (backup/generated/binary)"))
        if (
            not rel.startswith(PUBLIC_PLUGIN_PREFIXES)
            and any(rel.startswith(d) for d in SUSPICIOUS_TOP_DIRS)
        ) or any(f"/{d}" in f"/{rel}" for d in SUSPICIOUS_ANY_DIRS):
            flagged.append((rel, "generated or local state directory"))
        if rel in ("local.yaml", ".env") or rel.endswith("/local.yaml"):
            flagged.append((rel, "local configuration must never be committed"))
        if not p.is_file():
            continue
        if p.stat().st_size > 2_000_000:
            flagged.append((rel, f"large file ({p.stat().st_size // 1024} KiB)"))
        if rel.startswith(FIXTURE_PREFIX):
            try:
                ftext = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                ftext = ""
            n = sum(1 for line in ftext.splitlines() if CYRILLIC.search(line))
            if n:
                flagged.append((rel, f"Cyrillic in fixture ({n} line(s))"))
        if p.suffix.lower() in CODE_SUFFIXES or rel.endswith(
            ("Makefile", "Dockerfile")
        ):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if SECRET_PATTERNS.search(text):
                flagged.append((rel, "looks like a secret"))
            if (
                rel != SELF
                and not rel.startswith(ALLOWED_CYRILLIC_PREFIXES)
                and PRIVATE_PLUGIN_NAMES.search(text)
            ):
                n = sum(
                    1 for line in text.splitlines() if PRIVATE_PLUGIN_NAMES.search(line)
                )
                flagged.append((rel, f"names a private plugin ({n} line(s))"))
            if rel.startswith(PLUGIN_MODULE_ROOT) and p.suffix.lower() == ".py":
                signal = classify_plugin_placement(text)
                if signal is not None:
                    flagged.append((rel, f"plugin logic in public tree: {signal}"))
        if (
            (p.suffix.lower() in DOC_SUFFIXES or rel in DOC_FILES)
            and not rel.startswith(ALLOWED_CYRILLIC_PREFIXES)
            and rel not in ALLOWED_TERM_FILES
        ):
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            hits = [
                line for line in text.splitlines() if CLOSED_LOOP_TERMS.search(line)
            ]
            if hits:
                flagged.append(
                    (
                        rel,
                        f"closed-loop term in docs ({len(hits)} line(s): {hits[0].strip()[:60]!r})",
                    )
                )
            if PRIVATE_PLUGIN_NAMES.search(text):
                n = sum(
                    1 for line in text.splitlines() if PRIVATE_PLUGIN_NAMES.search(line)
                )
                flagged.append((rel, f"names a private plugin ({n} line(s))"))

    if requested is None:
        flagged.extend(placement_findings())
        flagged.extend(cyrillic_findings(files))
        public = public_tree_files()
        all_files = sorted(set(files) | set(public))
        flagged.extend(flag_backup_files(all_files))
        flagged.extend(audit_crates_plugin_names(all_files))
        flagged.extend(plugin_test_findings(public))
        flagged.extend(plugin_mention_findings(public))
        flagged.extend(banned_name_findings(public))
        flagged.extend(translation_findings())
        flagged.extend(check_translation_completeness())
    else:
        if any(rel.startswith(("src/", "tests/", "scripts/")) for rel in files):
            flagged.extend(placement_findings())
        flagged.extend(cyrillic_findings(files))
        flagged.extend(flag_backup_files(files))
        flagged.extend(audit_crates_plugin_names(files))
        flagged.extend(plugin_test_findings(files))
        flagged.extend(plugin_mention_findings(files))
        flagged.extend(banned_name_findings(files))
        if any(
            rel.startswith(("data/prompts/", "data/methodologies/")) for rel in files
        ):
            flagged.extend(translation_findings())
            flagged.extend(check_translation_completeness())
        flagged = [
            (rel, why)
            for rel, why in flagged
            if _split_finding_location(rel)[0] in requested
        ]

    if json_mode:
        print(json.dumps(format_rule_findings(flagged)))
        return 1 if flagged else 0

    if flagged:
        print(f"{len(flagged)} finding(s) in {len(files)} candidate file(s):\n")
        for rel, why in flagged:
            print(f"  {why:48s} {rel}")
        return 1
    print(f"OK: {len(files)} candidate file(s), nothing flagged.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
