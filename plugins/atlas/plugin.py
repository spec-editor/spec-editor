"""Atlas plugin entry point: serves the built Atlas bundle and supervises ``viz-speech``.

Independent of the Cycle plugin; found by directory-plugin discovery
(``plugins/atlas/plugin.py``).

@implements CA-020
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.hooks import PluginService, ServiceContext, SpecEditorPlugin

_ROOT = Path(__file__).resolve().parent


class _VizSpeechService:
    """Adapts :class:`src.speech.SpeechService` to the ``PluginService`` protocol."""

    name = "viz-speech"

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def start(self) -> None:
        self._inner.start()

    def stop(self) -> None:
        self._inner.stop()

    def status(self) -> dict:
        return {
            "recognizer": self._inner.recognizer,
            "model_installed": self._inner.model_installed,
            "running": self._inner.running,
        }


class AtlasPlugin(SpecEditorPlugin):
    """Atlas visualization: frontend bundle plus the local speech service.

    @implements CA-020
    @implements COM-1666
    """

    def capabilities(self) -> dict[str, Any]:
        """Declare Atlas's capabilities for ``GET /capabilities``."""
        return {
            "name": "atlas",
            "version": self._version(),
            "features": ["atlas", "speech"],
        }

    def frontend_manifest(self) -> dict[str, Any] | None:
        """Return the manifest built into ``dist-plugin``, or ``None`` if unbuilt."""
        dist_dir = self.frontend_static_dir()
        if dist_dir is None:
            return None
        import json

        try:
            built = json.loads((dist_dir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        # COM-1666: served unchanged, so sourceCommit/builtAt match what the promotion check reads.
        return built if isinstance(built, dict) else None

    def frontend_static_dir(self) -> Path | None:
        """Return ``plugins/atlas/dist-plugin`` if it exists, else ``None``."""
        dist_dir = _ROOT / "dist-plugin"
        return dist_dir if dist_dir.is_dir() else None

    def register_services(self, ctx: ServiceContext) -> list[PluginService]:
        """Provide the ``viz-speech`` service (started only for a local recognizer with a model)."""
        from src.speech import SpeechService, resolve_speech_recognizer

        recognizer = resolve_speech_recognizer(ctx.project_path)
        if recognizer != "local" or ctx.transport != "http" or not ctx.writable:
            return []
        speech = ctx.config.get("speech") if isinstance(ctx.config, dict) else None
        speech = speech if isinstance(speech, dict) else {}
        model = (
            speech.get("model_path") or _ROOT / ".local" / "models" / "ggml-base.bin"
        )
        binary = _ROOT / "target" / "release" / "viz-speech"
        command = [str(binary), "--model", str(model)]
        if speech.get("model_sha256"):
            command += ["--model-sha256", str(speech["model_sha256"])]
        return [_VizSpeechService(SpeechService(command, model, recognizer))]

    @staticmethod
    def _version() -> str:
        return "0.1.0"
