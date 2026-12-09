# @implements COM-2034
"""Audit the Atlas receiving copy using only the plugin's own files.

The temporary tree is retained under .local for review. Rust workspace and
native wheel receiving checks belong to the native core kit.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def assemble(root, output):
    output.mkdir(parents=True, exist_ok=True)
    ignored = shutil.ignore_patterns(
        "target",
        "node_modules",
        ".local",
        "__pycache__",
        "dist",
        "dist-plugin",
        "dist-harness",
        "test-results*",
        "playwright-report",
        ".vite",
    )
    shutil.copytree(root / "plugins/atlas", output / "plugins/atlas", ignore=ignored)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assemble-only", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    scratch = root / ".local/receiving-check"
    scratch.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="layout-", dir=scratch))
    assemble(root, output)
    report = {"layout": str(output), "standalone": False, "steps": [], "passed": False}
    commands = (
        []
        if args.assemble_only
        else [
            [sys.executable, "tools/check-public-tree.py"],
        ]
    )
    try:
        for number, command in enumerate(commands):
            started = time.perf_counter()
            log = output / f"check-{number}.log"
            print("Receiving check:", " ".join(command), flush=True)
            with log.open("w") as stream:
                result = subprocess.run(
                    command,
                    cwd=output / "plugins/atlas",
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                )
            report["steps"].append(
                {
                    "command": command,
                    "exit_code": result.returncode,
                    "seconds": time.perf_counter() - started,
                    "log": str(log),
                }
            )
            if result.returncode:
                print(log.read_text()[-6000:], flush=True)
                raise RuntimeError(f"Receiving check failed; see {log}")
        report["passed"] = True
    finally:
        (output / "receiving-check.json").write_text(
            json.dumps(report, indent=2) + "\n"
        )
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
