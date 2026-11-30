"""Wake-phrase benchmark on your own voice: record a set of clips once, then replay them through
several Whisper setups and count what NOVA's hands-free rules would have done with each.

  uv run python bin/voice-bench.py record [--set wake|negatives]  # prompts phrase by phrase; listening paused
  uv run python bin/voice-bench.py run [--setups before,en,small.en,hotword,small.en+hotword] [--text]

Clips live in <data_dir>/voice/bench/ (0700, never committed; delete the folder to forget them). The run prints
counts and wake-form labels; --text also prints what Whisper wrote for each miss and false wake.
The clips are fixed 4 s windows, not the listener's VAD cuts: Whisper's own VAD filter trims them, as live.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import wave
from collections import Counter
from pathlib import Path

from nova import handsfree
from nova.config import load_config

CLIP_S = 4.0
# (kind, phrase, times): "wake" = a wake phrase and a sentence; "bare" = the phrase alone; "none" = not for NOVA
PROMPTS = [
    ("wake", "Hey NOVA, what time is it?", 8),
    ("wake", "OK NOVA, what time is it?", 8),
    ("wake", "NOVA, pause the music.", 4),
    ("bare", "Hey NOVA.", 5),
    ("bare", "OK NOVA.", 3),
    ("none", "I told my friend about the new version.", 2),
    ("none", "Okay, no more coffee today.", 2),
]
# ordinary speech, some of it close to the wake phrase: what a NOVA hotword must not turn into a wake
NEGATIVES = [("none", phrase, 1) for phrase in (
    "Hey, how are you doing today?", "OK, let me check the weather first.", "I know what you mean.",
    "Nobody knows where the keys are.", "Noah's ark is a very old story.", "No, I'm okay, thanks.",
    "Have you seen the new Volvo?", "Okay, no problem at all.", "Hey, nobody told me about that.",
    "Is there any more coffee?", "The innovation team meets on Monday.", "Now, what was I saying?",
    "Hey, no worries, take your time.", "I'll have a look at it later.", "OK, now play it again.",
)]
SETS = {"wake": PROMPTS, "negatives": NEGATIVES}
SETUPS = {  # name: (model, language or None for the old en/pl guess, hotwords)
    "before": ("small", None, None),
    "en": ("small", "en", None),
    "small.en": ("small.en", "en", None),
    "hotword": ("small", "en", "NOVA"),
    "small.en+hotword": ("small.en", "en", "NOVA"),
}


def bench_dir() -> Path:
    path = load_config().voice_dir / "bench"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _voice(enabled: bool) -> bool | None:
    """Switches NOVA's voice (and its listening) on or off; returns whether it was on, None if NOVA is not up."""
    import httpx
    url = f"http://127.0.0.1:{load_config().port}/api/voice"
    try:
        with httpx.Client(timeout=30, trust_env=False) as client:
            was = client.get(url).json().get("enabled")
            client.post(url, json={"enabled": enabled}).raise_for_status()
            return bool(was)
    except httpx.HTTPError:
        return None


def record(which: str) -> int:
    out = bench_dir()
    prompts = SETS[which]
    try:  # a set is added to the clips already there
        clips = json.loads((out / "clips.json").read_text())
    except (OSError, ValueError):
        clips = []
    was_on = _voice(False)
    print("NOVA's listening is paused while you record." if was_on else "NOVA is not listening.")
    n, first = len(clips), len(clips)
    try:
        total = first + sum(times for _, _, times in prompts)
        for kind, phrase, times in prompts:
            for _ in range(times):
                n += 1
                input(f"\n[{n}/{total}] Press Enter, then say:  {phrase}")
                print("  ● recording…", flush=True)
                proc = subprocess.Popen(handsfree.RECORD, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
                want, pcm = int(CLIP_S * 16000) * 2, b""
                while len(pcm) < want and (chunk := proc.stdout.read(want - len(pcm))):
                    pcm += chunk
                proc.terminate()
                proc.wait()
                name = f"{n:02d}-{kind}.wav"
                with wave.open(str(out / name), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(16000)
                    w.writeframes(pcm)
                clips.append({"file": name, "kind": kind, "phrase": phrase})
                print(f"  ✓ {len(pcm) / 32000:.1f} s")
    finally:
        (out / "clips.json").write_text(json.dumps(clips, indent=1))
        if was_on:
            _voice(True)
            print("\nNOVA's listening is back on.")
    print(f"{len(clips) - first} new clips, {len(clips)} in {out}")
    return 0


def _audio(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as w:
        pcm = w.readframes(w.getnframes())
    pcm = handsfree.PAD + pcm + handsfree.PAD  # as hands-free hands each utterance over
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _transcribe(whisper, audio, language, hotwords) -> dict:
    """As the voice worker does it: `language` None is the old guess between English and Polish."""
    segments, info = whisper.transcribe(audio, beam_size=1, vad_filter=True, language=language, hotwords=hotwords)
    lang = info.language
    if language is None:
        probs = dict(info.all_language_probs or [(lang, 1.0)])
        best = max(("en", "pl"), key=lambda one: probs.get(one, 0.0))
        if best != lang:
            lang = best
            segments, info = whisper.transcribe(audio, beam_size=1, vad_filter=True, language=best, hotwords=hotwords)
    segments = list(segments)
    answer = {"text": " ".join(s.text.strip() for s in segments).strip(), "language": lang}
    if segments:
        answer["no_speech_prob"] = sum(s.no_speech_prob for s in segments) / len(segments)
        answer["avg_logprob"] = sum(s.avg_logprob for s in segments) / len(segments)
    return answer


def _verdict(kind: str, answer: dict) -> str:
    """What hands-free would have done, in the quiet room: ok, miss or false-wake."""
    text = answer["text"]
    sentence = handsfree.wake(text)
    heard = not handsfree.noise(answer) or sentence == ""  # the phrase alone passes the noise test
    woke = heard and sentence is not None
    if kind == "none":
        return "false-wake" if woke else "ok"
    if kind == "bare":
        return "ok" if woke and sentence == "" else "miss"
    return "ok" if woke and sentence else "miss"


def run(names: list[str], text: bool) -> int:
    from faster_whisper import WhisperModel
    out = bench_dir()
    try:
        clips = json.loads((out / "clips.json").read_text())
    except (OSError, ValueError):
        print("No clips yet: run `uv run python bin/voice-bench.py record` first.")
        return 1
    audio = {c["file"]: _audio(out / c["file"]) for c in clips}
    download = load_config().voice_dir / "whisper"
    loaded: dict[str, WhisperModel] = {}
    for name in names:
        model, language, hotwords = SETUPS[name]
        if model not in loaded:
            loaded.clear()  # one model in memory at a time
            loaded[model] = WhisperModel(model, device="cpu", compute_type="int8", download_root=str(download))
        whisper = loaded[model]
        per_kind, forms, langs, shown, started = Counter(), Counter(), Counter(), [], time.monotonic()
        for clip in clips:
            answer = _transcribe(whisper, audio[clip["file"]], language, hotwords)
            verdict = _verdict(clip["kind"], answer)
            per_kind[(clip["phrase"], verdict)] += 1
            forms[handsfree.wake_form(answer["text"])[0]] += 1
            langs[answer["language"]] += 1
            if verdict != "ok" and text:
                shown.append(f"    {clip['file']} {verdict}: {answer['text']!r}")
        ms = (time.monotonic() - started) * 1000 / len(clips)
        print(f"\n== {name}  (model {model}, language {language or 'en/pl guess'}, hotwords {hotwords or '-'}; "
              f"{ms:.0f} ms a clip)")
        for kind, phrase, _ in PROMPTS + NEGATIVES:
            ok, bad = per_kind[(phrase, "ok")], per_kind[(phrase, "miss")] + per_kind[(phrase, "false-wake")]
            if ok + bad:
                label = "not woken" if kind == "none" else "woke"
                print(f"  {ok:2d}/{ok + bad:<2d} {label:9s}  {phrase}")
        print(f"  wake forms: {dict(forms.most_common())}; languages: {dict(langs)}")
        print("\n".join(shown)) if shown else None
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="voice-bench")
    sub = parser.add_subparsers(dest="cmd", required=True)
    rec = sub.add_parser("record", help="record the clips (NOVA's listening is paused meanwhile)")
    rec.add_argument("--set", default="wake", choices=list(SETS), help="which phrases (added to the clips there)")
    go = sub.add_parser("run", help="replay the clips through each Whisper setup")
    go.add_argument("--setups", default=",".join(SETUPS), help=f"comma-separated, from: {', '.join(SETUPS)}")
    go.add_argument("--text", action="store_true", help="also show what Whisper wrote for misses and false wakes")
    args = parser.parse_args(argv)
    if args.cmd == "record":
        return record(args.set)
    names = [n.strip() for n in args.setups.split(",") if n.strip()]
    unknown = [n for n in names if n not in SETUPS]
    if unknown:
        parser.error(f"unknown setup(s): {', '.join(unknown)}")
    return run(names, args.text)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
