"""A config file the release step refuses is refused at start, with the same text journalled."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.config import release_config_check as check
from src.tracing import implements_module

implements_module("COM-877")


def test_clean_project_is_not_refused(tmp_path: Path) -> None:
    (tmp_path / "local.yaml").write_text("{}\n", encoding="utf-8")
    assert check.config_refusals(tmp_path) == []
    check.refuse_unloadable_config(tmp_path, process="server")


def test_refusal_is_raised_and_journalled_with_same_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "local.yaml").write_text("a: [unclosed\n", encoding="utf-8")
    refusals = check.config_refusals(tmp_path)
    assert refusals and refusals[0].startswith("local.yaml: ")
    events: list[tuple] = []
    monkeypatch.setattr(
        "src.tracing.emit_op_event", lambda *a, **kw: events.append((a, kw))
    )
    with pytest.raises(check.ConfigRefusedError) as raised:
        check.refuse_unloadable_config(tmp_path, process="execution_loop")
    assert str(raised.value) == "\n".join(refusals)
    ((args, kwargs),) = events
    assert args[0] == check.CONFIG_REFUSED_KIND
    assert args[3]["refusal"] == str(raised.value)
    assert args[3]["process"] == "execution_loop"
