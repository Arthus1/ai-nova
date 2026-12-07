"""A stand-in for nova.listenworker: same protocol, no microphone, no detector.

Its first argument is a JSON object of options (the children get a bare environment), then the real
arguments. It follows the file `feed`: each line the test appends is one JSON step:
{"say": "text"} -> a speech event, then an utterance whose audio is the text's own bytes
(fake_voice_worker.py with FAKE_VOICE_ECHO turns it back into text); with "quiet": true it is under the raised
bar and is not heard while the last {"mode"} line was "raised"; {"speech": true} -> only the start,
{"utterance": "text"} -> only the end;
{"dropped": true} -> a noise ("ms": its length); {"ignored": ms} -> a loud stretch that started no utterance,
sent only while the last {"diag"} line was true; {"silent": true} / {"live": true} -> the microphone went flat / came back;
{"end": true} -> the recorder stopped.
Every line it gets on stdin goes to the file `log`. `fail` -> not ready.
When the record command is ffmpeg (the preflight clip), it "hears" `clip` and ends.
"""

import json
import os
import sys
import threading
import time

out = sys.stdout.buffer
opts = json.loads(sys.argv[1])


def send(event, pcm=b""):
    out.write(json.dumps(event).encode() + b"\n" + pcm)
    out.flush()


def say(text):
    pcm = text.encode()
    pcm += b" " * (len(pcm) % 2)
    send({"event": "speech"})
    send({"event": "utterance", "bytes": len(pcm)}, pcm)


if opts.get("fail"):
    send({"ready": False, "error": "no microphone here"})
    sys.exit(1)
send({"ready": True})
if opts.get("argv"):  # what the core passed before the record command
    with open(opts["argv"], "w") as f:
        json.dump(sys.argv[2:sys.argv.index("--")], f)
record = sys.argv[sys.argv.index("--") + 1:]
if record[0] == "ffmpeg":
    say(opts.get("clip", "Hey NOVA, what time is it?"))
    send({"event": "end"})
    sys.exit(0)


mode, diag = ["normal"], [False]


def control():
    for line in sys.stdin:
        mode[0] = json.loads(line).get("mode", mode[0])
        diag[0] = json.loads(line).get("diag", diag[0])
        if opts.get("log"):
            with open(opts["log"], "a") as log:
                log.write(line)
    os._exit(0)  # stdin closed: the core is gone


threading.Thread(target=control, daemon=True).start()
feed = opts["feed"]
done = 0
while True:
    try:
        with open(feed) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    for line in lines[done:]:
        step = json.loads(line)
        if "say" in step:
            if not (step.get("quiet") and mode[0] == "raised"):
                say(step["say"])
        elif "utterance" in step:  # the end of speech that an earlier {"speech": true} started
            pcm = step["utterance"].encode()
            pcm += b" " * (len(pcm) % 2)
            send({"event": "utterance", "bytes": len(pcm)}, pcm)
        elif step.get("speech"):
            send({"event": "speech"})
        elif step.get("dropped"):
            send({"event": "speech"})
            send({"event": "dropped", **({"ms": step["ms"]} if "ms" in step else {})})
        elif "ignored" in step:
            if diag[0]:
                send({"event": "ignored", "ms": step["ignored"], "mode": mode[0], "mean": -38.5, "peak": -20.0,
                      "clipped": 0.0, "chance": 0.31, "bar": {"chance": 0.5, "level": -60.0}})
        elif "silent" in step or "live" in step:
            send({"event": "silent" if "silent" in step else "live"})
        elif step.get("end"):
            send({"event": "end"})
            sys.exit(0)
    done = len(lines)
    time.sleep(0.02)
