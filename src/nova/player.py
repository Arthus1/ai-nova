"""The player (hands-free design, phase 2): one `mpv` process NOVA drives over its JSON IPC socket, and a
YouTube search through `yt-dlp`. NOVA has no playback code of its own. mpv exists only between the first
"play" and "stop" (or NOVA stopping). Every answer is built from what yt-dlp and mpv really returned."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import signal
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .config import Config

SEARCH_RESULTS = 5
SEARCH_TIMEOUT_S = 20
START_TIMEOUT_S = 5   # mpv opening its socket
LOAD_TIMEOUT_S = 30   # mpv (through yt-dlp) finding and opening the stream
IPC_TIMEOUT_S = 3
RESTART_TIMEOUT_S = 2  # after the file loaded: mpv saying that playback began
SETTLE_S = 0.25       # after that: an mpv without a sound device gives up within milliseconds
QUIT_TIMEOUT_S = 3    # a leftover mpv letting go of the socket
MAX_SOCKET = 104      # bytes of socket path the real mpv was seen to take (it fails at 107)
STEP = 10
MAX_WORDS = 200       # characters of search words that reach yt-dlp
MAX_TITLE = 200
MAX_LAST = 65536      # bytes read of the saved last item
YOUTUBE = "https://www.youtube.com/"  # only one video there is ever handed to mpv
PACKAGE_MANAGERS = (("dnf", "sudo dnf install"), ("apt-get", "sudo apt install"), ("pacman", "sudo pacman -S"))


def package_line(package: str, which=shutil.which) -> str:
    """The command that installs a system package with this machine's package manager."""
    for tool, command in PACKAGE_MANAGERS:
        if which(tool):
            return f"{command} {package}"
    return f"install {package} with your package manager"


INSTALL = {"mpv": package_line("mpv"), "yt-dlp": "uv tool install yt-dlp"}
UPGRADE = "uv tool upgrade yt-dlp"
CONTROLS = ("pause", "resume", "stop", "next", "previous", "louder", "quieter", "volume", "status")
NOTHING = "Nothing is playing."


class PlayerError(Exception):
    """Why something could not be played or changed, in words for the owner."""


class _Gone(PlayerError):
    """mpv is no longer there: its process exited or its socket refuses."""


@dataclass(frozen=True)
class Did:
    answer: str
    status: str = "ok"
    changed: bool = False  # something really started, stopped or changed


def find_tool(name: str, which=shutil.which) -> str | None:
    """On PATH, or where `uv tool install` puts it (a user service's PATH may lack ~/.local/bin)."""
    local = Path.home() / ".local" / "bin" / name
    return which(name) or (str(local) if local.exists() else None)


def display_env(env) -> dict | None:
    """What must be added to `env` for a window: nothing when it already names a display, the desktop
    session's wayland socket when one is under $XDG_RUNTIME_DIR, None when no display is reachable."""
    if env.get("WAYLAND_DISPLAY") or env.get("DISPLAY"):
        return {}
    runtime = env.get("XDG_RUNTIME_DIR")
    for path in sorted(Path(runtime).glob("wayland-*")) if runtime else []:
        if path.is_socket():
            return {"WAYLAND_DISPLAY": path.name}
    return None


_ENV = ("PATH", "HOME", "LANG", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "DISPLAY", "XAUTHORITY")


def child_env(env) -> dict:
    """All that mpv and yt-dlp get of NOVA's environment: where programs, the home, the language, the
    display and the sound server are. No keys, no NOVA_* settings."""
    return {k: v for k, v in env.items() if k in _ENV or k.startswith(("LC_", "PULSE_", "PIPEWIRE_"))}


def video_url(url) -> str | None:
    """The address of one YouTube video, rebuilt from its id; None for anything else (a playlist, a
    channel, another site), which is never played."""
    if not isinstance(url, str) or not url.startswith(YOUTUBE):
        return None
    parts = urlsplit(url)
    found = parse_qs(parts.query).get("v", [""])[0] if parts.path == "/watch" else (
        parts.path[len("/shorts/"):] if parts.path.startswith("/shorts/") else "")
    return f"{YOUTUBE}watch?v={found}" if re.fullmatch(r"[\w-]{6,20}", found, re.ASCII) else None


def _title(raw) -> str:
    """One line of printable text, MAX_TITLE characters at most: the title is YouTube's, not ours."""
    kept = "".join(" " if unicodedata.category(c).startswith(("C", "Z")) else c for c in str(raw or ""))
    return " ".join(kept.split())[:MAX_TITLE].strip()


def _stopped(why) -> str:
    return f"mpv stopped right after loading ({why or 'no audio output?'}); see player/mpv.log"


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # it leads its own session: its children go with it
    except (ProcessLookupError, PermissionError):
        pass


async def search(command: list[str], words: str, count: int = SEARCH_RESULTS,
                 timeout: float = SEARCH_TIMEOUT_S, env=None) -> list[dict]:
    """YouTube's top results for `words` as [{title, url, duration}]. The words are one argument after
    `--`, behind the `ytsearchN:` prefix: whatever they contain, they are never an option or a shell line."""
    argv = [*command, "--flat-playlist", "--dump-single-json", "--no-warnings", "--",
            f"ytsearch{count}:{' '.join(words.split())[:MAX_WORDS]}"]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=child_env(os.environ if env is None else env),
            start_new_session=True)
    except OSError:
        raise PlayerError(f"yt-dlp is not installed ({INSTALL['yt-dlp']})") from None
    except ValueError:  # a NUL among the words
        raise PlayerError("those search words cannot be used") from None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        raise PlayerError(f"the search took more than {timeout:g} s") from None
    finally:
        if proc.returncode is None:
            _kill(proc)
            await proc.wait()
    if proc.returncode != 0:
        raise PlayerError(f"the search failed (yt-dlp exited with {proc.returncode}; try {UPGRADE})")
    try:
        entries = json.loads(out)["entries"]
    except (ValueError, KeyError, TypeError):
        raise PlayerError(f"the search answer could not be read (try {UPGRADE})") from None
    found = [{"title": _title(e.get("title")), "url": video_url(e.get("url")), "duration": e.get("duration")}
             for e in entries or [] if isinstance(e, dict)]
    return [item for item in found if item["title"] and item["url"]]


class Player:
    def __init__(self, cfg: Config, outbound=None, mpv: list[str] | None = None, ytdlp: list[str] | None = None,
                 env: dict | None = None):
        self.cfg = cfg
        self.outbound = outbound
        self._mpv, self._ytdlp = mpv, ytdlp  # tests pass fakes
        self._env = env                      # tests pass one; None: this process's, read when it is needed
        self._proc: asyncio.subprocess.Process | None = None
        self._window = False                 # the running mpv was started with a display
        self._lock = asyncio.Lock()          # one start, load or control at a time (never held by a search)
        self._starting: set[asyncio.Task] = set()  # plays and steps in flight: "stop" cancels them
        self._replaced: set[asyncio.Task] = set()  # those of them a newer play cancelled
        self._pending: dict[int, str | None] = {}  # each one in flight -> its title (search words) so far
        self._seq = 0
        self.results: list[dict] = []        # the last search; next and previous move through it
        self.index = 0
        self.words = ""
        self.title: str | None = None        # what mpv confirmed it loaded; None = nothing is playing
        self.last = self._read_last()        # {title, url} of the last item mpv loaded: kept after stop and restarts
        self.video = False                   # a window is showing it
        self._paused = False                 # as last heard from mpv
        self._wants_video = False
        self.volume = cfg.player_volume

    def _read_last(self) -> dict | None:
        try:
            with open(self.cfg.player_dir / "last.json") as src:
                data = json.loads(src.read(MAX_LAST))
            title, url = _title(data["title"]), video_url(data["url"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return {"title": title, "url": url} if title and url else None

    def _save_last(self) -> None:
        """Atomic and the owner's alone; a disk that refuses only means the next start forgets it."""
        folder = self.cfg.player_dir
        tmp = None
        try:
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=folder, prefix="last-", suffix=".tmp")  # 0600
            with os.fdopen(fd, "w") as out:
                json.dump(self.last, out)
            os.replace(tmp, folder / "last.json")
        except OSError:
            if tmp:
                Path(tmp).unlink(missing_ok=True)

    @property
    def _socket(self) -> Path:
        return self.cfg.player_dir / "mpv.sock"

    def _base_env(self):
        return os.environ if self._env is None else self._env

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.returncode is None

    def _note(self) -> None:
        if self.outbound is not None:  # yt-dlp and mpv open the connections; the turn still shows them
            self.outbound.note(YOUTUBE, "player.youtube")

    async def _start(self) -> None:
        folder = self.cfg.player_dir
        length = len(os.fsencode(self._socket))
        if length > MAX_SOCKET:  # mpv would only say "Could not create IPC socket" in its log
            raise PlayerError(f"the player's socket path is too long ({length} characters): use a shorter data_dir")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        folder.chmod(0o700)  # the control socket and the log are the owner's alone
        await self._quit()
        env = child_env(self._base_env())
        display = display_env(env)
        argv = [*(self._mpv or [find_tool("mpv") or "mpv"]), "--no-config", "--idle=yes", "--quiet",
                "--msg-level=all=warn", "--no-input-terminal", "--force-window=no", "--vid=no",
                f"--volume={self.volume}", f"--input-ipc-server={self._socket}"]
        ytdlp = find_tool("yt-dlp")
        if ytdlp:  # the yt-dlp NOVA found, not whichever mpv's own PATH has (or lacks)
            argv.append(f"--script-opts=ytdl_hook-ytdl_path={ytdlp}")
        try:
            log = os.open(folder / "mpv.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.fchmod(log, 0o600)
                proc = await asyncio.create_subprocess_exec(
                    *argv, stdin=asyncio.subprocess.DEVNULL, stdout=log, stderr=log,
                    env={**env, **(display or {})}, start_new_session=True)
            finally:
                os.close(log)
        except OSError:
            raise PlayerError(f"mpv is not installed ({INSTALL['mpv']})") from None
        self._proc, self._window = proc, display is not None
        for _ in range(int(START_TIMEOUT_S / 0.05)):
            if proc.returncode is not None:
                break
            if await self._accepts():
                return
            await asyncio.sleep(0.05)
        await self._quit()
        raise PlayerError("mpv did not start (see player/mpv.log in NOVA's data folder)")

    async def _accepts(self) -> bool:
        try:
            _, writer = await asyncio.open_unix_connection(str(self._socket))
        except OSError:
            return False
        writer.close()
        return True

    async def _quit(self) -> None:
        proc, self._proc = self._proc, None
        self.title, self.video, self._paused = None, False, False
        if proc is not None:
            if proc.returncode is None:  # never signal a process id that is no longer ours
                _kill(proc)
            await proc.wait()
        elif self._socket.exists():  # an mpv that outlived a NOVA that was killed: it must not play on
            with contextlib.suppress(PlayerError):
                await self._ipc(["quit"])
            for _ in range(int(QUIT_TIMEOUT_S / 0.05)):  # gone before a new one takes the same path
                if not await self._accepts():
                    break
                await asyncio.sleep(0.05)
        self._socket.unlink(missing_ok=True)

    async def _ipc(self, *commands: list, loaded: bool = False) -> list:
        """Send the commands on one fresh connection; the data of each reply (None for a property mpv
        does not have right now). `loaded`: then wait until mpv reports that the file loaded and that
        it still plays it a moment later (with no sound device mpv loads the file, says playback began, and
        gives up at once)."""
        gone = _Gone("mpv exited")

        async def talk() -> list:
            nonlocal gone
            reader, writer = await asyncio.open_unix_connection(str(self._socket))
            try:
                data = []
                for n, command in enumerate(commands):
                    writer.write(json.dumps({"command": command, "request_id": n}).encode() + b"\n")
                    await writer.drain()
                    while True:  # events arrive on the same line stream
                        reply = json.loads(await reader.readuntil(b"\n"))
                        if reply.get("request_id") == n and "error" in reply:
                            break
                    if reply["error"] != "success" and command[0] != "get_property":
                        raise PlayerError(f"mpv refused {command[0]}: {reply['error']}")
                    data.append(reply.get("data") if reply["error"] == "success" else None)
                started = False
                deadline = None  # until the file loaded, the whole call's time limit counts
                while loaded:
                    try:
                        line = await asyncio.wait_for(
                            reader.readuntil(b"\n"), deadline and max(0.0, deadline - time.monotonic()))
                    except TimeoutError:
                        break  # no word that playback began (a slow stream): what mpv holds now decides
                    event = json.loads(line)
                    if event.get("event") == "start-file":
                        started = True  # an end-file before this one is the file that was replaced
                    elif event.get("event") == "file-loaded":
                        gone, deadline = _Gone(_stopped(None)), time.monotonic() + RESTART_TIMEOUT_S
                    elif event.get("event") == "playback-restart" and deadline:
                        deadline = time.monotonic() + SETTLE_S  # mpv says this even when the sound device failed
                    elif event.get("event") == "end-file" and started and deadline:
                        raise PlayerError(_stopped(event.get("file_error")))
                    elif event.get("event") == "end-file" and started:
                        why = event.get("file_error") or f"it ended at once: {event.get('reason')}"
                        raise PlayerError(f"mpv could not open it ({why})")
                if loaded:
                    writer.write(b'{"command": ["get_property", "idle-active"], "request_id": "held"}\n')
                    await writer.drain()
                    while True:
                        reply = json.loads(await reader.readuntil(b"\n"))
                        if reply.get("event") == "end-file" or (reply.get("request_id") == "held" and reply.get("data")):
                            raise PlayerError(_stopped(reply.get("file_error")))
                        if reply.get("request_id") == "held":
                            break
                return data
            finally:
                writer.close()
        try:
            return await asyncio.wait_for(talk(), LOAD_TIMEOUT_S if loaded else IPC_TIMEOUT_S)
        except TimeoutError:
            raise PlayerError(f"mpv did not start it within {LOAD_TIMEOUT_S} s" if loaded
                              else "mpv does not answer") from None
        except (ValueError, AttributeError, asyncio.LimitOverrunError):
            raise PlayerError("mpv said something unreadable") from None
        except (OSError, asyncio.IncompleteReadError):
            raise gone from None

    async def _load(self) -> Did:
        """Play results[index], starting mpv when needed; "Playing" is said only once mpv reported the
        file loaded. Called with the lock held."""
        item = self.results[self.index]
        try:
            if (self._wants_video and self._alive() and not self._window
                    and display_env(child_env(self._base_env())) is not None):
                await self._quit()  # it was started before the desktop session had a display
            if not self._alive():
                await self._start()
            shown = self._wants_video and self._window
            self._note()
            await self._ipc(["set_property", "options/vid", "auto" if shown else "no"],
                            ["set_property", "pause", False], ["set_property", "volume", self.volume],
                            ["loadfile", item["url"], "replace"], loaded=True)
        except (PlayerError, asyncio.CancelledError):
            # it failed, "stop" was said or the request was dropped: mpv is ended, so that whatever it was
            # still trying can never start after the answer said that nothing plays
            await self._quit()
            raise
        self.title, self.video, self._paused = item["title"], shown, False
        self.last = {"title": item["title"], "url": item["url"]}
        self._save_last()
        answer = f"Playing: {self.title}."
        if self._wants_video and not shown:
            answer += " No display is reachable from here, so it is sound only."
        return Did(answer, changed=True)

    async def _run(self, doing, shown: str | None) -> Did:
        """`doing(token)` as a task of its own, so that "stop" or a newer play can end it while it searches
        or loads. While it runs the status is "loading" with `shown`, or the title `doing` put in its place."""
        self._seq += 1
        token = self._seq
        self._pending[token] = shown
        task = asyncio.create_task(doing(token))
        self._starting.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise  # the request itself was dropped (and the task with it)
            return Did("Not played: a newer play took its place." if task in self._replaced
                       else "Stopped before it started.")
        finally:
            self._starting.discard(task)
            self._replaced.discard(task)
            self._pending.pop(token, None)

    async def play(self, words: str, video: bool = False) -> Did:
        """Search, then play the top result in place of whatever was playing or about to."""
        shown = _title(words)  # as an answer repeats them: one printable line

        async def doing(token: int) -> Did:
            try:
                self._note()
                command = self._ytdlp or [find_tool("yt-dlp") or "yt-dlp"]
                results = await search(command, words, env=self._base_env())
                if not results:
                    return Did(f"Nothing found for {shown}.")
                async with self._lock:
                    self.results, self.index, self.words, self._wants_video = results, 0, shown, video
                    self._pending[token] = results[0]["title"]
                    return await self._load()
            except PlayerError as exc:
                return Did(f"Could not play: {exc}.", "error")
        for task in self._starting:  # the later request wins, also over one that is still searching
            self._replaced.add(task)
            task.cancel()
        return await self._run(doing, shown)

    async def play_item(self, title: str, url: str, video: bool = False) -> Did:
        """Play a known item (no search) in place of whatever was playing or about to; only a YouTube video."""
        clean = video_url(url)
        if not clean:
            return Did("Could not play: that link is not a YouTube link.", "error")
        item = {"title": _title(title) or clean, "url": clean, "duration": None}

        async def doing(token: int) -> Did:
            try:
                self._note()
                async with self._lock:
                    self.results, self.index, self.words, self._wants_video = [item], 0, item["title"], video
                    self._pending[token] = item["title"]
                    return await self._load()
            except PlayerError as exc:
                return Did(f"Could not play: {exc}.", "error")
        for task in self._starting:
            self._replaced.add(task)
            task.cancel()
        return await self._run(doing, item["title"])

    async def _step(self, action: str) -> Did:
        """Next or previous among the kept results, also after the one playing has ended."""
        async def doing(token: int) -> Did:
            async with self._lock:  # the place is worked out here: two quick presses move two steps
                index = self.index + (1 if action == "next" else -1)
                if not self.results:
                    return Did(NOTHING)
                if not 0 <= index < len(self.results):
                    return Did(f"That was the {'last' if action == 'next' else 'first'} result for {self.words}.")
                self.index = index
                self._pending[token] = self.results[index]["title"]
                try:
                    return await self._load()
                except PlayerError as exc:
                    return Did(f"Could not play: {exc}.", "error")
        return await self._run(doing, self.title)

    async def _playing(self) -> bool:
        if self.title is None:
            return False
        if not self._alive():
            raise _Gone("mpv exited")
        if (await self._ipc(["get_property", "idle-active"]))[0]:
            self.title, self.video = None, False  # it played to its end
            return False
        return True

    def _known(self, state: str, position=None) -> dict:
        title = self._pending[max(self._pending)] if state == "loading" else self.title  # the latest request's
        return {"state": state, "title": title, "volume": self.volume, "video": self.video, "position": position}

    async def _status(self) -> dict:
        if not await self._playing():
            return self._known("idle")
        paused, volume, position = await self._ipc(
            ["get_property", "pause"], ["get_property", "volume"], ["get_property", "time-pos"])
        self._paused = paused is True
        if isinstance(volume, (int, float)):
            self.volume = round(volume)
        return self._known("paused" if self._paused else "playing", position)

    async def status(self) -> dict:
        """idle | loading | playing | paused. It never waits for a load, and never ends an mpv that is
        only slow to answer."""
        if self._pending:
            return self._known("loading")
        async with self._lock:
            try:
                return await self._status()
            except _Gone:
                await self._quit()
                return self._known("idle")
            except PlayerError:  # no answer in time: what was last known
                return self._known("paused" if self._paused else "playing")

    async def control(self, action: str, value: int | None = None) -> Did:
        """One of CONTROLS on what is playing; with nothing playing it says so and changes nothing."""
        if action not in CONTROLS:
            raise ValueError(f"unknown player action {action!r}")
        if action in ("next", "previous"):
            return await self._step(action)
        if action == "status" and self._pending:  # never waits for the load it is asked about
            return Did(f"Loading: {self._known('loading')['title']}.")
        starting = list(self._starting) if action == "stop" else []
        for task in starting:  # "stop" does not wait for a search or a load: it ends them
            task.cancel()
        async with self._lock:
            try:
                if starting:
                    await asyncio.gather(*starting, return_exceptions=True)
                    await self._quit()
                    self.results = []
                    return Did("Stopped.", changed=True)
                now = await self._status()
                if action == "volume" and (value is None or not 0 <= value <= 100):
                    return Did(f"The volume goes from 0 to 100; it is still {self.volume}.")
                if now["state"] == "idle":
                    if action != "volume":
                        return Did(NOTHING)
                    self.volume = value
                    return Did(f"Volume set to {value} for the next play.")
                if action == "status":
                    return Did(f"{'Paused' if now['state'] == 'paused' else 'Playing'}: {self.title}.")
                if action in ("pause", "resume"):
                    await self._ipc(["set_property", "pause", action == "pause"])
                    self._paused = action == "pause"
                    return Did("Paused." if self._paused else f"Playing: {self.title}.", changed=True)
                if action == "stop":
                    await self._quit()
                    self.results = []
                    return Did("Stopped.", changed=True)
                wanted = value if action == "volume" else self.volume + (STEP if action == "louder" else -STEP)
                wanted = max(0, min(100, wanted))
                await self._ipc(["set_property", "volume", wanted])
                self.volume = wanted
                return Did(f"Volume {wanted}.", changed=True)
            except _Gone:
                await self._quit()
                return Did("Nothing is playing: the player stopped on its own.")
            except PlayerError as exc:
                return Did(f"Could not do that: {exc}.", "error")

    async def close(self) -> None:
        """Ends mpv; called when NOVA stops, and when it starts (for one left over from a NOVA that was killed)."""
        for task in list(self._starting):
            task.cancel()
        async with self._lock:
            await self._quit()
