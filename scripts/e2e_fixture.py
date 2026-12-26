"""Build the synthetic spec-editor project used by the OSS Playwright e2e
suites: ``packages/e2e``'s Spec-only scenarios (``tests/s01-trace-map.spec.ts``,
the Spec half of ``s15-sidebar-navigation.spec.ts``,
``s16-diagram-zoom-drilldown.spec.ts``) and this repo's own
``tests/test_e2e_{diagram,edit,tooltips,views}.py`` — see
``Product/v1-design-and-plan.md``'s "Contract 6.6" for why both build the
exact same project from one place instead of two copies drifting apart.

@implements REQ-440 -- a ``--trace-score`` build prints about 50 KB, far under
the few hundred kilobytes the stand's fixture build is sized for.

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

import os
import shutil
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

# @implements CON-075 -- `src` must be this checkout's own: run as a script,
# sys.path[0] is scripts/, so an editable install of another checkout (the
# main repo's .venv in a verify copy) would otherwise supply `src`, writing
# the project with one tree's code and extending it with another's.
if str(REPO_ROOT) not in sys.path[:1]:
    sys.path.insert(0, str(REPO_ROOT))


def _iso(dt: datetime) -> str:
    """Canonical ISO-8601 UTC with milliseconds, e.g. '2026-09-15T10:00:00.000Z'
    — matches ``src.journal.models.now_ts``'s format."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


# =============================================================================
# Fixture project: see module docstring for the element/journal inventory.
# =============================================================================

DEPLOY_BASE = datetime(2026, 9, 15, 10, 0, 0, tzinfo=UTC)
BUG_SIGNATURE = "sig-timeout-checkout"


def build_project(
    target_dir: Path, *, perf_elements: int = 0, trace_score: bool = False
) -> Path:
    """Build the fixture project directly at ``target_dir`` and return it.

    ``target_dir`` is created (with a ``source/`` subdirectory) if it
    doesn't exist yet; it becomes the project root itself (the directory
    that holds ``methodology.yaml``), not a parent of it.
    """
    from src.journal.context import run_context
    from src.journal.store import append_op_event
    from src.journal.writer import JournalWriter
    from src.storage.filesystem import shared_storage
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    project = target_dir
    project.mkdir(parents=True, exist_ok=True)
    (project / "source").mkdir(exist_ok=True)

    # The root methodology.yaml is gitignored (per-checkout); use the
    # default discovered methodology, falling back to the OSS lean pack.
    from src.config._data_path import data_path
    from src.config.methodology import MethodologyManager

    shutil.copy(
        MethodologyManager().find("software")
        or data_path("methodologies/software.yaml"),
        project / "methodology.yaml",
    )
    agents_yaml_path = project / "agents.yaml"
    shutil.copy(REPO_ROOT / "data" / "agents.example.yaml", agents_yaml_path)
    # data/agents.example.yaml ships its own `roles:` override
    # ("security_reviewer") purely as a documented example of the feature —
    # strip it here so registry_get's role list is exactly the
    # methodology's own 10 roles. Round-tripping through yaml is fine: this
    # is a generated fixture file, never hand-edited or committed.
    agents_yaml_data = (
        yaml.safe_load(agents_yaml_path.read_text(encoding="utf-8")) or {}
    )
    agents_yaml_data.pop("roles", None)
    # @implements CON-043 @implements CON-045 -- the core Discuss chat answers
    # as the analyst (analytic-1) and an Inbox question as the product
    # manager (product-mgr); the example file only carries the project team.
    from src.agents.registry import DEFAULT_AGENTS

    product = ["product-mgr", "analytic-1"]
    agents_yaml_data["teams"].insert(
        0,
        {
            "key": "product",
            "name": "Product Team",
            "description": "Requirements analysis and specification creation.",
            "agents": product,
        },
    )
    for key in product:
        agents_yaml_data["agents"][key] = {
            k: v for k, v in DEFAULT_AGENTS[key].items() if k != "team"
        }
    agents_yaml_path.write_text(
        yaml.safe_dump(agents_yaml_data, sort_keys=False), encoding="utf-8"
    )

    # Every journal record carries the project key (COM-530), read from the
    # manifest, so it must exist before the first journal write below.
    (project / "project.yaml").write_text(
        "key: se\nname: e2e fixture\n", encoding="utf-8"
    )

    # Storage writes emit op events, which need a bound process project (COM-1371).
    # A host process (the test suite) that is already bound keeps its binding.
    from src import tracing

    if tracing._process_project is None:
        tracing.bind_process_project(project)

    # A minimal local.yaml: no `breakpoints:`/`code:`/`pipeline:` keys — those
    # are plugin-only (added by fixture_pro.extend_project, below, when that
    # plugin is present). `provider: fake` selects `FakeEchoProvider`
    # (`src/providers/fake_provider.py`): no network, deterministic
    # `echo: <message>` reply within milliseconds, in case anything in the
    # OSS suites ever talks to `spec_editor_system chat`.
    (project / "local.yaml").write_text(
        "llm:\n  provider: fake\n  model: echo\n",
        encoding="utf-8",
    )

    # ── The journal store is the only write path (COM-556) and readers use it
    # only once `store_enabled` is set (COM-602). A fresh project has no jsonl
    # history, so the migration enables the store at once; without it every
    # read sees an empty journal and the continuity check (COM-603) refuses
    # the first JournalWriter append. ──
    from src.journal.store import migrate_journal_store

    migrate_journal_store(project)

    storage = shared_storage(project)

    # ── HLS-006 with DSC-029…DSC-037 under it: the lineage panel's
    # parent/sibling rows (S41, WID-079). ──
    storage.write_element(
        Element(
            id="HLS-006",
            aspect="user_scenarios",
            element_type="high_level_scenario",
            title="Run Agent Dialogue to Generate Specification",
            status=ElementStatus.CONFIRMED,
        ),
        dedupe_by_title=False,
    )
    for n in range(29, 38):
        storage.write_element(
            Element(
                id=f"DSC-{n:03d}",
                aspect="user_scenarios",
                element_type="detailed_scenario",
                title=f"Dialogue step {n}",
                status=ElementStatus.CONFIRMED,
                content=f"Scenario step {n}.",
                parent="HLS-006",
                children=["STP-4"] if n == 29 else [],
            ),
            dedupe_by_title=False,
        )

    # ── One requirement-leaf module — gives the Trace map and Diagram a
    # real requirement to point at. ──
    # @implements REQ-208 -- its creation names an author (the Atlas inspector's
    # "Created"); no run_id, so the run-root edit below stays its only run.
    with run_context(project_path=str(project), agent="analytic-1"):
        storage.write_element(
            Element(
                id="MOD-1",
                aspect="modules",
                element_type="module",
                title="Checkout module",
                status=ElementStatus.CONFIRMED,
                relationships={
                    "tested_by": [RelationshipEntry(role="tested_by", target="TC-1")]
                },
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
                # The analysis of the source (CON-157): one existing element to correct, one new.
                "analysis": {
                    "source_points": {
                        "E1": "Checkout times out",
                        "E2": "Timeouts are reported",
                    },
                    "document": {
                        "requirement_changes": [
                            {"id": "MOD-1", "title": "Checkout"},
                            {"id": None, "title": "Checkout timeout report"},
                        ],
                        "violates": ["MOD-1"],
                        "point_coverage": [
                            {"point": "E1", "change": "MOD-1"},
                            {"point": "E2", "change": "1"},
                        ],
                    },
                },
                "window": {
                    "first_seen": _iso(DEPLOY_BASE - timedelta(hours=2)),
                    "last_seen": _iso(DEPLOY_BASE - timedelta(hours=1)),
                },
            },
            relationships={
                "violates": [RelationshipEntry(role="violates", target="MOD-1")]
            },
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
            attributes={
                "kind": "deterministic",
                "command": "true",
                "expected": "exits 0",
            },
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
    # of the fix, not a live gate/team workflow — that's plugin-only) — kept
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

    # ── One scenario of two steps linked to two interface lanes (the
    # Interaction tab, WID-012: steps drawn between lanes). ──
    for uid, title in (("UI-1", "Cart screen"), ("UI-2", "Payment screen")):
        storage.write_element(
            Element(
                id=uid,
                aspect="user_interface",
                element_type="screen",
                title=title,
                status=ElementStatus.CONFIRMED,
            ),
            dedupe_by_title=False,
        )
    storage.write_element(
        Element(
            id="SCN-1",
            aspect="user_scenarios",
            element_type="detailed_scenario",
            title="Pay for the cart",
            status=ElementStatus.CONFIRMED,
            children=["STP-1", "STP-2", "STP-3"],
        ),
        dedupe_by_title=False,
    )
    # STP-3 is still under review, so SCN-1 has a descendant in flight on the
    # delivery board (@delivery-tab narrows the board to SCN-1's subtree).
    for sid, title, nxt, lanes, status in (
        ("STP-1", "Open payment", "STP-2", ("UI-1", "UI-2"), ElementStatus.CONFIRMED),
        ("STP-2", "Confirm order", "STP-3", ("UI-2",), ElementStatus.CONFIRMED),
        ("STP-3", "Send receipt", None, (), ElementStatus.REVIEWED),
    ):
        rels = {
            "interacts_with": [
                RelationshipEntry(role="interacts_with", target=t) for t in lanes
            ]
        }
        if nxt:
            rels["next_step"] = [RelationshipEntry(role="next_step", target=nxt)]
        storage.write_element(
            Element(
                id=sid,
                aspect="user_scenarios",
                element_type="step",
                title=title,
                status=status,
                parent="SCN-1",
                relationships=rels,
            ),
            dedupe_by_title=False,
        )

    # Two steps chained by next_step under DSC-029, so ?element=DSC-029 draws a diagram
    # (@interaction-address-element); a lone step would count as unordered (CON-030).
    storage.write_element(
        Element(
            id="STP-4",
            aspect="user_scenarios",
            element_type="step",
            title="Request refund",
            status=ElementStatus.CONFIRMED,
            parent="DSC-029",
            relationships={
                "interacts_with": [
                    RelationshipEntry(role="interacts_with", target=t)
                    for t in ("UI-1", "UI-2")
                ],
                "next_step": [RelationshipEntry(role="next_step", target="STP-5")],
            },
        ),
        dedupe_by_title=False,
    )
    storage.write_element(
        Element(
            id="STP-5",
            aspect="user_scenarios",
            element_type="step",
            title="Confirm refund",
            status=ElementStatus.CONFIRMED,
            parent="DSC-029",
            relationships={
                "interacts_with": [
                    RelationshipEntry(role="interacts_with", target=t)
                    for t in ("UI-1", "UI-2")
                ]
            },
        ),
        dedupe_by_title=False,
    )

    # A branching and merging scenario (COM-1106): STP-6 forks into STP-7 ("yes") and
    # STP-8 ("no"), both merge into STP-9; ?element=DSC-038 opens its Interaction view.
    storage.write_element(
        Element(
            id="DSC-038",
            aspect="user_scenarios",
            element_type="detailed_scenario",
            title="Refund with approval branch",
            status=ElementStatus.CONFIRMED,
            content="Approve or reject, then notify.",
            children=["STP-6", "STP-7", "STP-8", "STP-9"],
        ),
        dedupe_by_title=False,
    )
    for sid, title, nxt in (
        ("STP-6", "Review refund", (("yes", "STP-7"), ("no", "STP-8"))),
        ("STP-7", "Approve refund", (("next_step", "STP-9"),)),
        ("STP-8", "Reject refund", (("next_step", "STP-9"),)),
        ("STP-9", "Notify customer", ()),
    ):
        rels = {
            "interacts_with": [
                RelationshipEntry(role="interacts_with", target=t)
                for t in ("UI-1", "UI-2")
            ]
        }
        if nxt:
            rels["next_step"] = [
                RelationshipEntry(role=role, target=t) for role, t in nxt
            ]
        storage.write_element(
            Element(
                id=sid,
                aspect="user_scenarios",
                element_type="step",
                title=title,
                status=ElementStatus.CONFIRMED,
                parent="DSC-038",
                relationships=rels,
            ),
            dedupe_by_title=False,
        )

    # ── DEPLOY-1 keeps its commit reference as the dangling-target case of the
    # Atlas snapshot (@implements COM-1585); HOST-test is seeded by fixture_pro. ──
    storage.write_element(
        Element(
            id="DEPLOY-1",
            aspect="implementation",
            element_type="deployment",
            title="Test stand: 1.0.0",
            status=ElementStatus.REVIEWED,
            attributes={
                "environment": "HOST-test",
                "version": "1.0.0",
                "commit": "abc1234",
                "deployed_at": _iso(DEPLOY_BASE),
                "deploy_status": "live",
            },
            relationships={
                "deployed_to": [
                    RelationshipEntry(role="deployed_to", target="HOST-test")
                ]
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

    # ── One analysis run inside the default 24h window of real time, so the
    # Agents timeline (design × dynamic, WID-038/WID-041) has a capsule on an
    # analysis session lane without any plugin, and its details have a log,
    # a change, a cost and a model. ──
    analysis_start = datetime.now(UTC) - timedelta(minutes=20)
    writer.append(
        "run/start",
        {"label": "Triage checkout timeout"},
        run_id="run-analysis",
        agent="analyst",
        ts=_iso(analysis_start),
    )
    writer.append(
        "llm/call-finished",
        {
            "model": "claude-sonnet-5-5",
            "cost_usd": 0.12,
            "prompt_tokens": 900,
            "completion_tokens": 300,
        },
        run_id="run-analysis",
        agent="analyst",
        ts=_iso(analysis_start + timedelta(minutes=1)),
    )
    with run_context(project_path=str(project), run_id="run-analysis", agent="analyst"):
        bug1 = storage.read_element("SRC-BUG-1")
        bug1.tags = [*bug1.tags, "triaged"]
        storage.write_element(bug1)
    writer.append(
        "run/end",
        {"status": "ok"},
        run_id="run-analysis",
        agent="analyst",
        elements=["SRC-BUG-1"],
    )

    # ── Operation events of MOD-1 within the last hours of real time, so the
    # run × dynamic event graph (WID-100, CON-046) has bins and a legend
    # inside its default 24h window. ──
    now = datetime.now(UTC)
    for hours_ago, level in ((3, "info"), (2, "warn"), (1, "error"), (1, "info")):
        append_op_event(
            project,
            {
                "ts": _iso(now - timedelta(hours=hours_ago)),
                "element_id": "MOD-1",
                "operation": "checkout",
                "event": "op/end",
                "level": level,
                "message": f"checkout {level}",
            },
        )

    # REQ-191: Run Interaction opens on the same drawable refund scenario as
    # Design, with real events independent of incidental storage-write traces.
    for step_id in ("STP-4", "STP-5"):
        append_op_event(
            project,
            {
                "ts": _iso(now - timedelta(minutes=5)),
                "element_id": step_id,
                "operation": "refund",
                "event": "op/end",
                "level": "info",
                "run_id": "run-interaction-fixture",
                "message": "Refund scenario step completed",
            },
        )

    # ── One open question about MOD-1: MOD-1's own run-time text
    # (@element-runtime-text) and the board's owner lane (@delivery-lanes)
    # both have a row to show without any plugin. ──
    from src.agents.questions import QuestionList

    QuestionList(project).ask(
        "analyst",
        "Should checkout retry once on a timeout?",
        ["yes", "no"],
        category="product",
        source="MOD-1",
        audience="owner",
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
        if os.environ.get("SPEC_EDITOR_PROFILE") == "oss":
            # @implements COM-609 -- the open-core run has no plugin directory.
            raise ImportError("oss profile: plugin fixture not applied")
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

    if trace_score:
        seed_trace_score_project(project, storage)

    if perf_elements:
        seed_render_budget_project(project, perf_elements)

    return project


def seed_trace_score_project(project: Path, storage) -> None:
    """A 60-element direct chain with model links, real markers and deprecated neighbours.

    @implements WID-130
    @implements WID-131
    """
    from src.storage.models import Element, ElementStatus, RelationshipEntry

    def entry(target):
        return RelationshipEntry(role="", target=target)

    def put(
        id,
        aspect,
        element_type,
        title,
        relationships=None,
        status=ElementStatus.CONFIRMED,
    ):
        storage.write_element(
            Element(
                id=id,
                aspect=aspect,
                element_type=element_type,
                title=title,
                status=status,
                relationships=relationships or {},
            ),
            dedupe_by_title=False,
        )

    put(
        "HLS-008",
        "user_scenarios",
        "high_level_scenario",
        "Trace checkout to code and tests",
        {"tested_by": [entry(f"TC-{8300 + n}") for n in range(12)]},
    )
    for n in range(15):
        put(
            f"SRC-{8300 + n}",
            "sources",
            "source",
            f"Checkout source {n + 1}",
            {"violates": [entry("HLS-008")]},
        )
    for n in range(20):
        relationships = {"implements": [entry("HLS-008")]}
        if 8 <= n < 12:
            relationships["tested_by"] = [entry(f"TC-{8300 + n - 8}")]
        put(
            f"MOD-{8300 + n}",
            "modules",
            "module",
            f"Checkout component {n + 1}",
            relationships,
        )
    for n in range(12):
        put(
            f"IMP-{8300 + n}",
            "implementation",
            "code_artifact",
            f"Checkout implementation {n + 1}",
            {"implements": [entry(f"MOD-{8308 + n}")]},
        )
        put(
            f"TC-{8300 + n}",
            "implementation",
            "test_case",
            f"Checkout verification {n + 1}",
        )

    # These endpoints and their links contribute neither cards nor score slots.
    for id, aspect, element_type in [
        ("MOD-8399", "modules", "module"),
        ("IMP-8399", "implementation", "code_artifact"),
        ("TC-8399", "implementation", "test_case"),
    ]:
        put(
            id,
            aspect,
            element_type,
            "Deprecated checkout element",
            {"implements": [entry("HLS-008")]},
            ElementStatus.DEPRECATED,
        )
    # Sharing an upstream source must not widen the chain to a second requirement.
    put(
        "HLS-8399",
        "user_scenarios",
        "high_level_scenario",
        "Unrelated requirement",
        {"derived_from": [entry("SRC-8300")]},
    )

    # Confirm one link, then edit its target so the host emits a real suspect badge.
    from src.storage.relationships import refresh_snapshot

    source, target = storage.read_element("SRC-8300"), storage.read_element("HLS-008")
    refresh_snapshot(source.relationships["violates"][0], source, target)
    storage.write_element(source)
    target.content = "Checkout trace updated after the source link was confirmed."
    storage.write_element(target)

    code_root = project / ".code-repo" if (project / ".code-repo").is_dir() else project
    (code_root / "src").mkdir(exist_ok=True)
    (code_root / "tests").mkdir(exist_ok=True)
    # Four fully bound components and four with code alone; there are no model
    # code/test links for these eight components.
    for n in range(8):
        (code_root / "src" / f"checkout_{n}.py").write_text(
            f"# @implements MOD-{8300 + n}\ndef checkout_{n}():\n    return True\n",
            encoding="utf-8",
        )
    for n in range(4):
        (code_root / "tests" / f"test_checkout_{n}.py").write_text(
            f"# @implements MOD-{8300 + n}\ndef test_checkout_{n}():\n    assert True\n",
            encoding="utf-8",
        )


def seed_render_budget_project(project: Path, count: int) -> list[str]:
    """Prepare S26's wide lineage before its server starts.

    This is fixture data, written once, rather than a benchmark of 1 200
    interactive writes repeatedly serializing the growing parent. The browser
    still loads the real tree and card through the production MCP server.
    @implements WID-080
    """
    from src.storage.filesystem import FilesystemStorage
    from src.storage.models import Element
    from src.storage.parser import write_md_file

    if count < 0:
        raise ValueError("perf element count must be non-negative")
    storage = FilesystemStorage(project)
    parent = storage.read_element("MOD-1")
    ids = [f"PERF-SEED-{i}" for i in range(count)]
    directory = project / "aspects" / "modules"
    directory.mkdir(parents=True, exist_ok=True)
    for id_ in ids:
        target = directory / f"{id_}.md"
        if target.exists():
            raise FileExistsError(target)
        write_md_file(
            target,
            Element(
                id=id_,
                aspect="modules",
                element_type="module",
                parent=parent.id,
                title=f"Perf seed {id_}",
            ),
            schema=storage.schema,
        )
    parent.children = [*parent.children, *ids]
    # Index the completed dataset together; the initial instance predates the
    # fixture files and its native index may still contain only the base model.
    storage = FilesystemStorage(project)
    storage.write_element(parent, intent="update")
    return ids


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("target_dir", type=Path)
    parser.add_argument("--perf-elements", type=int, default=0)
    parser.add_argument("--trace-score", action="store_true")
    args = parser.parse_args(argv[1:])
    if args.perf_elements < 0:
        parser.error("--perf-elements must be non-negative")
    from src.tracing import stop_event_writer

    try:
        project = build_project(
            args.target_dir.resolve(),
            perf_elements=args.perf_elements,
            trace_score=args.trace_score,
        )
    finally:
        # @implements COM-1059.stop_event_writer -- flush and join the op-event
        # writer before the interpreter exits, so the store holds every event.
        stop_event_writer()
    print(str(project))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
