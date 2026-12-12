""""""

import importlib.util
import json
from pathlib import Path

import pytest

from src.tracing import implements_module, verifies

implements_module("COM-385")


_spec = importlib.util.spec_from_file_location(
    "check_public_tree",
    Path(__file__).resolve().parent.parent / "scripts" / "check_public_tree.py",
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)

# Built from pieces so this file itself never names the plugin.
PAID_NAME = "Auto" + "nomic"
FORMER = "P" + "ro"


def test_public_tree_banned_plugin_names(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text(f"ok\nspec-editor {PAID_NAME} here\n")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "ui-presentation.json").write_text(
        '{\n  "x": "' + FORMER + ' plugin"\n}\n'
    )
    (tmp_path / "cli.py").write_text(
        f'HELP = "Run the queue"\nraise SystemExit("{FORMER} license required")\n'
    )
    (tmp_path / "Makefile").write_text("test-" + FORMER.lower() + ": ## suite\n")
    (tmp_path / "c.txt").write_text(
        "clean\nmodel: deepseek/deepseek-v4-" + FORMER.lower() + "\nDeepSeek V4 Pro\n"
    )
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    files = ["a.md", "config/ui-presentation.json", "cli.py", "Makefile", "c.txt"]
    found = audit.banned_name_findings(files)
    assert [f for f, _ in found] == [
        "a.md:2",
        "config/ui-presentation.json:2",
        "cli.py:2",
        "Makefile:1",
    ]


def test_public_tree_banned_plugin_names_exit_nonzero(tmp_path, monkeypatch, capsys):
    (tmp_path / "README.md").write_text(f"# spec-editor {PAID_NAME}\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    assert audit.main() == 1
    assert "README.md:1" in capsys.readouterr().out


@verifies("REQ-483", note="the source tree outside tests names no host id.")
def test_no_literal_host_id():
    """"""
    import re

    root = Path(__file__).resolve().parent.parent
    host_id = re.compile(r"\bHOST-[A-Za-z][A-Za-z0-9_]*")
    found = []
    for base in (root / "src", root / "plugins" / "cycle" / "src"):
        for path in base.rglob("*.py"):
            if {"tests", "__pycache__", "node_modules"} & set(path.parts):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if host_id.search(line):
                    found.append(f"{path.relative_to(root)}:{n}")
    assert not found, found


def test_placement_names_indicator():
    found = audit.classify_plugin_placement("import celery\n")
    assert found.startswith("task queue") and "celery" in found
    assert audit.classify_plugin_placement("import os\n") is None


def test_public_tree_placement_violation_exits_nonzero(tmp_path, monkeypatch, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "pool.py").write_text("from x import account_pool\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    assert audit.main() == 1
    out = capsys.readouterr().out
    assert "src/pool.py" in out and "account pool" in out and "account_pool" in out


def test_public_tree_placement_violation_absent_exits_zero(tmp_path, monkeypatch):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "ok.py").write_text("import os\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    assert audit.main() == 0
    # The word checks still run next to the placement check.
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "t.py").write_text("x = '" + chr(0x436) + "'\n")
    assert audit.main() == 1


#: Every concern COM-385 names, as (reported concern, name a module would use).
PLACEMENT_NAMES = [
    ("execution data", "read_log"),  # logs
    ("execution data", "read_host_stand"),  # hosts
    ("execution data", "resolve_test_host"),
    ("execution data", "probe_host_programs"),
    ("execution data", "open_journal_incidents"),  # incidents
    ("execution data", "record_deployment"),  # deployments
    ("task queue", "task_queue"),
    ("task queue", "TaskQueue"),
    ("deploy", "run_deploy"),
    ("account pool", "account_pool"),
    ("account pool", "record_account_limit"),  # limits
    ("account pool", "park_limited_account"),
    ("account pool", "AccountLimits"),
]


def _audit_tree(monkeypatch, capsys, root, **files):
    """Run the audit on a tree of ``files``; return (exit code, report lines)."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    _quiet(monkeypatch, root)
    monkeypatch.setattr("sys.argv", ["check_public_tree.py"])
    code = audit.main()
    return code, capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    "use",
    ["from x import {name}\n", "import x\n\n\ndef f():\n    return x.{name}(1)\n"],
    ids=["import", "call"],
)
@pytest.mark.parametrize(("concern", "name"), PLACEMENT_NAMES)
@verifies("COM-385", note="each plugin concern is found by import and by call.")
def test_public_tree_placement_violation_names_module_and_indicator(
    tmp_path, monkeypatch, capsys, concern, name, use
):
    # A neutral file name: only the import or the call can classify the module.
    code, report = _audit_tree(
        monkeypatch,
        capsys,
        tmp_path,
        **{"src/pkg/neutral.py": use.format(name=name), "src/pkg/ok.py": "import os\n"},
    )
    assert code == 1
    [line] = [ln for ln in report if "src/pkg/" in ln]
    assert line.split()[-1] == "src/pkg/neutral.py"
    assert f"plugin logic in public tree: {concern}" in line
    assert name in line.split(": ", 2)[2]


@verifies("COM-385", note="several misplaced modules are all printed.")
def test_public_tree_placement_violation_prints_every_module(
    tmp_path, monkeypatch, capsys
):
    files = {
        f"src/m{i}.py": f"import x\nx.{n}()\n"
        for i, (_, n) in enumerate(PLACEMENT_NAMES)
    }
    code, report = _audit_tree(monkeypatch, capsys, tmp_path, **files)
    assert code == 1
    assert {ln.split()[-1] for ln in report if "src/m" in ln} == set(files)


@pytest.mark.parametrize(
    ("text", "finding"),
    [
        ("x = '" + chr(0x436) + "'\n", "Cyrillic"),
        ("# see spec_editor_" + "cycle\n", "names a private plugin"),
        ("KEY = 'sk-" + "a" * 24 + "'\n", "looks like a secret"),
    ],
    ids=["cyrillic", "plugin-mention", "secret"],
)
@verifies("COM-385", note="the placement check is added to the word checks.")
def test_public_tree_placement_violation_keeps_the_word_checks(
    tmp_path, monkeypatch, capsys, text, finding
):
    code, report = _audit_tree(monkeypatch, capsys, tmp_path, **{"src/word.py": text})
    assert code == 1
    assert any(finding in ln and "src/word.py" in ln for ln in report), report
    assert not any("plugin logic in public tree" in ln for ln in report), report
    # Beside a misplaced module both kinds of finding are printed.
    code, report = _audit_tree(
        monkeypatch,
        capsys,
        tmp_path,
        **{"src/queue_user.py": "from x import task_queue\n"},
    )
    assert code == 1
    assert any(finding in ln and "src/word.py" in ln for ln in report), report
    assert any(
        "plugin logic in public tree: task queue" in ln and "src/queue_user.py" in ln
        for ln in report
    ), report


def test_public_tree_execution_data_import_flagged(tmp_path, monkeypatch, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "logs.py").write_text("import docker\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    assert audit.main() == 1
    out = capsys.readouterr().out
    assert "src/logs.py" in out and "execution data" in out and "import docker" in out


def _quiet(monkeypatch, tmp_path, *files):
    """Audit ``tmp_path`` with ``files`` as the ``git ls-files -z`` output."""
    listing = "".join(f"{f}\0" for f in files)
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: listing)
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])


@verifies("COM-1958")
def test_backup_files_flagged(tmp_path, monkeypatch, capsys):
    """"""
    names = ["a.py.bak", "b.py.bak_20261031", "c.md.orig", "d.txt~"]
    for n in names:
        (tmp_path / n).write_text("x\n")
    _quiet(monkeypatch, tmp_path, *names)
    assert audit.main() == 1
    out = capsys.readouterr().out
    for n in names:
        assert n in out
    # Clean tree.
    clean = tmp_path / "clean"
    clean.mkdir()
    (clean / "ok.md").write_text("fine\n")
    _quiet(monkeypatch, clean, "ok.md")
    assert audit.main() == 0


@verifies("COM-1958", note="sed -i '' leftovers (*.py-E) are flagged.")
def test_py_e_backup_flagged(tmp_path, monkeypatch, capsys):
    """"""
    (tmp_path / "test_x.py-E").write_text("x\n")
    _quiet(monkeypatch, tmp_path, "test_x.py-E")
    assert audit.main() == 1
    assert "test_x.py-E" in capsys.readouterr().out


@verifies("COM-1958", note="a sed -i '' leftover *.py-E is reported by path.")
def test_py_e_backup_flagged(tmp_path, monkeypatch, capsys):
    """"""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py-E").write_text("x\n")
    _quiet(monkeypatch, tmp_path, "tests/test_x.py-E")
    assert audit.main() == 1
    assert "tests/test_x.py-E" in capsys.readouterr().out
    assert audit.flag_backup_files(["tests/test_x.py", "a.orig"]) == [
        ("a.orig", "backup or scratch file")
    ]


@verifies("COM-1957", note=".gitignore excludes backup and scratch files.")
def test_gitignore_backup_files(tmp_path):
    """

    The rules are checked in a scratch repository holding a copy of the
    repository .gitignore, so the test also runs in a tree without .git.
    """
    import shutil
    import subprocess

    root = Path(__file__).resolve().parent.parent
    shutil.copy(root / ".gitignore", tmp_path / ".gitignore")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    for n in ["src/example.py.bak_hotfix", "x.bak", "x.bak_1", "x.orig", "x~"]:
        r = subprocess.run(
            ["git", "check-ignore", "-q", "--no-index", n],
            cwd=tmp_path,
            capture_output=True,
        )
        assert r.returncode == 0, n


_SUBMISSION = (
    Path(__file__).resolve().parent.parent / "scripts" / "check_plugin_submission.py"
)


def _run_submission_check(root):
    import subprocess
    import sys

    return subprocess.run(
        [sys.executable, "-I", str(_SUBMISSION), str(root)],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _plugin_copy(tmp_path):
    import shutil

    root = Path(__file__).resolve().parent.parent
    copy = tmp_path / "plugin"
    shutil.copytree(root / ".claude-plugin", copy / ".claude-plugin")
    shutil.copy(root / ".mcp.json", copy / ".mcp.json")
    skills = json.loads((root / ".claude-plugin" / "plugin.json").read_text())["skills"]
    if (root / skills).is_dir():
        shutil.copytree(root / skills, copy / skills)
    return copy


@verifies("COM-2052", "COM-2049", "REQ-420")
def test_check_plugin_submission_on_plugin():
    """The shipped plugin folder passes the check, including its pinned launcher."""
    result = _run_submission_check(Path(__file__).resolve().parent.parent)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""


def _localhost(copy):
    (copy / ".claude-plugin" / "notes.md").write_text("see http://localhost:8080\n")


def _launcher(command, args):
    def mutate(copy):
        (copy / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"s": {"command": command, "args": args}}})
        )

    return mutate


def _missing_field(copy):
    path = copy / ".claude-plugin" / "plugin.json"
    manifest = json.loads(path.read_text())
    del manifest["license"]
    path.write_text(json.dumps(manifest))


def _binary(copy):
    (copy / ".claude-plugin" / "tool.bin").write_bytes(b"\x7fELF\0\0\1")


def _large(copy):
    (copy / ".claude-plugin" / "big.md").write_bytes(b"a\n" * (128 * 1024 + 1))


@pytest.mark.parametrize(
    ("mutate", "finding"),
    [
        (_localhost, "http://localhost URL"),
        (_launcher("npx", ["-y", "some-server"]), "launcher is not pinned"),
        (_launcher("uvx", ["spec-editor", "mcp"]), "launcher is not pinned"),
        (_missing_field, "missing manifest field 'license'"),
        (_binary, "binary file"),
        (_large, "file over 256 KiB"),
    ],
    ids=["localhost", "npx", "uvx", "manifest", "binary", "large"],
)
@verifies("COM-2052", note="each offline rule fails a temporary copy (E4, F2).")
def test_check_plugin_submission_findings_exit_nonzero(tmp_path, mutate, finding):
    """"""
    copy = _plugin_copy(tmp_path)
    assert _run_submission_check(copy).returncode == 0
    mutate(copy)
    result = _run_submission_check(copy)
    assert result.returncode != 0
    assert finding in result.stdout


@verifies(
    "COM-2105",
    note="(audit_public_tree_scope): private parts are skipped without .git.",
)
def test_private_parts_not_audited(tmp_path, monkeypatch, capsys):
    """"""
    (tmp_path / "aspects").mkdir()
    (tmp_path / "aspects" / "a.md").write_text(f"spec-editor {PAID_NAME}\n")
    (tmp_path / "methodology.yaml").write_text(f"name: {PAID_NAME}\n")
    (tmp_path / "plugins" / "cycle").mkdir(parents=True)
    (tmp_path / "plugins" / "cycle" / "x.py").write_text(f"# {PAID_NAME}\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
    monkeypatch.setattr(audit, "translation_findings", lambda: [])
    assert not (tmp_path / ".git").exists()
    assert audit.main() == 0
    capsys.readouterr()
    (tmp_path / "README.md").write_text(f"# spec-editor {PAID_NAME}\n")
    assert audit.main() == 1
    assert "README.md:1" in capsys.readouterr().out


@verifies("COM-2105", note="questions.jsonl.*.tmp is never audited.")
def test_question_store_tmp_ignored(tmp_path, monkeypatch):
    """"""
    (tmp_path / "questions.jsonl.123.tmp").write_text("x")
    (tmp_path / "README.md").write_text("ok\n")
    monkeypatch.setattr(audit, "ROOT", tmp_path)
    monkeypatch.setattr(audit, "git", lambda *a: "")
    files = audit.public_tree_files()
    assert "README.md" in files
    assert "questions.jsonl.123.tmp" not in files


@verifies(
    "COM-2674",
    note="--json prints [] with exit 0 on a clean tree and [{file, line, rule}] with exit 1 on violations.",
)
def test_public_tree_json_mode_clean_and_violation(tmp_path, monkeypatch, capsys):
    (tmp_path / "README.md").write_text("Clean documentation.\n", encoding="utf-8")
    _quiet(monkeypatch, tmp_path, "README.md")

    assert audit.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []

    (tmp_path / "README.md").write_text(
        f"Clean line\nspec-editor {PAID_NAME}\n", encoding="utf-8"
    )
    assert audit.main(["--json"]) == 1
    findings = json.loads(capsys.readouterr().out)
    assert isinstance(findings, list) and len(findings) >= 1
    for item in findings:
        assert {"file", "line", "rule"}.issubset(item.keys())
        assert isinstance(item["file"], str) and item["file"]
        assert isinstance(item["line"], int) and item["line"] >= 1
        assert isinstance(item["rule"], str) and item["rule"]
    assert any(
        item["file"] == "README.md" and item["line"] == 2 and "banned" in item["rule"]
        for item in findings
    )


@verifies(
    "COM-2674",
    note="--json supports positional file arguments and --files in either order.",
)
@pytest.mark.parametrize(
    "argv_factory",
    [
        lambda target: ["--json", target],
        lambda target: ["--json", "--files", target],
        lambda target: ["--files", target, "--json"],
    ],
    ids=["positional", "json-then-files", "files-then-json"],
)
def test_public_tree_json_mode_scoped_files(
    tmp_path, monkeypatch, capsys, argv_factory
):
    (tmp_path / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "bad.py").write_text(f"a = 1\n# {PAID_NAME}\n", encoding="utf-8")
    _quiet(monkeypatch, tmp_path, "clean.py", "bad.py")

    assert audit.main(argv_factory("clean.py")) == 0
    assert json.loads(capsys.readouterr().out) == []

    assert audit.main(argv_factory("bad.py")) == 1
    findings = json.loads(capsys.readouterr().out)
    assert findings
    assert all(item["file"] == "bad.py" for item in findings)
    assert any(item["line"] == 2 for item in findings)


@verifies(
    "COM-2674",
    note="subprocess CLI --json works with external file paths and exit codes 0/1.",
)
def test_public_tree_json_mode_cli_subprocess(tmp_path):
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parent.parent
    script = repo_root / "scripts" / "check_public_tree.py"
    clean = tmp_path / "clean.py"
    clean.write_text("def ok():\n    return 1\n", encoding="utf-8")
    dirty = tmp_path / "dirty.md"
    dirty.write_text(f"header\nuse {PAID_NAME} here\n", encoding="utf-8")

    res_clean = subprocess.run(
        [sys.executable, str(script), "--json", str(clean)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_clean.returncode == 0, res_clean.stderr
    assert json.loads(res_clean.stdout) == []

    res_dirty = subprocess.run(
        [sys.executable, str(script), "--json", str(dirty)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_dirty.returncode == 1, res_dirty.stderr
    findings = json.loads(res_dirty.stdout)
    assert findings
    assert any(
        item["file"] == str(dirty)
        and item["line"] == 2
        and isinstance(item["rule"], str)
        and bool(item["rule"])
        for item in findings
    )
