""""""

import pytest

from src.extensions import POINTS, get_extension, register_extension, reset_extensions
from src.extensions.points import protocol_methods
from src.tracing import implements_module, verifies

implements_module("COM-637")


def setup_function():
    reset_extensions()


def test_empty_implementation_is_noop():
    for point, protocol in POINTS.items():
        ext = get_extension(point)
        for method in protocol_methods(protocol):
            assert getattr(ext, method)("x", a=1) is None


def test_empty_implementation_answers_only_the_declared_methods():
    with pytest.raises(AttributeError):
        get_extension("delivery").run_cycle("p")
    with pytest.raises(AttributeError):
        get_extension("ops").anything()


def test_register_replaces_null():
    class Ops:
        def record_event(self, project_root, event):
            return "ok"

    register_extension("ops", Ops())
    assert get_extension("ops").record_event("p", {}) == "ok"


def test_rejects_unknown_and_wrong_impl():
    with pytest.raises(ValueError):
        register_extension("nope", object())
    with pytest.raises(TypeError):
        register_extension("ops", object())


@verifies("COM-638", note="@implements COM-639")
def test_attribution_skills_priors_provider_defaults_without_plugin():
    """"""
    from src.extensions import get_extension, reset_extensions

    reset_extensions()
    for point, call in (
        ("attribution", lambda e: e.attribute("/p", {})),
        ("skills_memory", lambda e: e.recall("/p", "coder")),
        ("stats_priors", lambda e: e.priors("/p", "k")),
        ("provider_selection", lambda e: e.decide("/p", "coder")),
    ):
        assert call(get_extension(point)) is None
