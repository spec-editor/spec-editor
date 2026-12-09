""""""

import json
import re
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from src.cli.commands import cli
from src.config.layered_settings import (
    check_misplaced_settings,
    load_accounts,
    load_settings,
    load_user_settings,
    migrate_settings,
    scaffold_project_settings,
)
from src.tracing import implements_module, verifies

implements_module("COM-1279")


ROOT = Path(__file__).resolve().parent.parent

_READ = re.compile(
    r"local\.yaml\"?\)?\s*\.(read_text|open)|open\([^)]*local[._]yaml|safe_load\([^)]*local"
)


def _host(home: Path, **facts) -> Path:
    f = home / "aspects" / "implementation" / "HOST-installation.md"
    f.parent.mkdir(parents=True)
    meta = {
        "id": "HOST-installation",
        "element_type": "host",
        "kind": "prod",
        "installation": True,
        **facts,
    }
    f.write_text("---\n" + yaml.safe_dump(meta) + "---\n")
    return f


def test_settings_layers(tmp_path):
    home, proj, uh = tmp_path / "home", tmp_path / "p", tmp_path / "u"
    _host(home, queue_url="redis://host")
    proj.mkdir()
    uh.mkdir()
    (proj / "local.yaml").write_text("project_slug: s\nbogus: 1\n")
    (uh / "user.yaml").write_text("ui: {theme: dark}\n")
    s = load_settings(proj, home_project=home, user_home=uh, env={})
    assert s.get_str("queue_url") == "redis://host" and s.origin["queue_url"] == "host"
    assert s.get_str("project_slug") == "s" and s.get_dict("ui") == {"theme": "dark"}
    assert s.get_int("max_unnamed_added_files") == 5
    s = load_settings(
        proj,
        home_project=home,
        user_home=uh,
        env={"SPEC_EDITOR__QUEUE_URL": "redis://env"},
    )
    assert s.get_str("queue_url") == "redis://env"


@verifies(
    "COM-1279", note="No code outside the parser reads local.yaml; no exception list."
)
def test_settings_layers_no_direct_local_yaml_read():
    """"""
    offenders = []
    # Every plugin's sources are found by pattern: a public test names no plugin (check:public-tree).
    plugin_sources = sorted(
        p.relative_to(ROOT).as_posix() for p in (ROOT / "plugins").glob("*/src")
    )
    for base in ("src", *plugin_sources):
        for f in (ROOT / base).rglob("*.py"):
            rel = f.relative_to(ROOT).as_posix()
            if rel == "src/config/layered_settings.py":
                continue
            if _READ.search(f.read_text(encoding="utf-8", errors="ignore")):
                offenders.append(rel)
    assert not offenders, sorted(offenders)


def test_installation_host_machine_facts(tmp_path):
    home = tmp_path / "home"
    _host(home, queue_url="redis://h", server={"port": 1})
    s = load_settings(None, home_project=home, user_home=tmp_path, env={})
    assert s.get_dict("server") == {"port": 1}


def test_user_settings(tmp_path):
    (tmp_path / "user.yaml").write_text(
        "accounts: {a: {config_dir: /x, token: SECRET}}\nlicense_key: K\n"
    )
    u = load_user_settings(tmp_path)
    assert u["license_key"] == "K" and "token" not in u["accounts"]["a"]


def test_misplaced_settings(tmp_path):
    (tmp_path / "local.yaml").write_text(
        "queue_url: r\nlicense_key: k\nproject_slug: s\n"
    )
    keys = {m["key"] for m in check_misplaced_settings(tmp_path)}
    assert keys == {"queue_url", "license_key"}


@verifies("MOD-005.check_misplaced_settings")
def test_misplaced_settings_names_layer(tmp_path):
    """"""
    (tmp_path / "local.yaml").write_text("queue_url: r\nlicense_key: k\n")
    belongs = {m["key"]: m["belongs"] for m in check_misplaced_settings(tmp_path)}
    assert belongs["queue_url"] == "installation host element"
    assert belongs["license_key"].endswith("user.yaml")


@verifies("MOD-005.check_misplaced_settings")
def test_misplaced_settings_policy_only_no_report(tmp_path):
    """"""
    from src.mcp.validator import ValidationReport, _check_misplaced_settings

    (tmp_path / "local.yaml").write_text("project_slug: s\nroles: {}\nmodules: []\n")
    assert check_misplaced_settings(tmp_path) == []
    report = ValidationReport()
    _check_misplaced_settings(report, tmp_path)
    assert not any("misplaced_settings" in str(w) for w in report.warnings)
    (tmp_path / "local.yaml").write_text("license_key: k\n")
    _check_misplaced_settings(report, tmp_path)
    assert any("misplaced_settings: 'license_key'" in str(w) for w in report.warnings)


@verifies("COM-1282")
def test_init_without_machine_settings(tmp_path, monkeypatch):
    """"""
    from tests.registry_stub import register_engine

    register_engine(monkeypatch, tmp_path, "t", tmp_path)
    r = CliRunner().invoke(
        cli, ["init", "-p", str(tmp_path), "--non-interactive"], input=""
    )
    assert r.exit_code == 0, r.output
    local = yaml.safe_load((tmp_path / "local.yaml").read_text())
    assert "queue_url" not in local and "use_web_ui" not in local
    assert check_misplaced_settings(tmp_path) == []
    p = tmp_path / "q"
    p.mkdir()
    scaffold_project_settings(p, queue_url="x")
    assert "queue_url" not in yaml.safe_load((p / "local.yaml").read_text())
    assert load_settings(p, user_home=tmp_path, env={}).get_str("queue_url")


@verifies("COM-1282")
def test_scaffold_project_settings_policy_only(tmp_path):
    """"""
    from src.config.layered_settings import MACHINE_KEYS, PERSONAL_KEYS

    leaked = dict.fromkeys(MACHINE_KEYS | PERSONAL_KEYS, "x")
    path = scaffold_project_settings(tmp_path, project_slug="s", **leaked)
    written = yaml.safe_load(path.read_text())
    assert written["project_slug"] == "s"
    assert not (set(written) & (MACHINE_KEYS | PERSONAL_KEYS)), sorted(written)
    assert check_misplaced_settings(tmp_path) == []


@verifies("COM-1282", note="a scaffolded project runs on the installation's settings.")
def test_project_without_machine_settings_runs_analysis(tmp_path):
    """"""
    home, proj, uh = tmp_path / "home", tmp_path / "p", tmp_path / "u"
    _host(home, queue_url="redis://host", memory_limit=512)
    proj.mkdir()
    uh.mkdir()
    (uh / "user.yaml").write_text("ui: {theme: dark}\n")
    scaffold_project_settings(proj, project_slug="s")
    s = load_settings(proj, home_project=home, user_home=uh, env={})
    assert s.get_str("queue_url") == "redis://host" and s.origin["queue_url"] == "host"
    assert s.get_dict("ui") == {"theme": "dark"}
    # the analysis of a source reads its bounds through the same layers
    assert s.get_int("max_unnamed_added_files") == 5
    assert "queue_url" not in yaml.safe_load((proj / "local.yaml").read_text())


@verifies("COM-1282")
def test_init_asks_no_error_reporting(tmp_path, monkeypatch):
    """"""
    from tests.registry_stub import register_engine

    register_engine(monkeypatch, tmp_path, "t", tmp_path)
    r = CliRunner().invoke(
        cli, ["init", "-p", str(tmp_path), "--non-interactive"], input=""
    )
    assert r.exit_code == 0, r.output
    low = r.output.lower()
    assert "error reports" not in low and "report_errors" not in low
    assert "stack trace" not in low
    assert "report_errors" not in yaml.safe_load((tmp_path / "local.yaml").read_text())


@pytest.fixture
def no_models_readers(monkeypatch):
    from src.config import layered_settings

    monkeypatch.setattr(layered_settings, "LLM_MODELS_READERS", ())


def test_migrate_settings(tmp_path, no_models_readers):
    proj, home, uh = tmp_path / "p", tmp_path / "h", tmp_path / "u"
    proj.mkdir()
    _host(home)
    (proj / "local.yaml").write_text("queue_url: r\nlicense_key: k\nproject_slug: s\n")
    moved = migrate_settings(proj, home_project=home, user_home=uh)
    assert moved == {"machine": ["queue_url"], "personal": ["license_key"]}
    assert yaml.safe_load((proj / "local.yaml").read_text()) == {"project_slug": "s"}
    assert load_user_settings(uh)["license_key"] == "k"
    assert (
        load_settings(proj, home_project=home, user_home=uh, env={}).get_str(
            "queue_url"
        )
        == "r"
    )
    ev = json.loads(
        (proj / "journal" / "settings_migration.jsonl").read_text().splitlines()[0]
    )
    assert ev["event"] == "settings/migrated"


def test_load_accounts(tmp_path):
    (tmp_path / "accounts.yaml").write_text(
        "a: {config_dir: /x, provider: claude-code, tariff: 30, priority: 5, token: S}\n"
    )
    acc = load_accounts(tmp_path)
    assert acc["a"]["config_dir"] == "/x" and acc["a"]["tariff"] == 30
    assert "token" not in acc["a"]


def test_migrate_settings_accounts_and_stale(tmp_path, no_models_readers):
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        "llm:\n  models:\n    - {account_id: a, provider: claude-code, tariff: 3,"
        " priority: 1, credentials: {config_dir: /c}}\n"
    )
    before = (proj / "local.yaml").read_text()
    s = load_settings(proj, user_home=uh, env={})
    assert s.get_dict("duty")["max_retry_rounds"] == 2
    assert (proj / "local.yaml").read_text() == before
    migrate_settings(proj, home_project=tmp_path / "h", user_home=uh)
    assert load_accounts(uh)["a"]["config_dir"] == "/c"
    assert (
        load_settings(proj, user_home=uh, env={}).get_dict("accounts")["a"]["tariff"]
        == 3
    )


@verifies("COM-1279", note="defaults < host < local.yaml < user.yaml < environment.")
def test_settings_layer_precedence_order(tmp_path):
    """"""
    home, proj, uh = tmp_path / "home", tmp_path / "p", tmp_path / "u"
    _host(home, queue_url="redis://host")
    proj.mkdir()
    uh.mkdir()
    kw = {"home_project": home, "user_home": uh}
    assert (
        load_settings(
            None, user_home=uh, env={}, home_project=tmp_path / "none"
        ).origin["queue_url"]
        == "default"
    )
    assert load_settings(proj, env={}, **kw).origin["queue_url"] == "host"
    (proj / "local.yaml").write_text("queue_url: redis://project\n")
    s = load_settings(proj, env={}, **kw)
    assert (s.get_str("queue_url"), s.origin["queue_url"]) == (
        "redis://project",
        "project",
    )
    (uh / "user.yaml").write_text("queue_url: redis://user\n")
    s = load_settings(proj, env={}, **kw)
    assert (s.get_str("queue_url"), s.origin["queue_url"]) == ("redis://user", "user")
    s = load_settings(proj, env={"SPEC_EDITOR__QUEUE_URL": "redis://env"}, **kw)
    assert (s.get_str("queue_url"), s.origin["queue_url"]) == ("redis://env", "env")


@verifies("COM-1279", note="an unknown key does not fail the load and is warned once.")
def test_unknown_key_warned_once(tmp_path):
    """"""
    from structlog.testing import capture_logs

    from src.config import layered_settings

    layered_settings._WARNED.clear()
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    uh.mkdir()
    (proj / "local.yaml").write_text("project_slug: s\nbogus_key: 1\n")
    with capture_logs() as logs:
        for _ in range(3):
            load_settings(proj, home_project=tmp_path / "none", user_home=uh, env={})
    warned = [e for e in logs if e.get("field") == "bogus_key"]
    assert len(warned) == 1
    assert warned[0]["event"] == "config_unknown_field_skipped"


@verifies("COM-1279", note="methodology_file written by init is not an unknown field.")
def test_methodology_file_is_known_project_key(tmp_path):
    """"""
    from structlog.testing import capture_logs

    from src.config import layered_settings

    layered_settings._WARNED.clear()
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    uh.mkdir()
    (proj / "local.yaml").write_text(
        "project_slug: s\nmethodology_file: waterfall.yaml\n"
    )
    with capture_logs() as logs:
        load_settings(proj, home_project=tmp_path / "none", user_home=uh, env={})
    assert not [e for e in logs if e.get("event") == "config_unknown_field_skipped"]


def test_walk_bound_settings_local_yaml(tmp_path):
    from src.config.layered_settings import DEFAULTS, walk_bound_settings

    assert walk_bound_settings(tmp_path, env={}) == {
        "fingerprint_reuse_ms": DEFAULTS["fingerprint_reuse_ms"],
        "implements_refresh_min_s": DEFAULTS["implements_refresh_min_s"],
    }
    (tmp_path / "local.yaml").write_text(
        "fingerprint_reuse_ms: 250\nimplements_refresh_min_s: 7\n"
    )
    got = walk_bound_settings(tmp_path, env={})
    assert (got["fingerprint_reuse_ms"], got["implements_refresh_min_s"]) == (250, 7)
    got = walk_bound_settings(
        tmp_path,
        env={
            "SPEC_EDITOR_FINGERPRINT_REUSE_MS": "40",
            "SPEC_EDITOR_IMPLEMENTS_REFRESH_MIN_S": "x",
        },
    )
    assert (got["fingerprint_reuse_ms"], got["implements_refresh_min_s"]) == (40, 7)


@verifies("COM-1844")
def test_walk_bound_settings_local_yaml(tmp_path) -> None:
    """COM-1844: defaults come from local.yaml; the environment overrides them."""
    from src.config.layered_settings import walk_bound_settings

    (tmp_path / "local.yaml").write_text(
        "fingerprint_reuse_ms: 250\nimplements_refresh_min_s: 7\n", encoding="utf-8"
    )
    assert walk_bound_settings(tmp_path, env={}) == {
        "fingerprint_reuse_ms": 250.0,
        "implements_refresh_min_s": 7.0,
    }
    out = walk_bound_settings(tmp_path, env={"SPEC_EDITOR_FINGERPRINT_REUSE_MS": "5"})
    assert out["fingerprint_reuse_ms"] == 5.0 and out["implements_refresh_min_s"] == 7.0


@verifies("COM-1283", note="the command named by the refusal is a real subcommand.")
def test_migrate_settings_refusal_command_exists():
    """"""
    from click.testing import CliRunner

    from src.cli.commands_migrate import migrate_cmd

    assert CliRunner().invoke(migrate_cmd, ["settings", "--help"]).exit_code == 0


@verifies("COM-1283", note="account records in llm.models neither raise nor move.")
def test_load_settings_tolerates_account_records(tmp_path):
    """"""
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        "duty: {max_retry_rounds: 7}\nspeech: {lang: ru}\ncode: {marker: X}\n"
        "llm:\n  models:\n    - {account_id: a, provider: claude-code, tariff: 3,"
        " priority: 1, credentials: {config_dir: /c}}\n"
    )
    before = (proj / "local.yaml").read_text()
    s = load_settings(proj, user_home=uh, env={})
    assert s.get_dict("duty")["max_retry_rounds"] == 7
    assert s.get_dict("speech") == {"lang": "ru"}
    assert s.get_dict("code") == {"marker": "X"}
    assert (proj / "local.yaml").read_text() == before
    assert not (uh / "accounts.yaml").exists()


@verifies(
    "COM-1283",
    "COM-1941",
    note="a remaining llm.models reader refuses, moves nothing, exits non-zero.",
)
def test_migrate_settings_refused_with_runtime_reader(tmp_path, monkeypatch):
    """


    The reader registers here itself: OSS-only CI loads no plugin reader."""
    from click.testing import CliRunner

    from src.cli.commands_migrate import migrate_cmd
    from src.config import layered_settings

    monkeypatch.setattr(layered_settings, "LLM_MODELS_READERS", ())
    layered_settings.register_llm_models_reader("pkg.model_pool")
    (tmp_path / "local.yaml").write_text(
        "queue_url: r\nlicense_key: k\nllm:\n  models:\n    - {account_id: a, provider: claude-code}\n"
    )
    before = (tmp_path / "local.yaml").read_text()
    res = CliRunner().invoke(migrate_cmd, ["settings", "-p", str(tmp_path)])
    assert res.exit_code != 0
    assert "pkg.model_pool" in res.output
    assert (tmp_path / "local.yaml").read_text() == before
    assert not (tmp_path / "journal").exists()


@verifies(
    "COM-1283",
    note="the duty pass journals a proposal and its projection loads (no ProjectionGetError)",
)
def test_duty_pass_with_local_accounts(bound_project, tmp_path):
    """
    in an isolated project whose local.yaml still holds llm.models account records."""
    from src.agents import operator_on_duty
    from src.agents.questions import QuestionList
    from src.journal.projections import load_projection
    from src.journal.reader import JournalReader

    (tmp_path / "local.yaml").write_text(
        "llm:\n  models:\n    - alias: acc1\n      provider: anthropic\n      model: claude-sonnet-5-5\n",
        encoding="utf-8",
    )
    ql = QuestionList(tmp_path)
    ql.ask(
        "analysis-coordinator",
        "[team:analysis][SRC-1] Analysis refused by cross-validation: no findings.",
        ["accept", "retry", "not_a_bug"],
        context={"routing_tags": ["team:analysis"]},
        category="technical",
        audience="team",
    )
    operator_on_duty.run_duty_proposals(ql)
    kinds = [
        e.kind
        for e in JournalReader(tmp_path).iter_events(
            kinds=["duty/proposal", "duty/answer"]
        )
    ]
    assert kinds
    assert isinstance(load_projection(tmp_path, "duty"), dict)


@verifies(
    "COM-1941",
    note="with account records in llm.models and readers left, nothing moves.",
)
def test_migrate_settings_guard_names_each_reader_and_moves_no_account(
    tmp_path, monkeypatch
):
    """"""
    from click.testing import CliRunner

    from src.cli.commands_migrate import migrate_cmd
    from src.config import layered_settings

    readers = ("pkg.model_pool.read_models", "pkg.cost_policy.read_models")
    monkeypatch.setattr(layered_settings, "LLM_MODELS_READERS", readers)
    home = tmp_path / "home"
    monkeypatch.setattr(layered_settings, "registry_home", lambda: home)
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        "queue_url: r\nllm:\n  models:\n    - {account_id: a, provider: claude-code, tariff: 3,"
        " priority: 1, credentials: {config_dir: /c}}\n"
    )
    before = (proj / "local.yaml").read_text()
    res = CliRunner().invoke(migrate_cmd, ["settings", "-p", str(proj)])
    assert res.exit_code != 0
    assert all(r in res.output for r in readers)
    assert (proj / "local.yaml").read_text() == before
    assert not (home / "accounts.yaml").exists()
    assert not (proj / "journal").exists()


@verifies(
    "COM-1941", note="a reader registered from its own module is named by the guard."
)
def test_register_llm_models_reader_feeds_guard(tmp_path, monkeypatch):
    """"""
    from src.config import layered_settings
    from src.config.layered_settings import (
        SettingsMigrationRefusedError,
        register_llm_models_reader,
    )

    monkeypatch.setattr(layered_settings, "LLM_MODELS_READERS", ())
    register_llm_models_reader("pkg.a")
    register_llm_models_reader("pkg.b")
    register_llm_models_reader("pkg.a")
    assert layered_settings.LLM_MODELS_READERS == ("pkg.a", "pkg.b")
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    (proj / "local.yaml").write_text(
        "llm:\n  models:\n    - {account_id: a, provider: claude-code}\n"
    )
    before = (proj / "local.yaml").read_text()
    with pytest.raises(SettingsMigrationRefusedError) as exc:
        migrate_settings(proj, user_home=uh)
    assert exc.value.readers == ("pkg.a", "pkg.b")
    assert (proj / "local.yaml").read_text() == before
    assert not (uh / "accounts.yaml").exists()


@verifies(
    "COM-1279",
    note="a known key is validated in its own layer and read through a typed accessor with the parser's single default.",
)
def test_settings_layers_known_keys_typed(tmp_path):
    """"""
    from src.config import layered_settings
    from src.config.layered_settings import DEFAULTS

    layered_settings._WARNED.clear()
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    uh.mkdir()
    kw = {"home_project": tmp_path / "none", "user_home": uh, "env": {}}
    s = load_settings(proj, **kw)
    assert s.get_int("max_unnamed_added_files") == DEFAULTS["max_unnamed_added_files"]
    assert s.get_str("log_level") == DEFAULTS["log_level"]
    assert s.get_bool("use_web_ui") is DEFAULTS["use_web_ui"]
    assert s.get_dict("duty")["max_retry_rounds"] == 2
    assert s.get_path("state_dir") is None
    (proj / "local.yaml").write_text("max_unnamed_added_files: 9\nlog_level: DEBUG\n")
    s = load_settings(proj, **kw)
    assert s.get_int("max_unnamed_added_files") == 9
    assert s.get_str("log_level") == "DEBUG"
    assert s.origin["log_level"] == "project"
    # a personal key in user.yaml is known there; a project key in user.yaml is not
    (uh / "user.yaml").write_text("ui: {theme: dark}\nlog_level: TRACE\n")
    s = load_settings(proj, **kw)
    assert s.get_dict("ui") == {"theme": "dark"}
    assert any(k == "log_level" for (_, k) in layered_settings._WARNED)
    # env strings are typed by the accessors
    s = load_settings(proj, **{**kw, "env": {"SPEC_EDITOR__USE_WEB_UI": "false"}})
    assert s.get_bool("use_web_ui") is False


@verifies(
    "COM-1279",
    note="an unknown key loads without failure and is warned once per key across repeated loads.",
)
def test_settings_layers_unknown_key_warned_once(tmp_path):
    """"""
    from structlog.testing import capture_logs

    from src.config import layered_settings

    layered_settings._WARNED.clear()
    proj, uh = tmp_path / "p", tmp_path / "u"
    proj.mkdir()
    uh.mkdir()
    (proj / "local.yaml").write_text("project_slug: s\nbogus_key: 1\n")
    with capture_logs() as logs:
        for _ in range(3):
            s = load_settings(
                proj, home_project=tmp_path / "none", user_home=uh, env={}
            )
    assert s.get_str("project_slug") == "s"
    warned = [e for e in logs if e.get("field") == "bogus_key"]
    assert len(warned) == 1
    assert warned[0]["event"] == "config_unknown_field_skipped"


@verifies(
    "COM-1279",
    note="the host layer comes from the home project's installation host and is overridden by local.yaml.",
)
def test_settings_layers_host_layer(tmp_path):
    """"""
    home, proj, uh = tmp_path / "home", tmp_path / "p", tmp_path / "u"
    _host(home, queue_url="redis://host", server={"port": 7})
    proj.mkdir()
    uh.mkdir()
    kw = {"home_project": home, "user_home": uh, "env": {}}
    s = load_settings(proj, **kw)
    assert s.origin["server"] == "host" and s.get_dict("server") == {"port": 7}
    (proj / "local.yaml").write_text("queue_url: redis://project\n")
    s = load_settings(proj, **kw)
    assert s.get_str("queue_url") == "redis://project"
    assert s.get_dict("server") == {"port": 7}
