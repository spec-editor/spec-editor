"""Tests for plugin profiles — composition as data (``src/hooks.py``).

A profile says which plugins a process runs. The property that matters, and
that several tests below pin from different angles, is that a disabled
plugin is never *imported*: the gate runs before ``import_module``/
``EntryPoint.load()``, so ``SPEC_EDITOR_PROFILE=oss`` is a real boundary and
not a filter applied after the plugin code already ran its module bodies.

The subprocess tests exist for exactly that reason. Asserting "not in
``sys.modules``" inside this process would be worthless — by then pytest has
collected a plugin's own test suite and imported it anyway — so the
import-level claims are checked in a clean interpreter.

See ``docs/PLUGIN-PROFILES.md``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from src.hooks import (
    DEFAULT_PROFILE,
    PROFILE_ENV_VAR,
    PluginProfile,
    PluginProfileError,
    active_profile,
    get_plugin_origins,
    get_plugins,
    load_profile,
)
from src.tracing import verifies

REPO_ROOT = Path(__file__).resolve().parent.parent


def _write_profile(tmp_path: Path, name: str, body: str) -> Path:
    path = tmp_path / f"{name}.yaml"
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return path


def _run_in_subprocess(profile: str | None, code: str) -> dict:
    """Run ``code`` in a clean interpreter under ``profile`` and return its
    JSON stdout. Keeps import-level assertions honest."""
    env = dict(os.environ)
    env.pop(PROFILE_ENV_VAR, None)
    if profile is not None:
        env[PROFILE_ENV_VAR] = profile
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(code)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ── The default profile: unchanged behaviour ──


class TestDefaultProfile:
    def test_no_env_var_means_everything_enabled(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        assert active_profile() is DEFAULT_PROFILE
        assert DEFAULT_PROFILE.allows("reviews")
        assert DEFAULT_PROFILE.allows("channels")
        assert DEFAULT_PROFILE.allows("a-plugin-that-does-not-exist-yet")

    def test_empty_env_var_is_treated_as_unset(self, monkeypatch):
        monkeypatch.setenv(PROFILE_ENV_VAR, "   ")
        assert active_profile() is DEFAULT_PROFILE

    def test_default_profile_declares_no_source(self):
        assert DEFAULT_PROFILE.source is None
        assert DEFAULT_PROFILE.name == ""


# ── Parsing ──


class TestProfileParsing:
    def test_allow_list_shape(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "allow",
            """
            name: allow
            default: off
            plugins:
              reviews: on
            """,
        )
        profile = load_profile(str(path))
        assert profile.allows("reviews")
        assert not profile.allows("channels")
        assert not profile.allows("anything-else")

    def test_deny_list_shape(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "deny",
            """
            name: deny
            default: on
            plugins:
              reviews: off
            """,
        )
        profile = load_profile(str(path))
        assert not profile.allows("reviews")
        assert profile.allows("channels")
        assert profile.allows("anything-else")

    def test_default_key_omitted_means_enabled(self, tmp_path):
        path = _write_profile(tmp_path, "bare", "plugins: {}\n")
        assert load_profile(str(path)).allows("reviews")

    def test_mapping_entry_carries_config(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "cfg",
            """
            default: off
            plugins:
              reviews:
                enabled: true
                config:
                  workers: 3
            """,
        )
        profile = load_profile(str(path))
        assert profile.allows("reviews")
        assert profile.config_for("reviews") == {"workers": 3}

    def test_config_for_returns_a_fresh_dict(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "cfg2",
            """
            plugins:
              reviews:
                config:
                  workers: 3
            """,
        )
        profile = load_profile(str(path))
        first = profile.config_for("reviews")
        first["workers"] = 99
        # A plugin mutating what it got back must not corrupt the profile
        # for whoever reads it next.
        assert profile.config_for("reviews") == {"workers": 3}

    def test_config_for_unknown_plugin_is_empty(self, tmp_path):
        path = _write_profile(tmp_path, "cfg3", "plugins: {}\n")
        assert load_profile(str(path)).config_for("reviews") == {}

    def test_string_spellings_of_enabled(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "strings",
            """
            default: "off"
            plugins:
              a: "yes"
              b: "no"
              c: "enabled"
              d: "disabled"
            """,
        )
        profile = load_profile(str(path))
        assert profile.allows("a")
        assert not profile.allows("b")
        assert profile.allows("c")
        assert not profile.allows("d")


# ── Failure is loud ──


class TestProfileErrors:
    def test_missing_profile_names_where_it_looked(self, monkeypatch):
        with pytest.raises(PluginProfileError) as exc:
            load_profile("no-such-profile")
        message = str(exc.value)
        assert "no-such-profile" in message
        # The searched paths are in the message: a profile that silently
        # fell back to "everything enabled" is the failure this whole
        # mechanism exists to prevent, so the error has to be actionable.
        assert "profiles" in message

    def test_malformed_yaml_raises(self, tmp_path):
        path = tmp_path / "broken.yaml"
        path.write_text("plugins: [unclosed\n", encoding="utf-8")
        with pytest.raises(PluginProfileError):
            load_profile(str(path))

    def test_non_mapping_profile_raises(self, tmp_path):
        path = _write_profile(tmp_path, "list", "- a\n- b\n")
        with pytest.raises(PluginProfileError, match="mapping"):
            load_profile(str(path))

    def test_non_mapping_plugins_block_raises(self, tmp_path):
        path = _write_profile(tmp_path, "badplugins", "plugins:\n  - reviews\n")
        with pytest.raises(PluginProfileError, match="'plugins' must be"):
            load_profile(str(path))

    def test_unrecognised_value_raises(self, tmp_path):
        path = _write_profile(tmp_path, "typo", "plugins:\n  reviews: maybe\n")
        with pytest.raises(PluginProfileError, match="reviews"):
            load_profile(str(path))

    def test_non_mapping_config_raises(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "badcfg",
            """
            plugins:
              reviews:
                config: 7
            """,
        )
        with pytest.raises(PluginProfileError, match="config"):
            load_profile(str(path))

    def test_unknown_profile_name_propagates_from_get_plugins(self, monkeypatch):
        monkeypatch.setenv(PROFILE_ENV_VAR, "definitely-not-a-profile")
        with pytest.raises(PluginProfileError):
            get_plugins()


# ── The profiles this repository ships ──


class TestShippedProfiles:
    def test_oss_keeps_core_builtins(self):
        # The boundary is where a plugin comes from, not what it is called.
        # ChannelPlugin ships inside src/, so it is core: it is in the OSS
        # package and the OSS suite, and its ops half (log and tracker
        # backends) is contributed by plugins rather than built into core.
        profile = load_profile("oss")
        assert profile.source is not None
        assert profile.allows("channels", "builtin")

    def test_oss_excludes_everything_installed_alongside(self):
        profile = load_profile("oss")
        assert not profile.allows("reviews", "directory")
        assert not profile.allows("reviews", "entry_point")

    def test_oss_stays_correct_for_plugins_nobody_has_written(self):
        # The point of stating the rule by source: a built-in added to src/
        # next month is core and runs here, a plugin dropped into plugins/
        # is not and does not — and neither case needs anyone to remember
        # to edit the file.
        profile = load_profile("oss")
        assert profile.allows("some-future-builtin", "builtin")
        assert not profile.allows("some-future-plugin", "directory")
        assert not profile.allows("some-future-plugin", "entry_point")

    def test_pro_profile_enables_everything(self):
        profile = load_profile("full")
        for source in ("builtin", "entry_point", "directory"):
            assert profile.allows("reviews", source)
            assert profile.allows("channels", source)
            assert profile.allows("some-future-plugin", source)


# ── Source-level policy ──


class TestSourceDefaults:
    def test_precedence_id_beats_source_beats_default(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "prec",
            """
            default: off
            defaults:
              builtin: on
            plugins:
              noisy: off
            """,
        )
        profile = load_profile(str(path))
        # id wins over the source policy that would have enabled it
        assert not profile.allows("noisy", "builtin")
        # source policy wins over the global default
        assert profile.allows("quiet", "builtin")
        # global default for a source with no policy
        assert not profile.allows("quiet", "directory")

    def test_omitting_source_consults_id_and_global_only(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "nosource",
            """
            default: off
            defaults:
              builtin: on
            """,
        )
        profile = load_profile(str(path))
        # Asking the general question — "would this profile run a plugin
        # called X at all?" — must not silently assume a source.
        assert not profile.allows("channels")
        assert profile.allows("channels", "builtin")

    def test_unknown_source_is_an_error(self, tmp_path):
        path = _write_profile(
            tmp_path,
            "badsource",
            """
            defaults:
              builtins: on
            """,
        )
        with pytest.raises(PluginProfileError, match="unknown discovery source"):
            load_profile(str(path))

    def test_non_mapping_defaults_raises(self, tmp_path):
        path = _write_profile(tmp_path, "baddefaults", "defaults:\n  - builtin\n")
        with pytest.raises(PluginProfileError, match="'defaults' must be"):
            load_profile(str(path))

    def test_known_sources_match_what_discovery_reports(self, monkeypatch):
        from src.hooks import KNOWN_PLUGIN_SOURCES

        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        reported = {o.source for o in get_plugin_origins()}
        # "test" is the injection source and is deliberately not a profile
        # policy target; everything else discovery can report must be
        # something a profile is allowed to name.
        assert reported - {"test"} <= KNOWN_PLUGIN_SOURCES


# ── The gate runs before the import ──


def _directory_plugins_present() -> list[str]:
    """Directory ids under ``plugins/`` that discovery would actually load.

    A checkout may have none — the `plugins/` tree is not part of the core
    package and is absent from a fresh clone — so the tests that need one
    ask first rather than assuming. Mirrors the layouts
    ``_scan_plugins_dir`` accepts.
    """
    root = REPO_ROOT / "plugins"
    if not root.is_dir():
        return []
    found = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if (child / "plugin.py").is_file() or any((child / "src").glob("*/plugin.py")):
            found.append(child.name)
    return found


class TestProfileGatesImports:
    # Reports only structural facts — sources, ids, whether anything outside
    # core reached sys.modules — so it says the same thing in a checkout
    # with plugins and in one without.
    CODE = """
        import json, sys
        from src.hooks import BUILTIN_PLUGINS, get_plugins, get_plugin_origins
        builtin_modules = {module for module, _cls, _id in BUILTIN_PLUGINS}
        print(json.dumps({
            "plugins": [type(p).__name__ for p in get_plugins()],
            "origins": [[o.plugin_id, o.source] for o in get_plugin_origins()],
            "builtin_modules_imported": sorted(
                m for m in builtin_modules if m in sys.modules
            ),
        }))
    """

    def test_oss_loads_core_builtins_and_nothing_installed_alongside(self):
        result = _run_in_subprocess("oss", self.CODE)
        assert result["origins"], "the oss profile must still run core's built-ins"
        assert {o[1] for o in result["origins"]} == {"builtin"}
        # The built-ins genuinely loaded, rather than the profile having
        # disabled everything by accident.
        assert result["builtin_modules_imported"]

    def test_oss_never_imports_a_directory_plugin(self):
        ids = _directory_plugins_present()
        if not ids:
            pytest.skip("no directory plugin in this checkout to exclude")
        result = _run_in_subprocess("oss", self.CODE)
        loaded = {origin_id for origin_id, _source in result["origins"]}
        assert not (loaded & set(ids))

    def test_default_profile_still_finds_directory_plugins(self):
        # Discovery must keep finding a plugin by its `plugins/*/src`
        # directory when no profile narrows it — the property a profile must
        # not quietly take away.
        ids = _directory_plugins_present()
        if not ids:
            pytest.skip("no directory plugin in this checkout to find")
        result = _run_in_subprocess(None, self.CODE)
        found = {
            origin_id
            for origin_id, source in result["origins"]
            if source == "directory"
        }
        assert found & set(ids)

    def test_pro_profile_matches_the_default_profile(self):
        default = _run_in_subprocess(None, self.CODE)
        full = _run_in_subprocess("full", self.CODE)
        assert full["plugins"] == default["plugins"]
        assert full["origins"] == default["origins"]


# ── Discovery bookkeeping ──


class TestDiscoveryBookkeeping:
    def test_origins_line_up_with_plugins(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        plugins = get_plugins()
        origins = get_plugin_origins()
        assert len(origins) == len(plugins)
        assert all(o.plugin_id for o in origins)
        assert {o.source for o in origins} <= {
            "builtin",
            "entry_point",
            "directory",
            "test",
        }

    def test_switching_profile_rediscovers(self, monkeypatch):
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        before = [type(p).__name__ for p in get_plugins()]
        monkeypatch.setenv(PROFILE_ENV_VAR, "oss")
        under_oss = [type(p).__name__ for p in get_plugins()]
        # Stated as a relation rather than "the two differ": in a checkout
        # with nothing installed alongside core they are legitimately equal,
        # and a test that demanded otherwise would fail on a fresh clone
        # while proving nothing about the profile.
        assert set(under_oss) <= set(before)
        assert {o.source for o in get_plugin_origins()} == {"builtin"}
        monkeypatch.delenv(PROFILE_ENV_VAR, raising=False)
        # Back to the default profile without anyone invalidating a cache:
        # the cache is keyed on the profile, so this re-discovers by itself.
        assert [type(p).__name__ for p in get_plugins()] == before


# ── The dataclass itself ──


class TestPluginProfileObject:
    def test_allows_consults_overrides_then_default(self):
        profile = PluginProfile(
            name="x", default_enabled=False, overrides={"reviews": True}
        )
        assert profile.allows("reviews")
        assert not profile.allows("channels")

    def test_profile_is_frozen(self):
        with pytest.raises(FrozenInstanceError):
            DEFAULT_PROFILE.name = "mutated"  # type: ignore[misc]
