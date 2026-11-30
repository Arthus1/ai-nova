"""A stand-in for the claude / opencode CLIs in runner tests.

Behaviour comes from the JSON file named by FAKE_AGENT_SCRIPT:
  {"lines": [...], "sleep": seconds between lines, "exit": code, "stderr": text, "hang": bool,
   "write": {"relative/path": "text"}}
Its argv and stdin are appended to FAKE_AGENT_LOG as one JSON line.
"""

import json
import os
import sys
import time

script = json.load(open(os.environ["FAKE_AGENT_SCRIPT"]))
stdin = sys.stdin.read()
with open(os.environ["FAKE_AGENT_LOG"], "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "stdin": stdin,
                          "env": {k: os.environ.get(k) for k in ("NOVA_RUN_ID", "PROMPT_FILE")},
                          "cwd": os.getcwd()}) + "\n")
for rel, text in script.get("write", {}).items():  # files the "agent" writes, relative to its cwd
    os.makedirs(os.path.dirname(rel) or ".", exist_ok=True)
    with open(rel, "w") as out:
        out.write(text)
for line in script.get("lines", []):
    print(line if isinstance(line, str) else json.dumps(line), flush=True)
    time.sleep(script.get("sleep", 0))
if script.get("stderr"):
    print(script["stderr"], file=sys.stderr, flush=True)
if script.get("hang"):
    while True:
        time.sleep(0.1)
sys.exit(script.get("exit", 0))
