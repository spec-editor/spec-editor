"""run_validate: the model keeps no decision records (REQ-140)."""

from __future__ import annotations

from pathlib import Path

from src.storage.models import ElementStatus
from src.tracing import verifies
from tests.test_validator_requirement_form import _element, _run


@verifies("REQ-140", note="decisions aspect or decision type, whatever the id")
def test_every_decision_record_is_a_finding(tmp_path: Path) -> None:
    report = _run(
        tmp_path,
        _element(
            id="DEC-001", aspect="decisions", element_type="decision", title="Both"
        ),
        _element(id="COM-900", aspect="decisions", title="Under the aspect only"),
        _element(id="ADR-7", element_type="decision", title="Of the type only"),
        _element(
            id="DEC-002",
            aspect="decisions",
            element_type="decision",
            title="Retired record",
            status=ElementStatus.DEPRECATED,
        ),
        _element(id="COM-001", title="An ordinary component"),
    )

    found = [e for e in report.errors if e.message.startswith("REQ-140:")]
    assert sorted(e.element_id for e in found) == [
        "ADR-7",
        "COM-900",
        "DEC-001",
        "DEC-002",
    ]
    assert not report.passed


@verifies(
    "REQ-140",
    note="a file planted under aspects/decisions is a finding of the run_validate "
    "tool and leaves with the migration",
)
def test_run_validate_reports_a_planted_decisions_folder(
    tmp_path: Path, monkeypatch
) -> None:
    import asyncio
    import shutil

    from src.agents.tools import run_validate_tool
    from src.cli import commands_migrate
    from src.config._data_path import data_path
    from src.config.methodology import load_methodology
    from src.mcp.journal_tools import tree
    from src.storage.filesystem import FilesystemStorage

    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    aspects = tmp_path / "aspects"
    planted = {
        "modules/MOD-001.md": "aspect: modules\nelement_type: module\n",
        "decisions/DEC-001.md": "aspect: decisions\nelement_type: decision\n",
        "decisions/COM-901.md": "aspect: modules\nelement_type: component\n",
        "decisions/REQ-901.md": "element_type: requirement\n",
        "modules/MOD-001/decisions/COM-902.md": (
            "aspect: modules\nelement_type: component\n"
        ),
    }
    for rel, fields in planted.items():
        path = aspects / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"---\nid: {path.stem}\n{fields}title: {path.stem}\n"
            "status: draft\n---\nbody\n",
            encoding="utf-8",
        )

    def findings() -> list[str]:
        report = asyncio.run(
            run_validate_tool(
                FilesystemStorage(tmp_path),
                load_methodology(tmp_path / "methodology.yaml"),
            )
        )
        return sorted(
            e["element_id"]
            for e in report["errors"]
            if e["message"].startswith("REQ-140:")
        )

    assert findings() == ["COM-901", "COM-902", "DEC-001", "REQ-901"]

    monkeypatch.setattr(commands_migrate, "emit_op_event", lambda *a, **kw: None)
    commands_migrate._migrate_decision_records(
        tmp_path, dry_run=False, emit=lambda *a: None
    )
    assert findings() == []
    assert not (aspects / "decisions").exists()
    assert [a["aspect"] for a in tree(FilesystemStorage(tmp_path))["aspects"]] == [
        "modules"
    ]


@verifies("REQ-140", note="migrate decision-records empties the model, once, journaled")
def test_migrate_removes_decision_records(tmp_path: Path, monkeypatch) -> None:
    import shutil

    from src.cli import commands_migrate
    from src.config._data_path import data_path

    shutil.copy(
        data_path("methodologies/waterfall.yaml"), tmp_path / "methodology.yaml"
    )
    aspects = tmp_path / "aspects"
    (aspects / "decisions").mkdir(parents=True)
    (aspects / "modules").mkdir()
    (aspects / "decisions" / "DEC-001.md").write_text(
        "---\nid: DEC-001\naspect: decisions\nelement_type: decision\n"
        "title: A record\nstatus: confirmed\n---\nbody\n",
        encoding="utf-8",
    )
    (aspects / "modules" / "MOD-001.md").write_text(
        "---\nid: MOD-001\naspect: modules\nelement_type: module\n"
        "title: Kept\nstatus: draft\n---\nbody\n",
        encoding="utf-8",
    )
    events: list[tuple] = []
    monkeypatch.setattr(
        commands_migrate, "emit_op_event", lambda *a, **kw: events.append((a, kw))
    )
    lines: list[tuple[str, str]] = []

    def emit(status: str, message: str) -> None:
        lines.append((status, message))

    commands_migrate._migrate_decision_records(tmp_path, dry_run=True, emit=emit)
    assert (aspects / "decisions" / "DEC-001.md").exists()
    commands_migrate._migrate_decision_records(tmp_path, dry_run=False, emit=emit)
    commands_migrate._migrate_decision_records(tmp_path, dry_run=False, emit=emit)

    assert [s for s, _ in lines] == ["WOULD", "OK", "SKIP"]
    assert not (aspects / "decisions").exists()
    assert (aspects / "modules" / "MOD-001.md").exists()
    assert len(events) == 1
    assert events[0][0][0] == "model/decision_records_removed"
    assert events[0][0][3] == {"ids": ["DEC-001"]}
