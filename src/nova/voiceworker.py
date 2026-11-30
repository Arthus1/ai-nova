"""The speech worker: Whisper hears, piper speaks. Started by `voice.Voice` only while voice is on.

The one module that imports faster_whisper, piper and numpy, so the core never carries them.
Protocol: one JSON line on stdout when ready, then one JSON answer per JSON request line on stdin.
Usage: python -m nova.voiceworker <voice_dir> <model> <voice_path>
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path

VOICE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0/{path}{ext}"


# Whisper is nudged toward writing the name: on one speaker's recorded clips (bin/voice-bench.py)
# 28/28 wake clips woke with it against 24/28 without, and none of 19 ordinary sentences woke either way
HOTWORDS = "NOVA"
MAX_FILE = 200 * 1024 * 1024
MAX_SECONDS = 90
FORMATS = {"webm", "ogg", "wav", "mov", "mp3"}  # ffmpeg demuxers voice.py's mime map may ask for


def fetch_voice(voice_dir: Path, path: str) -> Path:
    """The local .onnx of a piper voice, downloaded (with its .json) when missing."""
    target = voice_dir / "voices" / (path.rsplit("/", 1)[-1] + ".onnx")
    target.parent.mkdir(parents=True, exist_ok=True)
    for ext in (".onnx.json", ".onnx"):
        dest = target.with_name(target.name.removesuffix(".onnx") + ext)
        if dest.exists():
            continue
        tmp = dest.with_name(dest.name + ".part")
        try:
            with urllib.request.urlopen(VOICE_URL.format(path=path, ext=ext), timeout=60) as src, tmp.open("wb") as out:
                expected = src.headers.get("Content-Length")
                size = 0
                while chunk := src.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_FILE:
                        raise ValueError(f"{dest.name} is larger than {MAX_FILE >> 20} MB")
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size == 0 or (expected is not None and int(expected) != size):
                raise ValueError(f"{dest.name}: got {size} bytes, expected {expected or 'more than 0'}")
            os.replace(tmp, dest)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    return target


def decode(path: str, fmt: str):
    import numpy

    if fmt not in FORMATS:
        raise ValueError(f"unsupported audio format {fmt!r}")
    cap = MAX_SECONDS * 16000 * 4
    raw = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-f", fmt, "-t", str(MAX_SECONDS),
         "-i", path, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"],
        capture_output=True, check=True, timeout=60).stdout[:cap]
    return numpy.frombuffer(raw[: len(raw) // 4 * 4], numpy.float32)


def main(argv: list[str]) -> int:
    # the protocol owns a private copy of stdout; anything a library prints goes to stderr
    proto = os.fdopen(os.dup(1), "w", buffering=1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    voice_dir, model_name, en_path = Path(argv[0]), argv[1], argv[2]
    try:
        from faster_whisper import WhisperModel
        from piper import PiperVoice

        voice = PiperVoice.load(str(fetch_voice(voice_dir, en_path)))
        whisper = WhisperModel(model_name, device="cpu", compute_type="int8", download_root=str(voice_dir / "whisper"))
    except Exception as exc:  # noqa: BLE001 - whatever went wrong goes to the core as text
        print(json.dumps({"ready": False, "error": f"{type(exc).__name__}: {exc}"}), file=proto, flush=True)
        return 1
    print(json.dumps({"ready": True}), file=proto, flush=True)

    for line in sys.stdin:
        if not line.strip():
            continue
        start = time.monotonic()
        try:
            req = json.loads(line)
            if req["op"] == "hear":
                # always English: NOVA speaks English only, and Whisper's own language guess on short accented
                # clips is what turned "NOVA" into Polish "nowa"
                audio = decode(req["path"], req["format"])
                segments, info = whisper.transcribe(audio, beam_size=1, vad_filter=True, language="en",
                                                  hotwords=HOTWORDS)
                segments = list(segments)
                text = " ".join(s.text.strip() for s in segments)
                answer = {"ok": True, "text": text, "language": info.language}
                if segments:  # Whisper's own doubt, averaged: Hands-free drops what is clearly noise
                    answer["no_speech_prob"] = sum(s.no_speech_prob for s in segments) / len(segments)
                    answer["avg_logprob"] = sum(s.avg_logprob for s in segments) / len(segments)
            elif req["op"] == "speak":
                with wave.open(req["path"], "wb") as out:
                    voice.synthesize_wav(req["text"], out)
                answer = {"ok": True}
            else:
                answer = {"ok": False, "error": f"unknown op {req['op']!r}"}
        except Exception as exc:  # noqa: BLE001 - one bad request must not end the worker
            answer = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        if answer["ok"]:
            answer["ms"] = int((time.monotonic() - start) * 1000)
        print(json.dumps(answer), file=proto, flush=True)
    return 0


if __name__ == "__main__":
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    sys.exit(main(sys.argv[1:]))
