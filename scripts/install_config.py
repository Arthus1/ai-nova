"""Read and set keys in nova.toml for scripts/install.sh. Standard library only.

    install_config.py get FILE SECTION KEY DEFAULT
    install_config.py set FILE SECTION KEY [--replace-if RAW] [--list | --bool] VALUE...

Values are raw strings (paths, folder names); this file encodes them as TOML strings, or with --list as a list
of strings, or with --bool as true or false. A control character (a newline too) is refused. `set` fills a key only when it is unset (absent, or
only a commented `# key = ...` line); the user's own values are never touched. `--replace-if RAW` also replaces
a value that still equals RAW (the example's default). The new text is parsed before anything is written, and
the file is replaced in one step, keeping its mode.
"""
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path


def current(path: Path, section: str, key: str):
    return tomllib.loads(path.read_text(encoding="utf-8")).get(section, {}).get(key)


def encode(value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        sys.exit(f"refusing to write {value!r} to nova.toml: it has a control character (a newline?)")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def set_key(path: Path, section: str, key: str, values: list[str], as_list: bool = False,
            replace_if: str | bool | None = None, as_bool: bool = False) -> bool:
    if as_bool and values[0] not in ("true", "false"):
        sys.exit(f"--bool takes true or false, not {values[0]!r}")
    encoded = values[0] if as_bool else (
        "[" + ", ".join(encode(v) for v in values) + "]" if as_list else encode(values[0]))
    new = tomllib.loads(f"v = {encoded}")["v"]
    old = current(path, section, key)
    if old is not None and old != replace_if:
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    line = f"{key} = {encoded}"
    header = re.compile(rf"^\s*\[{re.escape(section)}\]\s*(#.*)?$")
    start = next((i for i, text in enumerate(lines) if header.match(text)), None)
    if start is None:
        lines += ["", f"[{section}]", line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
        active = re.compile(rf"^\s*{re.escape(key)}\s*=")
        commented = re.compile(rf"^\s*#\s*{re.escape(key)}\s*=")
        rows = range(start + 1, end)
        hit = next((i for i in rows if active.match(lines[i])), None)
        if hit is None:
            hit = next((i for i in rows if commented.match(lines[i])), None)
        if hit is not None:
            lines[hit] = line
        else:
            lines.insert(start + 1, line)
    text = "\n".join(lines) + "\n"
    try:
        got = tomllib.loads(text).get(section, {}).get(key)
    except tomllib.TOMLDecodeError as exc:
        sys.exit(f"{path} would not parse after setting [{section}] {key} ({exc}); nothing was written")
    if got != new:
        sys.exit(f"{path}: [{section}] {key} would not take the new value; nothing was written")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".nova.toml.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True


def main(argv: list[str]) -> int:
    if len(argv) >= 5 and argv[0] == "get":
        value = current(Path(argv[1]), argv[2], argv[3])
        print(argv[4] if value is None else value)
        return 0
    if len(argv) >= 5 and argv[0] == "set":
        rest = argv[4:]
        replace_if = None
        if rest[0] == "--replace-if" and len(rest) >= 2:
            replace_if, rest = rest[1], rest[2:]
        as_list = bool(rest) and rest[0] == "--list"
        as_bool = bool(rest) and rest[0] == "--bool"
        values = rest[1:] if as_list or as_bool else rest
        if not values and not as_list:
            sys.exit(__doc__)
        if as_bool and replace_if is not None:
            replace_if = replace_if == "true"
        print("set" if set_key(Path(argv[1]), argv[2], argv[3], values, as_list, replace_if, as_bool) else "kept")
        return 0
    sys.exit(__doc__)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
