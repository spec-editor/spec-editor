"""Atlas speech input: recognizer selection and the ``POST /api/atlas/speech`` answer."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, cast

from src.tracing import implements, implements_module

implements_module("COM-1512")


if TYPE_CHECKING:
    import subprocess

RECOGNIZERS = ("local", "cloud", "off")
ROUTE = "/api/atlas/speech"


@implements("COM-1512")
def resolve_speech_recognizer(
    project_path: Path | str | None = None, local: dict[str, Any] | None = None
) -> str:
    """Read ``speech.recognizer`` from local.yaml: local, cloud or off."""
    if local is None:
        from src.config.layered_settings import load_settings

        local = {"speech": load_settings(project_path).get_dict("speech")}
    speech = local.get("speech")
    value = speech.get("recognizer") if isinstance(speech, dict) else None
    return (
        value
        if value in RECOGNIZERS
        else ("local" if local_model_path().is_file() else "off")
    )


@implements("COM-1512")
def serve_speech(
    audio: bytes,
    recognizer: str,
    *,
    model_installed: bool = False,
    service_running: bool = False,
    transcribe: Callable[[bytes], str] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Answer ``POST /api/atlas/speech``: ``(status, body)``.

    503 with a ``reason`` when local has no installed model or the service is
    not running, or when no recognizer is available.


    """
    if recognizer == "off":
        return 503, {"reason": "speech recognizer is off"}
    if recognizer == "local":
        if not model_installed:
            return 503, {"reason": "local speech model is not installed"}
        if not service_running:
            return 503, {"reason": "local speech service is not running"}
    if transcribe is None:
        return 503, {"reason": f"{recognizer} speech recognizer is not available"}
    return 200, {"text": transcribe(audio)}


@implements("REQ-182")
def speech_status(recognizer: str) -> dict[str, Any]:
    """Answer ``GET /api/atlas/speech/status``: the microphone checks it before any recording request."""
    if recognizer == "off":
        return {
            "engine": f"host-{recognizer}",
            "ready": False,
            "model": None,
            "maxSeconds": 60,
            "reason": "speech recognizer is off",
        }
    return {
        "engine": f"host-{recognizer}",
        "ready": True,
        "model": None,
        "maxSeconds": 60,
    }


@implements("COM-1512")
def speech_ui_state(
    recognizer: str, status: int | None = None, body: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the atlas input renders: microphone only when not off; a 503 reason falls back to text."""
    state: dict[str, Any] = {
        "microphone": recognizer != "off",
        "text_input": True,
        "notice": None,
    }
    if status == 503:
        state["microphone"] = False
        state["notice"] = (body or {}).get("reason")
    return state


@implements("COM-1512")
def proxy_cloud_speech(
    audio: bytes,
    config: dict[str, Any],
    secrets: Any,
    *,
    post: Callable[..., Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    """Forward audio to the configured cloud provider; the key comes from the secrets store.

    ``config`` is ``speech.cloud`` of local.yaml: ``provider``, ``endpoint``, ``key_secret``.
    The key is sent only to the provider and never appears in a body, reason or log.


    """
    import urllib.request

    provider, endpoint = config.get("provider"), config.get("endpoint")
    if not provider or not endpoint:
        return 503, {"reason": "cloud speech provider or endpoint is not configured"}
    key = secrets.get_secret(config.get("key_secret") or f"{provider}_speech_key")
    if not key:
        return 503, {
            "reason": f"cloud speech key for {provider} is not in the secrets store"
        }
    try:
        if post is not None:
            text = post(endpoint, audio, key)
        else:
            req = urllib.request.Request(
                endpoint,
                data=audio,
                method="POST",
                headers={
                    "Authorization": f"Bearer {key}",
                    "Content-Type": "application/octet-stream",
                },
            )
            import json

            with urllib.request.urlopen(req, timeout=30) as resp:
                text = json.loads(resp.read()).get("text", "")
    except (
        Exception
    ) as exc:  # the message may echo request details; report the type only
        return 503, {
            "reason": f"cloud speech provider {provider} failed: {type(exc).__name__}"
        }
    return 200, {"text": text}


@implements("COM-1515")
class SpeechService:
    """Lifecycle of the local ``viz-speech`` program: start when local and a model is installed, stop with the server."""

    def __init__(
        self, command: list[str], model_path: Path | str | None, recognizer: str
    ) -> None:
        self.command, self.model_path, self.recognizer = command, model_path, recognizer
        self._proc: Any = None

    @property
    def model_installed(self) -> bool:
        return self.model_path is not None and Path(self.model_path).exists()

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> bool:
        if self.recognizer != "local" or not self.model_installed or self.running:
            return self.running
        import subprocess

        self._proc = subprocess.Popen(self.command)
        return True

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()
        self._proc = None


BASE_MODEL_SHA256 = "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe"


def local_model_path() -> Path:
    import os

    return Path(
        os.environ.get("VIZ_WHISPER_MODEL")
        or Path(__file__).resolve().parent.parent
        / "plugins/atlas/.local/models/ggml-base.bin"
    )


@implements("COM-1532")
class AtlasSpeech:
    """Own the local recognizer for one HTTP server; readiness reflects its model."""

    def __init__(self, project_path: Path | None):
        import threading

        self.project_path = project_path
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._url: str | None = None

    def _ready(self) -> str:
        import json
        import os
        import select
        import subprocess

        with self._lock:
            if self._process is not None and self._process.poll() is None and self._url:
                return self._url
            self.close()
            model = local_model_path()
            if not model.is_file():
                raise RuntimeError("local speech model is not installed")
            root = Path(__file__).resolve().parent.parent
            binary = Path(
                os.environ.get("VIZ_SPEECH_BINARY")
                or root / "target/release/viz-speech"
            )
            if not binary.is_file():
                raise RuntimeError(
                    "local speech service is not installed; build viz-speech"
                )
            checksum = os.environ.get("VIZ_WHISPER_MODEL_SHA256")
            if os.environ.get("VIZ_WHISPER_MODEL") and not checksum:
                raise RuntimeError(
                    "VIZ_WHISPER_MODEL_SHA256 is required for a custom model"
                )
            self._process = subprocess.Popen(
                [
                    str(binary),
                    "--port",
                    "0",
                    "--model",
                    str(model),
                    "--model-sha256",
                    checksum or BASE_MODEL_SHA256,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
            try:
                stdout = cast(IO[str], self._process.stdout)  # set: stdout=PIPE
                if not select.select([stdout], [], [], 15)[0]:
                    raise RuntimeError("local speech service did not become ready")
                receipt = json.loads(stdout.readline())
                if receipt.get("status") != "ready":
                    raise RuntimeError("local speech service did not become ready")
                self._url = receipt["url"]
            except (ValueError, KeyError):
                self.close()
                raise RuntimeError(
                    "local speech service could not load the model"
                ) from None
            except Exception:
                self.close()
                raise
            return self._url

    def status(self) -> dict[str, Any]:
        import json
        import urllib.request

        recognizer = resolve_speech_recognizer(self.project_path)
        if recognizer != "local":
            return {**speech_status("off"), "reason": "local speech recognition is off"}
        try:
            with urllib.request.urlopen(
                self._ready() + "/api/speech/status", timeout=3
            ) as response:
                return json.load(response)
        except (OSError, RuntimeError, ValueError) as error:
            return {
                "engine": "host-local",
                "ready": False,
                "model": None,
                "maxSeconds": 30,
                "reason": str(error),
            }

    def transcribe(self, audio: bytes, language: str) -> tuple[int, dict[str, Any]]:
        import json
        import urllib.error
        import urllib.parse
        import urllib.request

        if resolve_speech_recognizer(self.project_path) != "local":
            return 503, {"reason": "local speech recognition is off"}
        try:
            request = urllib.request.Request(
                self._ready()
                + "/api/speech/transcribe?"
                + urllib.parse.urlencode({"language": language}),
                data=audio,
                headers={"Content-Type": "audio/wav"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.load(response)
                return 200, {"text": result["transcript"]}
        except urllib.error.HTTPError as error:
            try:
                reason = json.load(error).get("error", "Speech recognition failed")
            except ValueError:
                reason = "Speech recognition failed"
            return error.code, {"reason": reason}
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            return 503, {"reason": str(error)}

    def close(self) -> None:
        if self._process is not None:
            if self._process.poll() is None:
                self._process.terminate()
                try:
                    self._process.wait(timeout=5)
                except __import__("subprocess").TimeoutExpired:
                    self._process.kill()
                    self._process.wait()
            if self._process.stdout:
                self._process.stdout.close()
        self._process = None
        self._url = None
