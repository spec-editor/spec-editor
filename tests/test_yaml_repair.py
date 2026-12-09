"""Lenient YAML for model output (live failures on 2026-09-19: unquoted colons)."""

from __future__ import annotations

import pytest
import yaml

from src.utils.yaml_repair import repair_yaml_text, safe_load_lenient

_BROKEN = """\
intent: \u0418\u0442\u043e\u0433 \u0437\u0430\u043a\u0430\u0437\u0430: \u043f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u0442\u044c \u0441\u0443\u043c\u043c\u0443 \u0441\u043e \u0441\u043a\u0438\u0434\u043a\u043e\u0439
affected: [WID-007]
new_requirements:
  - aspect: user_interface
    element_type: widget
    title: \u0418\u0442\u043e\u0433 \u0441\u043e \u0441\u043a\u0438\u0434\u043a\u043e\u0439
    content: \u0412\u0438\u0434\u0436\u0435\u0442 \u0434\u043e\u043b\u0436\u0435\u043d \u043f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u0442\u044c \u0438\u0442\u043e\u0433: \u0438\u0442\u043e\u0433 = \u0441\u0443\u043c\u043c\u0430 - \u0441\u043a\u0438\u0434\u043a\u0430. \u0422\u043e\u0447\u043a\u0430.
acceptance:
  - title: \u041f\u0440\u043e\u0432\u0435\u0440\u043a\u0430
    kind: judge
    judge_prompt: \u041f\u0440\u043e\u0432\u0435\u0440\u044c\u0442\u0435 \u0432\u0438\u0434\u0436\u0435\u0442: \u0441\u0443\u043c\u043c\u0430 \u043c\u0435\u043d\u044c\u0448\u0435 \u043f\u043e\u043b\u043d\u043e\u0439.
    expected: ok
open_questions: []
"""


def test_strict_parse_fails_but_lenient_succeeds() -> None:
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(_BROKEN)
    doc = safe_load_lenient(_BROKEN)
    assert (
        doc["intent"]
        == "\u0418\u0442\u043e\u0433 \u0437\u0430\u043a\u0430\u0437\u0430: \u043f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u0442\u044c \u0441\u0443\u043c\u043c\u0443 \u0441\u043e \u0441\u043a\u0438\u0434\u043a\u043e\u0439"
    )
    assert doc["affected"] == ["WID-007"]
    assert doc["new_requirements"][0]["content"].startswith(
        "\u0412\u0438\u0434\u0436\u0435\u0442 \u0434\u043e\u043b\u0436\u0435\u043d \u043f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u0442\u044c \u0438\u0442\u043e\u0433: \u0438\u0442\u043e\u0433 = "
    )
    assert (
        doc["acceptance"][0]["judge_prompt"]
        == "\u041f\u0440\u043e\u0432\u0435\u0440\u044c\u0442\u0435 \u0432\u0438\u0434\u0436\u0435\u0442: \u0441\u0443\u043c\u043c\u0430 \u043c\u0435\u043d\u044c\u0448\u0435 \u043f\u043e\u043b\u043d\u043e\u0439."
    )
    assert doc["open_questions"] == []


def test_valid_yaml_is_untouched() -> None:
    text = 'a: 1\nb: "x: y"\nc:\n  - d: [1, 2]\n'
    assert safe_load_lenient(text) == yaml.safe_load(text)
    assert repair_yaml_text(text) == text


def test_quotes_and_backslashes_are_escaped() -> None:
    text = 'k: say "hi": now \\ done\n'
    assert safe_load_lenient(text) == {"k": 'say "hi": now \\ done'}


def test_structural_errors_raise_the_original_error() -> None:
    text = "a:\n  - b\n c: 1\n"  # bad indentation, no scalar to quote
    with pytest.raises(yaml.YAMLError):
        safe_load_lenient(text)
