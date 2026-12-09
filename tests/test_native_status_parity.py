"""Native status set comes from ElementStatus; parity names a status it does not know."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.storage.models import ElementStatus
from src.tracing import implements_module

implements_module("COM-2469")


ROOT = Path(__file__).resolve().parents[1]
pytest.importorskip("spec_editor_core")
# Load the checked-in bridge source, not a stale installed copy.
_spec = importlib.util.spec_from_file_location(
    "bridge_model_under_test",
    ROOT / "crates/se-core-py/python/spec_editor_core_bridge/model.py",
)
model = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(model)


def _native(read):
    def parse_file(path, schema="{}"):
        text = Path(path).read_text()
        status = next(
            l.split(": ")[1] for l in text.splitlines() if l.startswith("status:")
        )
        return {"summary": {"status": read(status, json.loads(schema))}}

    return SimpleNamespace(parse_file=parse_file)


def test_schema_statuses_are_the_element_status_values():
    expected = sorted(s.value for s in ElementStatus)
    assert json.loads(model.schema_json(None))["statuses"] == expected
    assert "tested" in expected


def test_parity_passes_when_native_returns_every_status(monkeypatch):
    monkeypatch.setattr(model, "spec_editor_core", _native(lambda s, schema: s))
    assert model.check_status_parity() == [s.value for s in ElementStatus]


def test_parity_names_a_status_native_reads_as_draft(monkeypatch):
    legacy = {"draft", "reviewed", "confirmed", "blocked", "deprecated"}
    monkeypatch.setattr(
        model,
        "spec_editor_core",
        _native(lambda s, schema: s if s in legacy else "draft"),
    )
    with pytest.raises(ValueError, match="'tested'.*native index gave 'draft'"):
        model.check_status_parity()


def test_parity_reports_native_refusal_with_the_value(monkeypatch):
    def read(status, schema):
        if status not in schema["statuses"] or status == "tested":
            raise ValueError(f"unknown element status {status!r}")
        return status

    monkeypatch.setattr(model, "spec_editor_core", _native(read))
    with pytest.raises(ValueError, match="'tested'.*unknown element status 'tested'"):
        model.check_status_parity()
