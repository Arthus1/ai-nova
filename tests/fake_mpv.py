"""A stand-in for mpv: the JSON IPC lines nova.player uses, on the socket mpv would open. Plays nothing.

A URL whose id contains "broken" fails to load (end-file, reason error), "ended" ends at once (end-file,
reason eof), "slow" never loads; "noaudio" loads, says playback began and gives up (what the real mpv does
without a sound device), "dies" loads and exits, "quiet" loads and never says that playback began.
Started with `--fake '{"exit": 1}'` it exits before opening the socket, with `{"refuse_volume_over": 75}` it
refuses a louder volume. Setting the made-up property `fake-mode` to "hang"
makes it stop answering, "big" makes it answer with one enormous line. The made-up properties `fake-argv`,
`fake-env` and `fake-loaded` let a test read what this process was started with and what it was told to load.
"""

import asyncio
import json
import os
import sys

fake = json.loads(sys.argv[2]) if sys.argv[1:2] == ["--fake"] else {}
if fake.get("exit"):
    sys.exit(2)
socket_path = next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--input-ipc-server="))
props = {"idle-active": True, "pause": False, "options/vid": "no", "fake-argv": sys.argv[1:], "fake-loaded": [],
         "volume": float(next(a.split("=", 1)[1] for a in sys.argv if a.startswith("--volume="))),
         "fake-env": dict(os.environ), "fake-mode": ""}


async def serve(reader, writer):
    def send(message):
        writer.write(json.dumps(message).encode() + b"\n")

    while line := await reader.readline():
        request = json.loads(line)
        name, *args = request["command"]
        reply = {"request_id": request.get("request_id"), "error": "success"}
        events = []
        if props["fake-mode"] == "hang":
            continue
        if props["fake-mode"] == "big":
            reply["data"] = "x" * 200_000
        elif name == "get_property":
            if args[0] == "time-pos" and props["idle-active"]:
                reply["error"] = "property unavailable"
            else:
                reply["data"] = 12.5 if args[0] == "time-pos" else props[args[0]]
        elif name == "set_property":
            if args[0] == "volume" and args[1] > fake.get("refuse_volume_over", 100):
                reply["error"] = "property not found"
            else:
                props[args[0]] = args[1]
        elif name == "loadfile":
            props["fake-loaded"].append(args[0])
            if not props["idle-active"]:
                events.append({"event": "end-file", "reason": "stop"})  # the file this one replaces
            events.append({"event": "start-file"})
            props["idle-active"] = True
            if "broken" in args[0]:
                events.append({"event": "end-file", "reason": "error", "file_error": "loading failed"})
            elif "ended" in args[0]:
                events.append({"event": "end-file", "reason": "eof"})
            elif "noaudio" in args[0]:
                events += [{"event": "file-loaded"}, {"event": "playback-restart"},
                           {"event": "end-file", "reason": "error", "file_error": "audio output initialization failed"}]
            elif "slow" not in args[0]:
                props["idle-active"] = False
                events.append({"event": "file-loaded"})
                if "quiet" not in args[0]:
                    events.append({"event": "playback-restart"})
        elif name == "stop":
            props["idle-active"] = True
        elif name == "quit":
            os._exit(0)
        else:
            reply["error"] = "invalid parameter"
        send(reply)
        for event in events:
            send(event)
        await writer.drain()
        if name == "loadfile" and "dies" in args[0]:
            os._exit(1)


async def main():
    server = await asyncio.start_unix_server(serve, socket_path)
    async with server:
        await server.serve_forever()


asyncio.run(main())
