from __future__ import annotations

import json
from pathlib import Path

from src.config.project_runtime_paths import (
    project_cache_dir,
    project_logs_dir,
    project_runtime_dir,
)
from src.mcp.code_index_status import code_index_status
from src.tracing import verifies


@verifies("COM-3152")
def test_project_path_resolvers_and_legacy_fallback(tmp_path: Path) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert project_runtime_dir(fresh) == fresh / ".spec-editor" / "runtime"
    assert project_runtime_dir(str(fresh)) == fresh / ".spec-editor" / "runtime"
    assert project_logs_dir(fresh) == fresh / ".spec-editor" / "logs"
    assert project_cache_dir(fresh) == fresh / ".spec-editor" / "cache"

    legacy = tmp_path / "legacy"
    (legacy / "runtime").mkdir(parents=True)
    (legacy / "logs").mkdir(parents=True)
    assert project_runtime_dir(legacy) == legacy / "runtime"
    assert project_logs_dir(legacy) == legacy / "logs"
    assert project_cache_dir(legacy) == legacy / ".spec-editor" / "cache"

    migrated = tmp_path / "migrated"
    (migrated / ".spec-editor" / "runtime").mkdir(parents=True)
    (migrated / "runtime").mkdir(parents=True)
    (migrated / "logs").mkdir(parents=True)
    assert project_runtime_dir(migrated) == migrated / ".spec-editor" / "runtime"
    assert project_logs_dir(migrated) == migrated / ".spec-editor" / "logs"
    assert project_cache_dir(migrated) == migrated / ".spec-editor" / "cache"

    cache_dir = project_cache_dir(fresh)
    cache_dir.mkdir(parents=True)
    (cache_dir / "index_status.json").write_text(
        json.dumps(
            {
                "in_progress": False,
                "last_result": {"success": True, "finished_at": 900.0, "chunks": 42},
            }
        ),
        encoding="utf-8",
    )
    (cache_dir / "embeddings.npy").write_bytes(b"emb-bytes")

    status = code_index_status(str(fresh), now=1000.0)
    assert status["status"] == "ok"
    assert status["built_at"] == 900.0
    assert status["age_seconds"] == 100.0
    assert status["chunks"] == 42
    assert status["embeddings_bytes"] == len(b"emb-bytes")
    assert status["stale"] is False


@verifies("COM-3156")
def test_migrate_runtime_dirs_cli_and_merge_safety(tmp_path: Path, monkeypatch) -> None:
    import os

    import pytest
    from click.testing import CliRunner

    from src.cli.commands_migrate import (
        RuntimeDirsMigrationRefusedError,
        migrate_runtime_dirs,
    )
    from src.main import cli

    monkeypatch.setenv("SPEC_EDITOR_LOOP_STATE_DIR", str(tmp_path / "loop-state"))

    # Disjoint merge into an existing .spec-editor/runtime preserves both files.
    proj = tmp_path / "merge_ok"
    (proj / "runtime").mkdir(parents=True)
    (proj / "runtime" / "legacy.db").write_bytes(b"old")
    (proj / ".spec-editor" / "runtime").mkdir(parents=True)
    (proj / ".spec-editor" / "runtime" / "new.db").write_bytes(b"new")

    assert migrate_runtime_dirs(proj, dry_run=True) == {
        "runtime": "would_merge",
        "logs": "skipped",
    }
    assert migrate_runtime_dirs(proj, dry_run=False) == {
        "runtime": "merged",
        "logs": "skipped",
    }
    assert not (proj / "runtime").exists()
    assert (proj / ".spec-editor" / "runtime" / "legacy.db").read_bytes() == b"old"
    assert (proj / ".spec-editor" / "runtime" / "new.db").read_bytes() == b"new"

    # Conflicting files refuse migration rather than overwriting data.
    conflict = tmp_path / "merge_conflict"
    (conflict / "runtime").mkdir(parents=True)
    (conflict / "runtime" / "same.db").write_bytes(b"a")
    (conflict / ".spec-editor" / "runtime").mkdir(parents=True)
    (conflict / ".spec-editor" / "runtime" / "same.db").write_bytes(b"b")
    with pytest.raises(RuntimeDirsMigrationRefusedError, match="conflicting files"):
        migrate_runtime_dirs(conflict)
    assert (conflict / "runtime" / "same.db").read_bytes() == b"a"
    assert (conflict / ".spec-editor" / "runtime" / "same.db").read_bytes() == b"b"

    # CLI targeted subcommand `migrate runtime-dirs` moves when idle and errors when active.
    runner = CliRunner()
    cli_proj = tmp_path / "cli_target"
    (cli_proj / "runtime").mkdir(parents=True)
    (cli_proj / "runtime" / "r.txt").write_text("r", encoding="utf-8")
    (cli_proj / "logs").mkdir(parents=True)
    (cli_proj / "logs" / "l.txt").write_text("l", encoding="utf-8")

    ok = runner.invoke(cli, ["migrate", "runtime-dirs", "-p", str(cli_proj)])
    assert ok.exit_code == 0, ok.output
    assert project_runtime_dir(cli_proj) == cli_proj / ".spec-editor" / "runtime"
    assert project_logs_dir(cli_proj) == cli_proj / ".spec-editor" / "logs"
    assert (project_runtime_dir(cli_proj) / "r.txt").read_text(encoding="utf-8") == "r"
    assert (project_logs_dir(cli_proj) / "l.txt").read_text(encoding="utf-8") == "l"

    active_cli = tmp_path / "cli_active"
    (active_cli / "runtime").mkdir(parents=True)
    (active_cli / "runtime" / "mcp-http.json").write_text(
        json.dumps({"pid": os.getpid(), "port": 18089}), encoding="utf-8"
    )
    fail = runner.invoke(cli, ["migrate", "runtime-dirs", "-p", str(active_cli)])
    assert fail.exit_code != 0
    assert "active MCP HTTP server" in fail.output
