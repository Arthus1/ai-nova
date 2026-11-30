"""A stand-in for the herdr command line. Started with `--fake '<json>'` before herdr's own arguments:
{"down": true (herdr's server_not_running answer), "sleep": seconds, "out": {"pane list": answer, …} (key = the
first two arguments; a string is printed as it is, an object with "error" goes to stderr with exit 1 as herdr
does, anything else as JSON), "seen": path of a file that gets one line {"argv": […], "env": {…}} per call, "big": n (print n bytes of "x"
and nothing else: an answer too long to pass as an argument), "state": path of a JSON file that keeps what
`tab create`, `agent start` and `agent prompt` changed, so that `pane list`, `tab list` and `agent list` show it
(it starts as the recorded lists; an answer in "out" wins and changes nothing)}.

By default every answer is the one recorded from a real herdr 0.9.5 in tests/fixtures/herdr/ (see its README).
"""

import json
import os
import sys
import time
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "herdr"
RECORDED = {"pane list": "pane_list.json", "tab list": "tab_list.json", "workspace list": "workspace_list.json",
            "agent list": "agent_list.json", "pane read": "pane_read.txt", "pane process-info": "pane_process_info.json",
            "pane split": "pane_split.json", "pane rename": "pane_rename.json", "agent prompt": "agent_prompt.json",
            "tab create": "tab_create.json", "agent start": "agent_start.json"}
LISTS = {"pane list": "panes", "tab list": "tabs", "agent list": "agents"}


def recorded(key: str):
    return json.loads((FIXTURES / RECORDED[key]).read_text())


def option(name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv[:-1] else None


def stateful(key: str):
    """herdr's answer to `key` from the state file, changing it as herdr would; None for keys it does not keep."""
    path = Path(fake["state"])
    state = json.loads(path.read_text()) if path.exists() else {
        name: recorded(listed)["result"][name] for listed, name in LISTS.items()}
    if key in LISTS:
        answer = recorded(key)
        answer["result"][LISTS[key]] = state[LISTS[key]]
        return answer
    if key == "tab create":
        n = 100 + len(state["tabs"])
        pane = {**recorded(key)["result"]["root_pane"], "pane_id": f"w1:p{n}", "tab_id": f"w1:t{n}",
                "cwd": option("--cwd"), "foreground_cwd": option("--cwd"), "workspace_id": option("--workspace") or "w1"}
        tab = {**recorded(key)["result"]["tab"], "tab_id": f"w1:t{n}", "label": option("--label") or str(n),
               "workspace_id": pane["workspace_id"]}
        state["panes"].append(pane)
        state["tabs"].append(tab)
        answer = {"id": "cli:tab:create", "result": {"root_pane": pane, "tab": tab, "type": "tab_created"}}
    elif key == "agent start":
        pane = next(p for p in state["panes"] if p["pane_id"] == option("--pane"))
        agent = {**recorded(key)["result"]["agent"], **{k: pane[k] for k in ("pane_id", "tab_id", "workspace_id", "cwd")},
                 "name": argv[2], "agent": option("--kind"), "agent_status": "idle"}
        pane.update(agent=option("--kind"), agent_status="idle")
        state["agents"].append(agent)
        answer = {"id": "cli:agent:start", "result": {"agent": agent, "argv": [option("--kind")], "type": "agent_started"}}
    elif key == "agent prompt":
        agent = next(a for a in state["agents"] if argv[2] in (a.get("name"), a["pane_id"]))
        agent["agent_status"] = "working"
        answer = {"id": "cli:agent:prompt", "result": {"agent": agent, "type": "agent_prompted"}}
    else:
        return None
    path.write_text(json.dumps(state))
    return answer


fake = json.loads(sys.argv[2]) if sys.argv[1:2] == ["--fake"] else {}
argv = sys.argv[3:] if sys.argv[1:2] == ["--fake"] else sys.argv[1:]
if fake.get("seen"):
    with open(fake["seen"], "a") as out:
        out.write(json.dumps({"argv": argv, "env": dict(os.environ)}) + "\n")
time.sleep(fake.get("sleep", 0))
if fake.get("big"):
    sys.stdout.write("x" * fake["big"])
    sys.exit(0)
if fake.get("down"):
    sys.stderr.write(json.dumps(json.loads((FIXTURES / "error_server_not_running.json").read_text())))
    sys.exit(1)
key = " ".join(argv[:2])
if key in fake.get("out", {}):
    answer = fake["out"][key]
elif fake.get("state") and (kept := stateful(key)) is not None:
    answer = kept
elif key in RECORDED:
    answer = (FIXTURES / RECORDED[key]).read_text()
elif key == "pane run":
    answer = ""  # herdr 0.9.5 prints nothing when it took the command
else:
    sys.stderr.write(f"unknown command: {key}\n")
    sys.exit(2)
if isinstance(answer, dict) and "error" in answer:
    sys.stderr.write(json.dumps(answer))
    sys.exit(1)
sys.stdout.write(answer if isinstance(answer, str) else json.dumps(answer))
