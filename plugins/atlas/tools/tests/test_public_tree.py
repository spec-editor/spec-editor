"""Exercise all four audit rules and the exact copy/locale boundaries."""

import base64
import contextlib
import io
import json
import re
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

AUDIT = runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "check-public-tree.py")
)
VALUES = json.loads(base64.b64decode(AUDIT["BASELINE"]))
PATTERNS = {key: re.compile(pattern, flags) for key, (pattern, flags) in VALUES.items()}


class PublicTreeTests(unittest.TestCase):
    def test_contract_identity_exception_is_schema_bound_and_rejects_bodies(self):
        name = "crates/se-core-py/python/spec_editor_core_bridge/integration-contracts.json"
        private = PATTERNS["PRIVATE_PLUGIN_NAMES"].pattern.split("|")[2]
        row = dict(
            module=private,
            qualname="fixture",
            file="src/fixture.py",
            expected_hash="a" * 64,
            baseline_hash="b" * 64,
            signature=dict(
                arguments="{}", returns=None, **{"async": False}, decorators=[]
            ),
            critical=True,
            component="tracestorage",
            captured=False,
        )
        value = dict(schemaVersion=1, declarations=[row])
        text = json.dumps(value)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.write(root, name, text)
            self.assertEqual(AUDIT["findings"](root, [name], PATTERNS), (1, []))
            row["source"] = "function body"
            self.write(root, name, json.dumps(value))
            self.assertTrue(AUDIT["findings"](root, [name], PATTERNS)[1])
            self.write(root, "crates/elsewhere.json", text)
            self.assertTrue(
                AUDIT["findings"](root, ["crates/elsewhere.json"], PATTERNS)[1]
            )

    def write(self, root, name, content="public fixture"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def fixture(self, root):
        self.write(
            root,
            ".gitignore",
            "*.ignored\nplugins/atlas/ignored/\n!plugins/atlas/keep.ignored\n",
        )
        for name in [
            "plugins/atlas/main.ts",
            "plugins/atlas/keep.ignored",
            "crates/example/lib.rs",
        ]:
            self.write(root, name)
        self.write(root, "plugins/atlas/nested/.gitignore", "*.local-only\n")
        self.write(root, "plugins/atlas/nested/hidden.local-only")
        self.write(root, "plugins/atlas/hidden.ignored")
        self.write(root, "plugins/atlas/ignored/hidden.ts")

    def test_git_root_lists_tracked_and_nonignored_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            subprocess.run(["git", "init", "--quiet", str(root)], check=True)
            self.fixture(root)
            subprocess.run(
                ["git", "add", "-f", "plugins/atlas/hidden.ignored"],
                cwd=root,
                check=True,
            )
            method, files = AUDIT["list_files"](root)
            self.assertEqual(method, "git")
            self.assertIn("plugins/atlas/hidden.ignored", files)
            self.assertIn("plugins/atlas/main.ts", files)
            self.assertIn("plugins/atlas/keep.ignored", files)
            self.assertNotIn("plugins/atlas/ignored/hidden.ts", files)
            self.assertNotIn("plugins/atlas/nested/hidden.local-only", files)

    def test_filesystem_inside_and_outside_git_honors_ignores_and_generated_directories(
        self,
    ):
        for enclosing_git in (False, True):
            with (
                self.subTest(enclosing_git=enclosing_git),
                tempfile.TemporaryDirectory() as folder,
            ):
                parent = Path(folder)
                if enclosing_git:
                    subprocess.run(["git", "init", "--quiet", str(parent)], check=True)
                    self.write(parent, ".gitignore", "copy/\n")
                root = parent / "copy"
                self.fixture(root)
                generated = [
                    "node_modules",
                    ".local",
                    "target",
                    "dist",
                    "dist-plugin",
                    "dist-harness",
                    "test-results",
                    "test-results-plugin",
                ]
                for name in generated:
                    self.write(root, f"plugins/atlas/{name}/hidden.ts")
                method, files = AUDIT["list_files"](root)
                self.assertEqual(method, "filesystem (.gitignore-aware)")
                self.assertEqual(
                    set(files),
                    {
                        "crates/example/lib.rs",
                        "plugins/atlas/main.ts",
                        "plugins/atlas/keep.ignored",
                        "plugins/atlas/nested/.gitignore",
                    },
                )

    def test_actual_copied_script_checks_text_and_fails_on_a_finding(self):
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder)
            subprocess.run(["git", "init", "--quiet", str(parent)], check=True)
            root = parent / "receiving"
            script = self.write(root, "plugins/atlas/tools/check-public-tree.py", "")
            shutil.copyfile(
                Path(__file__).resolve().parents[1] / "check-public-tree.py", script
            )
            clean = subprocess.run(
                ["python3", str(script)],
                cwd=script.parent.parent,
                capture_output=True,
                text=True,
            )
            self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
            self.assertIn("Listing method: filesystem", clean.stdout)
            self.assertIn("1 text files, 0 findings", clean.stdout)
            self.write(
                root,
                "plugins/atlas/leak.ts",
                PATTERNS["PRIVATE_PLUGIN_NAMES"].pattern.split("|")[2],
            )
            leaking = subprocess.run(
                ["python3", str(script)],
                cwd=script.parent.parent,
                capture_output=True,
                text=True,
            )
            self.assertEqual(leaking.returncode, 1)
            self.assertIn("2 text files, 1 findings", leaking.stdout)

    def test_foreign_repository_without_ignores_excludes_outputs_but_catches_tracked_source(
        self,
    ):
        generated = [
            "dist",
            "dist-plugin",
            "dist-harness",
            "test-results",
            "test-results-plugin",
            "test-results-custom",
            "playwright-report",
            "node_modules",
            "target",
            ".local",
            "__pycache__",
            ".vite",
        ]
        private = PATTERNS["PRIVATE_PLUGIN_NAMES"].pattern.split("|")[2]
        for nested in (False, True):
            for track_outputs in (False, True):
                with (
                    self.subTest(nested=nested, track_outputs=track_outputs),
                    tempfile.TemporaryDirectory() as folder,
                ):
                    repository = Path(folder)
                    subprocess.run(
                        ["git", "init", "--quiet", str(repository)], check=True
                    )
                    subprocess.run(
                        ["git", "config", "core.excludesFile", "/dev/null"],
                        cwd=repository,
                        check=True,
                    )
                    root = repository / "receiving" if nested else repository
                    script = self.write(
                        root, "plugins/atlas/tools/check-public-tree.py", ""
                    )
                    shutil.copyfile(
                        Path(__file__).resolve().parents[1] / "check-public-tree.py",
                        script,
                    )
                    sources = [
                        self.write(root, prefix + "src/main.txt")
                        for prefix in AUDIT["OPEN_PREFIXES"]
                    ]
                    subprocess.run(
                        ["git", "add", *map(str, sources)], cwd=repository, check=True
                    )
                    outputs = []
                    for prefix in AUDIT["OPEN_PREFIXES"]:
                        for directory in generated:
                            for parent in ("", "nested/"):
                                outputs.append(
                                    self.write(
                                        root,
                                        f"{prefix}{parent}{directory}/generated.md",
                                        private,
                                    )
                                )
                    if track_outputs:
                        subprocess.run(
                            ["git", "add", *map(str, outputs)],
                            cwd=repository,
                            check=True,
                        )
                    listed = (
                        subprocess.check_output(
                            [
                                "git",
                                "ls-files",
                                "--cached",
                                "--others",
                                "--exclude-standard",
                                "-z",
                            ],
                            cwd=repository,
                        )
                        .decode()
                        .split("\0")
                    )
                    self.assertTrue(
                        all(
                            path.relative_to(repository).as_posix() in listed
                            for path in outputs
                        )
                    )
                    self.assertFalse(list(root.rglob(".gitignore")))

                    clean = subprocess.run(
                        ["python3", str(script)],
                        cwd=script.parent.parent,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(clean.returncode, 0, clean.stdout + clean.stderr)
                    method = "filesystem (.gitignore-aware)" if nested else "git"
                    self.assertIn(f"Listing method: {method}.", clean.stdout)
                    self.assertIn("3 text files, 0 findings", clean.stdout)
                    for prefix in AUDIT["OPEN_PREFIXES"]:
                        self.assertNotIn(
                            prefix + "dist-plugin/generated.md", clean.stdout
                        )

                    for source in sources:
                        source.write_text(private)
                    leaking = subprocess.run(
                        ["python3", str(script)],
                        cwd=script.parent.parent,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(
                        leaking.returncode, 1, leaking.stdout + leaking.stderr
                    )
                    self.assertIn("3 text files, 2 findings", leaking.stdout)
                    for prefix in AUDIT["OPEN_PREFIXES"]:
                        self.assertIn(
                            prefix + "src/main.txt:1: PRIVATE_PLUGIN_NAMES",
                            leaking.stdout,
                        )

    def test_generated_exclusions_apply_to_directories_and_not_similar_source_names(
        self,
    ):
        for git_root in (False, True):
            with (
                self.subTest(git_root=git_root),
                tempfile.TemporaryDirectory() as folder,
            ):
                root = Path(folder)
                if git_root:
                    subprocess.run(["git", "init", "--quiet", str(root)], check=True)
                expected = set()
                for prefix in AUDIT["OPEN_PREFIXES"]:
                    for name in (
                        "dist",
                        "dist-plugin",
                        "test-results",
                        "target",
                        ".local",
                    ):
                        expected.add(
                            self.write(root, prefix + name).relative_to(root).as_posix()
                        )
                    for name in (
                        "distribution",
                        "distance",
                        "dist-source",
                        "targeting",
                        "test-result",
                    ):
                        expected.add(
                            self.write(root, prefix + name + "/source.txt")
                            .relative_to(root)
                            .as_posix()
                        )
                _, files = AUDIT["list_files"](root)
                self.assertEqual(set(files), expected)

    def test_empty_and_binary_only_audits_fail(self):
        for binary in (False, True):
            with self.subTest(binary=binary), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                if binary:
                    self.write(root, "plugins/atlas/only.bin", "\0binary")
                output = io.StringIO()
                with (
                    mock.patch.dict(AUDIT["main"].__globals__, ROOT=root),
                    mock.patch("sys.argv", ["audit"]),
                    contextlib.redirect_stdout(output),
                ):
                    self.assertEqual(AUDIT["main"](), 1)
                self.assertIn("Audit failed: no public text files", output.getvalue())

    def test_current_patterns_match_the_standalone_capture(self):
        source = AUDIT["ROOT"].parent / "spec-editor2/scripts/check_public_tree.py"
        if source.exists() and not source.is_relative_to(AUDIT["ROOT"]):
            self.assertEqual(AUDIT["source_patterns"](source), VALUES)

    def test_all_four_rules_and_the_exact_boundaries(self):
        private = PATTERNS["PRIVATE_PLUGIN_NAMES"].pattern.split("|")[2]
        contents = {
            "crates/example/fixture.json": private,
            "plugins/atlas/example.ts": "p" + "ro",
            "plugins/atlas/docs/example.md": "code " + "index",
            "plugins/atlas/src/example.ts": chr(0x410),
            "plugins/atlas/src/voice/locales/example.ts": chr(0x410),
            "plugins/atlas/src/voice/example.ts": chr(0x410),
            "plugins/atlas/src/voice/locales/example.tsx": private,
            "plugins/atlas/docs/example.ts": "code " + "index",
            "private-adapters/example.md": private,
            "standalone/example.md": private,
            "tools/example.ts": private,
            "standalone/playwright.config.ts": private,
            "plugins/atlas/playwright.plugin.config.ts": private,
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, content in contents.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content)
            (root / "binary.png").write_bytes(b"\0" + private.encode())
            checked, found = AUDIT["findings"](
                root, [*contents, "binary.png"], PATTERNS
            )
        self.assertEqual(checked, 9)
        self.assertEqual(len(found), 7)
        self.assertEqual({kind for _, _, kind in found}, set(AUDIT["NAMES"]))
        self.assertNotIn(
            "plugins/atlas/src/voice/locales/example.ts", {name for name, _, _ in found}
        )
        self.assertIn(
            ("plugins/atlas/src/voice/locales/example.tsx", 1, "PRIVATE_PLUGIN_NAMES"),
            found,
        )


if __name__ == "__main__":
    unittest.main()
