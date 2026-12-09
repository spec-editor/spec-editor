# @implements COM-2034
"""Atlas receiving checks run without native core inputs."""

import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "receiving_layout", Path(__file__).parents[1] / "check-receiving-layout.py"
)
assert spec is not None and spec.loader is not None
layout = importlib.util.module_from_spec(spec)
spec.loader.exec_module(layout)


class ReceivingLayoutTests(unittest.TestCase):
    def fixture(self, root):
        atlas = root / "plugins/atlas"
        (atlas / "tools").mkdir(parents=True)
        for name in ("check-receiving-layout.py", "check-public-tree.py"):
            shutil.copyfile(Path(__file__).parents[1] / name, atlas / "tools" / name)
        shutil.copyfile(
            Path(__file__).parents[2] / "package.json", atlas / "package.json"
        )
        for name in ("node_modules", ".local", "dist-plugin", "test-results-plugin"):
            (atlas / name).mkdir()
            (atlas / name / "generated.js").write_text("generated output")
        return atlas

    def test_copy_contains_only_atlas_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            root, output = Path(folder) / "source", Path(folder) / "output"
            self.fixture(root)
            layout.assemble(root, output)
            self.assertEqual(
                (output / "plugins/atlas/package.json").read_bytes(),
                (root / "plugins/atlas/package.json").read_bytes(),
            )
            self.assertEqual({path.name for path in output.iterdir()}, {"plugins"})
            self.assertEqual(
                {path.name for path in (output / "plugins/atlas").iterdir()},
                {"package.json", "tools"},
            )

    def test_package_receiving_check_without_native_inputs_and_reports_audit_failures(
        self,
    ):
        for finding in (False, True):
            with self.subTest(finding=finding), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                atlas = self.fixture(root)
                if finding:
                    (atlas / "leak.ts").write_text(chr(0x410))
                result = subprocess.run(
                    ["npm", "run", "check:receiving"],
                    cwd=atlas,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(
                    result.returncode,
                    1 if finding else 0,
                    result.stdout + result.stderr,
                )
                reports = list(
                    (root / ".local/receiving-check").glob("*/receiving-check.json")
                )
                self.assertEqual(len(reports), 1)
                report = json.loads(reports[0].read_text())
                self.assertEqual(report["passed"], not finding)
                self.assertEqual(len(report["steps"]), 1)
                step = report["steps"][0]
                self.assertEqual(step["exit_code"], 1 if finding else 0)
                log = Path(step["log"]).read_text()
                self.assertIn("Listing method: filesystem", log)
                self.assertIn("1 findings" if finding else "0 findings", log)
                self.assertFalse((root / "docs").exists())
                self.assertFalse((root / "Cargo.toml").exists())
                self.assertFalse((root / "crates").exists())


if __name__ == "__main__":
    unittest.main()
