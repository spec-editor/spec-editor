import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import click
import pytest
from click.testing import CliRunner

from src.agents import open_core_analysis as oca
from src.agents.constants import ANALYST_MANAGER
from src.cli import commands_agents, commands_ingest, update_notice
from src.cli.commands import _PluginCommandsGroup, cli
from src.extensions import registry
from src.llm import gateway
from src.llm.gateway import role_provider as routed_role_provider
from src.providers.account import AccountIsolation
from src.providers.factory import NoPoolAccountError, ProviderDecision
from src.providers.model_registry import REGISTRY_FILE
from src.storage.filesystem import FilesystemStorage
from src.storage.models import ElementStatus
from src.tracing import verifies
from src.utils import placeholders
from tests.needs_plugin import plugin_or_skip


@verifies("COM-2875")
@pytest.mark.parametrize(
    "failure",
    [
        "session_limit",
        "weekly_limit",
        "rate_limit",
        "pool",
        "empty_pool",
        "rejected_pool",
    ],
)
def test_provider_unavailable_one_line(failure, monkeypatch, tmp_path):
    # Run the actual source command without plugin discovery or startup output.
    monkeypatch.setattr(cli, "_plugins_registered", True)

    def startup(no_menu=False):
        cli._ran_in = (tmp_path,)

    monkeypatch.setattr(cli, "callback", startup)
    notice = Mock()
    monkeypatch.setattr(update_notice, "print_update_notice", notice)
    monkeypatch.setattr(commands_ingest, "shared_storage", lambda path: object())
    monkeypatch.setattr(commands_agents, "check_model_pool", lambda path: None)
    if failure in {"empty_pool", "rejected_pool"}:
        # What the pool answers for a rejected record: its reason and repair.
        rejection = SimpleNamespace(message=lambda: "x: login_undeclared\n(add login)")
        state = ([], []) if failure == "empty_pool" else ([object()], [rejection])
        monkeypatch.setattr(commands_agents, "check_model_pool", lambda path: state)
        provider = Mock(side_effect=AssertionError("Pool must stop before a model"))
    elif failure == "pool":
        provider = Mock(side_effect=NoPoolAccountError("unusable\npool"))
    else:
        error = RuntimeError("provider detail\nthat must not be printed")
        error.limited = SimpleNamespace(
            account_id="primary",
            reason=failure,
            reset_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
        )
        provider = Mock(side_effect=error)
    monkeypatch.setattr(gateway, "agent_provider", provider)
    monkeypatch.setattr(
        "src.agents.open_core_analysis.oss_without_plugin", lambda: False
    )

    result = CliRunner().invoke(cli, ["source", "add", "--channel", "jira:SPEC"])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert len(result.output.splitlines()) == 1, result.output
    assert "Traceback" not in result.output
    assert "provider detail" not in result.output
    if "pool" in failure:
        assert "No account is usable" in result.output
        assert "spec-editor account setup" in result.output
    else:
        assert "primary" in result.output
        assert failure in result.output
        assert "2026-12-01T12:00:00+00:00" in result.output
    if failure in {"empty_pool", "rejected_pool"}:
        assert "No model account is set up" in result.output
        assert ("login_undeclared" in result.output) is (failure == "rejected_pool")
        provider.assert_not_called()
    notice.assert_not_called()


@verifies("COM-2875")
def test_unrelated_error_is_not_reported_as_provider_unavailable(monkeypatch):
    from src.cli.registry import COMMANDS

    monkeypatch.setattr("src.cli.registry.COMMANDS", dict(COMMANDS))
    root = _PluginCommandsGroup("test")

    @root.command()
    def fail():
        raise ValueError("unrelated failure")

    monkeypatch.setattr(root, "_plugins_registered", True)
    result = CliRunner().invoke(root, ["fail"])
    assert isinstance(result.exception, ValueError)
    assert result.output == ""


@verifies("COM-2875")
def test_json_option_formats_provider_unavailable_without_traceback():
    import json

    from src.cli.options import json_output_option

    @click.command()
    @json_output_option
    def cmd(kind: str) -> None:
        if kind == "pool":
            raise NoPoolAccountError("pool empty")
        raise ValueError("boom")

    cmd = click.option("--kind", default="pool")(cmd)

    pool_res = CliRunner().invoke(cmd, ["--kind", "pool", "--json"])
    assert pool_res.exit_code == 1
    payload = json.loads(pool_res.output)
    assert payload["ok"] is False
    assert "No account is usable" in payload["output"]
    assert "Traceback" not in payload["output"]

    err_res = CliRunner().invoke(cmd, ["--kind", "boom", "--json"])
    assert err_res.exit_code == 1
    err_payload = json.loads(err_res.output)
    assert err_payload["ok"] is False
    assert "ValueError: boom" in err_payload["output"]
    assert "Traceback" in err_payload["output"]


@pytest.fixture
def source_add_environment(monkeypatch):
    monkeypatch.setattr(cli, "_plugins_registered", True)
    monkeypatch.setattr(cli, "callback", lambda no_menu=False: None)
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: True)
    monkeypatch.setattr(oca, "provider_configured", lambda path: True)
    error = RuntimeError("The account is limited")
    error.limited = SimpleNamespace(
        account_id="primary",
        reason="weekly_limit",
        reset_at=datetime(2026, 12, 1, 12, tzinfo=UTC),
    )
    provider = Mock(side_effect=error)
    analysis = AsyncMock(side_effect=AssertionError("Analysis must be deferred"))
    monkeypatch.setattr(gateway, "agent_provider", provider)
    monkeypatch.setattr(gateway, "role_provider", provider)
    monkeypatch.setattr(oca, "start_open_core_analysis", analysis)
    return provider, analysis


def _input_args(input_kind, body, tmp_path):
    if input_kind == "text":
        return ["-t", body], "inline"
    source_file = tmp_path / "requirements.txt"
    source_file.write_text(body, encoding="utf-8")
    return ["-f", str(source_file)], source_file.name


@verifies("DSC-010", "COM-2873")
@pytest.mark.parametrize("input_kind", ["text", "file"])
@pytest.mark.parametrize("pool_state", ["empty", "limited"])
@pytest.mark.parametrize("plugin", [False, True], ids=["core_only", "with_plugin"])
def test_source_add_limited_pool(
    input_kind, pool_state, plugin, source_add_environment, monkeypatch, tmp_path
):
    """Adding asks no pool and no model, whoever analyses the source later."""
    # A limit does not reject a record: the pool still lists the account.
    pool = Mock(return_value=([], []) if pool_state == "empty" else ([object()], []))
    monkeypatch.setattr(commands_agents, "check_model_pool", pool)
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: not plugin)
    now = datetime(2026, 11, 30, 9, 30, tzinfo=UTC)
    monkeypatch.setattr(placeholders, "datetime", SimpleNamespace(now=lambda tz: now))
    body = "Users must log in via SSO by {{today}}\n\nAsked at {{now}}, {{other}}."
    args, source_name = _input_args(input_kind, body, tmp_path)

    result = CliRunner().invoke(cli, ["source", "add", "-p", str(tmp_path), *args])

    assert result.exit_code == 0, (result.output, result.exception)
    storage = commands_ingest.shared_storage(tmp_path)
    assert isinstance(storage, FilesystemStorage)
    sources = storage.list_aspect("sources")
    assert len(sources) == 1
    source = storage.read_element(sources[0].id)
    assert source.id.startswith("SRC-")
    assert source.status == ElementStatus.DRAFT
    assert source.title == "Users must log in via SSO by 2026-11-30"
    assert source.content == (
        "Users must log in via SSO by 2026-11-30\n\n"
        "Asked at 2026-11-30 09:30 UTC, {{other}}."
    )
    assert "unknown placeholder {{other}}" in result.output
    assert source.provenance.source == source_name
    assert source.attributes["author_kind"] == "human"
    # With the plugin the draft is the pipeline's to queue; alone it waits here.
    assert oca.waiting_sources(storage) == ([] if plugin else [source.id])
    handed_over = "The pipeline's analysis role analyses the source"
    assert (handed_over in result.output) is plugin
    assert source.id in result.output
    assert len(list(storage._aspects_path.rglob("*.md"))) == 1
    pool.assert_not_called()
    provider, analysis = source_add_environment
    provider.assert_not_called()
    analysis.assert_not_called()


@verifies("DSC-010", "COM-2873")
@pytest.mark.parametrize("input_kind", ["text", "file"])
def test_source_add_limited_pool_plugin_queues_analysis(
    input_kind, source_add_environment, monkeypatch, tmp_path
):
    """The pipeline queues the added source once, for the analysis role."""
    engine_class = plugin_or_skip("pipeline.engine", "DeliveryEngine")
    approve = plugin_or_skip("gates.owner_approval", "set_owner_approved")
    queue_class = plugin_or_skip("task_queue", "FileTaskQueue")
    queue_url = f"file://{tmp_path / 'tasks'}"
    monkeypatch.setenv("SPEC_EDITOR_QUEUE_URL", queue_url)
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: False)
    (tmp_path / "methodology.yaml").write_text("name: test\n", encoding="utf-8")
    # No agents run: a queued analysis only waits for agents start.
    (tmp_path / "local.yaml").write_text(
        "delivery:\n  workers:\n    auto_start: false\n", encoding="utf-8"
    )
    args, _ = _input_args(input_kind, "Users must log in via SSO", tmp_path)

    result = CliRunner().invoke(cli, ["source", "add", "-p", str(tmp_path), *args])

    assert result.exit_code == 0, (result.output, result.exception)
    storage = commands_ingest.shared_storage(tmp_path)
    [summary] = storage.list_aspect("sources")
    engine = engine_class(tmp_path, storage)

    async def queued_after_sweep():
        await engine._rule_e1({}, [])
        return await queue_class(queue_url).pending(ANALYST_MANAGER)

    # The pipeline waits for the owner's approval before it queues the source.
    assert asyncio.run(queued_after_sweep()) == []
    source = storage.read_element(summary.id)
    approve(tmp_path, source.id, source.attributes, True, author="human:owner")
    storage.write_element(source, actor="human:owner")

    for _ in range(2):  # a second sweep adds no second entry
        [task] = asyncio.run(queued_after_sweep())
        assert task.payload["action"] == "analyze_source"
        assert task.payload["source_id"] == source.id
    assert storage.read_element(source.id).status == ElementStatus.DRAFT
    provider, analysis = source_add_environment
    provider.assert_not_called()
    analysis.assert_not_called()


class _AccountRouting:
    """A provider-selection plugin whose pool holds one account."""

    def __init__(self, project_path, limited):
        self.project_path, self.limited = project_path, limited
        self.decided, self.launched = [], []

    def decide(self, project_path, role, **options):
        storage = commands_ingest.shared_storage(self.project_path)
        self.decided.append((role, [s.id for s in storage.list_aspect("sources")]))
        if self.limited:
            raise NoPoolAccountError("every account is parked")
        return ProviderDecision(
            role=role,
            provider="claude-code",
            model="pool-model",
            provider_model="opus",
            effort="high",
            account_id="analysis-account",
        )

    def launch_account(self, project_path, role, *, model, pool, decision):
        self.launched.append((role, decision.account_id))
        return model, AccountIsolation(decision.account_id, config_dir=project_path)

    def estimate_cost(self, model, usage, project_path=None):
        return None

    def forget(self):
        return None

    def raise_for_provider_limit(self, provider, model, **signal):
        return None


@verifies("DSC-010", "COM-2873")
@pytest.mark.parametrize("input_kind", ["text", "file"])
@pytest.mark.parametrize("account", ["limited", "usable"])
def test_source_add_limited_pool_analyse_now(
    input_kind, account, source_add_environment, monkeypatch, tmp_path
):
    """The source is written first, then routed under the analysis role."""
    (tmp_path / "methodology.yaml").write_text("name: test\n", encoding="utf-8")
    (tmp_path / REGISTRY_FILE).parent.mkdir(exist_ok=True)
    (tmp_path / REGISTRY_FILE).write_text("", encoding="utf-8")
    routing = _AccountRouting(tmp_path, limited=account == "limited")
    monkeypatch.setitem(registry._registered, "provider_selection", routing)
    provider, analysis = source_add_environment
    monkeypatch.setattr(gateway, "role_provider", routed_role_provider)
    monkeypatch.setattr(oca, "oss_without_plugin", lambda: False)
    monkeypatch.setattr(
        commands_agents, "check_model_pool", lambda path: ([object()], [])
    )
    status_at_analysis = []

    async def analyse(storage, methodology, source_id, project_path, *, provider):
        status_at_analysis.append(storage.read_element(source_id).status)
        return {"status": "ok"}

    analysis.side_effect = analyse
    body = "Users must log in via SSO"
    args, _ = _input_args(input_kind, body, tmp_path)

    result = CliRunner().invoke(
        cli, ["source", "add", "-p", str(tmp_path), *args, "--analyse-now"]
    )

    storage = commands_ingest.shared_storage(tmp_path)
    sources = storage.list_aspect("sources")
    assert len(sources) == 1, (result.output, result.exception)
    source = storage.read_element(sources[0].id)
    assert source.status == ElementStatus.DRAFT
    assert source.content == body
    # Routed once, under the analysis role, with the source already written.
    assert ANALYST_MANAGER == "analysis-coordinator"
    assert routing.decided == [(ANALYST_MANAGER, [source.id])]
    provider.assert_not_called()
    if account == "limited":
        # The analysis is stopped, in one plain line; the source stays added.
        assert result.exit_code == 1, result.output
        assert "No account is usable" in result.output
        assert "Traceback" not in result.output
        assert "analysed" not in result.output
        analysis.assert_not_called()
        return
    assert result.exit_code == 0, (result.output, result.exception)
    assert routing.launched == [(ANALYST_MANAGER, "analysis-account")]
    analysis.assert_awaited_once()
    assert analysis.await_args.args[0] is storage
    assert analysis.await_args.args[2:] == (source.id, str(tmp_path.resolve()))
    client = analysis.await_args.kwargs["provider"]
    assert client._role == ANALYST_MANAGER
    assert client._account.account_id == "analysis-account"
    assert status_at_analysis == [ElementStatus.DRAFT]
    assert f"{source.id} analysed" in result.output


@verifies("DSC-010", "COM-2874")
@pytest.mark.parametrize("input_kind", ["text", "file", "channel"])
@pytest.mark.parametrize("analyse_now", [False, True])
def test_source_add_dry_run_no_model(
    input_kind, analyse_now, source_add_environment, monkeypatch, tmp_path
):
    from src.channels.models import ChannelKind

    pool = Mock(side_effect=AssertionError("Dry run must not check the model pool"))
    storage = Mock(side_effect=AssertionError("Dry run must not open storage"))
    monkeypatch.setattr(commands_agents, "check_model_pool", pool)
    monkeypatch.setattr(commands_ingest, "shared_storage", storage)
    body = "Users must log in via SSO\n\nAdministrators must manage access."
    if input_kind == "file":
        source_file = tmp_path / "requirements.txt"
        source_file.write_text(body, encoding="utf-8")
        args, expected = ["-f", str(source_file)], [source_file.name, body]
    elif input_kind == "channel":
        pull = Mock(
            return_value=(
                SimpleNamespace(kind=ChannelKind.TRACKER),
                [
                    SimpleNamespace(id="SPEC-1", title="SSO login", description=body),
                    SimpleNamespace(
                        id="SPEC-2", title="Audit access", description="Keep a log."
                    ),
                    SimpleNamespace(id="SPEC-3", title="", description=""),
                ],
            )
        )
        monkeypatch.setattr(commands_ingest, "_pull_channel_items", pull)
        args = ["--channel", "jira:SPEC"]
        expected = [
            "SPEC-1",
            "SSO login",
            body,
            "SPEC-2",
            "Audit access",
            "Keep a log.",
        ]
    else:
        args, expected = ["-t", body], ["inline", body]

    def project_files():
        return {
            p.relative_to(tmp_path): p.read_bytes()
            for p in tmp_path.rglob("*")
            if p.is_file() and not p.name.startswith("op_events.db")
        }

    before = project_files()
    result = CliRunner().invoke(
        cli,
        ["source", "add", "-p", str(tmp_path), *args, "--dry-run"]
        + (["--analyse-now"] if analyse_now else []),
    )

    assert result.exit_code == 0, (result.output, result.exception)
    assert "Dry run" in result.output
    assert result.output.count("would create a source") == (
        2 if input_kind == "channel" else 1
    )
    for value in expected:
        assert value in result.output
    if input_kind == "channel":
        pull.assert_called_once_with(tmp_path.resolve(), "jira", "SPEC")
        assert "SPEC-3" not in result.output
    assert project_files() == before
    storage.assert_not_called()
    pool.assert_not_called()
    provider, analysis = source_add_environment
    provider.assert_not_called()
    analysis.assert_not_called()
