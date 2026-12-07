"""The listening process: records the microphone and cuts it into utterances. Started by
`handsfree.HandsFree` only while Hands-free is on; off means this process is gone and nothing records.

It never writes audio anywhere but its stdout (the core's pipe), and it logs nothing about what it hears.
Protocol: one JSON line when ready, then one JSON line per event: {"event": "speech"} when speech starts,
then {"event": "utterance", "bytes": N} followed by N bytes of 16 kHz mono s16 PCM, or {"event": "dropped", "ms": M}
for a noise too short to be speech (M: how long it was in ms, measured as an utterance's PCM would be); {"event": "end"} when the recorder stops. A {"mode": "normal" | "music" |
"raised"} line on stdin sets what counts as speech (music plays; NOVA is speaking). While a {"diag": true} line
is in force (until {"diag": false}) it also sends {"event": "ignored", ...}: counts only (`Ignored`), never audio.
After SILENT_S seconds of frames whose samples are all the same (a dead microphone, not a quiet room) it sends
{"event": "silent"} once, and {"event": "live"} once when a frame is not flat again.
Usage: python -m nova.listenworker <silence_ms> [<sensitivity>] -- <record command ...>
(`sensitivity`: the detector's chance a frame needs to start speech while listening normally, [voice] sensitivity)
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
from collections import deque

RATE = 16000
FRAME = 512  # samples the detector takes at a time (32 ms)
CONTEXT = 64  # samples of the frame before, which the detector wants in front of each frame
MIN_SPEECH_MS = 300
MAX_UTTERANCE_S = 30
MUSIC_PIECE_S = 6  # while music plays an utterance is cut here, so a wake phrase is not held up by singing
OVERLAP_FRAMES = 16  # 512 ms of a cut piece that the next one starts with: a phrase on the cut is whole in one
LEAD_FRAMES = 8  # kept from before the first speech frame, so a soft first sound is not cut off
# (chance of speech a frame needs, level in dBFS speech must start at): normally, while music plays (the
# bar must not depend on how loud the speakers are: muted, the user's voice must still start a piece), and
# while NOVA speaks (its own voice must not count)
NORMAL = (0.3, -60.0)  # 0.3: speech from across a room (echo blurs it) scores 0.33-0.42, noises 0.00
MUSIC = (0.6, -50.0)
RAISED = (0.8, -30.0)
MODES = {"normal": NORMAL, "music": MUSIC, "raised": RAISED}
STAY = 0.15  # once speech has started, a frame this much below the bar still counts, at any level
# diagnostics only: a stretch this loud and long that started no utterance is reported, at most once a second
LOUD_DB, IGNORED_MS, IGNORED_GAP_S = -45.0, 300, 1.0
SILENT_S = 3  # of frames with every sample the same: the microphone delivers digital silence
CLIP = 10 ** (-0.5 / 20)  # a sample at or above -0.5 dBFS is clipped


class Segmenter:
    """Cuts a stream of frames into utterances: one starts on a speech frame and ends after `silence_ms`
    without one (or at MAX_UTTERANCE_S); under MIN_SPEECH_MS from its first to its last speech frame it
    was only a noise. `music`: cut at MUSIC_PIECE_S instead, and the next piece starts with the cut one's
    last OVERLAP_FRAMES."""

    def __init__(self, silence_ms: int):
        self.silence_frames = math.ceil(silence_ms * RATE / 1000 / FRAME)
        self.max_frames = MAX_UTTERANCE_S * RATE // FRAME
        self.lead: deque[bytes] = deque(maxlen=LEAD_FRAMES)
        self.frames: list[bytes] | None = None  # None between utterances
        self.led = 0  # how many of them came before the first speech frame
        self.spoken = self.quiet = 0  # frames from the first to the last speech frame; quiet ones since
        self.music = False

    def feed(self, frame: bytes, speech: bool) -> tuple | None:
        """("speech",) when an utterance starts; ("utterance", pcm) or ("dropped", ms) when it ends."""
        if self.frames is None:
            if not speech:
                if self.lead.maxlen != LEAD_FRAMES:  # the overlap of a cut is only for speech that goes on
                    self.lead = deque(self.lead, maxlen=LEAD_FRAMES)
                self.lead.append(frame)
                return None
            self.led = len(self.lead)
            self.frames = [*self.lead, frame]
            self.lead = deque(maxlen=LEAD_FRAMES)
            self.spoken, self.quiet = 1, 0
            return ("speech",)
        self.frames.append(frame)
        self.quiet = 0 if speech else self.quiet + 1
        if speech:
            self.spoken = len(self.frames) - self.led
        if self.music and len(self.frames) >= MUSIC_PIECE_S * RATE // FRAME:
            tail = self.frames[-OVERLAP_FRAMES:]
            event = self.end()
            self.lead = deque(tail, maxlen=max(LEAD_FRAMES, OVERLAP_FRAMES))  # back to LEAD_FRAMES at the next start
            return event
        if self.quiet >= self.silence_frames or len(self.frames) >= self.max_frames:
            return self.end()
        return None

    def end(self) -> tuple | None:
        frames, self.frames = self.frames, None
        if frames is None:
            return None
        if self.spoken * FRAME * 1000 < MIN_SPEECH_MS * RATE:
            return ("dropped", len(frames) * FRAME * 1000 // RATE)
        return ("utterance", b"".join(frames))


class Ignored:
    """Diagnostics, fed each frame only while they are on: a stretch of frames at LOUD_DB or more that started
    no utterance, because the detector's chance or the level stayed below the mode's bar. Its event holds
    counts only: length, mean and peak dBFS, the share of clipped samples, the highest chance, the bar."""

    def __init__(self):
        self.frame = 0  # frames fed: the clock of the once-a-second limit
        self.sent = -math.inf
        self._clear()

    def _clear(self) -> None:
        self.frames, self.power, self.peak, self.clipped, self.chance = 0, 0.0, 0.0, 0, 0.0

    def feed(self, samples, loud: float, chance: float, spoke: bool, mode: str, modes: dict = MODES) -> dict | None:
        """`samples` as floats in -1..1; `spoke`: the frame is in an utterance or starts one."""
        self.frame += 1
        if loud >= LOUD_DB and not spoke and self.frames < MAX_UTTERANCE_S * RATE // FRAME:
            self.frames += 1
            self.power += 10 ** (loud / 10)
            self.peak = max(self.peak, float(abs(samples).max()))
            self.clipped += int((abs(samples) >= CLIP).sum())
            self.chance = max(self.chance, float(chance))
            return None
        frames, power, peak, clipped, best = self.frames, self.power, self.peak, self.clipped, self.chance
        self._clear()
        if spoke or frames * FRAME * 1000 < IGNORED_MS * RATE or (self.frame - self.sent) * FRAME < IGNORED_GAP_S * RATE:
            return None  # it started an utterance (then it is reported as one), too short, or too soon
        self.sent = self.frame
        bar, level = modes[mode]
        return {"event": "ignored", "ms": frames * FRAME * 1000 // RATE, "mode": mode,
                "mean": round(10 * math.log10(power / frames), 1), "peak": round(20 * math.log10(max(peak, 1e-6)), 1),
                "clipped": round(clipped / (frames * FRAME), 3), "chance": round(best, 2),
                "bar": {"chance": bar, "level": level}}


def main(argv: list[str]) -> int:
    # the protocol owns a private copy of stdout; anything a library prints goes to stderr
    proto = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr

    def send(event: dict, pcm: bytes = b"") -> None:
        proto.write(json.dumps(event).encode() + b"\n" + pcm)

    split = argv.index("--") if "--" in argv else 1
    head, record = argv[:split], argv[split + 1:]
    try:
        modes = {**MODES, "normal": (float(head[1]), NORMAL[1])} if len(head) > 1 else MODES
        if not STAY < modes["normal"][0] < 1:  # inside an utterance the bar is this minus STAY: it must stay above 0
            raise ValueError(f"sensitivity must be between {STAY} and 1, got {head[1]}")
        import numpy
        from faster_whisper.vad import get_vad_model  # the silero detector that ships with faster-whisper

        detector = get_vad_model().session
        recorder = subprocess.Popen(record, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
    except Exception as exc:  # noqa: BLE001 - whatever went wrong goes to the core as text
        send({"ready": False, "error": f"{type(exc).__name__}: {exc}"})
        return 1
    send({"ready": True})
    mode, diag, ignored = ["normal"], [False], [Ignored()]

    def control() -> None:
        for line in sys.stdin:
            try:
                said = json.loads(line)
                if (wanted := said.get("mode")) in MODES:
                    mode[0] = wanted
                if isinstance(said.get("diag"), bool):
                    diag[0], ignored[0] = said["diag"], Ignored()  # a new session starts no stretch half-way
            except (ValueError, AttributeError):
                pass
        recorder.kill()  # stdin closed: the core is gone, and nothing may go on recording

    threading.Thread(target=control, daemon=True).start()
    segmenter = Segmenter(int(head[0]))
    flat, silent = 0, False  # frames in a row whose samples are all the same; whether "silent" was sent
    h = c = numpy.zeros((1, 1, 128), numpy.float32)
    context = numpy.zeros(CONTEXT, numpy.float32)
    try:
        while len(frame := recorder.stdout.read(FRAME * 2)) == FRAME * 2:
            samples = numpy.frombuffer(frame, numpy.int16).astype(numpy.float32) / 32768
            out, h, c = detector.run(None, {"input": numpy.concatenate([context, samples])[None, :], "h": h, "c": c})
            context = samples[-CONTEXT:]
            flat = flat + 1 if samples.min() == samples.max() else 0
            if flat * FRAME >= SILENT_S * RATE and not silent:
                silent = True
                send({"event": "silent"})
            elif flat == 0 and silent:
                silent = False
                send({"event": "live"})
            chance, level = modes[mode[0]]
            segmenter.music = mode[0] == "music"
            inside = segmenter.frames is not None
            if inside:
                chance, level = chance - STAY, -math.inf
            loud = 10 * math.log10(max(float(numpy.mean(samples * samples)), 1e-12))
            event = segmenter.feed(frame, bool(out[0] >= chance) and loud >= level)
            if diag[0] and (stretch := ignored[0].feed(samples, loud, out[0].item(), inside or event == ("speech",),
                                                       mode[0], modes)):
                send(stretch)
            if event and event[0] == "utterance":
                send({"event": "utterance", "bytes": len(event[1])}, event[1])
            elif event:
                send({"event": event[0], **({"ms": event[1]} if event[0] == "dropped" else {})})
        last = segmenter.end()
        if last and last[0] == "utterance":
            send({"event": "utterance", "bytes": len(last[1])}, last[1])
        send({"event": "end"})
    except BrokenPipeError:
        pass
    finally:
        recorder.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
