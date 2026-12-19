"""`nova serve | runner | index | agents | module | skills | kitchen | llamacpp | password | tls | preflight | drill | voice-diag`: the command line."""

from __future__ import annotations

import argparse
import json
import os
from dataclasses import replace
from pathlib import Path

from .config import load_config


def add_user_bin(home: Path | None = None) -> None:
    """Put ~/.local/bin on PATH when it is missing. A user service started at boot, before any login, gets a
    PATH without it, and Claude Code, opencode and uv's tools install there: the runner would report them as
    not installed, and an agent it starts would not find them either."""
    local = str((home or Path.home()) / ".local" / "bin")
    parts = os.environ.get("PATH", os.defpath).split(os.pathsep)
    if local not in parts:
        os.environ["PATH"] = os.pathsep.join([*parts, local])


def _figure(value: float) -> str:
    return f"{value:.2f}".replace("0.", ".", 1)


def diag_line(rec: dict) -> str:
    """One Hands-free diagnostics record (handsfree.Diag) as one line: counts and labels only."""
    parts = [rec["at"][11:19], rec["mode"], rec["phase"], f"{rec['speech_ms'] / 1000:.1f}s"]
    level = rec["level_db"]
    if level["mean"] is not None:
        parts.append(f"{level['mean']:.0f}/{level['peak']:.0f} dB")
    if rec["language"] is not None:
        parts.append(rec["language"])
    if rec["no_speech_prob"] is not None and rec["avg_logprob"] is not None:
        parts.append(f"ns {_figure(rec['no_speech_prob'])} lp {_figure(rec['avg_logprob'])}")
    if rec["words"] is not None:
        parts.append(f"{rec['words']}w")
    if rec["wake"] != "none":
        parts.append(f"wake={rec['wake']}@{rec['wake_at']}")
    if rec["near_wake"]:
        parts.append("near-wake")
    if rec.get("vad_max") is not None:
        bar = rec["bar"]
        parts.append(f"vad {_figure(rec['vad_max'])} bar {_figure(bar['chance'])}/{bar['level']:.0f} dB")
    if (rec.get("clipped") or 0) >= 0.01:
        parts.append(f"CLIP {rec['clipped']:.0%}")
    line = "  ".join(parts) + f"  → {rec['outcome']}"
    if "text" in rec:  # diagnostics with text only
        line += f'\n    "{rec["text"]}{"…" if rec.get("text_cut") else ""}"'
    return line


def diag_summary(records: list[dict]) -> str:
    """Counts per outcome and per wake form, near misses, and the median level of what woke against what was
    dropped for want of the wake phrase."""
    from collections import Counter
    from statistics import median

    def counts(key: str) -> str:
        return ", ".join(f"{k} {n}" for k, n in Counter(r[key] for r in records).most_common()) or "none"

    def level(outcomes: tuple, woke: bool) -> str:
        found = [r["level_db"]["mean"] for r in records if r["outcome"] in outcomes
                 and (r["wake"] != "none") == woke and r["level_db"]["mean"] is not None]
        return f"{median(found):.1f} dB ({len(found)})" if found else "- (0)"

    heard = [r["clipped"] for r in records if r.get("clipped") is not None]
    loud = sum(c >= 0.01 for c in heard)
    return (f"outcomes: {counts('outcome')}\n"
            f"wake forms: {counts('wake')}; near misses: {sum(bool(r['near_wake']) for r in records)}\n"
            f"median level: woke {level(('sentence', 'woke:bare'), True)}, "
            f"dropped as no-wake {level(('dropped:no-wake',), False)}"
            + (f"\nclipped utterances: {loud} of {len(heard)} — the microphone input is too loud; lower it in "
               "the system sound settings" if loud >= 3 else ""))


def _voice_diag(base_url: str, minutes: float, text: bool = False) -> int:
    """Switches Hands-free diagnostics on, prints each new record, then switches them off and sums them up.
    `text`: with what was heard (in the core's memory only, until they stop)."""
    import contextlib
    import time

    import httpx

    url = f"{base_url}/api/voice/handsfree/diag"
    seen, records, silent = 0, [], False
    try:
        with httpx.Client(timeout=5, trust_env=False) as client:
            try:  # however it ends, Ctrl-C at any moment included, diagnostics are switched off
                client.post(url, json={"enabled": True, **({"text": True} if text else {})}).raise_for_status()
                if text:
                    print("With text: what the microphone hears in this room is shown here and kept in memory until "
                          "diagnostics stop — including other people. Nothing is saved.")
                print(f"Hands-free diagnostics for {minutes:g} min (Ctrl-C ends them). "
                      + ("Counts, labels and what was heard." if text else "Counts and labels only."))
                end = time.monotonic() + minutes * 60
                while time.monotonic() < end:
                    got = client.get(url).raise_for_status().json()
                    if not got["enabled"]:
                        print("Diagnostics were switched off.")
                        break
                    new = got["total"] - seen
                    for rec in got["records"][max(0, len(got["records"]) - new):] if new > 0 else []:
                        print(diag_line(rec), flush=True)
                        records.append(rec)
                    seen = got["total"]
                    silent = silent or bool(client.get(url.removesuffix("/diag")).json().get("silent"))
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
            finally:
                with contextlib.suppress(httpx.HTTPError):
                    client.post(url, json={"enabled": False})
    except httpx.HTTPStatusError as exc:
        print(f"The core answered {exc.response.status_code} for {url}.")
        return 1
    except (httpx.HTTPError, ValueError) as exc:
        print(f"The core does not answer at {base_url} ({type(exc).__name__}). Start it with: uv run nova serve")
        return 1
    print()
    print(diag_summary(records))
    if silent:
        from .handsfree import SILENT_WSL
        from .system import is_wsl
        print("\nthe microphone delivers silence (every sample is the same)" + (SILENT_WSL if is_wsl() else ""))
    return 0


def _minutes(text: str) -> float:
    """--minutes: a finite number from 0.1 to 30 (the core switches diagnostics off after 30)."""
    import math

    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and 0.1 <= value <= 30):
        raise argparse.ArgumentTypeError("a number of minutes from 0.1 to 30")
    return value


async def _discover_until_enter(cfg, discover):
    """Run discover with a `done` future that resolves when Enter is pressed. A daemon thread reads stdin so a
    closed browser window does not leave the process waiting for a keypress."""
    import asyncio
    import sys
    import threading

    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def read():
        if not sys.stdin.readline():
            return  # EOF (no terminal): never "done"; only a real line is Enter
        try:
            loop.call_soon_threadsafe(lambda: done.done() or done.set_result(None))
        except RuntimeError:
            pass  # the loop is already closed

    threading.Thread(target=read, daemon=True).start()
    return await discover(cfg, done=done)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nova", description="N.O.V.A. core")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the core and serve the UI")
    serve.add_argument("--port", type=int, help="override the configured port")
    sub.add_parser("runner", help="run agent jobs queued in NOVA (a separate process from serve)")
    sub.add_parser("index", help="rebuild the index and print the report")
    agt = sub.add_parser("agents", help="NOVA's hooks for Claude Code and opencode, its MCP server for every agent, jevq, the local memory agent")
    agt.add_argument("action", choices=["status", "install", "uninstall"])
    agt.add_argument("targets", nargs="*", help="claude-code, opencode, jevq, local-agent, mcp (default: all)")
    agt.add_argument("--dry-run", action="store_true", help="only show what would change")
    agt.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    mod = sub.add_parser("module", help="the optional Home and Kitchen modules: list, add, remove")
    mod.add_argument("action", nargs="?", choices=["list", "add", "remove"], default="list")
    mod.add_argument("name", nargs="?", choices=["home", "kitchen"])
    mod.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    skl = sub.add_parser("skills", help="NOVA's own skills (config/skills/): list them, or install the missing ones")
    skl.add_argument("action", nargs="?", choices=["list", "install"], default="list")
    skl.add_argument("names", nargs="*", help="only these skills (default: all)")
    skl.add_argument("--update", action="store_true", help="replace your copy of a same-named skill with the bundled one (still scanned)")
    kit = sub.add_parser("kitchen", help="the Lidl session for Monsieur Cuisine: login, status, discover, capture")
    kit.add_argument("action", choices=["login", "status", "discover", "capture"])
    llc = sub.add_parser("llamacpp", help="run a llama.cpp server for NOVA as a Podman user service: install, uninstall")
    llc.add_argument("action", choices=["install", "uninstall"])
    llc.add_argument("--model", type=Path, help="the .gguf file to serve; for a split model name the first part")
    llc.add_argument("--alias", default="local", help="the model name the server reports (default local)")
    llc.add_argument("--ctx", type=int, help="context window (default: chosen from the GPU memory)")
    llc.add_argument("--port", type=int, default=8092, help="port on 127.0.0.1 (default 8092)")
    llc.add_argument("--image", help="container image (default: the upstream Vulkan one with a GPU, else the CPU one)")
    llc.add_argument("--dry-run", action="store_true", help="only print the unit")
    sub.add_parser("password", help="set the password for signing in to NOVA from the LAN")
    sub.add_parser("tls", help="make or renew NOVA's LAN certificate and show where its CA file is")
    sub.add_parser("preflight", help="run every live check against the running core")
    sub.add_parser("drill", help="run one turn and list every connection it opened")
    diag = sub.add_parser("voice-diag", help="watch what Hands-free does with each utterance (counts only)")
    diag.add_argument("--minutes", type=_minutes, default=5, help="how long, 0.1 to 30 (default 5)")
    diag.add_argument("--with-text", action="store_true",
                      help="also show what was heard (other people's words too; in memory only, never saved; at most 10 min)")
    args = parser.parse_args(argv)
    cfg = load_config()
    base_url = f"http://{cfg.host}:{cfg.port}"

    if args.command in ("serve", "runner"):
        add_user_bin()

    if args.command == "serve":
        import uvicorn

        from .api import create_app

        if args.port:
            cfg = replace(cfg, port=args.port)
        if cfg.remote_enabled:
            import asyncio

            from . import auth, tls
            from .serve import serve_both

            if auth.has_password(cfg):
                names = tls.default_names(list(cfg.remote_names))
                files = tls.ensure(cfg, names)
                print(f"NOVA on the LAN: " + ", ".join(f"https://{n}:{cfg.remote_port}" for n in names))
                asyncio.run(serve_both(create_app(cfg, remote_names=names, jev=True), cfg, files))
                return 0
            print("[remote] is on, but no password is set: the LAN listener stays off. Run: nova password")
        uvicorn.run(create_app(cfg, jev=True), host=cfg.host, port=cfg.port, log_level="info")
        return 0

    if args.command == "llamacpp":
        import subprocess

        from . import llamacpp

        if args.action == "install" and not args.model:
            parser.error("llamacpp install needs --model")
        try:
            if args.action == "install":
                print(llamacpp.install(args.model, args.alias, args.ctx, args.port, args.image, args.dry_run))
            else:
                print(llamacpp.uninstall())
        except (ValueError, OSError, subprocess.CalledProcessError) as exc:
            print(exc)
            return 1
        return 0

    if args.command == "password":
        import getpass

        from . import auth

        first = getpass.getpass("New NOVA password (at least 10 characters): ")
        if getpass.getpass("Once more: ") != first:
            print("The two passwords differ. Nothing changed.")
            return 1
        try:
            auth.set_password(cfg, first)
        except ValueError as exc:
            print(f"{exc} Nothing changed.")
            return 1
        print("Password set. Every device signed in before has to sign in again.")
        return 0

    if args.command == "tls":
        from . import tls

        names = tls.default_names(list(cfg.remote_names))
        files = tls.ensure(cfg, names)
        print(f"Certificate for: {', '.join(names)}")
        print(f"NOVA's CA (install it once on each device as a trusted CA): {files.ca}")
        print(f"It can also be downloaded from https://<this machine>:{cfg.remote_port}/nova-ca.pem")
        return 0

    if args.command == "runner":
        import asyncio
        import signal

        from .runner import Runner, RunnerBusy

        async def run() -> None:
            runner = Runner(cfg)
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, runner.request_stop)
            print(f"NOVA runner: up to {cfg.runs_max_parallel} runs at once. "
                  "Ctrl+C drains running agents; press it again to stop them.", flush=True)
            await runner.run_forever()

        try:
            asyncio.run(run())
        except RunnerBusy as exc:
            print(exc)
            return 1
        return 0

    if args.command == "agents":
        from . import agentsetup

        paths = agentsetup.Paths.default(cfg)
        targets = args.targets or list(agentsetup.TARGETS)
        unknown = [t for t in targets if t not in agentsetup.TARGETS]
        if unknown:
            print(f"Unknown target(s): {', '.join(unknown)}. Choose from: {', '.join(agentsetup.TARGETS)}")
            return 2
        if args.action == "status":
            for name, info in agentsetup.status(paths).items():
                print(f"{name:12} {info['state']:6} {'; '.join(info['detail'])}")
            return 0
        remove = args.action == "uninstall"
        for line in agentsetup.plan(paths, targets, remove):
            print(f"  - {line}")
        if args.dry_run:
            print("Dry run: nothing was changed.")
            return 0
        if not args.yes:
            try:
                if input("Make these changes? Type yes to continue: ").strip().lower() != "yes":
                    print("Nothing was changed.")
                    return 1
            except EOFError:
                print("Nothing was changed.")
                return 1
        folder = agentsetup.apply(paths, targets, remove)
        print(f"Done. The old files are in {folder}.")
        return 0

    if args.command == "module":
        from . import modules

        return modules.run(cfg, args.action, args.name, args.yes)

    if args.command == "skills":
        from . import bundled

        unknown = [n for n in args.names if n not in bundled.names()]
        if unknown:
            print(f"Unknown skill(s): {', '.join(unknown)}. Bundled: {', '.join(bundled.names())}")
            return 2
        if args.action == "list":
            print("\n".join(bundled.listing(cfg)))
            return 0
        found = bundled.install(cfg, args.names or None, update=args.update)
        print("\n".join(o.line() for o in found))
        return 1 if any(o.failed for o in found) else 0

    if args.command == "kitchen":
        import asyncio
        from datetime import datetime

        from .kitchenauth import LoginFailedError, Session, discover, login_interactive

        if args.action == "status":
            info = Session(cfg).status()
            print(info["state"])
            if info["checked_at"]:
                print(f"checked {datetime.fromtimestamp(info['checked_at']).isoformat(timespec='seconds')}")
            return 0
        if args.action in ("discover", "capture") and not Session(cfg).has_saved():
            print("Log in first: nova kitchen login")
            return 1
        try:
            if args.action == "capture":
                from .kitchencapture import capture

                print("Recording up to 6 read-only calls from your account, 1.5 s apart; personal data is scrubbed.")
                names = asyncio.run(capture(cfg))
                print(f"Wrote {len(names)} fixture file(s).")
            elif args.action == "login":
                print("A browser window opens: log in to Lidl by hand (CAPTCHA and 2FA included).")
                asyncio.run(login_interactive(cfg))
                print("Logged in.")
            else:
                print("A browser window opens with your saved session.")
                print("Browse the account pages, then press Enter here (or close the browser window).")
                print(asyncio.run(_discover_until_enter(cfg, discover)))
        except LoginFailedError as exc:
            print(f"{'Login failed' if args.action == 'login' else 'Discovery failed'}: {exc}")
            if args.action == "login":
                print(f"Details: {cfg.kitchen_dir / 'last-login.log'}")
            return 1
        except KeyboardInterrupt:
            print("Cancelled.")
            return 1
        return 0

    if args.command == "index":
        from .index import Index
        from .store import open_db

        index = Index(open_db(cfg.db_path), cfg)
        report = index.refresh()
        print(json.dumps({**report, "counts": index.graph()["counts"]}, indent=2))
        return 0

    if args.command == "preflight":
        import asyncio

        from .preflight import format_latency, render, run_preflight, summary

        checks, latency = asyncio.run(run_preflight(cfg, base_url))
        line, code = summary(checks)
        print(render(checks))
        print()
        print(format_latency(latency))
        print(line)
        return code

    if args.command == "voice-diag":
        if args.with_text and args.minutes > 10:
            print("With text, diagnostics last at most 10 min.")
            args.minutes = 10
        return _voice_diag(base_url, args.minutes, args.with_text)

    if args.command == "drill":
        import asyncio

        import httpx

        from .preflight import run_drill

        try:
            connections, honest = asyncio.run(run_drill(cfg, base_url))
        except httpx.HTTPError as exc:
            print(f"The core does not answer at {base_url} ({type(exc).__name__}). Start it with: uv run nova serve")
            return 1
        print("Connections opened by one turn:")
        for c in connections:
            print(f"  {'local ' if c['loopback'] else 'AWAY  '} {c['host']}  ({c['reason']})")
        away = sorted({c["host"] for c in connections if not c["loopback"]})
        print()
        print("Needs something other than this machine (read from the code and your config):")
        for item in honest:
            print(f"  {item}")
        print()
        if away:
            print(f"DRILL FAILED: this turn reached {', '.join(away)}.")
            return 1
        print("DRILL PASSED: every connection in this turn stayed on this machine.")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
