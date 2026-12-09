""""""

import pytest

from src.extensions import get_extension, register_extension, reset_extensions
from src.extensions.symbols import (
    PluginUnavailableError,
    plugin_exception,
    plugin_module,
    plugin_symbol,
)
from src.providers import model_registry
from src.tracing import implements_module, verifies

implements_module("COM-637")


def setup_function():
    reset_extensions()


def teardown_function():
    reset_extensions()


def test_without_a_plugin_the_symbol_is_unavailable():
    with pytest.raises(PluginUnavailableError):
        plugin_symbol("skills_memory", "SkillsMemoryService")
    # The model registry is part of the core build, so it stays importable.
    assert model_registry.REGISTRY_FILE.name == "llm.models.yaml"


def test_exception_stand_in_never_matches_without_a_plugin():
    stand_in = plugin_exception("skills_memory.errors", "SoulAccessError")
    assert issubclass(stand_in, Exception)
    try:
        raise ValueError("unrelated")
    except stand_in:  # pragma: no cover - must not match
        pytest.fail("the stand-in must not catch unrelated errors")
    except ValueError:
        pass


def test_registered_resolver_supplies_symbols():
    class Symbols:
        def resolve(self, module, name):
            return {("a.b", "X"): 42, ("a.b", "Err"): KeyError}.get((module, name))

    register_extension("plugin_symbols", Symbols())
    assert plugin_symbol("a.b", "X") == 42
    assert plugin_module("a.b").X == 42
    assert plugin_exception("a.b", "Err") is KeyError


def test_delivery_calls_are_empty_without_a_plugin():
    delivery = get_extension("delivery")
    assert delivery.criterion_ids({"x": 1}) is None
    assert delivery.is_validation_question(["a"]) is None
    assert delivery.role_queue_view([], []) is None


@verifies("COM-996.skip_unavailable_plugin_setting")
def test_skip_unavailable_plugin_setting_warns_and_loads(caplog):
    """"""
    import logging

    from src.config.plugin_settings import (
        PLUGIN_SETTING_SKIPPED_EVENT,
        skip_unavailable_plugin_setting,
    )

    with caplog.at_level(logging.WARNING, logger="src.config.plugin_settings"):
        skip_unavailable_plugin_setting(
            "local.yaml", "REGISTRY_FILE", "nonexistent.plugin: plugin is not installed"
        )

    (record,) = caplog.records
    line = record.getMessage()
    assert PLUGIN_SETTING_SKIPPED_EVENT in line
    assert "\n" not in line
    for part in ("local.yaml", "REGISTRY_FILE", "nonexistent.plugin", "not installed"):
        assert part in line


@verifies("COM-996.skip_unavailable_plugin_setting")
def test_skip_unavailable_plugin_setting_required_fails():
    """"""
    from src.config.plugin_settings import (
        PluginSettingUnavailableError,
        skip_unavailable_plugin_setting,
    )

    with pytest.raises(PluginSettingUnavailableError) as err:
        skip_unavailable_plugin_setting(
            "local.yaml",
            "REGISTRY_FILE",
            "nonexistent.plugin: plugin is not installed",
            required=True,
        )
    message = str(err.value)
    assert "\n" not in message
    for part in ("local.yaml", "REGISTRY_FILE", "nonexistent.plugin", "not installed"):
        assert part in message
