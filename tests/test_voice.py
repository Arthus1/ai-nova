import asyncio
import base64
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nova.api import create_app
from nova.config import load_config
from nova.handsfree import HandsFree
from nova.preflight import VOICE_SENTENCE, voice_check
from nova.voice import Voice, VoiceError

FAKE = [sys.executable, str(Path(__file__).parent / "fake_voice_worker.py")]


def deaf(cfg, voice):
    """Listening that can never start (no XDG_RUNTIME_DIR, so no recorder is ever spawned): Voice's one switch
    also listens, and nothing here may touch a microphone."""
    return HandsFree(cfg, voice, listener=["false"], record=["false"], play=["false"], env={"PATH": os.environ["PATH"]})


def run(coro):
    return asyncio.run(coro)


def test_config_voice_section(tmp_path):
    assert load_config(tmp_path / "none.toml").voice_enabled is False
    path = tmp_path / "n.toml"
    path.write_text('[voice]\nenabled = true\nmodel = "base"\nen = "x/en"\npl = "x/pl"\n')  # an old pl: ignored
    cfg = load_config(path)
    assert (cfg.voice_enabled, cfg.voice_model, cfg.voice_en) == (True, "base", "x/en")
    assert not hasattr(cfg, "voice_pl")
    assert cfg.voice_dir == cfg.data_dir / "voice"


def test_start_hear_speak_stop(cfg):
    async def go():
        v = Voice(cfg, FAKE)
        assert v.status()["state"] == "off" and v.status()["rss_mb"] == 0 and v.status()["enabled"] is False
        await v.start()
        assert v.status()["enabled"] is True  # on means running, whatever the config's default
        proc = v._proc
        await v.start()  # idempotent
        assert v._proc is proc
        st = v.status()
        assert st["state"] == "ready" and st["rss_mb"] > 0 and st["model"] == "small"
        heard = await v.hear(b"abc", ".webm")
        assert heard == {"text": "hello from the fake", "language": "en", "ms": 5}
        assert (await v.speak("hi"))[:4] == b"RIFF"
        assert not list((cfg.voice_dir / "tmp").iterdir())  # temp dirs are cleaned
        await v.stop()
        assert proc.returncode is not None
        assert v.status()["state"] == "off" and v.status()["rss_mb"] == 0 and v.status()["enabled"] is False
        await v.stop()  # idempotent
    run(go())


def test_request_while_off_is_409(cfg):
    with pytest.raises(VoiceError) as err:
        run(Voice(cfg, FAKE).speak("hi"))
    assert err.value.status == 409


def test_worker_crash_is_502_and_error(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_CRASH", "1")

    async def go():
        v = Voice(cfg, FAKE)
        await v.start()
        with pytest.raises(VoiceError) as err:
            await v.hear(b"x", ".wav")
        assert err.value.status == 502
        assert v.status()["state"] == "error"
        await v.stop()
    run(go())


def test_ready_failure_is_error_with_detail(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_READY_FAIL", "1")

    async def go():
        v = Voice(cfg, FAKE)
        await v.start()
        assert v.status()["state"] == "error" and "no models here" in v.status()["detail"]
    run(go())


@pytest.fixture
def client(cfg):
    voice = Voice(cfg, FAKE)
    with TestClient(create_app(cfg, voice=voice, handsfree=deaf(cfg, voice)), base_url="http://127.0.0.1:4700") as c:
        yield c


def test_api_round_trip(client):
    assert client.get("/api/voice").json()["state"] == "off"
    assert client.post("/api/voice/speak", json={"text": "hi", "language": "en"}).status_code == 409
    assert client.post("/api/voice", json={"enabled": True}).json()["state"] == "ready"
    wav = client.post("/api/voice/speak", json={"text": "hi", "language": "pl"})
    assert wav.headers["content-type"] == "audio/wav" and wav.content[:4] == b"RIFF"
    audio = base64.b64encode(wav.content).decode()
    heard = client.post("/api/voice/hear", json={"audio": audio, "mime": "audio/wav"})
    assert heard.json()["text"] == "hello from the fake"
    assert client.post("/api/voice", json={"enabled": False}).json()["state"] == "off"


def test_api_rejects_bad_input(client):
    client.post("/api/voice", json={"enabled": True})
    assert client.post("/api/voice", json={"enabled": "yes"}).status_code == 400
    assert client.post("/api/voice/speak", json={"text": "  "}).status_code == 400
    assert client.post("/api/voice/speak", json={"text": "x" * 2001}).status_code == 400
    assert client.post("/api/voice/hear", json={"audio": "not base64!!", "mime": "audio/webm"}).status_code == 400
    big = base64.b64encode(b"\0" * (8 * 1024 * 1024 + 1)).decode()
    assert client.post("/api/voice/hear", json={"audio": big, "mime": "audio/webm"}).status_code == 413


def test_shutdown_stops_worker(cfg):
    voice = Voice(cfg, FAKE)
    with TestClient(create_app(replace(cfg, voice_enabled=True), voice=voice, handsfree=deaf(cfg, voice))):
        import time
        for _ in range(100):  # startup runs in the background
            if voice.status()["state"] == "ready":
                break
            time.sleep(0.05)
        assert voice.status()["state"] == "ready"
        proc = voice._proc
    assert proc.returncode is not None and voice.status()["state"] == "off"


def test_voice_check():
    ready = {"state": "ready"}
    heard = "the finish window is nine hundred milliseconds"
    assert voice_check({"state": "off"}, None, VOICE_SENTENCE, None).status == "pass"
    assert voice_check({"state": "error", "detail": "boom"}, None, VOICE_SENTENCE, None).status == "warn"
    assert voice_check(ready, heard, VOICE_SENTENCE, None).status == "pass"
    assert voice_check(ready, "finish window nine hundred", VOICE_SENTENCE, None).status == "pass"
    assert voice_check(ready, "banana", VOICE_SENTENCE, None).status == "fail"
    assert voice_check(ready, None, VOICE_SENTENCE, "request failed").status == "fail"


def test_stop_during_slow_start_returns_quickly(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "30")

    async def go():
        import time
        v = Voice(cfg, FAKE)
        starting = asyncio.create_task(v.start())
        await asyncio.sleep(0.5)
        assert v.status()["state"] == "starting"
        t = time.monotonic()
        await v.stop()
        assert time.monotonic() - t < 3
        await asyncio.wait_for(starting, 5)
        assert v.status()["state"] == "off"
    run(go())


def test_cancelled_start_is_not_stuck_starting(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "30")

    async def go():
        v = Voice(cfg, FAKE)
        starting = asyncio.create_task(v.start())
        await asyncio.sleep(0.5)
        starting.cancel()
        await asyncio.gather(starting, return_exceptions=True)
        assert v.status()["state"] == "off" and v._proc is None
    run(go())


def test_second_start_while_starting_spawns_one(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "1")

    async def go():
        v = Voice(cfg, FAKE)
        await asyncio.gather(v.start(), v.start())
        assert v.status()["state"] == "ready"
        await v.stop()
    run(go())


def test_request_after_stop_is_409(cfg):
    async def go():
        v = Voice(cfg, FAKE)
        await v.start()
        await v.stop()
        with pytest.raises(VoiceError) as err:
            await v.hear(b"x", ".wav")
        assert err.value.status == 409 and v.status()["state"] == "off"
    run(go())


def test_oversize_and_unknown_mime(client):
    client.post("/api/voice", json={"enabled": True})
    huge = {"audio": "A" * (12 * 1024 * 1024), "mime": "audio/webm"}
    assert client.post("/api/voice/hear", json=huge).status_code == 413
    # a declared length over the cap is refused without reading the body
    r = client.post("/api/voice/speak", content=b"{}", headers={"content-type": "application/json",
                                                               "content-length": str(10 * 1024 * 1024)})
    assert r.status_code == 413
    assert client.post("/api/voice/hear", json={"audio": "AAAA", "mime": "video/mp4"}).status_code == 415
    assert client.post("/api/voice/hear", json={"audio": "AAAA"}).status_code == 415


def test_startup_does_not_wait_for_the_worker(cfg, monkeypatch):
    import time
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "30")
    voice = Voice(cfg, FAKE)
    t = time.monotonic()
    with TestClient(create_app(replace(cfg, voice_enabled=True), voice=voice, handsfree=deaf(cfg, voice))):
        assert time.monotonic() - t < 5
        assert voice.status()["state"] in ("starting", "off")
    assert voice.status()["state"] == "off" and voice._proc is None


def test_voice_check_starting():
    assert voice_check({"state": "starting"}, None, VOICE_SENTENCE, None).status == "warn"


def test_worker_import_pulls_no_speech_libs():
    import subprocess
    code = ("import sys, nova.voiceworker; "
            "bad=[m for m in ('faster_whisper','piper','numpy') if m in sys.modules]; sys.exit(1 if bad else 0)")
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


_STUB_WHISPER = """
import json, os
class _Info:
    language = "en"
    all_language_probs = None
class _Seg:
    text, no_speech_prob, avg_logprob = " Hey Nova.", 0.01, -0.2
class WhisperModel:
    def __init__(self, *args, **kwargs):
        pass
    def transcribe(self, audio, **kwargs):
        with open(os.environ["STUB_ASKED"], "a") as out:
            out.write(json.dumps(kwargs) + "\\n")
        return iter([_Seg()]), _Info()
"""
_STUB_PIPER = """
class PiperVoice:
    @staticmethod
    def load(path):
        return PiperVoice()
"""


def test_the_worker_always_hears_english_with_the_nova_hotword(tmp_path):
    # the real worker, with stand-ins for Whisper and piper: what it asks Whisper for is what decides the wake
    import subprocess
    import wave
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "faster_whisper.py").write_text(_STUB_WHISPER)
    (stubs / "piper.py").write_text(_STUB_PIPER)
    voice_dir = tmp_path / "voice"
    (voice_dir / "voices").mkdir(parents=True)
    for ext in (".onnx", ".onnx.json"):
        (voice_dir / "voices" / f"en_US-lessac-medium{ext}").write_text("x")  # nothing is downloaded
    clip = tmp_path / "in.wav"
    with wave.open(str(clip), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 1600)
    asked = tmp_path / "asked.jsonl"
    env = {**os.environ, "PYTHONPATH": f"{stubs}{os.pathsep}{os.environ.get('PYTHONPATH', '')}", "STUB_ASKED": str(asked)}
    request = json.dumps({"op": "hear", "path": str(clip), "format": "wav", "language": "pl", "among": ["en", "pl"]})
    done = subprocess.run([sys.executable, "-m", "nova.voiceworker", str(voice_dir), "small",
                           "en/en_US/lessac/medium/en_US-lessac-medium"], input=request + "\n", env=env,
                          capture_output=True, text=True, timeout=60)
    ready, answer = (json.loads(line) for line in done.stdout.splitlines())
    assert ready == {"ready": True} and answer["ok"] and answer["text"] == "Hey Nova." and answer["language"] == "en"
    (kwargs,) = [json.loads(line) for line in asked.read_text().splitlines()]  # one pass: no language guess
    assert kwargs["language"] == "en" and kwargs["hotwords"] == "NOVA"  # an old language / among is ignored


def test_the_page_may_play_spoken_answers(client):
    # the browser plays each spoken sentence from a blob: URL; without media-src it falls back to 'self' only
    csp = client.get("/api/voice").headers["content-security-policy"]
    assert "media-src 'self' blob:" in csp


def test_a_failed_spawn_is_not_left_starting(cfg):
    async def go():
        v = Voice(cfg, ["/nonexistent/voice-worker"])
        with pytest.raises(Exception):
            await v.start()
        assert v.status()["state"] == "error" and v.status()["enabled"] is False
    run(go())


def test_off_then_on_quickly_ends_on(cfg, monkeypatch):
    monkeypatch.setenv("FAKE_VOICE_SLEEP", "0.5")
    async def go():
        v = Voice(cfg, FAKE)
        first = asyncio.create_task(v.start())
        await asyncio.sleep(0.1)
        await v.stop()
        await v.start()  # must not just wait for the boot that was stopped
        assert v.status()["state"] == "ready"
        await first if not first.done() else None
        await v.stop()
    run(go())


def test_deeply_nested_json_is_a_400(client):
    body = "[" * 20000
    r = client.post("/api/voice/speak", content=body, headers={"content-type": "application/json"})
    assert r.status_code == 400
