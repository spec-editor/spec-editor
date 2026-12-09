"""Analyze images (diagrams, screenshots, UI mockups) using local vision LLM.

Uses Ollama with granite3.2-vision (IBM, optimized for documents/diagrams)
running on Apple Silicon. No cloud API calls.

A vision call is a model call like any other, so it is sent through the
gateway (:class:`~src.llm.LlmGateway`) rather than by calling the provider
here: the run gets its ``run_id`` before the first attempt and every attempt
— the answer, a refusal, a provider error — becomes one line of
``logs/llm-runs/image-analyzer/<run_id>.jsonl``.

Usage:
    provider = build_ollama_provider("granite3.2-vision:2b")
    analyzer = ImageAnalyzer(storage, provider)
    result = await analyzer.analyze(image_path)
    # result = {"description": "...", "diagram_type": "flowchart", ...}


"""

import base64
from pathlib import Path

from src.config import get_logger
from src.llm import LlmGateway
from src.providers.base import LLMProvider, Message, MessageRole
from src.providers.clients import build_ollama_provider
from src.storage.adapter import StorageAdapter
from src.tracing import implements_module

implements_module("COM-033")


logger = get_logger(__name__)

#: The role this analyzer's run log is filed under.
ROLE = "image-analyzer"

_DIAGRAM_PROMPT = """Analyze this image and describe what you see.

If this is a DIAGRAM or CHART:
1. Identify the diagram type (flowchart, ER diagram, architecture, sequence, etc.)
2. Describe the main components/nodes and how they are connected
3. Extract any text labels visible in the diagram
4. Summarize what the diagram is trying to convey

If this is a UI SCREENSHOT or MOCKUP:
1. Describe the layout and key UI elements
2. Identify the purpose of this screen
3. List any visible controls, buttons, text fields

If this is a TEXT DOCUMENT:
1. Extract and transcribe the visible text
2. Summarize the content

Be specific and detailed. Extract EVERY visible label and relationship."""


class ImageAnalyzer:
    """Analyzes images using a local vision LLM via Ollama."""

    def __init__(
        self,
        storage: StorageAdapter,
        provider: LLMProvider | None = None,
        gateway: LlmGateway | None = None,
    ) -> None:
        self._storage = storage
        self._provider = provider
        self._gateway = gateway or LlmGateway()

    async def analyze(self, file_path: str) -> dict:
        """Analyze an image file and return structured description.

        Args:
            file_path: Path to image file (PNG, JPG, etc.)

        Returns:
            dict with keys: description, diagram_type, elements, error
        """
        path = Path(file_path)
        if not path.exists():
            return {"error": f"File not found: {file_path}", "description": ""}

        if self._provider is None:
            try:
                self._provider = build_ollama_provider("granite3.2-vision:2b")
            except Exception as exc:
                return {
                    "error": f"Ollama not available: {exc}",
                    "description": "",
                }

        # Read and encode image
        try:
            image_data = base64.b64encode(path.read_bytes()).decode("utf-8")
        except Exception as exc:
            return {"error": f"Cannot read image: {exc}", "description": ""}

        # Detect image type
        suffix = path.suffix.lower()
        media_type = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".bmp": "image/bmp",
        }.get(suffix, "image/png")

        messages = [
            Message(
                role=MessageRole.SYSTEM, content="You analyze images and diagrams."
            ),
            Message(
                role=MessageRole.USER,
                content=_DIAGRAM_PROMPT,
            ),
        ]

        # Add image as base64 in Ollama format
        # Ollama vision API: put image in content as {"type": "image_url", "image_url": {...}}
        # But our OllamaProvider uses the chat API directly, so we need to
        # extend the message with the image data

        try:
            with self._gateway.run(ROLE, provider=self._provider) as run:
                response = await run.complete(
                    messages,
                    method="complete_with_image",
                    image_data=image_data,
                    media_type=media_type,
                )
        except Exception as exc:
            logger.error("vision_analyze_error", error=str(exc))
            return {
                "error": f"Vision analysis failed: {exc}",
                "description": "",
            }

        return {
            "description": response.content,
            "error": None,
        }
