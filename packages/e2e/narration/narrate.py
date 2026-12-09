#!/usr/bin/env python3
"""Voice-over for the release screencasts (REQ-284, REQ-285).

    narrate.py synth <name>           synthesize the lines of narration/<name>.yaml
    narrate.py mix <run dir> <name>   lay the voice and the music under <run dir>/<name>.mp4

`synth` writes runs/.narration-cache/<name>.json: every caption with its audio
file and its length in seconds. With SCREENCAST_NARRATION=1 the recording holds
each step at least as long as its line (demos/demo-helpers.ts). `mix` places
every line at its caption's start from <name>.recording.json, lays the music
under the voice (quieter while the voice speaks) and writes
<run dir>/voiceover/<name>.mp4 at -14 LUFS.

The ElevenLabs key comes from ELEVENLABS_API_KEY or from the file named by
ELEVENLABS_API_KEY_FILE. Lines already in the cache are not synthesized again.

@implements REQ-284 @implements REQ-285
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml

HERE = Path(__file__).resolve().parent
CACHE = HERE.parent / "runs" / ".narration-cache"
API = "https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=wav_48000"
LOUDNESS = "I=-14:TP=-1.5:LRA=11"  # the usual target of LinkedIn and YouTube
MUSIC_LUFS = -26  # music level before it ducks under the voice


def load(name: str) -> dict[str, Any]:
    spec = yaml.safe_load((HERE / f"{name}.yaml").read_text(encoding="utf-8"))
    captions = [line["caption"] for line in spec.get("lines") or []]
    if not captions:
        sys.exit(f"narrate.py: {name}.yaml has no lines")
    if len(set(captions)) != len(captions):
        sys.exit(f"narrate.py: {name}.yaml repeats a caption")
    return spec


def duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    return float(out.strip())


def api_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
    file = os.environ.get("ELEVENLABS_API_KEY_FILE")
    if not key and file:
        key = Path(file).expanduser().read_text(encoding="utf-8").strip()
    if not key:
        sys.exit("narrate.py: set ELEVENLABS_API_KEY or ELEVENLABS_API_KEY_FILE")
    return key


def speak(voice: str, body: dict[str, Any], key: str) -> bytes:
    request = urllib.request.Request(
        API.format(voice=voice), data=json.dumps(body).encode(), method="POST",
        headers={"xi-api-key": key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = error.read()[:300].decode(errors="replace")
        sys.exit(f"narrate.py: ElevenLabs refused {body['text']!r}: {error.code} {detail}")


def synth(name: str) -> Path:
    spec = load(name)
    voice, model = spec["voice"], spec["model"]
    CACHE.mkdir(parents=True, exist_ok=True)
    key = ""
    lines = []
    for line in spec["lines"]:
        body: dict[str, Any] = {"text": line["say"], "model_id": model}
        if spec.get("voice_settings"):
            body["voice_settings"] = spec["voice_settings"]
        digest = hashlib.sha256(json.dumps([voice, body], sort_keys=True).encode()).hexdigest()[:20]
        audio = CACHE / f"{digest}.wav"
        if not audio.exists():
            key = key or api_key()
            part = audio.with_suffix(".part")
            part.write_bytes(speak(voice, body, key))
            part.replace(audio)
        lines.append({"caption": line["caption"], "say": line["say"], "audio": str(audio),
                      "seconds": round(duration(audio), 3)})
    manifest = CACHE / f"{name}.json"
    manifest.write_text(json.dumps({"name": name, "voice": voice, "model": model, "lines": lines},
                                   indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(manifest)
    return manifest


def graph(spec: dict[str, Any], starts: list[float], length: float) -> tuple[list[str], str]:
    """Inputs after the video and the filter graph ending in [mix] (stereo, film length)."""
    lines = json.loads((CACHE / f"{spec['name']}.json").read_text(encoding="utf-8"))["lines"]
    inputs: list[str] = []
    parts: list[str] = []
    for i, (start, line) in enumerate(zip(starts, lines, strict=True), start=1):
        inputs += ["-i", line["audio"]]
        parts.append(f"[{i}:a]aformat=sample_rates=48000:channel_layouts=mono,"
                     f"adelay={round(start * 1000)}:all=1[l{i}]")
    n = len(lines)
    voice = ("".join(f"[l{i}]" for i in range(1, n + 1))
             + f"amix=inputs={n}:normalize=0:duration=longest,highpass=f=70,"
             + "acompressor=threshold=-21dB:ratio=3:attack=5:release=150,"
             + f"apad,atrim=0:{length:.3f},pan=stereo|c0=c0|c1=c0")
    if not spec.get("music"):
        parts.append(voice + "[mix]")
        return inputs, ";".join(parts)
    music = (HERE / spec["music"]).resolve()
    inputs += ["-stream_loop", "-1", "-i", str(music)]
    level = spec.get("music_lufs", MUSIC_LUFS)
    parts.append(voice + ",asplit=2[voice][key]")
    parts.append(f"[{n + 1}:a]aformat=sample_rates=48000:channel_layouts=stereo,atrim=0:{length:.3f},"
                 f"loudnorm=I={level}:LRA=7:TP=-3,aresample=48000,afade=t=in:d=1,"
                 f"afade=t=out:st={max(0.0, length - 2.5):.3f}:d=2.5[bed]")
    parts.append("[bed][key]sidechaincompress=threshold=0.03:ratio=6:attack=30:release=500[ducked]")
    parts.append("[voice][ducked]amix=inputs=2:normalize=0:duration=first[mix]")
    return inputs, ";".join(parts)


def mix(run: Path, name: str) -> Path:
    spec = load(name) | {"name": name}
    manifest = json.loads((CACHE / f"{name}.json").read_text(encoding="utf-8"))
    cues = json.loads((run / f"{name}.recording.json").read_text(encoding="utf-8"))["cues"]
    if [cue["text"] for cue in cues] != [line["caption"] for line in manifest["lines"]]:
        sys.exit("narrate.py: the film's captions differ from the voice-over lines; synth and record again")
    video = run / f"{name}.mp4"
    length = duration(video)
    inputs, filters = graph(spec, [cue["start"] for cue in cues], length)
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-y", "-i", str(video), *inputs]
    measure = subprocess.run(
        [*base, "-filter_complex", f"{filters};[mix]loudnorm={LOUDNESS}:print_format=json",
         "-map", "0:v", "-f", "null", "-"], check=True, capture_output=True, text=True,
    ).stderr
    found = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", measure)
    if not found:
        sys.exit("narrate.py: loudness measurement failed")
    m = json.loads(found.group(0))
    norm = (f"loudnorm={LOUDNESS}:measured_I={m['input_i']}:measured_TP={m['input_tp']}"
            f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
            f":offset={m['target_offset']}:linear=true,aresample=48000")
    out = run / "voiceover" / f"{name}.mp4"
    out.parent.mkdir(exist_ok=True)
    subprocess.run(
        [*base, "-filter_complex", f"{filters};[mix]{norm}[out]", "-map", "0:v", "-map", "[out]",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
        check=True, capture_output=True, text=True,
    )
    print(out)
    return out


def main(argv: list[str]) -> None:
    if len(argv) == 2 and argv[0] == "synth":
        synth(argv[1])
    elif len(argv) == 3 and argv[0] == "mix":
        mix(Path(argv[1]), argv[2])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
