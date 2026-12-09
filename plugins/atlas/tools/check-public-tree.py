"""Audit the public copy using Git at its root, or a gitignore-aware filesystem walk."""

import argparse
import ast
import base64
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NAMES = ("PRIVATE_PLUGIN_NAMES", "BANNED_PLUGIN_NAMES", "CLOSED_LOOP_TERMS", "CYRILLIC")
OPEN_PREFIXES = ("crates/", "plugins/atlas/")
GENERATED_DIRECTORIES = frozenset(
    {
        ".git",
        "dist",
        "dist-plugin",
        "dist-harness",
        "playwright-report",
        "node_modules",
        "target",
        ".local",
        "__pycache__",
        ".vite",
    }
)
# Encoded only so the audit can check its own file with the same rules.
BASELINE = "eyJDWVJJTExJQyI6IFsiW1xcdTA0MDAtXFx1MDRmZl0iLCAwXSwgIlBSSVZBVEVfUExVR0lOX05BTUVTIjogWyIoc3BlY19lZGl0b3JfY3ljbGV8Y3ljbGVfcGx1Z2lufEN5Y2xlUGx1Z2lufHBsdWdpbnMvY3ljbGV8c3BlYy1lZGl0b3ItY3ljbGUpIiwgMF0sICJDTE9TRURfTE9PUF9URVJNUyI6IFsiKGJyZWFrcG9pbnR8Z2F0ZV9kZWNpZGV8Z2F0ZXNcXC55YW1sfHJpc2sgY2xhc3N8aW5jaWRlbnR8cHJvbW90ZV9jaGFuZ2V8Y2hhbmdlIHJlcXVlc3R8Ymxhc3QgcmFkaXVzfGNvZGUgaW5kZXh8Y2xvc2VkIGxvb3B8aW1wbGVtZW50YXRpb24gdGVhbSkiLCAyXSwgIkJBTk5FRF9QTFVHSU5fTkFNRVMiOiBbIig/aTphdXRvbm9taWMpfCg/aTpzcGVjWy1fIF1lZGl0b3JbLV8gXXBybylcXGJ8KD88IVtWdl1cXGQgKVxcYig/OlByb3xQUk8pXFxifCg/PCFbXFx3Li1dKXBybyg/IVtcXHctXSl8KD88PVthLXpdKS1wcm9cXGIiLCAwXX0="


def source_patterns(path):
    values = {}
    for node in ast.parse(path.read_text()).body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in NAMES
        ):
            call = node.value
            assert isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            assert call.func.attr == "compile"
            flags = 0
            if len(call.args) > 1:
                flag = call.args[1]
                assert isinstance(flag, ast.Attribute) and flag.attr == "IGNORECASE"
                flags = int(re.IGNORECASE)
            values[node.targets[0].id] = [ast.literal_eval(call.args[0]), flags]
    if set(values) != set(NAMES):
        raise ValueError("Source audit no longer declares the four expected patterns")
    return values


def contract_declarations(name, text):
    """One schema-bound exception for integration identities and hashes only."""
    if (
        name
        != "crates/se-core-py/python/spec_editor_core_bridge/integration-contracts.json"
    ):
        return False
    try:
        value = json.loads(text)
        if (
            set(value) != {"schemaVersion", "declarations"}
            or value["schemaVersion"] != 1
        ):
            return False
        fields = {
            "module",
            "qualname",
            "file",
            "expected_hash",
            "baseline_hash",
            "signature",
            "critical",
            "component",
            "captured",
        }
        if not isinstance(value["declarations"], list) or not value["declarations"]:
            return False
        seen = set()
        for row in value["declarations"]:
            if not isinstance(row, dict) or set(row) != fields:
                return False
            if any(
                not isinstance(row[k], str)
                or not re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", row[k])
                for k in ("module", "qualname")
            ):
                return False
            if any(
                not isinstance(row[k], str) or not re.fullmatch("[0-9a-f]{64}", row[k])
                for k in ("expected_hash", "baseline_hash")
            ):
                return False
            path = Path(row["file"])
            if path.is_absolute() or ".." in path.parts or path.suffix != ".py":
                return False
            if (
                type(row["critical"]) is not bool
                or type(row["captured"]) is not bool
                or row["component"]
                not in {"tracestorage", "model", "policies", "folds"}
            ):
                return False
            if not isinstance(row["signature"], dict) or set(row["signature"]) != {
                "arguments",
                "returns",
                "async",
                "decorators",
            }:
                return False
            key = row["module"], row["qualname"]
            if key in seen:
                return False
            seen.add(key)
        return True
    except (ValueError, TypeError, KeyError):
        return False


def findings(root, files, patterns):
    checked = 0
    found = []
    for name in sorted(set(files)):
        if not name or not name.startswith(OPEN_PREFIXES):
            continue
        path = root / name
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        checked += 1
        text = data.decode("utf-8", errors="replace")
        declarations = contract_declarations(name, text)
        for line_no, line in enumerate(text.splitlines(), 1):
            for kind, pattern in patterns.items():
                if kind == "PRIVATE_PLUGIN_NAMES" and declarations:
                    continue
                if kind == "CLOSED_LOOP_TERMS" and path.suffix != ".md":
                    continue
                if kind == "CYRILLIC" and name.startswith(
                    "plugins/atlas/src/voice/locales/"
                ):
                    continue
                if pattern.search(line):
                    found.append((name, line_no, kind))
    return checked, found


def generated_directory(name):
    return name in GENERATED_DIRECTORIES or name.startswith("test-results")


def generated_path(name):
    return any(generated_directory(part) for part in Path(name).parts[:-1])


def filesystem_files(root):
    files = []
    for prefix in OPEN_PREFIXES:
        for folder, directories, names in os.walk(root / prefix, followlinks=False):
            directories[:] = [
                name for name in directories if not generated_directory(name)
            ]
            files.extend(
                (Path(folder) / name).relative_to(root).as_posix() for name in names
            )
    if not files:
        return []
    # A temporary Git directory supplies Git's own ignore semantics even outside
    # a repository. It never changes the copied tree or reads the enclosing index.
    with tempfile.TemporaryDirectory(prefix="atlas-audit-git-") as temporary:
        subprocess.run(
            ["git", "init", "--quiet", "--bare", temporary],
            check=True,
            capture_output=True,
        )
        result = subprocess.run(
            [
                "git",
                f"--git-dir={temporary}",
                f"--work-tree={root}",
                "-c",
                f"core.excludesFile={os.devnull}",
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",
            ],
            input="\0".join(files).encode() + b"\0",
            capture_output=True,
        )
        if result.returncode not in (0, 1):
            raise RuntimeError(
                "Cannot apply .gitignore rules: "
                + result.stderr.decode(errors="replace")
            )
    ignored = set(result.stdout.decode().split("\0"))
    return [name for name in files if name not in ignored]


def list_files(root):
    root = root.resolve()
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=root,
        capture_output=True,
        text=True,
    )
    if top.returncode == 0 and Path(top.stdout.strip()).resolve() == root:
        files = (
            subprocess.check_output(
                ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                cwd=root,
            )
            .decode()
            .split("\0")
        )
        return "git", [name for name in files if name and not generated_path(name)]
    return "filesystem (.gitignore-aware)", filesystem_files(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-audit", type=Path)
    args = parser.parse_args()
    local_source = ROOT / "scripts/check_public_tree.py"
    source = args.source_audit or (
        local_source
        if local_source.exists()
        else ROOT.parent / "spec-editor2/scripts/check_public_tree.py"
    )
    baseline = json.loads(base64.b64decode(BASELINE))
    values = source_patterns(source) if source.exists() else baseline
    patterns = {
        name: re.compile(pattern, flags) for name, (pattern, flags) in values.items()
    }
    method, files = list_files(ROOT)
    print(f"Listing method: {method}.")
    checked, found = findings(ROOT, files, patterns)
    for name, line, kind in found:
        print(f"{name}:{line}: {kind}")
    for prefix in OPEN_PREFIXES:
        count, subset = findings(
            ROOT, [name for name in files if name.startswith(prefix)], patterns
        )
        print(f"{prefix}: {count} text files, {len(subset)} findings.")
    origin = (
        "current source patterns" if source.exists() else "captured 2026-10-18 patterns"
    )
    print(f"Public-tree audit: {checked} text files, {len(found)} findings ({origin}).")
    if checked == 0:
        print(
            "Audit failed: no public text files were checked. Verify the crates/ and plugins/atlas/ copy locations."
        )
    return bool(found) or checked == 0


if __name__ == "__main__":
    raise SystemExit(main())
