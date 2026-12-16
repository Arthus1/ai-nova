"""Files the owner attaches to a run: text, images and PDFs, kept under data_dir/uploads.

Each upload is a folder `<16 hex>/` holding the file under a safe name and `.meta.json`. The agent
gets small text inlined in its prompt and everything else by path (see `prompt_block`).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path, PurePosixPath

MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 10
INLINE_TEXT = 50 * 1024
PDF_TIMEOUT_S = 30
KEEP_AFTER_RUN_S = 14 * 24 * 3600  # a finished run can be restarted with its files for two weeks
LOOSE_S = 24 * 3600  # uploaded but never started with: the form was cancelled or left open
GONE = ("The files attached to this run were cleaned up 14 days after it last ran. "
        "Start a new run and attach them again.")
ACTIVE = ("queued", "running", "cancelling")
NOT_ALLOWED = "NOVA can attach text, images and PDFs."
META = ".meta.json"
_ID = re.compile(r"^[0-9a-f]{16}$")
_UNSAFE = re.compile(r"[^A-Za-z0-9._ -]")
# text may hold tabs, line breaks, form feeds and ESC (coloured logs); other control bytes mean binary
_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0e-\x1a\x1c-\x1f\x7f]")
IMAGE_MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")


class UploadError(ValueError):
    """The file cannot be attached. The message is shown to the owner."""


def kind_of(data: bytes) -> str:
    if data.startswith(b"%PDF-"):
        return "pdf"
    if data.startswith(IMAGE_MAGIC) or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return "image"
    if not _CONTROL.search(data):
        try:
            data.decode("utf-8")
            return "text"
        except UnicodeDecodeError:
            pass
    raise UploadError(NOT_ALLOWED)


def safe_name(name: str) -> str:
    base = PurePosixPath(name.replace("\\", "/")).name
    base = _UNSAFE.sub("_", base).lstrip(". ").strip() or "file"
    if len(base) > 120:
        stem, dot, ext = base.rpartition(".")
        base = (stem[: 119 - len(ext)] + dot + ext) if dot and len(ext) <= 10 else base[:120]
    return base


def _write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)


def _pdf_extras(path: Path) -> dict:
    extras: dict = {}
    if shutil.which("pdfinfo"):
        try:
            info = subprocess.run(["pdfinfo", str(path)], capture_output=True, text=True,
                                  timeout=PDF_TIMEOUT_S, check=False).stdout
            pages = re.search(r"^Pages:\s+(\d+)", info, re.MULTILINE)
            if pages:
                extras["pages"] = int(pages.group(1))
        except (OSError, subprocess.TimeoutExpired):
            pass
    if shutil.which("pdftotext"):
        text = path.with_name(path.name + ".txt")
        try:
            done = subprocess.run(["pdftotext", "-layout", str(path), str(text)], capture_output=True,
                                  timeout=PDF_TIMEOUT_S, check=False)
            if done.returncode == 0 and text.is_file():
                os.chmod(text, 0o600)
                extras["text_path"] = str(text)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return extras


def save(root: Path, name: str, data: bytes) -> dict:
    """Keep one attached file and return what a run needs to know about it."""
    if not data:
        raise UploadError(f"{safe_name(name)} is empty.")
    if len(data) > MAX_BYTES:
        raise UploadError(f"{safe_name(name)} is larger than 10 MB.")
    kind = kind_of(data)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    upload_id = secrets.token_hex(8)
    folder = root / upload_id
    folder.mkdir(mode=0o700)
    os.chmod(folder, 0o700)  # mkdir's mode is masked by the umask
    path = folder / safe_name(name)
    _write_private(path, data)
    meta = {"id": upload_id, "name": path.name, "kind": kind, "size": len(data), "path": str(path)}
    if kind == "pdf":
        meta.update(_pdf_extras(path))
    _write_private(folder / META, json.dumps(meta).encode())
    return meta


def find(root: Path, upload_id: str) -> dict | None:
    if not _ID.match(upload_id or ""):
        return None
    try:
        return json.loads((root / upload_id / META).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _fenced(name: str, text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    lang = name.rpartition(".")[2] if "." in name else ""
    return f'<attachment name="{name}">\n{fence}{lang}\n{text.rstrip(chr(10))}\n{fence}\n</attachment>'


def _line(meta: dict) -> str:
    name, kind, path = meta["name"], meta["kind"], meta["path"]
    if kind == "text" and meta["size"] <= INLINE_TEXT:
        try:
            return _fenced(name, Path(path).read_text(encoding="utf-8"))
        except OSError:
            return f'<attachment name="{name}" kind="text" /> (the file is gone)'
    return _by_path(meta)


def _by_path(meta: dict) -> str:
    name, kind, path = meta["name"], meta["kind"], meta["path"]
    pages = f' pages="{meta["pages"]}"' if meta.get("pages") else ""
    text = f' text="{meta["text_path"]}"' if meta.get("text_path") else ""
    return f'<attachment name="{name}" kind="{kind}"{pages} path="{path}"{text} />'


def prompt_block(attachments: list[dict]) -> str:
    if not attachments:
        return ""
    lines = [_line(m) for m in attachments]
    return "Attached files (read the ones given by path with your file-reading tool):\n" + "\n".join(lines)


def earlier_block(files: list[tuple[int, dict]], limit: int) -> str:
    """The files of a conversation's earlier messages, as (message number, file) oldest first, for an agent that
    gets the conversation as text. By path only, each file once (its newest message); the newest within `limit`."""
    newest: dict[str, tuple[int, dict]] = {}
    for number, meta in reversed(files):
        newest.setdefault(meta["id"], (number, meta))
    lines: list[str] = []
    used = 0
    for number, meta in newest.values():
        gone = "" if Path(meta["path"]).is_file() else " (the file is gone)"
        line = f"message {number}: {_by_path(meta)}{gone}"
        used += len(line) + 1
        if used > limit:
            break
        lines.append(line)
    if not newest:
        return ""
    left = len(newest) - len(lines)
    if left:
        lines.append(f"({left} older files left out)")
    return ("--- files attached to the earlier messages ---\n"
            "(read one with your file-reading tool if you need it)\n" + "\n".join(reversed(lines)))


def media_type(meta: dict) -> str:
    if meta["kind"] == "pdf":
        return "application/pdf"
    if meta["kind"] == "text":
        return "text/plain; charset=utf-8"
    with open(meta["path"], "rb") as f:
        head = f.read(12)
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if head.startswith(b"GIF8"):
        return "image/gif"
    return "image/webp"


# -- cleanup ---------------------------------------------------------------------

def remove(root: Path, upload_id: str) -> bool:
    if not _ID.match(upload_id or "") or not (root / upload_id).is_dir():
        return False
    shutil.rmtree(root / upload_id)
    return True


def in_use(db: sqlite3.Connection, upload_id: str) -> bool:
    needle = json.dumps({"id": upload_id})[1:-1]  # '"id": "<id>"', as create_run stores it
    return db.execute("SELECT 1 FROM runs WHERE instr(attachments, ?) LIMIT 1", (needle,)).fetchone() is not None


def _when(stamp: str | None) -> float:
    try:
        return datetime.fromisoformat(stamp).timestamp() if stamp else 0.0
    except ValueError:
        return 0.0


def sweep(root: Path, db: sqlite3.Connection, now: float | None = None) -> list[str]:
    """Delete uploads no run needs: 14 days after the last run using them ended, or a day after
    an upload no run ever used. Files of a queued or running run always stay."""
    if not root.is_dir():
        return []
    now = time.time() if now is None else now
    busy: set[str] = set()
    last: dict[str, float] = {}
    for row in db.execute("SELECT attachments, status, finished_at, queued_at FROM runs WHERE attachments != '[]'"):
        try:
            ids = [m["id"] for m in json.loads(row["attachments"]) if isinstance(m, dict) and "id" in m]
        except (ValueError, TypeError):
            continue
        ended = _when(row["finished_at"] or row["queued_at"])
        for upload_id in ids:
            if row["status"] in ACTIVE:
                busy.add(upload_id)
            last[upload_id] = max(last.get(upload_id, 0.0), ended)
    removed = []
    for folder in root.iterdir():
        upload_id = folder.name
        if not folder.is_dir() or not _ID.match(upload_id) or upload_id in busy:
            continue
        if upload_id in last:
            expired = now - last[upload_id] > KEEP_AFTER_RUN_S
        else:
            expired = now - folder.stat().st_mtime > LOOSE_S
        if expired and remove(root, upload_id):
            removed.append(upload_id)
    return removed
