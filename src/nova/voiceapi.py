"""Voice API: one switch (the voice worker and listening for "hey NOVA"), hear (audio to text), speak (text to
audio), and what listening is doing."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from . import handsfree as hands_free
from . import voices
from .handsfree import HandsFree, HandsFreeError
from .voice import Voice, VoiceError

MAX_AUDIO = 8 * 1024 * 1024  # about 60 s of browser audio
MAX_TEXT = 2000
MAX_JSON = 64 * 1024
MAX_HEAR_BODY = MAX_AUDIO * 4 // 3 + 64 * 1024
# mime -> (file suffix, ffmpeg demuxer)
MIMES = {"audio/webm": (".webm", "webm"), "audio/ogg": (".ogg", "ogg"), "audio/wav": (".wav", "wav"),
         "audio/x-wav": (".wav", "wav"), "audio/mp4": (".m4a", "mov"), "audio/mpeg": (".mp3", "mp3")}


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


async def _body(request: Request, limit: int) -> dict | None | JSONResponse:
    """The JSON body, read only when its declared and its actual size are within `limit` (else a 413)."""
    too_big = _error(413, "That request is too large.")
    try:
        length = int(request.headers.get("content-length", ""))
    except ValueError:
        return too_big  # no length: refuse before reading
    if length > limit:
        return too_big
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            return too_big
    try:
        body = json.loads(data)
    except (ValueError, RecursionError):  # deeply nested JSON raises RecursionError
        return None
    return body if isinstance(body, dict) else None


def router(voice: Voice, handsfree: HandsFree) -> APIRouter:
    api = APIRouter()

    def status() -> dict:
        """`enabled`: the switch (it stays on while listening is in error and tries again); `state`: the voice
        worker's; `listening`: what listening on this machine's microphone is doing."""
        return {**voice.status(), "enabled": hands_free.wanted(voice.cfg), "listening": handsfree.status()}

    @api.get("/api/voice")
    async def state():
        return status()

    @api.post("/api/voice")
    async def switch(request: Request):
        """The one Voice switch, remembered across restarts: on starts the voice worker, then listening for
        "hey NOVA"; off ends both, and nothing is recorded."""
        body = await _body(request, MAX_JSON)
        if isinstance(body, JSONResponse):
            return body
        if body is None or not isinstance(body.get("enabled"), bool):
            return _error(400, 'Send {"enabled": true} or {"enabled": false}.')
        hands_free.save(voice.cfg, body["enabled"])
        if body["enabled"]:
            await handsfree.start()  # the worker first: it is up even when listening cannot start
        else:
            await handsfree.stop()
            await voice.stop()
        return status()

    @api.get("/api/voice/handsfree")
    async def listening():
        return handsfree.status()

    @api.post("/api/voice/handsfree/check")
    async def listen_check():
        """Preflight: a prepared clip goes through the listening path in place of the microphone (409 while
        Hands-free is off)."""
        try:
            return await handsfree.check()
        except (VoiceError, HandsFreeError, OSError) as exc:
            return _error(getattr(exc, "status", 502), str(exc))

    @api.get("/api/voice/handsfree/diag")
    async def diag():
        """Counts-only diagnostics of listening (handsfree.Diag): never a word of what was said, unless they
        were switched on with text by the owner (`text`: true)."""
        return handsfree.diag.status()

    @api.post("/api/voice/handsfree/diag")
    async def diag_switch(request: Request):
        """On or off; off clears the records. It also switches itself off after half an hour. `text`: true
        only together with {"enabled": true}, when that switches them on: the transcripts, for this session."""
        body = await _body(request, MAX_JSON)
        if isinstance(body, JSONResponse):
            return body
        if body is None or not isinstance(body.get("enabled"), bool) or not isinstance(body.get("text", False), bool):
            return _error(400, 'Send {"enabled": true} (with "text": true to see what was heard) or {"enabled": false}.')
        if body.get("text") and not body["enabled"]:
            return _error(400, 'Text comes only with switching diagnostics on: {"enabled": true, "text": true}.')
        handsfree.diag.switch(body["enabled"], body.get("text", False))
        handsfree.tell_diag()
        return handsfree.diag.status()

    @api.post("/api/voice/hear")
    async def hear(request: Request):
        body = await _body(request, MAX_HEAR_BODY)
        if isinstance(body, JSONResponse):
            return body
        if body is None or not isinstance(body.get("audio"), str):
            return _error(400, "Send {audio: <base64>, mime}.")
        mime = str(body.get("mime", "")).split(";")[0].strip().lower()
        if mime not in MIMES:
            return _error(415, f"Unsupported audio type; use one of: {', '.join(MIMES)}.")
        if len(body["audio"]) > MAX_AUDIO * 4 // 3 + 4:
            return _error(413, "That recording is too long (60 s at most).")
        try:
            audio = await asyncio.to_thread(base64.b64decode, body["audio"], validate=True)
        except (binascii.Error, ValueError):
            return _error(400, "The audio is not valid base64.")
        if len(audio) > MAX_AUDIO:
            return _error(413, "That recording is too long (60 s at most).")
        suffix, fmt = MIMES[mime]
        try:
            return await voice.hear(audio, suffix, fmt)
        except VoiceError as exc:
            return _error(exc.status, str(exc))

    @api.get("/api/voice/voices")
    async def voice_list():
        return {"catalog": voices.CATALOG, "chosen": voices.chosen(voice.cfg), "samples": voices.SAMPLE}

    @api.post("/api/voice/voices")
    async def voice_choose(request: Request):
        """Change the voice; a running worker restarts with it."""
        body = await _body(request, MAX_JSON)
        if isinstance(body, JSONResponse):
            return body
        changes = {k: v for k, v in (body or {}).items() if k == "en"}
        if not changes:
            return _error(400, 'Send {"en": "<voice id>"}.')
        try:
            picked = voices.save(voice.cfg, changes)
        except ValueError as exc:
            return _error(400, str(exc))
        if voice.state in ("starting", "ready"):
            listening = handsfree.status()["enabled"]
            await handsfree.stop()
            await voice.stop()
            await voice.start()  # a new voice downloads once (~63 MB), then loads in about a second
            if listening:
                await handsfree.start()
        return {"chosen": picked, "status": status()}

    @api.post("/api/voice/speak")
    async def speak(request: Request):
        body = await _body(request, MAX_JSON)
        if isinstance(body, JSONResponse):
            return body
        text = body.get("text") if body else None
        if not isinstance(text, str) or not text.strip():
            return _error(400, "Send {text}; the text may not be empty.")
        if len(text) > MAX_TEXT:
            return _error(400, f"The text is too long ({MAX_TEXT} characters at most).")
        try:
            wav = await voice.speak(text)  # an old "language" field is ignored
        except VoiceError as exc:
            return _error(exc.status, str(exc))
        return Response(wav, media_type="audio/wav")

    return api
