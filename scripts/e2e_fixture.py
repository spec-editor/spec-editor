"""Build the synthetic spec-editor project used by the OSS Playwright e2e
suites: ``packages/e2e``'s Spec-only scenarios (``tests/s01-trace-map.spec.ts``,
the Spec half of ``s15-sidebar-navigation.spec.ts``,
``s16-diagram-zoom-drilldown.spec.ts``) and this repo's own
``tests/test_e2e_{diagram,edit,tooltips,views}.py`` — see
``Product/v1-design-and-plan.md``'s "Contract 6.6" for why both build the
exact same project from one place instead of two copies drifting apart.

Usage as a library::

    from scripts.e2e_fixture import build_project
    project_dir = build_project(Path("/tmp/some-dir"))

Usage as a CLI (what ``packages/e2e/global-setup.ts`` shells out to via
``.venv/bin/python``)::

    python scripts/e2e_fixture.py <dir>

``<dir>`` becomes the project root itself (methodology.yaml, agents.yaml,
source/ all live directly under it) — not a subdirectory of it.

This builder is spec-only, by design — the OSS repository must not
describe or exercise the closed loop. What it seeds: one module
(``MOD-1``), one code-artifact-aspect element (``IMP-1``) with real
relationships to it (a plain, static ``change_request`` attribute —
descriptive spec content, not a live plugin-owned workflow), an open
bug (``SRC-BUG-1``) that violates ``MOD-1``, and two test cases
(``TC-1``, ``TC-2``) — plus one journal run that edits ``MOD-1`` (so
the Trace map's "🔀 Changes" overlay, S1, has something to show;
``run_context``/``JournalWriter`` are core traceability infrastructure,
unrelated to any plugin-only agent orchestration). Nothing here imports
from a plugin or writes any of its plugin-owned journal event kinds.

Optional extension hook: if an optional ``fixture_pro.py`` found under
``plugins/*/e2e/`` is importable (a full, private checkout of that
plugin's own e2e tree, checked out alongside this repo), ``build_project``
calls its ``extend_project(project, storage, writer, deploy_base)`` once
the above is built, which seeds everything that plugin's own e2e suite
additionally needs, including whatever extra ``local.yaml`` keys it
owns. Absent that plugin, this function returns a project that is
complete and valid on its own (``spec-editor validate`` passes) — this
is what a public, plugin-less checkout builds.
"""

from __future__ import annotations

import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def _iso(dt: datetime) -> str:
    """Canonical ISO-8601 UTC with milliseconds, e.g. '2026-09-15T10:00:00.000Z'
    — matches ``src.journal.models.now_ts``'s format."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


# =============================================================================
# Fixture project: see module docstring for the element/journal inventory.
# =============================================================================

DEPLOY_BASE = datetime(2026, 9, 15, 10, 0, 0, tzinfo=UTC)
BUG_SIGNATURE = "sig-timeout-checkout"


def build_project(target_dir: Path) -> Path:
    """Build the fixture project directly at ``target_dir`` and return it.

    ``target_dir`` is created (with a ``source/`` subdirectory) if it
    doesn't exist yet; it becomes the project root itself (the directory
    that holds ``methodology.yaml``), not a parent of it.
    """
    from src.journal.context import run_context
    from src.journal.writer import JournalWriter
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    project = target_dir
    project.mkdir(parents=True, exist_ok=True)
    (project / "source").mkdir(exist_ok=True)

    shutil.copy(REPO_ROOT / "methodology.yaml", project / "methodology.yaml")
    agents_yaml_path = project / "agents.yaml"
    shutil.copy(REPO_ROOT / "data" / "agents.example.yaml", agents_yaml_path)
    # data/agents.example.yaml ships its own `roles:` override
    # ("security_reviewer") purely as a documented example of the feature —
    # strip it here so registry_get's role list is exactly the
    # methodology's own 10 roles. Round-tripping through yaml is fine: this
    # is a generated fixture file, never hand-edited or committed.
    agents_yaml_data = yaml.safe_load(agents_yaml_path.read_text(encoding="utf-8")) or {}
    agents_yaml_data.pop("roles", None)
    agents_yaml_path.write_text(yaml.safe_dump(agents_yaml_data, sort_keys=False), encoding="utf-8")

    # A minimal local.yaml: no `breakpoints:`/`code:`/`pipeline:` keys — those
    # are Pro-only (added by fixture_pro.extend_project, below, when that
    # plugin is present). `provider: fake` selects `FakeEchoProvider`
    # (`src/providers/fake_provider.py`): no network, deterministic
    # `echo: <message>` reply within milliseconds, in case anything in the
    # OSS suites ever talks to `spec_editor_system chat`.
    (project / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n",
        encoding="utf-8",
    )

    storage = FilesystemStorage(project)

    # ── One requirement-leaf module — gives the Trace map and Diagram a
    # real requirement to point at. ──
    storage.write_element(
        Element(
            id="MOD-1",
            aspect="modules",
            element_type="module",
            title="Checkout module",
            status=ElementStatus.CONFIRMED,
            relationships={"tested_by": [RelationshipEntry(role="tested_by", target="TC-1")]},
        ),
        dedupe_by_title=False,
    )

    # ── An open bug that violates MOD-1 (S1's "Violated" health badge). ──
    storage.write_element(
        Element(
            id="SRC-BUG-1",
            aspect="sources",
            element_type="source",
            title="Checkout times out under load",
            status=ElementStatus.DRAFT,
            content="Checkout requests intermittently time out.",
            attributes={
                "signature": BUG_SIGNATURE,
                "occurrences": 3,
                "window": {
                    "first_seen": _iso(DEPLOY_BASE - timedelta(hours=2)),
                    "last_seen": _iso(DEPLOY_BASE - timedelta(hours=1)),
                },
            },
            relationships={"violates": [RelationshipEntry(role="violates", target="MOD-1")]},
        ),
        dedupe_by_title=False,
    )

    # ── Test cases (2) — plain, healthy nodes distinct from the "violated"
    # MOD-1 / "affected" IMP-1 / "bug" SRC-BUG-1 trio above, so the Trace
    # map's "Only unhealthy" filter (S1) actually narrows the graph instead
    # of leaving every node in place. ──
    storage.write_element(
        Element(
            id="TC-1",
            aspect="implementation",
            element_type="test_case",
            title="TC-1 checkout smoke test",
            status=ElementStatus.REVIEWED,
            attributes={"kind": "deterministic", "command": "true", "expected": "exits 0"},
        ),
        dedupe_by_title=False,
    )
    storage.write_element(
        Element(
            id="TC-2",
            aspect="implementation",
            element_type="test_case",
            title="TC-2 checkout judge review",
            status=ElementStatus.REVIEWED,
            attributes={
                "kind": "judge",
                "judge_prompt": "Does checkout complete without timing out?",
                "expected": "no timeouts",
            },
        ),
        dedupe_by_title=False,
    )

    # ── A code-artifact-aspect element with real relationships to a
    # *different* aspect each (implements -> MOD-1/"modules", resolves ->
    # SRC-BUG-1/"sources") — this is what makes the Diagram's drill-down
    # into it (task 9.3) a convincing, non-degenerate example: the scoped
    # diagram pulls in elements from aspects other than "implementation".
    # `change_request` here is plain, static spec content (a description
    # of the fix, not a live gate/team workflow — that's Pro-only) — kept
    # deliberately minimal, mirroring `tests/test_e2e_navigation.py`'s own
    # fixture shape. ──
    storage.write_element(
        Element(
            id="IMP-1",
            aspect="implementation",
            element_type="code_artifact",
            title="Fix checkout timeout",
            status=ElementStatus.CONFIRMED,
            derived_from=["SRC-BUG-1"],
            attributes={
                "change_request": {
                    "origin": ["SRC-BUG-1"],
                    "hypothesis": "connection pool exhausted under load",
                    "risk_class": "B",
                    "plan": [],
                }
            },
            relationships={
                "resolves": [RelationshipEntry(role="resolves", target="SRC-BUG-1")],
                "implements": [RelationshipEntry(role="implements", target="MOD-1")],
            },
        ),
        dedupe_by_title=False,
    )

    # ── Journal: one run that edits MOD-1 — the only journal history the
    # OSS suites need (S1's "🔀 Changes" overlay, Contract 6.2b). Real
    # before_hash/after_hash on the resulting element/changed event: writing
    # MOD-1 again HERE, inside run_context, is what attaches
    # run_id="run-root" to it — every other write in this file happens
    # outside any run context and so carries no run_id at all. ──
    writer = JournalWriter(project)
    writer.append(
        "run/start",
        {"label": "Fix checkout timeout"},
        run_id="run-root",
        agent="coder-1",
        ts=_iso(DEPLOY_BASE - timedelta(hours=3)),
    )
    with run_context(project_path=str(project), run_id="run-root", agent="coder-1"):
        mod1 = storage.read_element("MOD-1")
        mod1.tags = ["checkout"]
        storage.write_element(mod1)
    writer.append(
        "run/end",
        {"status": "ok"},
        run_id="run-root",
        agent="coder-1",
        ts=_iso(DEPLOY_BASE - timedelta(hours=3) + timedelta(seconds=1)),
    )

    # ── Optional extension hook — seeds everything a plugin's own e2e
    # suite additionally needs, via an optional ``fixture_pro.py`` found
    # under ``plugins/*/e2e/`` (a full, private checkout of that plugin
    # next to this repo). A public, plugin-less checkout finds no such
    # file and the project built above — spec-only, already valid on
    # its own — is the final result. ──
    fixture_pro_dir = next(
        (
            d
            for d in sorted(REPO_ROOT.glob("plugins/*/e2e"))
            if (d / "fixture_pro.py").is_file()
        ),
        None,
    )
    try:
        if fixture_pro_dir is None:
            raise ImportError("no plugins/*/e2e/fixture_pro.py found")
        sys.path.insert(0, str(fixture_pro_dir))
        from fixture_pro import extend_project  # type: ignore[import-not-found]
    except ImportError:
        print("e2e_fixture: OSS-only project (no plugins/*/e2e/fixture_pro.py found)")
    else:
        extend_project(project, storage, writer, DEPLOY_BASE)
        print(
            f"e2e_fixture: plugin-extended project "
            f"({fixture_pro_dir}/fixture_pro.py applied)"
        )

    return project


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: python {argv[0]} <target-dir>", file=sys.stderr)
        return 2
    target = Path(argv[1]).resolve()
    project = build_project(target)
    print(str(project))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
