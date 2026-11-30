"""A stand-in for pw-play: no sound. Its first argument is a JSON object of options, the last one the file.
One line per call goes to the file `log` ("start <bytes of the file>", then "end" when it was not killed);
it "plays" for `seconds` and exits with `exit`."""

import json
import os
import sys
import time

opts = json.loads(sys.argv[1])


def log(line):
    with open(opts["log"], "a") as f:
        f.write(line + "\n")


log(f"start {os.path.getsize(sys.argv[-1])}")
time.sleep(opts.get("seconds", 0.05))
log("end")
sys.exit(opts.get("exit", 0))
