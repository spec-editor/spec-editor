"""Deterministic CLI tests for the product feedback widget switch and status."""

from __future__ import annotations

import json
from pathlib import Path

from click.testing import CliRunner

from scripts.check_public_tree import ROOT as REPO_ROOT
from scripts.check_public_tree import (
    public_tree_files,
    publish_open_sdk_web,
)
from src.cli.commands import cli
from src.cli.commands_agents import commercial_plugin_present
from src.cli.commands_core import (
    show_feedback_widget_status,
    toggle_product_feedback_widget,
)
from src.config.layered_settings import (
    DEFAULTS,
    PROJECT_KEYS,
    read_project_settings,
    write_project_settings,
)
from src.tracing import verifies


def _init_project(runner: CliRunner, tmp_path: Path) -> Path:
    proj = tmp_path / "sample-project"
    init = runner.invoke(cli, ["init", "-p", str(proj), "--non-interactive"])
    assert init.exit_code == 0, init.output
    return proj


def _invoke_status(runner: CliRunner, proj: Path, *extra: str) -> str:
    env = {"SPEC_EDITOR_QUIET": "1"} if "--json" in extra else {}
    res = runner.invoke(cli, ["status", "-p", str(proj), *extra], env=env)
    assert res.exit_code == 0, res.output
    return res.stdout


@verifies(
    "COM-2996",
    "COM-2996.toggle_product_feedback_widget",
    "COM-2996.show_feedback_widget_status",
)
def test_widget_cli_short_form_and_status(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    proj = _init_project(runner, tmp_path)

    # Project setting is registered in PROJECT_KEYS and off by default.
    assert "feedback_widget" in PROJECT_KEYS
    assert DEFAULTS["feedback_widget"]["enabled"] is False
    assert show_feedback_widget_status(proj) == {
        "enabled": False,
        "state": "off",
        "location": "footer",
        "public_endpoint": "",
    }

    sync_calls: list[dict] = []
    monkeypatch.setattr(
        "src.cli.commands_agents.commercial_plugin_present", lambda: True
    )
    monkeypatch.setattr(
        "src.mcp.system_tools._get_plugin_system_commands",
        lambda: {
            "sync_product_feedback_widget": lambda args: (
                sync_calls.append(args) or {"ok": True}
            )
        },
    )
    monkeypatch.setattr(
        "src.cli.commands_core.check_environment", lambda *a, **kw: True
    )
    monkeypatch.setattr("src.cli.commands_core.print_ui_link", lambda *a, **kw: None)
    monkeypatch.delenv("SPEC_EDITOR_PROJECT", raising=False)
    monkeypatch.chdir(proj)

    # Short CLI form without options prints current state and the two commands that change it.
    short_res = runner.invoke(cli, ["widget"])
    assert short_res.exit_code == 0, short_res.output
    assert "Product feedback widget: off" in short_res.output
    assert "spec-editor widget on" in short_res.output
    assert "spec-editor widget off" in short_res.output

    # Status reports default off state in both text and JSON.
    status_text_off = _invoke_status(runner, proj)
    assert "Product feedback widget: off" in status_text_off
    status_json_off = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_off["feedback_widget"] == {
        "enabled": False,
        "state": "off",
        "location": "footer",
        "public_endpoint": "",
    }

    # Turning it on without options updates local.yaml and triggers plugin sync.
    on_res = runner.invoke(cli, ["widget", "on"])
    assert on_res.exit_code == 0, on_res.output
    assert "Product feedback widget: on" in on_res.output
    assert read_project_settings(proj)["feedback_widget"] == {
        "enabled": True,
        "location": "footer",
    }
    assert sync_calls == [{"project_path": str(proj.resolve())}]

    status_text_on = _invoke_status(runner, proj)
    assert "Product feedback widget: on (location: footer)" in status_text_on
    status_json_on = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_on["feedback_widget"] == {
        "enabled": True,
        "state": "on",
        "location": "footer",
        "public_endpoint": "",
    }

    # --dry-run previews without modifying local.yaml or triggering sync.
    dry_res = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "--location",
            "header",
            "--endpoint",
            "https://feedback.example.com",
            "--dry-run",
        ],
    )
    assert dry_res.exit_code == 0, dry_res.output
    assert "dry-run" in dry_res.output.lower()
    assert read_project_settings(proj)["feedback_widget"] == {
        "enabled": True,
        "location": "footer",
    }
    assert len(sync_calls) == 1

    # Setting a custom location and public endpoint persists and appears in status.
    custom_res = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "--location",
            "header",
            "--endpoint",
            "https://feedback.example.com",
            "--json",
        ],
    )
    assert custom_res.exit_code == 0, custom_res.output
    custom_payload = json.loads(custom_res.stdout)
    assert custom_payload["ok"] is True
    assert custom_payload["enabled"] is True
    assert custom_payload["location"] == "header"
    assert custom_payload["public_endpoint"] == "https://feedback.example.com"
    assert custom_payload["synced"] is True

    status_text_custom = _invoke_status(runner, proj)
    assert (
        "Product feedback widget: on (location: header, endpoint: https://feedback.example.com)"
        in status_text_custom
    )
    status_json_custom = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_custom["feedback_widget"] == {
        "enabled": True,
        "state": "on",
        "location": "header",
        "public_endpoint": "https://feedback.example.com",
    }

    # Turning it off updates local.yaml, triggers plugin sync, and status reports off.
    off_res = runner.invoke(cli, ["widget", "off"])
    assert off_res.exit_code == 0, off_res.output
    assert "Product feedback widget: off" in off_res.output
    assert read_project_settings(proj)["feedback_widget"]["enabled"] is False
    assert len(sync_calls) == 3

    status_json_after_off = json.loads(_invoke_status(runner, proj, "--json"))
    assert status_json_after_off["feedback_widget"]["enabled"] is False
    assert status_json_after_off["feedback_widget"]["state"] == "off"


@verifies(
    "COM-2996",
    "COM-2996.toggle_product_feedback_widget",
    "COM-2996.show_feedback_widget_status",
)
def test_widget_cli_oss_local_mode_ungated(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    assert commercial_plugin_present() is False

    proj = tmp_path / "oss-project"
    proj.mkdir()
    write_project_settings(proj, {"project_slug": "sample-oss"})

    runner = CliRunner()

    # Short status form works in OSS profile without commercial plugin refusal.
    status_res = runner.invoke(toggle_product_feedback_widget, ["-p", str(proj)])
    assert status_res.exit_code == 0, status_res.output
    assert "Product feedback widget: off" in status_res.output
    assert "spec-editor widget on" in status_res.output

    # Turning widget on in local capture mode succeeds and writes local.yaml.
    local_on = runner.invoke(
        cli,
        ["widget", "on", "-p", str(proj), "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert local_on.exit_code == 0, local_on.output
    local_payload = json.loads(local_on.stdout)
    assert local_payload["ok"] is True
    assert local_payload["enabled"] is True
    assert local_payload["state"] == "on"
    assert local_payload["location"] == "footer"
    assert local_payload["public_endpoint"] == ""
    assert local_payload["synced"] is False
    assert read_project_settings(proj)["feedback_widget"] == {
        "enabled": True,
        "location": "footer",
    }

    # Turning widget on with a webhook endpoint succeeds in OSS mode.
    webhook_on = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "-p",
            str(proj),
            "--endpoint",
            "https://webhook.example.com",
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert webhook_on.exit_code == 0, webhook_on.output
    webhook_payload = json.loads(webhook_on.stdout)
    assert webhook_payload["ok"] is True
    assert webhook_payload["enabled"] is True
    assert webhook_payload["public_endpoint"] == "https://webhook.example.com"
    assert show_feedback_widget_status(proj) == {
        "enabled": True,
        "state": "on",
        "location": "footer",
        "public_endpoint": "https://webhook.example.com",
    }

    # Turning widget off also succeeds in OSS mode.
    off_res = runner.invoke(toggle_product_feedback_widget, ["off", "-p", str(proj)])
    assert off_res.exit_code == 0, off_res.output
    assert show_feedback_widget_status(proj)["enabled"] is False


@verifies("COM-3201", "COM-3201.publish_open_sdk_web")
def test_open_sdk_web_public_package_mit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    assert commercial_plugin_present() is False

    oss_profile = (REPO_ROOT / "data" / "profiles" / "oss.yaml").read_text(
        encoding="utf-8"
    )
    assert "name: oss" in oss_profile

    pkg_dir = REPO_ROOT / "packages" / "sdk-web"
    pkg_json = pkg_dir / "package.json"
    license_file = pkg_dir / "LICENSE"
    sdk_src = pkg_dir / "src" / "sdk.ts"
    types_src = pkg_dir / "src" / "types.ts"

    assert pkg_json.is_file()
    assert license_file.is_file()
    assert "MIT License" in license_file.read_text(encoding="utf-8")

    manifest = publish_open_sdk_web(REPO_ROOT)
    assert manifest["name"] == "@spec-editor/sdk-web"
    assert manifest["private"] is False
    assert manifest["license"] == "MIT"

    public_files = set(public_tree_files())
    assert "packages/sdk-web/package.json" in public_files
    assert "packages/sdk-web/LICENSE" in public_files
    assert "packages/sdk-web/src/sdk.ts" in public_files

    types_text = types_src.read_text(encoding="utf-8")
    sdk_text = sdk_src.read_text(encoding="utf-8")
    assert 'export type CaptureMode = "webhook" | "local"' in types_text
    assert "onLocalCapture" in types_text
    assert 'captureMode === "local"' in sdk_text

    # OSS widget toggle supports local and webhook capture without commercial plugin.
    proj = tmp_path / "oss-sdk-project"
    proj.mkdir()
    write_project_settings(proj, {"project_slug": "sample-open-sdk"})
    runner = CliRunner()
    res = runner.invoke(
        cli,
        [
            "widget",
            "on",
            "-p",
            str(proj),
            "--endpoint",
            "https://hooks.example.com",
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["enabled"] is True
    assert payload["public_endpoint"] == "https://hooks.example.com"


@verifies("COM-3204", "COM-3204.run_solo_fix")
def test_solo_fix_one_shot_no_redis_no_daemons(tmp_path: Path, monkeypatch) -> None:
    import sys
    import threading
    from types import SimpleNamespace

    import yaml

    from src.agents.file_task_queue import FileTaskQueue
    from src.agents.open_core_analysis import provider_analyst
    from src.agents.org_governance_dsl import (
        DEFAULT_SOLO_PRESET_PATH,
        load_org_governance,
        load_solo_preset,
        verify_guardrail_precedence,
    )
    from src.cli.commands_fix import run_solo_fix
    from src.config.layered_settings import load_settings
    from src.storage.filesystem import FilesystemStorage

    monkeypatch.setenv("SPEC_EDITOR_PROFILE", "oss")
    # Block any redis import so the solo flow is guaranteed zero-Redis.
    monkeypatch.setitem(sys.modules, "redis", None)
    assert commercial_plugin_present() is False
    assert "fix" in cli.commands

    # 1. Declarative presets/solo.yaml loads and validates via load_org_governance.
    assert DEFAULT_SOLO_PRESET_PATH.is_file()
    raw_solo = yaml.safe_load(DEFAULT_SOLO_PRESET_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw_solo, dict)
    solo_cfg = load_solo_preset()
    assert load_org_governance(raw_solo["org_governance"]) == solo_cfg
    verify_guardrail_precedence(solo_cfg)
    assert [c.id for c in solo_cfg.org.circles] == ["solo-circle"]
    assert {p.post_kind for p in solo_cfg.org.posts} == {"human_owner", "ai_worker"}
    assert raw_solo["delivery"] == {
        "mode": "solo_one_shot",
        "queue_backend": "file",
        "redis": False,
        "daemons": False,
        "max_coder_passes": 1,
        "zero_inference_cogs": True,
        "edit_mode": "in_tree",
        "manual_confirm": True,
    }

    settings_dir = tmp_path / "solo-settings"
    settings_dir.mkdir()
    (settings_dir / "local.yaml").write_text(
        DEFAULT_SOLO_PRESET_PATH.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    layered = load_settings(
        settings_dir, home_project=settings_dir, user_home=settings_dir
    )
    assert layered.get("org_governance") == solo_cfg
    assert layered.get("delivery")["queue_backend"] == "file"

    # 2. Decoupled in-core FileTaskQueue operates locally on JSON files without Redis/daemons.
    standalone_q_dir = tmp_path / "standalone-queue"
    standalone_q = FileTaskQueue(standalone_q_dir)
    assert standalone_q.backend == "file"
    assert standalone_q.uses_redis is False
    assert standalone_q.uses_daemons is False
    queued = standalone_q.push("task-1", role="coding", payload={"step": 1})
    assert queued["status"] == "queued"
    assert standalone_q.pending_count() == 1
    claimed = standalone_q.pop(role="coding")
    assert claimed is not None and claimed["status"] == "in_progress"
    assert standalone_q.pending_count() == 0
    done = standalone_q.complete("task-1", result={"ok": True})
    assert done["status"] == "completed"
    standalone_q.push("task-2", role="verifier")
    standalone_q.pop(role="verifier")
    failed = standalone_q.fail("task-2", "assertion mismatch")
    assert failed["status"] == "failed" and failed["error"] == "assertion mismatch"

    # 3. Initialise OSS project and verify --dry-run creates no queue or model writes.
    runner = CliRunner()
    proj = _init_project(runner, tmp_path)

    dry_res = runner.invoke(
        cli,
        ["fix", "-p", str(proj), "--source", "SOU-001", "--dry-run", "--json"],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert dry_res.exit_code == 0, dry_res.output
    dry_payload = json.loads(dry_res.stdout)
    assert dry_payload["ok"] is True
    assert dry_payload["dry_run"] is True
    assert dry_payload["queue_backend"] == "file"
    assert dry_payload["redis_used"] is False
    assert dry_payload["daemons_started"] == 0
    assert not (proj / ".spec-editor" / "solo-queue").exists()

    # 4. In-process single-shot loop: source -> spec delta -> 1 coder pass -> deterministic AC check.
    ac_python_cmd = (
        f'"{sys.executable}" -c '
        "\"from pathlib import Path; assert Path('solo_status.txt').read_text(encoding='utf-8').strip() == 'ready'\""
    )

    class _StubAnalystProvider:
        def __init__(self, title: str, check_cmd: str) -> None:
            self.calls = 0
            self._title = title
            self._check_cmd = check_cmd

        def supports_tools(self) -> bool:
            return False

        async def complete(self, messages, **kwargs):
            self.calls += 1
            doc = {
                "elements": [
                    {
                        "aspect": "modules",
                        "element_type": "module",
                        "title": self._title,
                        "content": "Solo single-shot health marker module.",
                        "acceptance": [
                            {
                                "id": "AC-1",
                                "kind": "deterministic",
                                "command": self._check_cmd,
                            }
                        ],
                    }
                ],
                "links": [],
                "questions": [],
            }
            return SimpleNamespace(
                content=json.dumps(doc),
                tool_calls=None,
                response_items=None,
                reasoning_content=None,
            )

    stub_provider = _StubAnalystProvider("Solo Health Marker Module", ac_python_cmd)
    coder_invocations: list[dict] = []

    def _single_shot_coder(ctx: dict) -> dict:
        coder_invocations.append(ctx)
        (proj / "solo_status.txt").write_text("ready\n", encoding="utf-8")
        return {"ok": True, "changed_files": ["solo_status.txt"], "passes": 1}

    threads_before = {
        t.name
        for t in threading.enumerate()
        if t.name.startswith("open-core-analysis-")
    }
    solo_res = run_solo_fix(
        proj,
        source_text="Widget report: write solo_status.txt with ready marker",
        analyst_runner=provider_analyst(stub_provider),
        coder_runner=_single_shot_coder,
    )
    threads_after = {
        t.name
        for t in threading.enumerate()
        if t.name.startswith("open-core-analysis-")
    }
    assert threads_after == threads_before

    assert solo_res["ok"] is True
    assert solo_res["mode"] == "solo"
    assert solo_res["queue_backend"] == "file"
    assert solo_res["redis_used"] is False
    assert solo_res["daemons_started"] == 0
    assert stub_provider.calls == 1
    assert len(coder_invocations) == 1
    assert solo_res["coder_passes"] == 1
    assert solo_res["spec_delta"]["status"] == "ok"
    assert len(solo_res["spec_delta"]["written"]) == 1
    assert solo_res["ac_check"]["ok"] is True
    assert solo_res["ac_check"]["checked"] == 1

    written_mod_id = solo_res["spec_delta"]["written"][0]
    storage = FilesystemStorage(proj)
    written_elem = storage.read_element(written_mod_id)
    assert written_elem.title == "Solo Health Marker Module"
    assert written_elem.attributes["acceptance"][0]["command"] == ac_python_cmd

    solo_queue = FileTaskQueue(proj / ".spec-editor" / "solo-queue")
    assert solo_queue.pending_count() == 0
    assert [(t["role"], t["status"]) for t in solo_queue.list_tasks()] == [
        ("analyst", "completed"),
        ("coding", "completed"),
        ("verifier", "completed"),
    ]

    # 5. End-to-end CLI invocation: `spec-editor fix` runs 1 CLI coder command and AC check.
    cli_check_cmd = (
        f'"{sys.executable}" -c '
        "\"from pathlib import Path; assert Path('cli_fix_marker.txt').read_text(encoding='utf-8').strip() == 'fixed-via-cli'\""
    )
    cli_coder_cmd = (
        f'"{sys.executable}" -c '
        "\"from pathlib import Path; Path('cli_fix_marker.txt').write_text('fixed-via-cli\\n', encoding='utf-8')\""
    )
    cli_provider = _StubAnalystProvider("CLI Solo Marker Module", cli_check_cmd)
    monkeypatch.setattr(
        "src.providers.factory.build_provider_for_role",
        lambda *a, **kw: cli_provider,
    )

    cli_res = runner.invoke(
        cli,
        [
            "fix",
            "-p",
            str(proj),
            "--input",
            "Widget report: create cli_fix_marker.txt",
            "--coder-cmd",
            cli_coder_cmd,
            "--check-cmd",
            cli_check_cmd,
            "--json",
        ],
        env={"SPEC_EDITOR_QUIET": "1"},
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_payload = json.loads(cli_res.stdout)
    assert cli_payload["ok"] is True
    assert cli_payload["queue_backend"] == "file"
    assert cli_payload["redis_used"] is False
    assert cli_payload["daemons_started"] == 0
    assert cli_payload["coder_passes"] == 1
    assert cli_payload["ac_check"]["ok"] is True
    assert cli_payload["ac_check"]["checked"] == 1
    assert (proj / "cli_fix_marker.txt").read_text(encoding="utf-8").strip() == (
        "fixed-via-cli"
    )
