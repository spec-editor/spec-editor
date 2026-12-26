"""Commands named in public docs exist: each answers --help with exit 0."""

import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import click
import pytest
from click.testing import CliRunner

from src.main import cli
from src.tracing import implements_module, verifies

implements_module("COM-613")


ROOT = Path(__file__).resolve().parent.parent
DOCS = ["README.md", "docs/QUICKSTART.md", "docs/PLUGINS.md", "CHANGELOG.md"]
NAMED = re.compile(r"(?:^\s*|`|\$ )spec-editor((?: [a-z][a-z0-9-]*)+)", re.M)


@verifies("COM-613", "REQ-010")
def _named(documents=None) -> list[tuple[str, tuple[str, ...], str]]:
    """Resolve every documented group and verb; trailing leaf arguments are allowed."""
    if documents is None:
        documents = {doc: (ROOT / doc).read_text(encoding="utf-8") for doc in DOCS}
    out = []
    for doc, text in documents.items():
        for m in NAMED.finditer(text):
            cmd, path = cli, []
            for w in m.group(1).split():
                if not isinstance(cmd, click.Group):
                    break
                assert w in cmd.commands, f"{doc}: unknown command `{m.group(0)}`"
                cmd = cmd.commands[w]
                path.append(w)
            out.append((doc, tuple(path), m.group(0).strip("`$ ")))
    return out


def test_docs_name_only_existing_commands():
    runner = CliRunner()
    seen = set()
    for doc, path, text in _named():
        assert path, f"{doc}: `{text}` is not a spec-editor command"
        if path in seen:
            continue
        seen.add(path)
        res = runner.invoke(cli, [*path, "--help"])
        assert res.exit_code == 0, f"{doc}: {' '.join(path)} --help -> {res.exit_code}"


_REENGINEER_TOPIC = re.compile(
    r"re-?engineer|reverse[- ]engineer|code[- ](?:scanning|reading)", re.I
)
_NEEDS_PLUGIN = re.compile(
    r"\b(?:requires?|needs?|needed|only with|comes? with|available with|"
    r"provided by|part of)\b[^.!?]*\bplugin\b",
    re.I,
)


def _sentences(text: str) -> list[str]:
    prose = re.sub(r"```.*?```|<!--.*?-->", "\n\n", text, flags=re.S)
    return [
        " ".join(s.split())
        for s in re.split(r"(?<=[.!?])\s+|\n\s*\n|\n(?=\s*(?:[-*|#>]|\d+\.) )", prose)
    ]


def _reengineering_docs() -> dict[str, str]:
    """The four public documents of COM-2018; CHANGELOG is cut to its release (E2)."""
    texts = {doc: (ROOT / doc).read_text(encoding="utf-8") for doc in DOCS}
    changelog = texts["CHANGELOG.md"]
    texts["CHANGELOG.md"] = re.split(r"^## \[", changelog, flags=re.M)[1]
    return texts


@verifies("COM-2018", "COM-613", note="free reengineering path in the public docs.")
def test_docs_name_only_existing_commands_present_reengineering_free():
    """

    README, QUICKSTART, PLUGINS and the CHANGELOG release section present
    reengineering as part of the free version, never tie it to a plugin, say in
    exactly one place what the commercial plugin adds (delivery of changes
    through the pipeline), describe init then reengineer or filling by hand,
    keep `agents start` out of the README reverse-engineering section, and name
    only commands that exist.
    """
    assert set(DOCS) == {
        "README.md",
        "docs/QUICKSTART.md",
        "docs/PLUGINS.md",
        "CHANGELOG.md",
    }
    docs = _reengineering_docs()
    plugin_adds = []
    for doc, text in docs.items():
        sentences = _sentences(text)
        topical = [s for s in sentences if _REENGINEER_TOPIC.search(s)]
        assert any("part of the free version" in s for s in topical), (
            f"{doc}: does not say reengineering is part of the free version"
        )
        tied = [s for s in topical if _NEEDS_PLUGIN.search(s)]
        assert not tied, f"{doc}: ties reengineering to a plugin: {tied}"
        flat = " ".join(text.split())
        plugin_adds += [doc] * flat.count("delivery of changes through the pipeline")
    assert plugin_adds == ["README.md"], (
        f"what the plugin adds must be said in exactly one place: {plugin_adds}"
    )

    readme = docs["README.md"]
    section = readme.split("### Reverse Engineering\n", 1)[1].split("\n## ", 1)[0]
    assert "agents start" not in section
    quick = docs["docs/QUICKSTART.md"]
    quick_section = quick.split(
        "### Putting spec-editor on an existing code project\n", 1
    )[1].split("\n## ", 1)[0]
    for doc, part in (("README.md", section), ("docs/QUICKSTART.md", quick_section)):
        assert "spec-editor init\nspec-editor reengineer\n" in part, doc
        assert "by hand" in " ".join(part.split()), doc
        assert "agents start" not in part, doc

    paths = {path for _doc, path, _text in _named(docs)}
    assert ("init",) in paths and ("reengineer",) in paths
    runner = CliRunner()
    for path in paths:
        assert path, "a documented spec-editor command does not resolve"
        res = runner.invoke(cli, [*path, "--help"])
        assert res.exit_code == 0, f"{' '.join(path)} --help -> {res.exit_code}"


@pytest.mark.parametrize(
    "command", ["analyze", "source missing", "methodology missing"]
)
@verifies("COM-613", note="a known group cannot hide an invalid verb.")
def test_docs_name_only_existing_commands_rejects_unknown_verbs(command):
    """"""
    with pytest.raises(AssertionError, match="unknown command"):
        _named({"example.md": f"`spec-editor {command}`"})


@verifies("COM-613", note="Quick Start names the usable open-source path.")
def test_readme_open_source_analysis():
    """"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    quickstart = readme.split("## Quick Start\n", 1)[1].split("\n## ", 1)[0]
    for text in (quickstart, (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8")):
        assert "spec-editor source add" in text
        assert "source analyze" not in text
        assert "start_open_core_analysis" not in text
    result = CliRunner().invoke(cli, ["source", "add", "--help"])
    assert result.exit_code == 0, result.output


def _slug(heading: str) -> str:
    s = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return s.replace(" ", "-")


@verifies("COM-613", note="Markdown and HTML links resolve to headings.")
def test_readme_anchors():
    """"""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    slugs = {_slug(h) for h in re.findall(r"^#{1,6} (.+)$", text, re.M)}
    anchors = re.findall(r"\]\(#([^)]+)\)", text) + re.findall(r'href="#([^"]+)"', text)
    quickstart = (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8")
    anchors += re.findall(r"\]\(\.\./README\.md#([^)]+)\)", quickstart)
    assert anchors
    for anchor in anchors:
        assert anchor in slugs, f"README.md: anchor #{anchor} has no heading"


@verifies("COM-613", note="no plugin names; License last; exact tool count.")
def test_readme_wording(monkeypatch):
    """"""
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert not re.search(
        r"\b(" + "|".join(["Cyc" + "le", "Auto" + "nomic"]) + r")\b", text
    )
    heads = re.findall(r"^## (.+)$", text, re.M)
    assert heads[-1] == "License"
    from src.mcp.server import MCPHandler

    monkeypatch.setattr("src.hooks.get_plugins", lambda: [])
    schemas = MCPHandler._build_schemas(
        SimpleNamespace(_writable=True, _client_name="")
    )
    registered = len({tool["name"] for tool in schemas})
    counts = re.findall(r"(\d+)\+? tools", text)
    assert counts, "README must state the registered MCP tool count"
    for count in counts:
        assert int(count) == registered, (
            f"README claims {count} tools, code has {registered}"
        )


@verifies("COM-613", note="public version metadata and the top changelog agree.")
def test_public_release_versions():
    """"""
    expected = (ROOT / "VERSION").read_text().strip()
    assert expected
    semver = f"{expected}.0" if len(expected.split(".")) == 2 else expected
    assert (
        tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
        == expected
    )
    for package in ("frontend", "web", "vscode-extension"):
        assert (
            json.loads((ROOT / f"packages/{package}/package.json").read_text())[
                "version"
            ]
            == semver
        )
    zed = ROOT / "packages/zed-extension"
    assert tomllib.loads((zed / "extension.toml").read_text())["version"] == semver
    assert (
        tomllib.loads((zed / "Cargo.toml").read_text())["package"]["version"] == semver
    )
    locked = tomllib.loads((zed / "Cargo.lock").read_text())["package"]
    assert (
        next(p["version"] for p in locked if p["name"] == "spec-editor-zed") == semver
    )
    jetbrains = ROOT / "packages/jetbrains-extension"
    assert re.search(
        rf'^version = "{re.escape(semver)}"$',
        (jetbrains / "build.gradle.kts").read_text(),
        re.M,
    )
    assert (
        f"pluginVersion={semver}"
        in (jetbrains / "gradle.properties").read_text().splitlines()
    )
    assert (
        ElementTree.parse(
            jetbrains / "src/main/resources/META-INF/plugin.xml"
        ).findtext("version")
        == semver
    )
    changelog = (ROOT / "CHANGELOG.md").read_text()
    assert re.findall(r"^## \[([^]]+)\]", changelog, re.M)[0] == expected
    for doc in [*DOCS, "docs/ARCHITECTURE.md", "docs/FAQ.md"]:
        assert not re.search(r"(?<![\d.])2\.4(?!\d)", (ROOT / doc).read_text()), doc


@verifies("COM-2248", note="documented commands run as written on the free path.")
def test_run_as_written():
    """"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    quick = (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8")
    for text in (readme, quick):
        assert not re.search(r"spec-editor init (?!-)[^\s-]", text)
        assert "accounts.yaml" not in text
    assert "3080" not in readme.split("spec-editor ui")[1].split("\n")[0]
    assert not re.search(r"^\s*spec-editor agents start", quick, re.M)
    assert "init -p my-project" in quick


@verifies(
    "COM-2249", note="quickstart commands are extracted from the document itself."
)
def test_quickstart_ci():
    """"""
    text = (ROOT / "docs/QUICKSTART.md").read_text(encoding="utf-8")
    cmds = [
        ln.strip()
        for b in re.findall(r"```bash\n(.*?)```", text, re.S)
        for ln in b.splitlines()
        if ln.strip().startswith("spec-editor ")
    ]
    # The Update section (COM-2853) precedes project creation and needs no project.
    assert cmds[:2] == [
        "spec-editor update",
        "spec-editor init -p my-project --with-example",
    ]


@verifies("COM-613", note="release metadata and public docs name 2.0.")
def test_docs_version_2_0():
    """"""
    test_public_release_versions()
    migration = (ROOT / "docs/MIGRATION-1.4.md").read_text(encoding="utf-8")
    assert migration.startswith("# Upgrading to 2.0\n")
    assert "spec-editor-vscode-2.0.0.vsix" in migration


@verifies("COM-613", "REQ-010")
def _legacy_format_promises(text):
    """Find promises to keep reading old formats, allowing removal statements."""
    return re.findall(
        r"\b(?:older?|legacy)\s+(?:stored\s+)?(?:events|files|formats)\b"
        r"[^.!?]*?\b(?:still\s+(?:read|work)|never fail to parse)"
        r"|\b(?:is\s+still\s+)?read exactly as before\b"
        r"|\bnothing\b[^.!?]*?\brequired\b[^.!?]*?\bkeep using\b"
        r"|\bfalls? back to\s+the legacy shorthand\b",
        " ".join(text.split()),
        re.I,
    )


@verifies("COM-613", "REQ-010", note="public docs promise no old-format fallback.")
def test_docs_no_legacy_fallback():
    """ """
    for doc in [*DOCS, "docs/ARCHITECTURE.md", "docs/FAQ.md", "docs/MIGRATION-1.4.md"]:
        assert not _legacy_format_promises((ROOT / doc).read_text(encoding="utf-8")), (
            doc
        )


@pytest.mark.parametrize(
    ("text", "promised"),
    [
        ("Older stored events still read back fine.", True),
        ("Older files without a methodology never fail to parse.", True),
        ("agents.yaml is still read exactly as before.", True),
        ("Nothing here is required to keep using the old version.", True),
        ("The parser falls back to the legacy shorthand rule.", True),
        ("Removed legacy format fallback and backward-compatible parsing.", False),
        ("Old formats are not supported.", False),
        ("Use an explicit, logged one-time migration for model data.", False),
        ("LLM profiles declare a fallback chain of providers.", False),
    ],
)
@verifies("REQ-010", note="distinguish promises from removal and LLM routing.")
def test_docs_no_legacy_fallback_policy(text, promised):
    """"""
    assert bool(_legacy_format_promises(text)) is promised


@verifies("COM-2018", note="README presents reengineering as free, with no plugin.")
def test_readme_reengineering_free():
    """"""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    prose = re.sub(r"```.*?```|<!--.*?-->", "\n\n", readme, flags=re.S)
    sentences = [
        " ".join(s.split())
        for s in re.split(r"(?<=[.!?])\s+|\n\s*\n|\n(?=\s*(?:[-*|#>]|\d+\.) )", prose)
    ]
    topic = re.compile(
        r"re-?engineer|reverse[- ]engineer|code[- ](?:scanning|reading)", re.I
    )
    tied = [s for s in sentences if topic.search(s) and "plugin" in s.lower()]
    assert not tied, f"README ties reengineering to a plugin: {tied}"
    section = readme.split("### Reverse Engineering\n", 1)[1].split("\n## ", 1)[0]
    flat = " ".join(section.split())
    assert re.search(r"Reengineering [^.]*is part of the free version", flat)
    assert "spec-editor init\nspec-editor reengineer\n" in section
    assert "by hand" in flat
    assert "agents start" not in flat
    assert "delivery of changes through the pipeline" in flat


@verifies("REQ-521")
def test_online_documentation_proposal_document():
    """Verify the online documentation proposal in docs/ covers E14, E15, E16, and E17."""
    proposal_path = ROOT / "docs/ONLINE_DOCUMENTATION_PROPOSAL.md"
    assert proposal_path.is_file(), f"Missing proposal document: {proposal_path}"
    text = proposal_path.read_text(encoding="utf-8")
    lower = text.lower()

    # E14: grounded in measured numbers from repository runs (first-pass & incremental cost).
    assert "measure_reengineer_and_docs_cost" in text
    assert re.search(r"\$\d+\.\d+", text), (
        "Proposal must include measured USD cost numbers"
    )
    assert "first-pass" in lower and "incremental" in lower
    assert "small" in lower and "medium" in lower and "large" in lower

    # E15: how a model reaches the hosted view, comparing committed by a maintainer vs built by us.
    assert "publish.spec-editor.com" in text
    assert "/api/v1/publish" in text
    assert "committed by a maintainer" in lower
    assert "built by us" in lower

    # E16: README badge with a backlink.
    assert "readme" in lower and "badge" in lower and "backlink" in lower
    assert "img.shields.io/badge" in text
    assert "https://publish.spec-editor.com/s/" in text

    # E17: limits and who pays for which run.
    assert "5 mib" in lower
    assert "7 days" in lower
    assert "10 uploads" in lower and "5 uploads" in lower
    assert "who pays" in lower

    # All documented spec-editor CLI commands in the proposal resolve to real commands.
    for _doc, path, cmd_text in _named({"docs/ONLINE_DOCUMENTATION_PROPOSAL.md": text}):
        assert path, (
            f"docs/ONLINE_DOCUMENTATION_PROPOSAL.md: `{cmd_text}` is not a spec-editor command"
        )
