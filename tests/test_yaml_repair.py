"""Lenient YAML for model output (live failures on 2026-09-19: unquoted colons)."""

from __future__ import annotations

import pytest
import yaml

from src.utils.yaml_repair import repair_yaml_text, safe_load_lenient

_BROKEN = """\
intent: Итог заказа: показывать сумму со скидкой
affected: [WID-007]
new_requirements:
  - aspect: user_interface
    element_type: widget
    title: Итог со скидкой
    content: Виджет должен показывать итог: итог = сумма - скидка. Точка.
acceptance:
  - title: Проверка
    kind: judge
    judge_prompt: Проверьте виджет: сумма меньше полной.
    expected: ok
open_questions: []
"""


def test_strict_parse_fails_but_lenient_succeeds() -> None:
    with pytest.raises(yaml.YAMLError):
        yaml.safe_load(_BROKEN)
    doc = safe_load_lenient(_BROKEN)
    assert doc["intent"] == "Итог заказа: показывать сумму со скидкой"
    assert doc["affected"] == ["WID-007"]
    assert doc["new_requirements"][0]["content"].startswith("Виджет должен показывать итог: итог = ")
    assert doc["acceptance"][0]["judge_prompt"] == "Проверьте виджет: сумма меньше полной."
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
