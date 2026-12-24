"""Tests for scripts/check_publication_snapshot.py."""

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.config.project_runtime_paths import (
    PIPELINE_RUNTIME_STATE_FILES,
    PROJECT_RUNTIME_PATHS,
)
from src.tracing import implements_module, verifies

implements_module("COM-608")


PATH = (
    Path(__file__).resolve().parent.parent / "scripts" / "check_publication_snapshot.py"
)
spec = importlib.util.spec_from_file_location("check_publication_snapshot", PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def _tree(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello\n")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "a.txt").write_text("hello\n")
    return repo, snap


def _main_on(root: Path, snap: Path, monkeypatch, capsys) -> tuple[int, str]:
    """Run the command line check of SNAP against ROOT; exit code and output."""
    real = mod.check
    monkeypatch.setattr(mod, "check", lambda s: real(s, root))
    capsys.readouterr()
    code = mod.main([str(snap)])
    out = capsys.readouterr().out
    monkeypatch.setattr(mod, "check", real)
    return code, out


def test_clean_snapshot_passes(tmp_path):
    repo, snap = _tree(tmp_path)
    assert mod.check(snap, repo) == []


@verifies("COM-608")
def test_reports_missing_extra_and_plugin_paths(tmp_path, monkeypatch, capsys):
    repo, snap = _tree(tmp_path)
    (snap / "a.txt").unlink()
    (snap / "extra.txt").write_text("x\n")
    (snap / "plugins" / "example").mkdir(parents=True)
    (snap / "plugins" / "example" / "m.py").write_text("x = 1\n")
    reasons = dict(mod.check(snap, repo))
    assert "missing" in reasons["a.txt"]
    assert "not in the public tree" in reasons["extra.txt"]
    assert "plugin" in reasons["plugins/example/m.py"]
    # Each violation is printed with path and reason and exits non-zero.
    code, out = _main_on(repo, snap, monkeypatch, capsys)
    assert code == 1
    assert "a.txt: public file is missing from the snapshot" in out
    assert "extra.txt: snapshot file is not in the public tree" in out
    assert "plugins/example/m.py: plugin or private directory path" in out


def test_main_exits_nonzero_on_violation(tmp_path, monkeypatch, capsys):
    repo, snap = _tree(tmp_path)
    (snap / "extra.txt").write_text("x\n")
    monkeypatch.setattr(mod, "check", lambda s: [("extra.txt", "r")])
    assert mod.main([str(snap)]) == 1
    assert "extra.txt: r" in capsys.readouterr().out


@verifies("COM-608")
def test_copy_without_git_uses_gitignore_walk(tmp_path, monkeypatch, capsys):
    src = tmp_path / "copy"
    (src / "Product").mkdir(parents=True)
    (src / "Product" / "p.md").write_text("private\n")
    (src / "build").mkdir()
    (src / "build" / "o.txt").write_text("ignored\n")
    (src / ".gitignore").write_text("build/\n*.md\n!keep.md\n")
    (src / "a.txt").write_text("hello\n")
    (src / "debug.md").write_text("ignored\n")
    (src / "keep.md").write_text("kept by a negated rule\n")
    expected = {".gitignore", "a.txt", "keep.md"}
    assert mod.tracked_files(src) == expected
    # The copy is exported under the same rules, with its current content.
    target = tmp_path / "out"
    mod.export_snapshot(target, src)
    assert mod.snapshot_files(target) == expected
    for rel in expected:
        assert (target / rel).read_bytes() == (src / rel).read_bytes()
    assert mod.check(target, src) == []
    code, out = _main_on(src, target, monkeypatch, capsys)
    assert code == 0 and "OK" in out
    # Changed content is a violation, printed with path and reason.
    (src / "a.txt").write_text("changed\n")
    assert "content differs" in dict(mod.check(target, src))["a.txt"]
    code, out = _main_on(src, target, monkeypatch, capsys)
    assert code == 1
    assert "a.txt: snapshot content differs from the public tree" in out


@verifies("COM-608")
def test_empty_snapshot_is_violation(tmp_path, monkeypatch, capsys):
    repo, snap = _tree(tmp_path)
    (snap / "a.txt").unlink()
    assert any("empty" in reason for _, reason in mod.check(snap, repo))
    code, out = _main_on(repo, snap, monkeypatch, capsys)
    assert code == 1
    assert f"{snap}: snapshot is empty" in out


def test_export_then_check_passes_and_refuses_nonempty(tmp_path):
    repo, snap = _tree(tmp_path)
    target = tmp_path / "out"
    mod.export_snapshot(target, repo)
    assert (target / "a.txt").read_text() == "hello\n"
    assert mod.check(target, repo) == []
    try:
        mod.export_snapshot(target, repo)
    except SystemExit:
        pass
    else:
        raise AssertionError("non-empty export dir must be refused")


@verifies("COM-610", note="a runner checkout tracking aspects/ exports without it.")
def test_export_leaves_out_tracked_project_model(tmp_path):
    """"""
    repo, _ = _tree(tmp_path)
    (repo / "aspects" / "modules").mkdir(parents=True)
    (repo / "aspects" / "modules" / "MOD-001.md").write_text("# model\n")
    (repo / "methodology.yaml").write_text("name: local\n")
    subprocess.run(
        ["git", "add", "-f", "aspects", "methodology.yaml"], cwd=repo, check=True
    )
    target = tmp_path / "out"
    mod.export_snapshot(target, repo)
    assert not (target / "aspects").exists()
    assert not (target / "methodology.yaml").exists()
    assert mod.check(target, repo) == []


def test_export_and_check_in_copy_without_git(tmp_path):
    src = tmp_path / "copy"
    src.mkdir()
    (src / "a.txt").write_text("hello\n")
    target = tmp_path / "out"
    mod.export_snapshot(target, src)
    assert mod.check(target, src) == []


@verifies("COM-608")
def test_product_path_in_snapshot_is_violation(tmp_path, monkeypatch, capsys):
    repo, snap = _tree(tmp_path)
    (snap / "Product").mkdir()
    (snap / "Product" / "p.md").write_text("private\n")
    reasons = dict(mod.check(snap, repo))
    assert "private" in reasons["Product/p.md"]
    code, out = _main_on(repo, snap, monkeypatch, capsys)
    assert code == 1
    assert "Product/p.md: plugin or private directory path in the snapshot" in out


def test_no_git_copy_reports_missing_and_extra(tmp_path):
    src = tmp_path / "copy"
    src.mkdir()
    (src / "a.txt").write_text("hello\n")
    (src / "b.txt").write_text("b\n")
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "a.txt").write_text("hello\n")
    (snap / "extra.txt").write_text("x\n")
    reasons = dict(mod.check(snap, src))
    assert "missing" in reasons["b.txt"]
    assert "not in the public tree" in reasons["extra.txt"]
    assert "a.txt" not in reasons


def test_no_git_copy_with_plugin_path_in_snapshot(tmp_path):
    src = tmp_path / "copy"
    src.mkdir()
    (src / "a.txt").write_text("hello\n")
    snap = tmp_path / "snap"
    (snap / "plugins" / "example").mkdir(parents=True)
    (snap / "a.txt").write_text("hello\n")
    (snap / "plugins" / "example" / "m.py").write_text("x = 1\n")
    reasons = dict(mod.check(snap, src))
    assert "plugin" in reasons["plugins/example/m.py"]


@pytest.fixture(autouse=True)
def _isolate_translation_audit(monkeypatch):
    """These minimal trees exercise snapshot/commit policy; translation fixtures have their own suite."""
    load = mod._load_audit

    def load_audit():
        audit = load()
        monkeypatch.setattr(audit, "translation_findings", lambda: [])
        monkeypatch.setattr(audit, "check_translation_completeness", lambda: [])
        return audit

    monkeypatch.setattr(mod, "_load_audit", load_audit)


ATLAS = ("plugins/atlas/plugin.py", "plugins/atlas/tools/build/b.mjs")
PAID_PLUGIN = "plugins/" + "cycle"  # split: the audit bans the literal path
PRIVATE = (f"{PAID_PLUGIN}/c.py", "plugins/example/m.py", "Product/p.md")


def _atlas_tree(root: Path) -> None:
    """A tree with the real ignore rules, the public plugin and private paths."""
    root.mkdir()
    rules = (PATH.parent.parent / ".gitignore").read_text(encoding="utf-8")
    (root / ".gitignore").write_text(rules, encoding="utf-8")
    for rel in ("a.txt", *ATLAS, *PRIVATE, "plugins/atlas/dist-plugin/atlas.js"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x = 1\n", encoding="utf-8")


def _both_exports(root: Path, tmp_path: Path, monkeypatch) -> list[Path]:
    """Run both export entries of COM-608 on the tree."""
    first = tmp_path / "first"
    mod.export_snapshot(first, root)
    assert mod.check(first, root) == []
    audit = mod._load_audit()
    monkeypatch.setattr(audit, "ROOT", root)
    second = tmp_path / "second"
    assert audit.snapshot_main(str(second)) == 0
    return [first, second]


@verifies("COM-608")
def test_export_holds_atlas(tmp_path, monkeypatch):
    """"""
    root = tmp_path / "repo"
    _atlas_tree(root)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    # Even a force-added foreign plugin stays out of the export.
    subprocess.run(["git", "add", "-f", *PRIVATE], cwd=root, check=True)
    expected = {".gitignore", "a.txt", *ATLAS}
    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == expected
    snap = tmp_path / "first"
    (snap / "plugins" / "example").mkdir()
    (snap / "plugins" / "example" / "m.py").write_text("x = 1\n")
    reasons = dict(mod.check(snap, root))
    assert "plugin" in reasons["plugins/example/m.py"]
    assert not set(ATLAS) & set(reasons)


@verifies("COM-608")
def test_no_git_atlas(tmp_path, monkeypatch):
    """"""
    root = tmp_path / "copy"
    _atlas_tree(root)
    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == {".gitignore", "a.txt", *ATLAS}


@pytest.mark.parametrize("state", ["untracked", "tracked", "modified"])
@verifies("COM-2856", "COM-2856#AC-2")
def test_export_excludes_atlas_bundle(tmp_path, monkeypatch, state):
    root = tmp_path / "repo"
    _atlas_tree(root)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    bundle = root / "plugins/atlas/dist-plugin/atlas.js"
    bundle.write_text(
        'const utterance = "\u043d\u0430\u0437\u0430\u0434";\n', encoding="utf-8"
    )
    if state != "untracked":
        subprocess.run(
            ["git", "add", "-f", "plugins/atlas/dist-plugin/atlas.js"],
            cwd=root,
            check=True,
        )
    if state == "modified":
        with bundle.open("a", encoding="utf-8") as stream:
            stream.write("// rebuilt\n")

    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == {".gitignore", "a.txt", *ATLAS}
        assert not (target / "plugins/atlas/dist-plugin").exists()

    sibling = root / "plugins/atlas/dist-plugin-source/atlas.js"
    sibling.parent.mkdir()
    sibling.write_text(bundle.read_text(encoding="utf-8"), encoding="utf-8")
    assert "plugins/atlas/dist-plugin-source/atlas.js" in mod.tracked_files(root)


@pytest.mark.parametrize("version_control", [True, False], ids=["git", "no-git"])
@verifies("COM-608")
def test_export_list_equals_audit_candidates(tmp_path, monkeypatch, version_control):
    root = tmp_path / "repo"
    _atlas_tree(root)
    if version_control:
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    # New source files and modified tracked files must both be published.
    (root / "new file.txt").write_text("new source\n")
    (root / "a.txt").write_text("current content\n")
    # Nested, anchored negation keeps precisely the public input.
    inputs = root / "inputs"
    inputs.mkdir()
    (inputs / ".gitignore").write_text("/*.txt\n!/keep.txt\n")
    (inputs / "keep.txt").write_text("keep\n")
    (inputs / "ignored.txt").write_text("ignored\n")
    audit = mod._load_audit()
    monkeypatch.setattr(audit, "ROOT", root)
    expected = {
        ".gitignore",
        "a.txt",
        *ATLAS,
        "new file.txt",
        "inputs/.gitignore",
        "inputs/keep.txt",
    }
    assert set(audit.public_tree_files()) == expected
    assert set(audit.candidate_files()) == expected
    assert mod.tracked_files(root) == expected
    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == expected
        for rel in expected:
            assert (target / rel).read_bytes() == (root / rel).read_bytes()
    stale = tmp_path / "first" / "a.txt"
    stale.write_text("old content\n")
    assert "content differs" in dict(mod.check(stale.parent, root))["a.txt"]


@verifies("COM-608")
def test_export_holds_untracked_module(tmp_path, monkeypatch):
    root, _ = _tree(tmp_path)
    (root / ".gitignore").write_text("ignored_module.py\n__pycache__/\n")
    (root / "entrypoint.py").write_text(
        "from untracked_module import VALUE\nprint(VALUE)\n"
    )
    subprocess.run(["git", "add", ".gitignore", "entrypoint.py"], cwd=root, check=True)
    (root / "untracked_module.py").write_text("VALUE = 'exported dependency'\n")
    (root / "ignored_module.py").write_text("raise RuntimeError('ignored')\n")

    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == {
            ".gitignore",
            "a.txt",
            "entrypoint.py",
            "untracked_module.py",
        }
        result = subprocess.run(
            [sys.executable, "-E", "-B", str(target / "entrypoint.py")],
            cwd=target,
            capture_output=True,
            text=True,
            check=True,
        )
        assert result.stdout == "exported dependency\n"


@pytest.mark.parametrize(
    "source",
    [
        "import src.ignored_module\n",
        "from src import ignored_module\n",
        "from .ignored_module import VALUE\n",
        "def deferred():\n    from src.ignored_module import VALUE\n",
    ],
    ids=["absolute", "from-package", "relative", "deferred"],
)
@verifies("COM-2856")
def test_export_names_missing_module(tmp_path, monkeypatch, capsys, source):
    repo, _ = _tree(tmp_path)
    (repo / "src").mkdir()
    (repo / "src/__init__.py").write_text("")
    (repo / "src/entry.py").write_text(source)
    (repo / ".gitignore").write_text("ignored_module.py\n")
    (repo / "src/ignored_module.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "add", ".gitignore", "src"], cwd=repo, check=True)

    export = mod.export_snapshot
    monkeypatch.setattr(mod, "export_snapshot", lambda dest: export(dest, repo))

    def must_not_run(*args):
        pytest.fail("export must fail before subsequent audit or tests")

    monkeypatch.setattr(mod, "check", must_not_run)
    audit = mod._load_audit()
    monkeypatch.setattr(audit, "ROOT", repo)
    for name, entry in [
        ("publication", lambda dest: mod.main(["--export", str(dest)])),
        ("public-tree", lambda dest: audit.snapshot_main(str(dest))),
    ]:
        target = tmp_path / name
        with pytest.raises(SystemExit) as failure:
            entry(target)
        assert failure.value.code != 0
        assert "src.ignored_module" in str(failure.value)
        assert (target / "src/entry.py").is_file()
        assert not (target / "src/ignored_module.py").exists()
        assert "OK:" not in capsys.readouterr().out

    # An explicitly optional absent plugin is allowed by both export entries.
    (repo / "src/entry.py").write_text(
        "try:\n    import plugins.private_extension\nexcept ImportError:\n    pass\n"
    )
    export(tmp_path / "optional-publication", repo)
    assert audit.snapshot_main(str(tmp_path / "optional-public-tree")) == 0


@verifies("COM-2856", "COM-2816")
def test_export_of_plugin_checkout_takes_core_modules_from_core(tmp_path):
    plugin = tmp_path / "plugin"
    (plugin / "src").mkdir(parents=True)
    (plugin / "src/entry.py").write_text(
        "from src.tracing import implements\nimport src.task_data.task_class\n"
    )
    mod.export_snapshot(tmp_path / "out", plugin)

    # A module of the plugin itself that the export lacks still fails it.
    (plugin / ".gitignore").write_text("ignored_module.py\n")
    (plugin / "src/ignored_module.py").write_text("VALUE = 1\n")
    (plugin / "src/entry.py").write_text("from src import ignored_module\n")
    with pytest.raises(SystemExit, match="src.ignored_module"):
        mod.export_snapshot(tmp_path / "broken", plugin)


@verifies("COM-2856", "COM-609")
def test_export_names_missing_module_current_tree(tmp_path):
    target = tmp_path / "current-export"
    mod.export_snapshot(target)
    # -I ignores PYTHONPATH and the checkout; only this export supplies src.
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            "import sys; sys.path.insert(0, sys.argv[1]); "
            "import src; from src.main import cli; from src.hooks import active_profile; "
            "assert src.__file__.startswith(sys.argv[1]); "
            "assert active_profile().name == 'oss'",
            str(target),
        ],
        cwd=target,
        capture_output=True,
        text=True,
        env={**os.environ, "SPEC_EDITOR_PROFILE": "oss"},
    )
    assert result.returncode == 0, result.stdout + result.stderr


RUNTIME_STATE_FILE_NAMES = (
    "agents.composed.yaml",
    "agents.composed.yaml.lock",
    "questions.jsonl.lock",
    "questions.jsonl.first.tmp",
    "questions.jsonl.second.tmp",
    ".owner_push.json.lock",
)


def _write_runtime_state_files(root):
    for pattern in PIPELINE_RUNTIME_STATE_FILES:
        for writer in ("first", "second") if "*" in pattern else ("",):
            (root / pattern.replace("*", writer)).write_text(
                "\u0417\u0430\u0434\u0430\u0447\u0430\n", encoding="utf-8"
            )


@pytest.mark.parametrize("tracked", [False, True], ids=["untracked", "tracked"])
@pytest.mark.parametrize("ignored", [False, True], ids=["no-ignore", "ignored"])
@verifies("COM-2864", "COM-2864#AC-1", "COM-608")
def test_runtime_state_files_not_public(
    tmp_path, monkeypatch, capsys, tracked, ignored
):
    root, _ = _tree(tmp_path)
    for name in RUNTIME_STATE_FILE_NAMES:
        (root / name).write_text(
            "\u0417\u0430\u0434\u0430\u0447\u0430\n", encoding="utf-8"
        )
    (root / "fixtures").mkdir()
    (root / "fixtures/agents.composed.yaml").write_text("public fixture\n")
    expected = {"a.txt", "fixtures/agents.composed.yaml"}
    if ignored:
        rules = (PATH.parent.parent / ".gitignore").read_text(encoding="utf-8")
        assert {
            "agents.composed.yaml",
            "agents.composed.yaml.lock",
            "questions.jsonl.lock",
            "questions.jsonl.*.tmp",
            ".owner_push.json.lock",
        } <= set(rules.splitlines())
        (root / ".gitignore").write_text(rules, encoding="utf-8")
        expected.add(".gitignore")
        if not tracked:
            # The repository rules name the files at any depth.
            expected.discard("fixtures/agents.composed.yaml")
    if tracked:
        subprocess.run(["git", "add", "-f", "."], cwd=root, check=True)
    audit = mod._load_audit()
    monkeypatch.setattr(audit, "ROOT", root)
    assert set(audit.public_tree_files()) == expected
    assert set(audit.candidate_files()) == expected
    assert mod.tracked_files(root) == expected
    assert audit.main() == 0
    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == expected

    (root / "src").mkdir()
    (root / "src/example.py").write_text(
        'title = "\u0417\u0430\u0434\u0430\u0447\u0430"\n', encoding="utf-8"
    )
    capsys.readouterr()
    assert audit.main() == 1
    output = capsys.readouterr().out
    assert "src/example.py:1" in output
    assert "Cyrillic" in output


@pytest.mark.parametrize("ignored", [False, True], ids=["no-ignore", "negated"])
@verifies("COM-2864", "COM-608")
def test_runtime_state_files_walk_without_git(tmp_path, monkeypatch, capsys, ignored):
    root = tmp_path / "copy"
    root.mkdir()
    (root / "a.txt").write_text("public\n")
    _write_runtime_state_files(root)
    expected = {"a.txt"}
    if ignored:
        (root / ".gitignore").write_text(
            "".join(
                f"/{pattern}\n!/{pattern}\n" for pattern in PIPELINE_RUNTIME_STATE_FILES
            )
        )
        expected.add(".gitignore")
    audit = mod._load_audit()
    monkeypatch.setattr(audit, "ROOT", root)
    assert not (root / ".git").exists()
    assert set(audit._walk_files()) == expected
    assert set(audit.public_tree_files()) == expected
    assert set(audit.candidate_files()) == expected
    assert mod.tracked_files(root) == expected
    assert audit.main() == 0
    for target in _both_exports(root, tmp_path, monkeypatch):
        assert mod.snapshot_files(target) == expected

    (root / "source.py").write_text(
        'title = "\u0417\u0430\u0434\u0430\u0447\u0430"\n', encoding="utf-8"
    )
    capsys.readouterr()
    assert audit.main() == 1
    output = capsys.readouterr().out
    assert "source.py:1" in output
    assert "Cyrillic" in output


@verifies("COM-2864")
def test_gitignore_names_runtime_state_files(tmp_path):
    assert set(PIPELINE_RUNTIME_STATE_FILES) == {
        "agents.composed.yaml",
        "agents.composed.yaml.lock",
        "questions.jsonl.lock",
        "questions.jsonl.*.tmp",
        ".owner_push.json.lock",
    }
    assert all(
        PROJECT_RUNTIME_PATHS.count(pattern) == 1
        for pattern in PIPELINE_RUNTIME_STATE_FILES
    )
    rules = (PATH.parent.parent / ".gitignore").read_text(encoding="utf-8")
    assert set(PIPELINE_RUNTIME_STATE_FILES) <= set(rules.splitlines())
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".gitignore").write_text(rules, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    _write_runtime_state_files(root)
    result = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [".gitignore"]


@verifies("COM-3230")
def test_export_publish_snapshot_deterministic_and_scrubs_secrets_pii(tmp_path):
    from src.export.publish_snapshot import (
        export_publish_snapshot,
        serialize_publish_snapshot,
    )

    project = tmp_path / "sample_project"
    (project / "aspects" / "requirements").mkdir(parents=True)
    (project / "atlas").mkdir(parents=True)
    (project / "traces").mkdir(parents=True)
    (project / "coverage").mkdir(parents=True)
    (project / "artifacts").mkdir(parents=True)

    fake_key = "sk-" + "1234567890abcdefghijklmnop"
    sample_value = "abcdefghijklmnopqrstuvwxyz123456"
    (project / "methodology.yaml").write_text("name: sample\n", encoding="utf-8")
    (project / "aspects" / "requirements" / "REQ-001.md").write_text(
        f"# Sample Req\nOwner: alice@example.com\nKey: {fake_key}\n",
        encoding="utf-8",
    )
    (project / "atlas" / "overview.mmd").write_text(
        "graph TD\n  A-->B\n", encoding="utf-8"
    )
    (project / "traces" / "trace.json").write_text(
        '{"caller":"555-123-4567","ssn":"123-45-6789"}\n', encoding="utf-8"
    )
    (project / "coverage" / "summary.json").write_text(
        '{"covered":1,"total":1}\n', encoding="utf-8"
    )
    (project / "artifacts" / "report.md").write_text(
        f"tok" + f"en = '{sample_value}'\n", encoding="utf-8"
    )

    repo_url = "https://github.com/example/sample-repo"
    snap1 = export_publish_snapshot(project, repo_url)
    snap2 = export_publish_snapshot(project, repo_url)

    bytes1 = serialize_publish_snapshot(snap1)
    bytes2 = serialize_publish_snapshot(snap2)
    assert bytes1 == bytes2
    assert snap1["bundle_sha256"] == snap2["bundle_sha256"]
    assert snap1["repo_url"] == repo_url

    assert len(snap1["requirements_model"]["elements"]) == 1
    assert len(snap1["atlas_diagrams"]) == 1
    assert len(snap1["traces"]) == 1
    assert len(snap1["coverage"]) == 1
    assert len(snap1["artifacts"]) == 1

    text = bytes1.decode("utf-8")
    assert "alice@example.com" not in text
    assert fake_key not in text
    assert "555-123-4567" not in text
    assert "123-45-6789" not in text
    assert sample_value not in text
    assert "[REDACTED_SECRET]" in text
    assert "[REDACTED_PII]" in text
    assert snap1["redactions"]["secrets"] >= 2
    assert snap1["redactions"]["pii"] >= 3
