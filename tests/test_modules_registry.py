""""""

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from src.agents.file_task_queue import FileTaskQueue
from src.agents.operator_on_duty import source_owner_approved
from src.channels.mirror import (
    ingest_local_widget_capture,
    mirror_chat_item_to_sources_raw,
    mirror_tracker_item_to_sources_raw,
)
from src.cli.commands_fix import run_solo_fix
from src.config.host_lookup import shared_tree_host_id
from src.delegation.skill_md import load_skill_catalog, load_skill_md
from src.hooks import (
    PROFILE_ENV_VAR,
    active_profile,
)
from src.journal.writer import JournalWriter
from src.mcp.journal_tools import (
    _is_open_approved_non_backlog,
    compute_convergence_burndown,
)
from src.modules import (
    BUILTIN_MODULE_POINTS,
    ModuleChoiceError,
    list_modules,
    resolve_execution_mode,
    resolve_governance_mode,
    resolve_local_placement_target,
    resolve_module_choice,
    resolve_placement_mode,
    resolve_skills_memory_mode,
    resolve_widget_bridge_mode,
    validate_module_choices,
)
from src.tracing import implements_module, verifies

implements_module("COM-1022", note="@implements COM-1023")


class _Stub:
    def capabilities(self):
        return {"name": "stub", "version": "1.2", "points": {"store": ["a", "b"]}}


def _proj(tmp_path, text):
    (tmp_path / "local.yaml").write_text(text)
    return tmp_path


def test_stub_plugin_two_alternatives(tmp_path):
    inv = list_modules([_Stub()], _proj(tmp_path, "modules:\n  store: b\n"))
    assert inv["plugins"][0]["version"] == "1.2"
    assert inv["plugins"][0]["points"] == ["store"]
    assert inv["points"]["store"]["available"] == ["a", "b"]
    assert inv["points"]["store"]["active"] == "b"
    assert inv["points"]["store"]["providers"]["b"] == {
        "plugin": "stub",
        "version": "1.2",
    }


def test_old_key_ignored_and_unavailable(tmp_path):
    p = _proj(tmp_path, "memory:\n  backend: file\n")
    assert resolve_module_choice("memory", p) is None
    p = _proj(tmp_path, "modules:\n  store: zzz\n")
    with pytest.raises(ModuleChoiceError, match="store.*a, b"):
        validate_module_choices(p, [_Stub()])


def test_set_choice_and_enable(tmp_path):
    from src.modules import set_module_choice, set_plugin_enabled

    set_module_choice("store", "a", tmp_path, [_Stub()])
    assert list_modules([_Stub()], tmp_path)["points"]["store"]["active"] == "a"
    with pytest.raises(ModuleChoiceError, match="a, b"):
        set_module_choice("store", "zzz", tmp_path, [_Stub()])
    set_plugin_enabled("stub", False, tmp_path, [_Stub()])
    assert list_modules([_Stub()], tmp_path)["plugins"][0]["enabled"] is False


@verifies("COM-3206")
def test_skills_memory_static_oss_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")

    inv = list_modules([], tmp_path)
    entry = inv["points"]["skills_memory"]
    assert entry["available"] == ["static"]
    assert entry["active"] == "static"
    assert entry["providers"]["static"] == {"plugin": "core", "version": ""}

    assert resolve_module_choice("skills_memory", tmp_path) == "static"
    assert resolve_skills_memory_mode(tmp_path, plugins=[]) == "static"

    p_static = _proj(tmp_path, "modules:\n  skills_memory: static\n")
    validate_module_choices(p_static, [])

    p_bad = _proj(tmp_path, "modules:\n  skills_memory: nonexistent\n")
    with pytest.raises(ModuleChoiceError, match="skills_memory.*static"):
        validate_module_choices(p_bad, [])
    with pytest.raises(ModuleChoiceError, match="skills_memory.*static"):
        resolve_skills_memory_mode(p_bad, plugins=[])

    skills_dir = Path(__file__).resolve().parent.parent / "data" / "skills"
    delegate_path = skills_dir / "delegate" / "SKILL.md"
    skill = load_skill_md(delegate_path)
    assert skill.name == "delegate"
    assert skill.prompt.strip()
    assert skill.requires_owner_confirmation is False

    catalog = load_skill_catalog([skills_dir], ["delegate"])
    assert list(catalog) == ["delegate"]
    assert catalog["delegate"].prompt == skill.prompt

    class _SampleSkillsPlugin:
        def capabilities(self):
            return {
                "name": "sample",
                "version": "0.1",
                "points": {"skills_memory": ["custom"]},
            }

    merged = list_modules([_SampleSkillsPlugin()], tmp_path)
    assert merged["points"]["skills_memory"]["available"] == ["static", "custom"]
    p_custom = _proj(tmp_path, "modules:\n  skills_memory: custom\n")
    assert (
        resolve_skills_memory_mode(p_custom, plugins=[_SampleSkillsPlugin()])
        == "custom"
    )


@verifies("COM-3211")
def test_governance_basic_mode(tmp_path, monkeypatch):
    assert BUILTIN_MODULE_POINTS["governance"] == ["basic"]

    profiles_dir = Path(__file__).resolve().parent.parent / "data" / "profiles"
    assert (profiles_dir / "oss.yaml").is_file()
    assert (profiles_dir / "full.yaml").is_file()

    empty_plugins = tmp_path / "empty_plugins"
    empty_plugins.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(empty_plugins))
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kw: ())
    monkeypatch.setattr("src.hooks._plugins_cache", None)
    monkeypatch.setattr("src.hooks._plugins_cache_key", None)

    for profile in ("oss", "full"):
        monkeypatch.setenv(PROFILE_ENV_VAR, profile)
        loaded_profile = active_profile()
        assert loaded_profile.source == profiles_dir / f"{profile}.yaml"
        assert active_profile().source == profiles_dir / f"{profile}.yaml"

        proj = tmp_path / f"proj_{profile}"
        proj.mkdir()
        (proj / "project.yaml").write_text(
            "key: sample\nname: Sample\n", encoding="utf-8"
        )

        for inv in (list_modules(None, proj), list_modules([], proj)):
            entry = inv["points"]["governance"]
            assert entry["available"] == ["basic"]
            assert entry["active"] == "basic"
            assert entry["providers"]["basic"] == {"plugin": "core", "version": ""}

        assert resolve_module_choice("governance", proj) == "basic"
        assert resolve_governance_mode(proj) == "basic"
        assert resolve_governance_mode(proj, plugins=[]) == "basic"

        sources_dir = proj / "aspects" / "sources"
        sources_dir.mkdir(parents=True)
        (sources_dir / "SRC-1.md").write_text(
            "---\nowner_approved: true\n---\nApproved\n", encoding="utf-8"
        )
        (sources_dir / "SRC-2.md").write_text(
            "---\nowner_approved: false\n---\nPending\n", encoding="utf-8"
        )
        assert source_owner_approved(proj, "Proceed with [SRC-1]") is True
        assert source_owner_approved(proj, "Proceed with [SRC-2]") is False
        assert source_owner_approved(proj, "No source reference") is False

        assert (
            _is_open_approved_non_backlog(
                status="reviewed",
                tags=[],
                owner_approved=True,
                approved_by=None,
                is_source=True,
            )
            is True
        )
        assert (
            _is_open_approved_non_backlog(
                status="reviewed",
                tags=[],
                owner_approved=False,
                approved_by=None,
                is_source=True,
            )
            is False
        )
        assert (
            _is_open_approved_non_backlog(
                status="reviewed",
                tags=[],
                owner_approved=False,
                approved_by=None,
                is_source=False,
            )
            is False
        )
        assert (
            _is_open_approved_non_backlog(
                status="draft",
                tags=[],
                owner_approved=None,
                approved_by=None,
                is_source=True,
            )
            is False
        )

        now_ts = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        writer = JournalWriter(proj)
        writer.append(
            "element/changed",
            {
                "element_id": "SRC-1",
                "action": "created",
                "aspect": "sources",
                "element_type": "source",
                "status": "reviewed",
                "owner_approved": True,
            },
            elements=["SRC-1"],
            ts=now_ts,
        )
        writer.append(
            "element/changed",
            {
                "element_id": "SRC-2",
                "action": "created",
                "aspect": "sources",
                "element_type": "source",
                "status": "reviewed",
                "owner_approved": False,
            },
            elements=["SRC-2"],
            ts=now_ts,
        )
        writer.append(
            "element/changed",
            {
                "element_id": "REQ-1",
                "action": "created",
                "aspect": "requirements",
                "element_type": "requirement",
                "status": "reviewed",
                "owner_approved": True,
            },
            elements=["REQ-1"],
            ts=now_ts,
        )
        writer.append(
            "element/changed",
            {
                "element_id": "REQ-2",
                "action": "created",
                "aspect": "requirements",
                "element_type": "requirement",
                "status": "reviewed",
                "owner_approved": False,
            },
            elements=["REQ-2"],
            ts=now_ts,
        )
        assert compute_convergence_burndown(proj, unit="sources")["open_scope"] == 1
        assert compute_convergence_burndown(proj, unit="elements")["open_scope"] == 2

        p_basic = _proj(proj, "modules:\n  governance: basic\n")
        assert "org_governance" not in yaml.safe_load(
            (p_basic / "local.yaml").read_text(encoding="utf-8")
        )
        validate_module_choices(p_basic, [])
        assert resolve_governance_mode(p_basic, plugins=[]) == "basic"

        p_bad = _proj(proj, "modules:\n  governance: nonexistent\n")
        with pytest.raises(ModuleChoiceError, match=r"modules\.governance.*basic"):
            validate_module_choices(p_bad, [])
        with pytest.raises(ModuleChoiceError, match=r"modules\.governance.*basic"):
            resolve_governance_mode(p_bad, plugins=[])

    class _SampleGovernancePlugin:
        def capabilities(self):
            return {
                "name": "sample",
                "version": "0.1",
                "points": {"governance": ["custom"]},
            }

    merged = list_modules([_SampleGovernancePlugin()], tmp_path)
    assert merged["points"]["governance"]["available"] == ["basic", "custom"]
    p_custom = _proj(tmp_path, "modules:\n  governance: custom\n")
    assert (
        resolve_governance_mode(p_custom, plugins=[_SampleGovernancePlugin()])
        == "custom"
    )


@verifies("COM-3213")
def test_placement_local_only_mode(tmp_path, monkeypatch):
    assert BUILTIN_MODULE_POINTS["placement"] == ["local_only"]

    profiles_dir = Path(__file__).resolve().parent.parent / "data" / "profiles"
    assert (profiles_dir / "oss.yaml").is_file()
    assert (profiles_dir / "full.yaml").is_file()

    empty_plugins = tmp_path / "empty_plugins"
    empty_plugins.mkdir()
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(empty_plugins))
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kw: ())
    monkeypatch.setattr("src.hooks._plugins_cache", None)
    monkeypatch.setattr("src.hooks._plugins_cache_key", None)
    monkeypatch.delenv("SPEC_EDITOR_HOST", raising=False)
    monkeypatch.delenv("CI", raising=False)

    for profile in ("oss", "full"):
        monkeypatch.setenv(PROFILE_ENV_VAR, profile)
        loaded_profile = active_profile()
        assert loaded_profile.source == profiles_dir / f"{profile}.yaml"
        assert active_profile().source == profiles_dir / f"{profile}.yaml"

        proj = tmp_path / f"proj_{profile}"
        proj.mkdir()
        (proj / "project.yaml").write_text(
            "key: sample\nname: Sample\n", encoding="utf-8"
        )

        for inv in (list_modules(None, proj), list_modules([], proj)):
            entry = inv["points"]["placement"]
            assert entry["available"] == ["local_only"]
            assert entry["active"] == "local_only"
            assert entry["providers"]["local_only"] == {"plugin": "core", "version": ""}

        assert resolve_module_choice("placement", proj) == "local_only"
        assert resolve_placement_mode(proj) == "local_only"
        assert resolve_placement_mode(proj, plugins=[]) == "local_only"

        impl_dir = proj / "aspects" / "implementation"
        impl_dir.mkdir(parents=True)
        (impl_dir / "HOST-local.md").write_text(
            "---\n"
            "id: HOST-local\n"
            "aspect: implementation\n"
            "element_type: host\n"
            "title: Local workstation stand\n"
            "status: draft\n"
            "kind: test\n"
            "shared_tree: true\n"
            "---\n",
            encoding="utf-8",
        )
        (impl_dir / "HOST-ci-1.md").write_text(
            "---\n"
            "id: HOST-ci-1\n"
            "aspect: implementation\n"
            "element_type: host\n"
            "title: Single CI runner\n"
            "status: draft\n"
            "kind: test\n"
            "---\n",
            encoding="utf-8",
        )
        (impl_dir / "HOST-remote-1.md").write_text(
            "---\n"
            "id: HOST-remote-1\n"
            "aspect: implementation\n"
            "element_type: host\n"
            "title: Remote SSH host\n"
            "status: draft\n"
            "kind: test\n"
            "address: runner@node1.example.net\n"
            "transport: ssh\n"
            "---\n",
            encoding="utf-8",
        )
        (impl_dir / "HOST-remote-2.md").write_text(
            "---\n"
            "id: HOST-remote-2\n"
            "aspect: implementation\n"
            "element_type: host\n"
            "title: Remote CI pool host\n"
            "status: draft\n"
            "kind: test\n"
            "transport: github-actions\n"
            "repository: org/repo\n"
            "---\n",
            encoding="utf-8",
        )

        assert shared_tree_host_id(proj) == "HOST-local"
        ws_target = resolve_local_placement_target(proj, plugins=[], ci=False)
        assert ws_target["mode"] == "local_only"
        assert ws_target["target"] == "workstation"
        assert ws_target["host"] == "HOST-local"
        assert ws_target["max_hosts"] == 1
        assert ws_target["remote_offload"] is False
        assert set(ws_target["excluded_remote_hosts"]) == {
            "HOST-remote-1",
            "HOST-remote-2",
        }

        ci_target = resolve_local_placement_target(
            proj, plugins=[], ci=True, runner_host="HOST-ci-1"
        )
        assert ci_target["mode"] == "local_only"
        assert ci_target["target"] == "single_ci_runner"
        assert ci_target["host"] == "HOST-ci-1"
        assert ci_target["max_hosts"] == 1
        assert ci_target["remote_offload"] is False
        assert set(ci_target["excluded_remote_hosts"]) == {
            "HOST-remote-1",
            "HOST-remote-2",
        }

        for remote_host in ("HOST-remote-1", "HOST-remote-2"):
            with pytest.raises(
                ModuleChoiceError,
                match=rf"modules\.placement.*local_only.*{remote_host}",
            ):
                resolve_local_placement_target(
                    proj, plugins=[], runner_host=remote_host
                )

        p_local = _proj(proj, "modules:\n  placement: local_only\n")
        validate_module_choices(p_local, [])
        assert resolve_placement_mode(p_local, plugins=[]) == "local_only"

        p_bad = _proj(proj, "modules:\n  placement: nonexistent\n")
        with pytest.raises(ModuleChoiceError, match=r"modules\.placement.*local_only"):
            validate_module_choices(p_bad, [])
        with pytest.raises(ModuleChoiceError, match=r"modules\.placement.*local_only"):
            resolve_placement_mode(p_bad, plugins=[])
        with pytest.raises(ModuleChoiceError, match=r"modules\.placement.*local_only"):
            resolve_local_placement_target(p_bad, plugins=[])

    class _SamplePlacementPlugin:
        def capabilities(self):
            return {
                "name": "sample",
                "version": "0.1",
                "points": {"placement": ["custom"]},
            }

    merged = list_modules([_SamplePlacementPlugin()], tmp_path)
    assert merged["points"]["placement"]["available"] == ["local_only", "custom"]
    p_custom = _proj(tmp_path, "modules:\n  placement: custom\n")
    assert (
        resolve_placement_mode(p_custom, plugins=[_SamplePlacementPlugin()]) == "custom"
    )


@verifies("COM-3221")
def test_execution_solo_oss_mode(tmp_path, monkeypatch):
    assert BUILTIN_MODULE_POINTS["execution"] == ["solo"]

    empty_plugins = tmp_path / "empty_plugins"
    empty_plugins.mkdir()
    monkeypatch.setenv(PROFILE_ENV_VAR, "oss")
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(empty_plugins))
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kw: ())
    monkeypatch.setattr("src.hooks._plugins_cache", None)
    monkeypatch.setattr("src.hooks._plugins_cache_key", None)

    profiles_dir = Path(__file__).resolve().parent.parent / "data" / "profiles"
    assert active_profile().source == profiles_dir / "oss.yaml"

    proj = tmp_path / "proj_oss_exec"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: sample\nname: Sample\n", encoding="utf-8")

    for inv in (list_modules(None, proj), list_modules([], proj)):
        entry = inv["points"]["execution"]
        assert entry["available"] == ["solo"]
        assert entry["active"] == "solo"
        assert entry["providers"]["solo"] == {"plugin": "core", "version": ""}

    assert resolve_module_choice("execution", proj) == "solo"
    assert resolve_execution_mode(proj) == "solo"
    assert resolve_execution_mode(proj, plugins=[]) == "solo"

    p_solo = _proj(proj, "modules:\n  execution: solo\n")
    validate_module_choices(p_solo, [])
    assert resolve_execution_mode(p_solo, plugins=[]) == "solo"

    p_bad = _proj(proj, "modules:\n  execution: nonexistent\n")
    with pytest.raises(ModuleChoiceError, match=r"modules\.execution.*solo"):
        validate_module_choices(p_bad, [])
    with pytest.raises(ModuleChoiceError, match=r"modules\.execution.*solo"):
        resolve_execution_mode(p_bad, plugins=[])

    dry = run_solo_fix(proj, source_id="SRC-1", dry_run=True)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["mode"] == "solo"
    assert dry["queue_backend"] == FileTaskQueue.backend
    assert dry["redis_used"] is False
    assert dry["daemons_started"] == 0
    assert FileTaskQueue.uses_redis is False
    assert FileTaskQueue.uses_daemons is False

    class _SampleExecutionPlugin:
        def capabilities(self):
            return {
                "name": "sample",
                "version": "0.1",
                "points": {"execution": ["custom"]},
            }

    merged = list_modules([_SampleExecutionPlugin()], tmp_path)
    assert merged["points"]["execution"]["available"] == ["solo", "custom"]
    p_custom = _proj(tmp_path, "modules:\n  execution: custom\n")
    assert (
        resolve_execution_mode(p_custom, plugins=[_SampleExecutionPlugin()]) == "custom"
    )


@verifies("COM-3223")
def test_widget_bridge_local_oss_mode(tmp_path, monkeypatch):
    from types import SimpleNamespace

    assert BUILTIN_MODULE_POINTS["widget_bridge"] == ["local"]

    empty_plugins = tmp_path / "empty_plugins"
    empty_plugins.mkdir()
    monkeypatch.setenv(PROFILE_ENV_VAR, "oss")
    monkeypatch.setenv("SPEC_EDITOR_PLUGINS_PATH", str(empty_plugins))
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **kw: ())
    monkeypatch.setattr("src.hooks._plugins_cache", None)
    monkeypatch.setattr("src.hooks._plugins_cache_key", None)

    profiles_dir = Path(__file__).resolve().parent.parent / "data" / "profiles"
    assert active_profile().source == profiles_dir / "oss.yaml"

    proj = tmp_path / "proj_oss_widget"
    proj.mkdir()
    (proj / "project.yaml").write_text("key: sample\nname: Sample\n", encoding="utf-8")

    for inv in (list_modules(None, proj), list_modules([], proj)):
        entry = inv["points"]["widget_bridge"]
        assert entry["available"] == ["local"]
        assert entry["active"] == "local"
        assert entry["providers"]["local"] == {"plugin": "core", "version": ""}

    assert resolve_module_choice("widget_bridge", proj) == "local"
    assert resolve_widget_bridge_mode(proj) == "local"
    assert resolve_widget_bridge_mode(proj, plugins=[]) == "local"

    p_local = _proj(proj, "modules:\n  widget_bridge: local\n")
    validate_module_choices(p_local, [])
    assert resolve_widget_bridge_mode(p_local, plugins=[]) == "local"

    widget_path = ingest_local_widget_capture(
        p_local,
        {
            "id": "cap-101",
            "title": "Submit button misaligned",
            "text": "The submit button overflows on narrow viewports.",
            "url": "http://localhost:3000/checkout",
            "component": "CheckoutSubmit",
            "timestamp": "2026-12-22T00:00:00Z",
        },
        plugins=[],
    )
    assert widget_path.parent == p_local / "sources_raw"
    assert widget_path.is_file()
    widget_text = widget_path.read_text(encoding="utf-8")
    assert "**mode:** local" in widget_text
    assert "**endpoint:** http://127.0.0.1:8765" in widget_text
    assert "overflows on narrow viewports" in widget_text

    p_bad = _proj(proj, "modules:\n  widget_bridge: nonexistent\n")
    with pytest.raises(ModuleChoiceError, match=r"modules\.widget_bridge.*local"):
        validate_module_choices(p_bad, [])
    with pytest.raises(ModuleChoiceError, match=r"modules\.widget_bridge.*local"):
        resolve_widget_bridge_mode(p_bad, plugins=[])

    mirror_tracker_item_to_sources_raw(
        p_local,
        "gh-issues",
        SimpleNamespace(
            id="42",
            title="Issue card",
            status="open",
            description="Mirrored issue body",
        ),
    )
    mirror_chat_item_to_sources_raw(
        p_local,
        "webhook-chat",
        SimpleNamespace(
            sender="alice",
            chat_id="c1",
            message_id="m1",
            timestamp="2026-12-22T00:00:00Z",
            text="Mirrored chat body",
        ),
    )
    raw_files = sorted(p.name for p in (p_local / "sources_raw").iterdir())
    assert any(
        name.startswith("card_") and name.endswith("_42.md") for name in raw_files
    )
    assert any(
        name.startswith("msg_") and name.endswith("_m1.md") for name in raw_files
    )

    class _SampleWidgetPlugin:
        def capabilities(self):
            return {
                "name": "sample",
                "version": "0.1",
                "points": {"widget_bridge": ["custom"]},
            }

    merged = list_modules([_SampleWidgetPlugin()], tmp_path)
    assert merged["points"]["widget_bridge"]["available"] == ["local", "custom"]
    p_custom = _proj(tmp_path, "modules:\n  widget_bridge: custom\n")
    assert (
        resolve_widget_bridge_mode(p_custom, plugins=[_SampleWidgetPlugin()])
        == "custom"
    )
    with pytest.raises(
        ModuleChoiceError, match=r"modules\.widget_bridge.*local.*custom"
    ):
        ingest_local_widget_capture(
            p_custom,
            {"id": "cap-102", "text": "Should fail in non-local mode"},
            plugins=[_SampleWidgetPlugin()],
        )
