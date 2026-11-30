"""A stand-in for yt-dlp: prints a search answer. Started with `--fake '<json>'` before yt-dlp's own
arguments: {"out": text printed instead, "exit": code, "sleep": seconds, "seen": path of a file that gets
{"argv": the arguments after --fake, "env": the environment}}.

By default: results named after the search words; among them one from another site and a playlist, which
are never played.
"""

import json
import os
import sys
import time

fake = json.loads(sys.argv[2]) if sys.argv[1:2] == ["--fake"] else {}
argv = sys.argv[3:] if fake or sys.argv[1:2] == ["--fake"] else sys.argv[1:]
if fake.get("seen"):
    with open(fake["seen"], "w") as out:
        json.dump({"argv": argv, "env": dict(os.environ)}, out)
time.sleep(fake.get("sleep", 0))
words = argv[-1].split(":", 1)[1]
print(fake["out"] if "out" in fake else json.dumps({"entries": [
    {"id": "aaaaaaaaaa1", "title": f"{words} (first)", "url": "https://www.youtube.com/watch?v=aaaaaaaaaa1", "duration": 201.0},
    {"id": "x", "title": "elsewhere", "url": "https://example.com/watch?v=xxxxxxxxxxx", "duration": 5},
    {"id": "PL1", "title": "a playlist", "url": "https://www.youtube.com/playlist?list=PL1234567890", "duration": None},
    {"id": "bbbbbbbbbb2", "title": f"{words} (second)", "url": "https://www.youtube.com/watch?v=bbbbbbbbbb2&list=PL1", "duration": 99},
    {"id": "cccccccccc3", "title": f"{words} (third)", "url": "https://www.youtube.com/shorts/cccccccccc3", "duration": None},
]}))
sys.exit(fake.get("exit", 0))
