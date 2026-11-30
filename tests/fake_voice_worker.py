"""A stand-in for nova.voiceworker: same JSON-lines protocol, no models.

FAKE_VOICE_READY_FAIL=1 -> answers not ready and exits 1. FAKE_VOICE_CRASH=1 -> dies on the first request.
FAKE_VOICE_TEXT -> what `hear` returns (default "hello from the fake").
FAKE_VOICE_ECHO=1 -> `hear` returns the WAV's own bytes as text (fake_listener.py sends text as audio), always as
English like the real worker; "noise:" and "mumble:" prefixes give Whisper's figures for no speech and for a poor
guess, "fail-this" fails that one request, a "slow:" prefix takes half a second, and FAKE_VOICE_PATHS is a file
that gets the path of each audio file. FAKE_VOICE_ASKED -> a file that gets each hear request's keys besides path
and format (none: the worker is never told a language). FAKE_VOICE_SPOKEN -> a file that gets one line per
`speak` text, as "en: <text>".
"""

import json
import os
import sys
import time
import wave

if os.environ.get("FAKE_VOICE_READY_FAIL"):
    print(json.dumps({"ready": False, "error": "no models here"}), flush=True)
    sys.exit(1)
time.sleep(float(os.environ.get("FAKE_VOICE_SLEEP", "0")))
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    if os.environ.get("FAKE_VOICE_CRASH"):
        sys.exit(3)
    req = json.loads(line)
    if req["op"] == "hear" and os.environ.get("FAKE_VOICE_ECHO"):
        with wave.open(req["path"], "rb") as w:
            text = w.readframes(w.getnframes()).decode().strip("\0 \n")  # silence around it is padding
        if text.startswith("slow:"):  # Whisper taking its time
            time.sleep(0.5)
            text = text.removeprefix("slow:")
        if os.environ.get("FAKE_VOICE_PATHS"):
            with open(os.environ["FAKE_VOICE_PATHS"], "a") as paths:
                paths.write(req["path"] + "\n")
        if text == "fail-this":
            print(json.dumps({"ok": False, "error": "could not decode"}), flush=True)
            continue
        mark = text.split(":")[0] if text.startswith(("noise:", "mumble:")) else ""
        text = text.removeprefix(mark + ":")
        if os.environ.get("FAKE_VOICE_ASKED"):
            with open(os.environ["FAKE_VOICE_ASKED"], "a") as asked:
                asked.write(json.dumps(sorted(set(req) - {"op", "path", "format"})) + "\n")
        print(json.dumps({"ok": True, "text": text, "language": "en",
                          "no_speech_prob": 0.9 if mark == "noise" else 0.02,
                          "avg_logprob": -1.4 if mark == "mumble" else -0.3, "ms": 5}), flush=True)
    elif req["op"] == "hear":
        print(json.dumps({"ok": True, "text": os.environ.get("FAKE_VOICE_TEXT", "hello from the fake"),
                          "language": "en", "no_speech_prob": 0.02, "avg_logprob": -0.3, "ms": 5}), flush=True)
    elif req["op"] == "speak" and "fail-speak" in req["text"]:
        print(json.dumps({"ok": False, "error": "no voice for that"}), flush=True)
    elif req["op"] == "speak":
        if os.environ.get("FAKE_VOICE_SPOKEN"):
            with open(os.environ["FAKE_VOICE_SPOKEN"], "a") as spoken:
                spoken.write(f"en: {req['text']}\n")
        with wave.open(req["path"], "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\0\0" * 160)
        print(json.dumps({"ok": True, "ms": 3}), flush=True)
    else:
        print(json.dumps({"ok": False, "error": "unknown op"}), flush=True)
