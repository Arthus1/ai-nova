import json
import shutil
import stat
import os
import time

import pytest

from nova import uploads
from nova.uploads import UploadError

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


def tiny_pdf(text: str = "Hello NOVA") -> bytes:
    """A one-page PDF with `text` on it, offsets computed so any reader accepts it."""
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def test_kind_by_content():
    assert uploads.kind_of(b"plain notes\n") == "text"
    assert uploads.kind_of(PNG) == "image"
    assert uploads.kind_of(b"\xff\xd8\xff\xe0rest") == "image"
    assert uploads.kind_of(b"GIF89a....") == "image"
    assert uploads.kind_of(b"RIFF\0\0\0\0WEBPVP8 ") == "image"
    assert uploads.kind_of(b"%PDF-1.7\n...") == "pdf"
    for data in (b"\0binary\0", b"\xff\xfe\xfd not utf8", b"PK\x03\x04zip"):
        with pytest.raises(UploadError, match="NOVA can attach text, images and PDFs."):
            uploads.kind_of(data)


def test_safe_names():
    assert uploads.safe_name("../../etc/passwd") == "passwd"
    assert uploads.safe_name(".bashrc") == "bashrc"
    assert uploads.safe_name("my notes (1).md") == "my notes _1_.md"
    assert uploads.safe_name("") == "file"
    assert uploads.safe_name(".meta.json") == "meta.json"
    long = uploads.safe_name("a" * 300 + ".pdf")
    assert len(long) <= 120 and long.endswith(".pdf")


def test_save_and_find_text(tmp_path):
    meta = uploads.save(tmp_path, "notes.md", b"# Title\nbody\n")
    assert meta["kind"] == "text" and meta["name"] == "notes.md" and meta["size"] == 13
    assert len(meta["id"]) == 16
    folder = tmp_path / meta["id"]
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / "notes.md").stat().st_mode) == 0o600
    assert meta["path"] == str(folder / "notes.md")
    assert uploads.find(tmp_path, meta["id"]) == meta


def test_find_refuses_odd_ids(tmp_path):
    assert uploads.find(tmp_path, "../x") is None
    assert uploads.find(tmp_path, "0123456789abcdef") is None


def test_too_big_and_empty(tmp_path):
    with pytest.raises(UploadError, match="10 MB"):
        uploads.save(tmp_path, "big.txt", b"a" * (uploads.MAX_BYTES + 1))
    with pytest.raises(UploadError, match="empty"):
        uploads.save(tmp_path, "nothing.txt", b"")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler is not installed")
def test_pdf_gets_its_text_and_pages(tmp_path):
    meta = uploads.save(tmp_path, "spec.pdf", tiny_pdf())
    assert meta["kind"] == "pdf" and meta["pages"] == 1
    assert "Hello NOVA" in open(meta["text_path"], encoding="utf-8").read()


def test_pdf_without_poppler_still_saves(tmp_path, monkeypatch):
    monkeypatch.setattr(uploads.shutil, "which", lambda name: None)
    meta = uploads.save(tmp_path, "spec.pdf", tiny_pdf())
    assert meta["kind"] == "pdf" and "text_path" not in meta and "pages" not in meta


def test_prompt_block(tmp_path):
    small = uploads.save(tmp_path, "notes.md", b"keep `this`\n")
    big = uploads.save(tmp_path, "log.txt", b"x\n" * (uploads.INLINE_TEXT // 2 + 1))
    shot = uploads.save(tmp_path, "shot.png", PNG)
    pdf = dict(uploads.save(tmp_path, "spec.pdf", tiny_pdf()), pages=3, text_path="/t/spec.pdf.txt")
    block = uploads.prompt_block([small, big, shot, pdf])
    assert block.startswith("Attached files (read the ones given by path with your file-reading tool):\n")
    assert '<attachment name="notes.md">\n```md\nkeep `this`\n```\n</attachment>' in block
    assert f'<attachment name="log.txt" kind="text" path="{big["path"]}" />' in block
    assert f'<attachment name="shot.png" kind="image" path="{shot["path"]}" />' in block
    assert (f'<attachment name="spec.pdf" kind="pdf" pages="3" path="{pdf["path"]}" '
            'text="/t/spec.pdf.txt" />') in block
    assert uploads.prompt_block([]) == ""


def test_prompt_block_survives_a_missing_file(tmp_path):
    meta = uploads.save(tmp_path, "notes.md", b"hi\n")
    (tmp_path / meta["id"] / "notes.md").unlink()
    assert "(the file is gone)" in uploads.prompt_block([meta])


def test_names_are_quoted(tmp_path):
    meta = uploads.save(tmp_path, 'a"b.png', PNG)
    assert json.dumps(meta)  # plain data, safe to store
    assert '"' not in meta["name"]


# -- cleanup -------------------------------------------------------------------

DAY = 24 * 3600


def aged(root, meta, seconds_old, now):
    for p in (root / meta["id"]).iterdir():
        os.utime(p, (now - seconds_old, now - seconds_old))
    os.utime(root / meta["id"], (now - seconds_old, now - seconds_old))


def test_sweep_keeps_what_runs_need(tmp_path):
    from nova import runs
    from nova.store import open_db
    db = open_db(tmp_path / "nova.db")
    root = tmp_path / "uploads"
    now = time.time()
    fresh_orphan = uploads.save(root, "a.txt", b"a")
    old_orphan = uploads.save(root, "b.txt", b"b")
    aged(root, old_orphan, DAY + 60, now)
    running = uploads.save(root, "c.txt", b"c")
    aged(root, running, 90 * DAY, now)
    recent = uploads.save(root, "d.txt", b"d")
    stale = uploads.save(root, "e.txt", b"e")
    shared = uploads.save(root, "f.txt", b"f")  # an old run and a recent restart both use it
    for m in (recent, stale, shared):
        aged(root, m, 90 * DAY, now)
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%S.000000Z", time.gmtime(t))
    r1 = runs.create_run(db, prompt="x", attachments=[running])
    runs.update_run(db, r1.id, status="running")
    r2 = runs.create_run(db, prompt="x", attachments=[recent, shared])
    runs.update_run(db, r2.id, status="finished", finished_at=iso(now - 3 * DAY))
    r3 = runs.create_run(db, prompt="x", attachments=[stale, shared])
    runs.update_run(db, r3.id, status="error", finished_at=iso(now - 20 * DAY))
    (root / "not-an-upload").mkdir()

    removed = uploads.sweep(root, db, now=now)
    assert sorted(removed) == sorted([old_orphan["id"], stale["id"]])
    left = {p.name for p in root.iterdir()}
    assert left == {fresh_orphan["id"], running["id"], recent["id"], shared["id"], "not-an-upload"}
    assert uploads.sweep(tmp_path / "absent", db, now=now) == []


def test_used_by_a_run(tmp_path):
    from nova import runs
    from nova.store import open_db
    db = open_db(tmp_path / "nova.db")
    meta = uploads.save(tmp_path / "u", "a.txt", b"a")
    assert not uploads.in_use(db, meta["id"])
    runs.create_run(db, prompt="x", attachments=[meta])
    assert uploads.in_use(db, meta["id"])


def test_remove(tmp_path):
    meta = uploads.save(tmp_path, "a.txt", b"a")
    assert uploads.remove(tmp_path, meta["id"]) is True
    assert not (tmp_path / meta["id"]).exists()
    assert uploads.remove(tmp_path, meta["id"]) is False
    assert uploads.remove(tmp_path, "../etc") is False
