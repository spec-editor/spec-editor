"""COM-033 — the vision call of the image analyzer is recorded like any other.

``scripts/check_llm_gateway_chokepoint.py`` knows ``complete_with_image`` is a
model call, so the analyzer sends it through the gateway instead of calling
the provider itself. These tests are what says the migration actually records:
one JSONL line per attempt under the run's role, on the answer *and* on a
provider error.


"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.export.image_analyzer import ROLE, ImageAnalyzer
from src.llm import LlmGateway
from src.providers.base import LLMResponse, LLMUsage
from src.tracing import implements_module

implements_module("COM-033")


class _VisionProvider:
    """A vision provider that answers (or fails) without a model."""

    def __init__(self, *, error: Exception | None = None) -> None:
        self._error = error
        self.calls: list[dict[str, Any]] = []

    @property
    def model(self) -> str:
        return "granite3.2-vision:2b"

    async def complete_with_image(
        self,
        messages: list[Any],
        image_data: str,
        media_type: str = "image/png",
    ) -> LLMResponse:
        self.calls.append({"image_data": image_data, "media_type": media_type})
        if self._error is not None:
            raise self._error
        return LLMResponse(
            content="A flowchart of the checkout.",
            usage=LLMUsage(prompt_tokens=11, completion_tokens=7, total_tokens=18),
        )


def _image(tmp_path: Path) -> Path:
    path = tmp_path / "diagram.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\nnot-really-an-image")
    return path


def _lines(tmp_path: Path) -> list[dict[str, Any]]:
    run_dir = tmp_path / "logs" / "llm-runs" / ROLE
    return [
        json.loads(line)
        for path in sorted(run_dir.glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


@pytest.mark.asyncio
async def test_a_vision_answer_is_one_run_log_line(tmp_path: Path) -> None:
    provider = _VisionProvider()
    analyzer = ImageAnalyzer(
        storage=None,
        provider=provider,
        gateway=LlmGateway(project_path=tmp_path),
    )

    result = await analyzer.analyze(str(_image(tmp_path)))

    assert result["description"] == "A flowchart of the checkout."
    assert result["error"] is None
    # The image really reached the provider, base64-encoded.
    assert provider.calls[0]["media_type"] == "image/png"

    lines = _lines(tmp_path)
    assert len(lines) == 1, lines
    line = lines[0]
    assert line["role"] == ROLE
    assert line["attempt"] == 1
    assert line["model"] == "granite3.2-vision:2b"
    assert line["response"] == "A flowchart of the checkout."
    assert line["usage"]["total_tokens"] == 18
    assert line["validation_errors"] == []
    assert line["prompt"]["system"] == "You analyze images and diagrams."


@pytest.mark.asyncio
async def test_a_failed_vision_call_is_recorded_too(tmp_path: Path) -> None:
    """A provider error is the attempt the run log must not be missing."""
    analyzer = ImageAnalyzer(
        storage=None,
        provider=_VisionProvider(error=RuntimeError("ollama is not running")),
        gateway=LlmGateway(project_path=tmp_path),
    )

    result = await analyzer.analyze(str(_image(tmp_path)))

    assert "ollama is not running" in result["error"]

    lines = _lines(tmp_path)
    assert len(lines) == 1, lines
    assert lines[0]["response"] is None
    assert any(
        "ollama is not running" in str(error) for error in lines[0]["validation_errors"]
    )
