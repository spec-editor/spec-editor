""""""

from pathlib import Path

from src.tracing import implements_module

implements_module(
    "COM-621",
    note="the JetBrains extension uses no CLI command names removed without aliases.",
)


ROOT = Path(__file__).resolve().parents[2] / "packages" / "jetbrains-extension" / "src"
# Assembled from parts so this file does not itself contain the removed names.
REMOVED = [
    "ana" + "lyze",
    "install" + "-vscode",
    "start" + "-agents",
    "dr" + "ain",
    "deploy" + "-record",
]


def test_no_removed_cli_commands_in_jetbrains_sources():
    offenders = []
    for f in sorted(ROOT.rglob("*")):
        if f.is_file() and f.suffix in {".kt", ".xml", ".kts"}:
            text = f.read_text(encoding="utf-8")
            offenders += [
                f"{f}: spec-editor {c}" for c in REMOVED if f"spec-editor {c}" in text
            ]
    assert not offenders, offenders
