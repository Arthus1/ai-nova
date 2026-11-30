"""Voice, on demand: the core talks to a speech worker process (voiceworker.py) that exists only
while voice is on, so the models cost nothing when it is off. This module never imports them."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

from .config import Config

START_TIMEOUT_S = 600  # the first start downloads ~0.6 GB
REQUEST_TIMEOUT_S = 120


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # the worker leads its own session (start_new_session)
    except (ProcessLookupError, PermissionError):
        pass


class VoiceError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class Voice:
    def __init__(self, cfg: Config, command: list[str] | None = None):
        self.cfg = cfg
        self._command = command  # tests pass a fake worker
        self.state = "off"
        self.detail = ""
        self._proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()  # one request at a time
        self._boot_task: asyncio.Task | None = None

    @property
    def command(self) -> list[str]:
        """The worker's command line, with the voices chosen in Settings at the moment it starts."""
        if self._command:
            return self._command
        from . import voices
        return [sys.executable, "-m", "nova.voiceworker", str(self.cfg.voice_dir), self.cfg.voice_model,
                voices.path(self.cfg)]

    async def start(self) -> None:
        if self.state == "ready":
            return
        if self._boot_task is None or self._boot_task.done():
            self._boot_task = asyncio.create_task(self._boot())
        await self._boot_task  # a second start() waits for the one in flight

    async def _boot(self) -> None:
        self.cfg.voice_dir.mkdir(parents=True, exist_ok=True)
        self.state, self.detail = "starting", ""
        try:
            with (self.cfg.voice_dir / "worker.log").open("ab") as log:
                proc = await asyncio.create_subprocess_exec(
                    *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=log,
                    start_new_session=True)
        except BaseException as exc:  # a missing python, an unwritable folder: never stay "starting"
            if self.state == "starting":
                self.state, self.detail = ("off", "") if isinstance(exc, asyncio.CancelledError) else (
                    "error", f"the voice worker could not start: {type(exc).__name__}")
            raise
        if self.state != "starting":  # stop() ran while it was being spawned
            _kill(proc)
            await proc.wait()
            return
        self._proc = proc
        try:
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), START_TIMEOUT_S)
                answer = json.loads(line) if line else {"ready": False, "error": "the worker exited before it was ready"}
            except asyncio.TimeoutError:
                answer = {"ready": False, "error": "the worker did not get ready in time"}
            except ValueError:
                answer = {"ready": False, "error": "the worker said something unreadable"}
            if self._proc is not proc:  # stop() ended this worker meanwhile and set the state
                _kill(proc)
                return
            if answer.get("ready"):
                self.state = "ready"
                return
            self._proc = None
            _kill(proc)
            await proc.wait()
            self.state, self.detail = "error", str(answer.get("error") or "the worker did not start")
        except BaseException as exc:  # includes CancelledError: never stay "starting"
            _kill(proc)
            if self._proc is proc:
                self._proc = None
                self.state = "off" if isinstance(exc, asyncio.CancelledError) else "error"
                self.detail = "" if self.state == "off" else f"{type(exc).__name__}: {exc}"
            raise

    async def stop(self) -> None:
        """Ends the worker at once, even while it is still starting."""
        proc, self._proc = self._proc, None
        self.state, self.detail = "off", ""
        self._boot_task = None  # the next start() boots afresh instead of waiting for this one to wind down
        if proc is None:
            return
        if proc.returncode is None and self._boot_task is not None and self._boot_task.done():
            try:  # a ready worker gets a moment to leave on its own
                proc.stdin.close()
                await asyncio.wait_for(proc.wait(), 5)
            except (asyncio.TimeoutError, OSError):
                pass
        _kill(proc)  # the whole group: ffmpeg children never outlive the worker
        await proc.wait()

    async def _ask(self, request: dict) -> dict:
        if self.state != "ready" or self._proc is None:
            raise VoiceError("Voice is off.", 409)
        async with self._lock:
            proc = self._proc
            if self.state != "ready" or proc is None:
                raise VoiceError("Voice is off.", 409)
            try:
                async def exchange() -> dict:
                    proc.stdin.write((json.dumps(request) + "\n").encode())
                    await proc.stdin.drain()
                    line = await proc.stdout.readline()
                    if not line:
                        raise ConnectionError("the voice worker stopped")
                    return json.loads(line)
                answer = await asyncio.wait_for(exchange(), REQUEST_TIMEOUT_S)
            except (asyncio.TimeoutError, OSError, ValueError) as exc:
                _kill(proc)
                if self._proc is proc:  # a deliberate stop() stays "off"
                    self._proc = None
                    self.state, self.detail = "error", str(exc) or type(exc).__name__
                    raise VoiceError(f"The voice worker failed: {self.detail}") from None
                raise VoiceError("Voice is off.", 409) from None
        if not answer.get("ok"):
            raise VoiceError(str(answer.get("error") or "the voice worker refused"))
        return answer

    def _tmp(self, base: Path | None = None) -> Path:
        base = base or self.cfg.voice_dir / "tmp"
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        return Path(tempfile.mkdtemp(dir=base))  # mkdtemp is 0700

    async def hear(self, audio: bytes, suffix: str, fmt: str = "webm", base: Path | None = None,
                   figures: bool = False) -> dict:
        """`base`: where the audio's temp folder is made (Hands-free keeps it in memory, never on disk).
        Always transcribed as English (the worker forces it). `figures`: also Whisper's own doubt that it was speech (`no_speech_prob`, `avg_logprob`; None without words)."""
        work = self._tmp(base)
        try:
            path = work / f"in{suffix}"
            path.write_bytes(audio)
            answer = await self._ask({"op": "hear", "path": str(path), "format": fmt})
            heard = {"text": answer["text"], "language": answer["language"], "ms": answer["ms"]}
            if figures:
                heard |= {key: answer.get(key) for key in ("no_speech_prob", "avg_logprob")}
            return heard
        finally:
            shutil.rmtree(work, ignore_errors=True)

    async def speak(self, text: str) -> bytes:
        work = self._tmp()
        try:
            path = work / "out.wav"
            await self._ask({"op": "speak", "text": text, "path": str(path)})
            return path.read_bytes()
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def status(self) -> dict:
        rss = 0
        if self._proc is not None and self._proc.returncode is None:
            try:
                for line in Path(f"/proc/{self._proc.pid}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1]) // 1024
            except (OSError, ValueError):
                pass
        return {"enabled": self.state in ("starting", "ready"), "state": self.state, "detail": self.detail,
                "model": self.cfg.voice_model, "rss_mb": rss}
