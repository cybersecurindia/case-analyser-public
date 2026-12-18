"""Disk-image validation against ground truth (listings, sizes, timestamps, content hashes, deleted flags, ADS,
partition tables, volume sizes, acquisition hashes, verification) + carving recall/precision.

Methodology and acceptance criteria: docs/validation/images.md. Ground truth never comes from the parser under test:
  * synthetic images: tests/fixtures/images/synth_truth.json, written by build_synthetic.py from the data it put on
    the disks;
  * dfVFS test images: the published dfVFS test data (contents of password.txt / another_file / a_file, the
    directory layout created by dfVFS' generation scripts) plus independent second paths: plain-file
    concatenation of the split raw image (media hash, EWF stored MD5), libfsfat (FAT listings + contents),
    libvsgpt (GPT), an independent MBR parser in this module;
  * carving: a copy of synth_mbr.raw whose free space is overwritten with seeded noise and planted with generated
    files (some intact, some partially overwritten, decoy headers, one duplicate of an allocated file).

    python validation/image_validation.py --out validation/reports        # JSON + Markdown report
    from validation.image_validation import suite_images                   # for validation/engine.py
    suite_images(cases, work_dir)   # appends test cases (engine format) and returns the carving metrics

Nothing is written to the fixtures: gzip images are expanded into a work directory, the carving image is a copy.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import io
import json
import os
import random
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
FIX = os.path.join(ROOT, "tests", "fixtures", "images")
SUITE = "images"

# published dfVFS test data (test_data/password.txt, test_data/another_file; a_file text) - see
# tests/fixtures/images/README.md for the source commit
DFVFS_PASSWORDS_SHA = "02a2a6af2f1ecf4720d7d49d640f0d0a269a7ec733e41973bdd34f09dad0e252"
DFVFS_ANOTHER_SHA = "c7fbc0e821c0871805a99584c6a384533909f68a6bbe9a2a687d28d9f3b10c16"
DFVFS_A_FILE = b"This is a text file.\n\nWe should be able to parse it.\n"
DFVFS_EXT_TREE = {"/lost+found", "/a_directory", "/a_directory/a_file", "/a_directory/another_file",
                  "/passwords.txt", "/a_link"}
DFVFS_CORE = {"/a_directory/a_file": hashlib.sha256(DFVFS_A_FILE).hexdigest(),
              "/a_directory/another_file": DFVFS_ANOTHER_SHA, "/passwords.txt": DFVFS_PASSWORDS_SHA}
MATURITY = {"apfs": "experimental", "hfs": "beta", "exfat": "beta", "luks": "beta", "vss": "beta"}


def tc(cases: list, id_, title, requirement, method, expected, actual, ok, source, notes=""):
    result = ok if isinstance(ok, str) else ("PASS" if ok else "FAIL")
    cases.append({"id": id_, "suite": SUITE, "title": title, "requirement": requirement, "method": method,
                  "expected": expected, "actual": actual, "result": result, "source": source, "notes": notes})


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha_stream(f) -> str:
    h = hashlib.sha256()
    for b in iter(lambda: f.read(1 << 20), b""):
        h.update(b)
    return h.hexdigest()


def expand_fixtures(work: str, fixtures: str = FIX) -> str:
    """gunzip every fixture image into work/images (read-only sources); returns that directory."""
    d = os.path.join(work, "images")
    os.makedirs(d, exist_ok=True)
    for sub in ("", "dfvfs"):
        src = os.path.join(fixtures, sub)
        if not os.path.isdir(src):
            continue
        for n in sorted(os.listdir(src)):
            if n.endswith(".gz") and not os.path.exists(os.path.join(d, n[:-3])):
                with gzip.open(os.path.join(src, n), "rb") as g, open(os.path.join(d, n[:-3]), "wb") as o:
                    shutil.copyfileobj(g, o)
    e01 = os.path.join(fixtures, "synth_mbr.E01")
    if os.path.isfile(e01) and not os.path.exists(os.path.join(d, "synth_mbr.E01")):
        shutil.copy(e01, os.path.join(d, "synth_mbr.E01"))
    return d


# ======================================================================================== sample files
T_ZIP = (2023, 5, 6, 7, 8, 10)


def _img(seed: int, w: int, h: int):
    from PIL import Image
    r = random.Random(seed)
    im = Image.new("RGB", (w, h))
    px = im.load()
    a, b, c = r.randrange(256), r.randrange(256), r.randrange(256)
    for y in range(h):
        for x in range(w):
            px[x, y] = ((x * 3 + a) % 256, (y * 5 + b) % 256, ((x ^ y) + c + r.randrange(24)) % 256)
    return im


def jpeg(seed: int, w: int = 160, h: int = 120, quality: int = 85, exact: int | None = None) -> bytes:
    b = io.BytesIO()
    _img(seed, w, h).save(b, "JPEG", quality=quality)
    data = b.getvalue()
    if exact is not None:            # pad with a COM segment to an exact size (to replace an allocated file)
        need = exact - len(data) - 4
        if need < 0 or need > 65533:
            raise ValueError("cannot pad JPEG to the requested size")
        data = data[:2] + b"\xff\xfe" + struct.pack(">H", need + 2) + bytes(random.Random(seed).choice(b"abcdefgh ")
                                                                               for _ in range(need)) + data[2:]
    return data


def png(seed: int) -> bytes:
    b = io.BytesIO()
    _img(seed, 120, 90).save(b, "PNG")
    return b.getvalue()


def gif(seed: int) -> bytes:
    b = io.BytesIO()
    _img(seed, 100, 80).convert("P", palette=1, colors=64).save(b, "GIF")
    return b.getvalue()


def pdf(seed: int, incremental: bool = False) -> bytes:
    b = io.BytesIO()
    _img(seed, 200, 140).save(b, "PDF", resolution=72)
    data = b.getvalue()
    if not incremental:
        return data
    # append an incremental update (new Info object + xref section + trailer): two %%EOF markers
    obj_pos = len(data)
    obj = b"99 0 obj\n<< /Title (carving test revision 2) /Producer (validation) >>\nendobj\n"
    xref_pos = obj_pos + len(obj)
    import re
    prev = int(re.findall(rb"startxref\s+(\d+)", data)[-1])
    root = re.findall(rb"/Root\s+(\d+\s+\d+\s+R)", data)[-1]
    size = int(re.findall(rb"/Size\s+(\d+)", data)[-1])
    upd = (b"xref\n99 1\n%010d 00000 n \ntrailer\n<< /Size %d /Root %s /Info 99 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n"
           % (obj_pos, max(size, 100), root, prev, xref_pos))
    return data + obj + upd


def _zip(members: dict[str, bytes], method=zipfile.ZIP_DEFLATED) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", method) as z:
        for k, v in members.items():
            z.writestr(zipfile.ZipInfo(k, date_time=T_ZIP), v, compress_type=method)
    return b.getvalue()


def docx(seed: int) -> bytes:
    r = random.Random(seed)
    words = " ".join(r.choice(["harbour", "invoice", "courier", "ledger", "shipment", "meeting", "friday"])
                     for _ in range(400))
    return _zip({
        "[Content_Types].xml": b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                               b'content-types"><Default Extension="xml" ContentType="application/xml"/><Override '
                               b'PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
                               b'officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": b'<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                       b'relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
                       b'officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                       b'</Relationships>',
        "word/document.xml": ('<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
                              'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>' + words +
                              '</w:t></w:r></w:p></w:body></w:document>').encode()})


def xlsx(seed: int) -> bytes:
    rows = "".join(f'<row r="{i}"><c r="A{i}"><v>{i * seed % 997}</v></c></row>' for i in range(1, 200))
    return _zip({
        "[Content_Types].xml": b'<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
                               b'content-types"><Default Extension="xml" ContentType="application/xml"/></Types>',
        "xl/workbook.xml": b'<?xml version="1.0"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/'
                           b'2006/main"><sheets><sheet name="S" sheetId="1"/></sheets></workbook>',
        "xl/worksheets/sheet1.xml": ('<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/'
                                     'spreadsheetml/2006/main"><sheetData>' + rows + '</sheetData></worksheet>'
                                     ).encode()})


def plain_zip(seed: int) -> bytes:
    r = random.Random(seed)
    return _zip({"notes/a.txt": b"zip member alpha " * 200,
                 "notes/b.bin": bytes(r.getrandbits(8) for _ in range(3000)),
                 "c.txt": b"stored member", }, method=zipfile.ZIP_DEFLATED)


def ole_doc(seed: int, stream_len: int = 6000) -> bytes:
    """Minimal compound file (512-byte sectors): one 'WordDocument' stream in regular sectors."""
    r = random.Random(seed)
    payload = bytes(r.getrandbits(8) for _ in range(stream_len))
    ss = 512
    nsec = (stream_len + ss - 1) // ss
    ENDC, FREE, FATS, NOS = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
    # sector 0: FAT, sector 1: directory, sectors 2..: stream
    fat = [FATS, ENDC] + [i + 1 for i in range(2, 2 + nsec - 1)] + [ENDC]
    fat += [FREE] * (128 - len(fat))
    hdr = bytearray(512)
    hdr[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", hdr, 0x18, 0x3E, 3, 0xFFFE, 9, 6)
    struct.pack_into("<IIIIIIIII", hdr, 0x28, 0, 1, 1, 0, 4096, ENDC, 0, ENDC, 0)
    difat = [0] + [FREE] * 108
    struct.pack_into("<109I", hdr, 0x4C, *difat)

    def dirent(name: str, typ: int, child=NOS, start=ENDC, size=0) -> bytes:
        e = bytearray(128)
        n = name.encode("utf-16-le") + b"\x00\x00"
        e[0:len(n)] = n
        struct.pack_into("<HBB", e, 64, len(n), typ, 1)
        struct.pack_into("<III", e, 68, NOS, NOS, child)
        struct.pack_into("<II", e, 116, start, size)
        return bytes(e)
    d = dirent("Root Entry", 5, child=1) + dirent("WordDocument", 2, start=2, size=stream_len) + bytes(256)
    body = struct.pack("<128I", *fat) + d + payload + bytes(nsec * ss - stream_len)
    return bytes(hdr) + body


def sqlite_db(seed: int) -> tuple[bytes, dict]:
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        con = sqlite3.connect(p)
        con.execute("PRAGMA secure_delete=OFF")
        con.execute("PRAGMA page_size=1024")
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, sender TEXT, body TEXT, ts INTEGER)")
        con.execute("CREATE TABLE contacts (id INTEGER PRIMARY KEY, name TEXT, phone TEXT)")
        for i in range(1, 301):
            con.execute("INSERT INTO messages VALUES (?,?,?,?)",
                        (i, f"user{i % 7}", f"message number {i} about the harbour shipment", 1700000000 + i))
        for i in range(1, 21):
            con.execute("INSERT INTO contacts VALUES (?,?,?)", (i, f"Contact {i}", f"+91-98{i:08d}"))
        con.commit()
        single = [5, 17, 42, 77, 150]
        con.execute(f"DELETE FROM messages WHERE id IN ({','.join(map(str, single))})")
        con.execute("DELETE FROM messages WHERE id BETWEEN 200 AND 260")
        con.execute("DELETE FROM contacts WHERE id IN (3, 4, 10)")
        con.commit()
        con.close()
        with open(p, "rb") as f:
            data = f.read()
    finally:
        os.remove(p)
    deleted = {"messages": {i: f"message number {i} about the harbour shipment" for i in single + list(range(200, 261))},
               "contacts": {i: f"Contact {i}" for i in (3, 4, 10)}}
    return data, deleted


def eml(seed: int) -> bytes:
    body = ("Hi Ravi,\r\n\r\nThe consignment leaves the harbour on Friday. Bring the ledger.\r\n" * 20)
    att = ("".join(random.Random(seed).choice("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/")
                   for _ in range(76)) + "\r\n") * 30
    return ("Return-Path: <anil@example.org>\r\nReceived: from mail.example.org by mx.example.net; "
            "Sat, 6 May 2023 07:08:09 +0000\r\nFrom: Anil <anil@example.org>\r\nTo: Ravi <ravi@example.net>\r\n"
            "Subject: Friday consignment\r\nDate: Sat, 6 May 2023 07:08:09 +0000\r\n"
            "Message-ID: <carve-test-1@example.org>\r\nMIME-Version: 1.0\r\n"
            'Content-Type: multipart/mixed; boundary="BOUNDARY42"\r\n\r\n'
            "--BOUNDARY42\r\nContent-Type: text/plain; charset=us-ascii\r\n\r\n" + body +
            "--BOUNDARY42\r\nContent-Type: application/octet-stream; name=\"x.bin\"\r\n"
            "Content-Transfer-Encoding: base64\r\n\r\n" + att + "--BOUNDARY42--\r\n").encode("ascii")


def make_samples(seed: int = 7) -> tuple[dict[str, bytes], dict]:
    db, deleted = sqlite_db(seed)
    s = {
        "photo.jpg": jpeg(seed, 240, 180),
        "big_photo.jpg": jpeg(seed + 1, 480, 360, quality=92),
        "diagram.png": png(seed + 2),
        "anim.gif": gif(seed + 3),
        "statement.pdf": pdf(seed + 4),
        "revised.pdf": pdf(seed + 5, incremental=True),
        "letter.docx": docx(seed + 6),
        "accounts.xlsx": xlsx(seed + 7),
        "bundle.zip": plain_zip(seed + 8),
        "legacy.doc": ole_doc(seed + 9),
        "chat.sqlite": db,
        "mail.eml": eml(seed + 10),
        "partial_photo.jpg": jpeg(seed + 11, 480, 360, quality=95),
        "partial_bundle.zip": docx(seed + 12),
        "partial_report.pdf": pdf(seed + 13),
    }
    return s, deleted


def plain_zip_big(seed: int) -> bytes:
    """ZIP with incompressible members (~40 KB): cutting it loses the central directory."""
    r = random.Random(seed)
    return _zip({f"data/part{i}.bin": r.randbytes(10000) for i in range(4)}, method=zipfile.ZIP_STORED)


# ======================================================================================== carving image
DECOYS = [b"\xff\xd8\xff\xe0\x00\x10JFIF", b"%PDF-1.7\n", b"PK\x03\x04\x14\x00", b"\x89PNG\r\n\x1a\n",
          b"SQLite format 3\x00", b"GIF89a", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", b"From: someone\r\n"]


def build_carving_image(src_raw: str, out_path: str, seed: int = 7) -> dict:
    """Copy src_raw (synth_mbr.raw) to out_path; fill the free space of p1 (NTFS), p5 (FAT16) and p6 (exFAT) with
    seeded noise; plant generated files (intact, partially overwritten, truncated by a later file), decoy headers,
    and a duplicate of an allocated file. Returns the ground truth (also written to out_path + '.truth.json')."""
    from analyser.image import open_image
    shutil.copyfile(src_raw, out_path)
    samples, deleted_rows = make_samples(seed)
    samples["partial_bundle.zip"] = plain_zip_big(seed + 20)
    samples["overwriter.png"] = png(seed + 30)
    samples["fat_photo.jpg"] = jpeg(seed + 31, 200, 150)
    samples["exfat_report.pdf"] = pdf(seed + 32)
    rnd = random.Random(seed)
    img = open_image(out_path)
    try:
        vols = {v.id: v for v in img.volumes()}
        geo = {vid: vols[vid].offset for vid in vols}
        free = {vid: list(vols[vid].open_fs().unallocated_ranges()) for vid in ("p1", "p5", "p6")}
        fs5 = vols["p5"].open_fs()
        hol = next(e for e in fs5.walk() if e.path == "/Photos/holiday photo 2023.jpg")
        hol_off, hol_size = fs5.cluster_offset(hol.ids["first_cluster"]), hol.size
    finally:
        img.close()
    dup = jpeg(seed + 40, 200, 150, exact=hol_size)
    plants: list[dict] = []
    cursors = {vid: [list(r) for r in rs if r[1] >= 256 * 1024] for vid, rs in free.items()}

    with open(out_path, "r+b") as f:
        def w(vid, off, data):
            f.seek(geo[vid] + off)
            f.write(data)
        for vid, rs in free.items():                            # 1. noise over all free space
            for off, n in rs:
                p = 0
                while p < n:
                    k = min(1 << 20, n - p)
                    w(vid, off + p, rnd.randbytes(k))
                    p += k

        def place(vid, n) -> int:
            for c in cursors[vid]:
                gap = 4096 * rnd.randint(1, 6)
                start = c[0] + gap
                start += -start % 4096
                if start + n + 4096 <= c[0] + c[1]:
                    used = start + n - c[0]
                    used += -used % 4096
                    c[1] -= used
                    c[0] += used
                    return start
            raise RuntimeError(f"no room for {n} bytes on {vid}")

        def plant(name, vid, kind="intact", cut=None, data=None, at=None):
            data = samples[name] if data is None else data
            off = place(vid, len(data)) if at is None else at
            body = data if cut is None else data[:cut]
            w(vid, off, body)
            e = {"name": name, "volume": vid, "offset": off, "length": len(data), "sha256": sha(data),
                 "kind": kind, "type": os.path.splitext(name)[1].lstrip(".")}
            if cut is not None:
                e.update(intact_prefix=cut, prefix_sha256=sha(data[:cut]))
            plants.append(e)
            return off

        for name in ("photo.jpg", "diagram.png", "anim.gif", "statement.pdf", "revised.pdf", "letter.docx",
                     "accounts.xlsx", "bundle.zip", "legacy.doc", "chat.sqlite", "mail.eml"):
            plant(name, "p1")
        for name in ("partial_photo.jpg", "partial_bundle.zip", "partial_report.pdf"):   # deleted, then partly
            n = len(samples[name])                                                     # overwritten (noise)
            plant(name, "p1", "partial", cut=(n * 6 // 10) // 512 * 512)
        big = samples["big_photo.jpg"]                         # deleted, then a later file reused its 5th cluster
        off = place("p1", len(big))
        w("p1", off, big)
        ow = samples["overwriter.png"]
        w("p1", off + 16384, ow)
        plants.append({"name": "big_photo.jpg", "volume": "p1", "offset": off, "length": len(big), "sha256": sha(big),
                       "kind": "partial", "type": "jpg", "intact_prefix": 16384, "prefix_sha256": sha(big[:16384])})
        plants.append({"name": "overwriter.png", "volume": "p1", "offset": off + 16384, "length": len(ow),
                       "sha256": sha(ow), "kind": "intact", "type": "png"})
        plant("fat_photo.jpg", "p5")
        plant("exfat_report.pdf", "p6")
        plant("dup_of_allocated.jpg", "p6", "duplicate", data=dup)     # same bytes as an allocated file (p5)
        w("p5", hol_off, dup)                                        # the allocated holiday photo := dup
        decoys = []
        for i, sig in enumerate(DECOYS):
            vid = ("p1", "p5")[i % 2]
            d = sig + rnd.randbytes(6000)
            o = place(vid, len(d))
            w(vid, o, d)
            decoys.append({"volume": vid, "offset": o, "signature": sig.hex()})
    # the allocated file must now read back as `dup` through the file system (contiguous clusters)
    img = open_image(out_path)
    try:
        fs5 = next(v for v in img.volumes() if v.id == "p5").open_fs()
        e = next(e for e in fs5.walk() if e.path == "/Photos/holiday photo 2023.jpg")
        if sha(e.open().read()) != sha(dup):
            raise RuntimeError("allocated duplicate could not be written contiguously")
    finally:
        img.close()
    truth = {"source": os.path.basename(src_raw), "seed": seed, "plants": plants, "decoys": decoys,
             "duplicate_of_allocated": {"volume": "p5", "path": "/Photos/holiday photo 2023.jpg", "sha256": sha(dup)},
             "sqlite_deleted_rows": {t: {str(k): v for k, v in rows.items()} for t, rows in deleted_rows.items()},
             "noise_volumes": sorted(free)}
    with open(out_path + ".truth.json", "w", encoding="utf-8") as fh:
        json.dump(truth, fh, indent=1)
    return truth


def evaluate_carving(image_path: str, truth: dict, workers: int = 0, options: dict | None = None) -> dict:
    """Carve every volume (engine level) and score against the planted ground truth."""
    from analyser.image import open_image
    from analyser.image.carve import carve_volume
    img = open_image(image_path)
    t0 = time.monotonic()
    carved: dict[tuple[str, int], dict] = {}
    scanned = 0
    try:
        for v in img.volumes():
            rep = carve_volume(v, options=options, workers=workers)
            scanned += rep["stats"]["bytes_scanned"]
            for fdesc in rep["files"]:
                carved[(v.id, fdesc["offset"])] = fdesc
        secs = time.monotonic() - t0
        rows = []
        vols = {v.id: v for v in img.volumes()}
        for p in truth["plants"]:
            f = carved.get((p["volume"], p["offset"]))
            row = {"name": p["name"], "volume": p["volume"], "offset": p["offset"], "kind": p["kind"],
                   "found": bool(f), "validation": f and f["validation"], "carved_length": f and f["length"],
                   "planted_length": p["length"]}
            if p["kind"] in ("intact", "duplicate"):
                row["byte_identical"] = bool(f) and f["sha256"] == p["sha256"]
                row["ok"] = row["byte_identical"] and f["validation"] == "valid"
            else:
                pre = p["intact_prefix"]
                if f:
                    k = min(f["length"], pre)
                    got = vols[p["volume"]].read(p["offset"], k)
                    row["prefix_match"] = sha(got) == p["prefix_sha256"] if k == pre else False
                    row["prefix_recovered"] = round(k / pre, 3)
                    if k < pre:      # shorter than the intact prefix: compare what was carved
                        row["prefix_match"] = got == _plant_bytes(truth, p, k, vols)
                row["ok"] = bool(f) and f["validation"] == "partial" and bool(row.get("prefix_match")) \
                    and row.get("prefix_recovered", 0) >= 0.5
            rows.append(row)
        planted = {(p["volume"], p["offset"]) for p in truth["plants"]}
        decoy_keys = {(d["volume"], d["offset"]) for d in truth["decoys"]}
        kept = [(k, f) for k, f in carved.items() if f["validation"] in ("valid", "partial")]
        tp = [k for k, _ in kept if k in planted]
        fp = [{"volume": k[0], "offset": k[1], "type": f["type"], "validation": f["validation"],
               "length": f["length"], "decoy": k in decoy_keys, "detail": f["detail"][:160]}
              for k, f in kept if k not in planted]
        intact = [r for r in rows if r["kind"] in ("intact", "duplicate")]
        partial = [r for r in rows if r["kind"] == "partial"]
        return {
            "plants": rows, "false_positives": fp,
            "intact_recall": round(sum(r["ok"] for r in intact) / len(intact), 4) if intact else None,
            "intact_recovered": sum(r["ok"] for r in intact), "intact_total": len(intact),
            "partial_flagged": sum(r["ok"] for r in partial), "partial_total": len(partial),
            "partial_recall": round(sum(r["ok"] for r in partial) / len(partial), 4) if partial else None,
            "precision": round(len(tp) / len(kept), 4) if kept else None, "kept": len(kept), "true_positives": len(tp),
            "decoys_total": len(decoy_keys), "decoys_kept": sum(1 for k, _ in kept if k in decoy_keys),
            "bytes_scanned": scanned, "seconds": round(secs, 2),
            "mib_per_s": round(scanned / (1 << 20) / secs, 1) if secs > 0 else None, "workers": workers}
    finally:
        img.close()


def _plant_bytes(truth, p, k, vols):
    # the planted prefix is in the image itself (only bytes after intact_prefix were overwritten)
    return vols[p["volume"]].read(p["offset"], k)


def evaluate_carving_ingest(image_path: str, truth: dict, work: str) -> dict:
    """Process the carving image with profile full_carve (workers=0) and check the case: carved items, paths,
    metadata, deduplication against the allocated file, recovered SQLite rows."""
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    case = Case.create(os.path.join(work, "carve-case"), "Carving validation", examiner="validation")
    cp = case.path
    try:
        ev, job = add_evidence(case, image_path, "carve image", None,
                               {"kind": "image", "image_profile": "full_carve", "workers": 0, "ocr": False},
                               "validation", kind="image")
    finally:
        case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    try:
        items = con.execute("SELECT i.id, i.vpath, i.name, i.sha256, i.size, i.meta, i.status FROM items i "
                            "WHERE i.evidence_id=? AND json_extract(i.meta, '$.carved') IS NOT NULL", (ev,)).fetchall()
        notes = json.loads(con.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (ev,)).fetchone()[0])
        rec = con.execute("SELECT data FROM artifacts a JOIN items i ON i.id=a.item_id WHERE i.evidence_id=? AND "
                          "a.type='sqlite.recovered_record'", (ev,)).fetchall()
        job_status = con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0]
    finally:
        con.close()
    def _name_ok(r) -> bool:                    # Carved_<sector>[_<byte>].<ext> (Slack_... for file slack)
        m = json.loads(r["meta"])["carved"]
        sec, inner = divmod(int(m["source_offset"]), 512)
        pre, folder = ("Slack", "/[File slack]/") if m.get("source") == "slack" else ("Carved", "/[Carved files]/")
        return r["name"].startswith(f"{pre}_{sec}{'_' + str(inner) if inner else ''}.") and folder in r["vpath"]
    names_ok = all(_name_ok(r) for r in items)
    dup_sha = truth["duplicate_of_allocated"]["sha256"]
    dup_items = [r for r in items if r["sha256"] == dup_sha]
    dup_marked = [r for r in dup_items if str(json.loads(r["meta"])["carved"].get("duplicate_of") or "").endswith(
        truth["duplicate_of_allocated"].get("path") or "/Photos/holiday photo 2023.jpg")]
    sums = {r["sha256"] for r in items}
    intact = [p for p in truth["plants"] if p["kind"] == "intact"]
    meta_ok = all({"source_offset", "length", "method", "validation", "status"} <= set(json.loads(r["meta"])["carved"])
                  for r in items)
    partial_items = [r for r in items if json.loads(r["meta"])["carved"]["status"] == "partial"]
    deleted_rows = truth["sqlite_deleted_rows"]
    want = {v for rows in deleted_rows.values() for v in rows.values()}
    got_vals = set()
    for (d,) in rec:
        vals = (json.loads(d).get("values") or {})
        for v in vals.values():
            if isinstance(v, str):
                got_vals.add(v)
    return {"job_status": job_status, "carved_items": len(items), "names_generic": names_ok,
            "metadata_complete": meta_ok, "partial_items": len(partial_items),
            "intact_in_case": sum(1 for p in intact if p["sha256"] in sums), "intact_total": len(intact),
            "duplicate_items": len(dup_items), "duplicates_marked": len(dup_marked),
            "deduplicated": (notes.get("carve") or {}).get("deduplicated"),
            "sqlite_recovered_records": len(rec), "sqlite_deleted_rows": len(want),
            "sqlite_deleted_rows_recovered": len(want & got_vals), "carve_summary": notes.get("carve")}


# ======================================================================================== listings vs truth
def _walk(vol):
    fs = vol.open_fs()
    return fs, list(fs.walk()) if fs else []


def _match(by: dict, path: str):
    if "*" in path:
        pre = path.split("*")[0]
        return next((e for p, e in by.items() if p.startswith(pre)), None)
    return by.get(path)


_META_PREFIXES = ("/$", "/lost+found", "/[Orphaned files]", "/System Volume Information", "/.fseventsd")


def validate_synthetic(cases: list, imgdir: str) -> None:
    from analyser.image import open_image
    with open(os.path.join(FIX, "synth_truth.json"), encoding="utf-8") as f:
        truth = json.load(f)
    for image in ("synth_mbr.raw", "synth_gpt_fat32.raw", "synth_mbr.E01"):
        key = "synth_mbr.raw" if image.endswith(".E01") else image
        t = truth[key]
        path = os.path.join(imgdir, image)
        if not os.path.isfile(path):
            tc(cases, f"IM-{image}", f"{image}: available", "-", "-", "fixture present", "missing", "SKIP",
               "synth_truth.json")
            continue
        img = open_image(path)
        try:
            tag = image.replace(".", "_")
            vols = img.volumes()
            got_fs = {v.id: v.fs_type for v in vols}
            tc(cases, f"IM-{tag}-FS", f"{image}: volumes and file-system types", "partition table",
               "engine volumes vs builder layout", json.dumps(t["fs"], sort_keys=True),
               json.dumps(got_fs, sort_keys=True), got_fs == t["fs"], "synth_truth.json (builder)")
            if "layout" in t:
                parts = [p for p in t["layout"]["partitions"] if p["type"] not in ("f", "5")]
                want = [(p["start"] * 512, p["size"] * 512) for p in parts]
                got = [(v.offset, v.size) for v in vols]
                tc(cases, f"IM-{tag}-PT", f"{image}: partition offsets and sizes", "partition table / volume sizes",
                   "engine (offset, size) vs sfdisk layout written by the builder", str(want), str(got), got == want,
                   "synth_truth.json (sfdisk)")
            if image.endswith(".E01"):
                acq = img.acquisition()
                stored = {a: (acq.get(a) or "").lower() for a in ("md5", "sha1")}
                want = {"md5": t["md5"], "sha1": t["sha1"]}
                tc(cases, f"IM-{tag}-ACQ", f"{image}: stored acquisition hashes", "acquisition hashes",
                   "EWF stored MD5/SHA1 vs hashes of the raw image computed by the builder", json.dumps(want),
                   json.dumps(stored), stored == want, "synth_truth.json")
                res = img.hash_stream(("md5", "sha1", "sha256"))
                comp = {a: res[a] for a in ("md5", "sha1", "sha256")}
                ok = comp == {"md5": t["md5"], "sha1": t["sha1"], "sha256": t["sha256"]}
                tc(cases, f"IM-{tag}-VER", f"{image}: verification (re-hash of the media)", "verification result",
                   "Image.hash_stream vs builder hashes and vs the stored hashes", "match",
                   "match" if ok and stored == want else f"computed {comp}", ok and stored == want,
                   "synth_truth.json")
            else:
                h = hashlib.sha256()
                with open(path, "rb") as fh:
                    for b in iter(lambda: fh.read(1 << 20), b""):
                        h.update(b)
                res = img.hash_stream(("sha256",))
                tc(cases, f"IM-{tag}-MEDIA", f"{image}: media size and sha256", "volume sizes / acquisition hashes",
                   "Image.size + hash_stream vs builder", f"{t['size']} / {t['sha256'][:16]}",
                   f"{img.size} / {res['sha256'][:16]}", img.size == t["size"] and res["sha256"] == t["sha256"]
                   and h.hexdigest() == t["sha256"], "synth_truth.json")
            for v in vols:
                if v.id not in t["volumes"]:
                    continue
                _check_volume(cases, f"IM-{tag}-{v.id}", f"{image} {v.id} ({v.fs_type})", v, t["volumes"][v.id])
        finally:
            img.close()


def _check_volume(cases, cid, label, vol, expected) -> None:
    fs, ents = _walk(vol)
    by = {e.path: e for e in ents}
    src = "synth_truth.json (builder)"
    fs_type = vol.fs_type
    beta = MATURITY.get(fs_type)
    note = f"{fs_type} support is {beta}" if beta else ""
    missing = [t["path"] for t in expected if _match(by, t["path"]) is None]
    extra = sorted(p for p, e in by.items() if not p.startswith(_META_PREFIXES) and not e.virtual
                   and not any(_match({p: e}, t["path"]) for t in expected))
    tc(cases, f"{cid}-LIST", f"{label}: file/directory listing", "listings", "walk(include_deleted=True) paths vs truth",
       f"{len(expected)} entries", f"{len(expected) - len(missing)} found, missing {missing[:5]}, extra {extra[:5]}",
       not missing and not extra, src, note)
    sizes, dele, content, ads, times, kinds = [], [], [], [], [], []
    tol = 2 if fs_type in ("fat", "exfat") else 0
    n_times = 0
    for t in expected:
        e = _match(by, t["path"])
        if e is None:
            continue
        if e.is_dir != t["is_dir"]:
            kinds.append(t["path"])
        if e.deleted != t["deleted"] or e.allocated == t["deleted"] or e.orphan != t.get("orphan", False):
            dele.append(t["path"])
        if not t["is_dir"]:
            if e.size != t["size"]:
                sizes.append(f"{t['path']} {e.size}!={t['size']}")
            if t.get("sha256"):
                try:
                    with e.open() as fh:
                        if sha_stream(fh) != t["sha256"]:
                            content.append(t["path"])
                except Exception as ex:  # noqa: BLE001
                    content.append(f"{t['path']} ({type(ex).__name__})")
            if t.get("link_target") and e.link_target != t["link_target"]:
                content.append(f"{t['path']} link {e.link_target}")
            if "resident" in t and e.resident != t["resident"]:
                content.append(f"{t['path']} resident {e.resident}")
        for name, digest in (t.get("streams") or {}).items():
            try:
                with e.open(name) as fh:
                    if name not in e.streams or sha_stream(fh) != digest:
                        ads.append(f"{t['path']}:{name}")
            except Exception:  # noqa: BLE001
                ads.append(f"{t['path']}:{name}")
        if t.get("mtime") is not None and not t["deleted"] and not t["is_dir"]:
            n_times += 1
            m, a = e.times.get("modified"), e.times.get("accessed")
            if m is None or abs(m - t["mtime"]) > tol:
                times.append(f"{t['path']} modified {m}")
            if fs_type == "fat":           # FAT: last-access date only (midnight UTC here)
                ok_a = a is not None and a == t["mtime"] - t["mtime"] % 86400
            else:
                ok_a = a is not None and abs(a - t["mtime"]) <= tol
            if not ok_a:
                times.append(f"{t['path']} accessed {a}")
            if fs_type == "ntfs" and (e.times.get("created") is None or e.times.get("fn_created") is None):
                times.append(f"{t['path']} creation times missing")
    nfiles = sum(1 for t in expected if not t["is_dir"])
    tc(cases, f"{cid}-SIZE", f"{label}: file sizes and entry kinds", "sizes", "FileEntry.size / is_dir vs truth",
       f"{nfiles} sizes", "all equal" if not sizes and not kinds else f"diff {sizes[:4]} {kinds[:4]}",
       not sizes and not kinds, src, note)
    tc(cases, f"{cid}-DEL", f"{label}: deleted / allocated / orphan flags", "deleted flags",
       "FileEntry.deleted/allocated/orphan vs truth", f"{sum(t['deleted'] for t in expected)} deleted",
       "all equal" if not dele else f"diff {dele[:5]}", not dele, src, note)
    nsha = sum(1 for t in expected if t.get("sha256"))
    tc(cases, f"{cid}-SHA", f"{label}: content sha256 (incl. recoverable deleted files)", "sha256 of content",
       "sha256 of FileEntry.open() vs truth", f"{nsha} files", "all equal" if not content else f"diff {content[:5]}",
       not content, src, note)
    nads = sum(len(t.get("streams") or {}) for t in expected)
    if nads:
        tc(cases, f"{cid}-ADS", f"{label}: alternate data streams", "ADS", "named streams + sha256 vs truth",
           f"{nads} streams", "all equal" if not ads else f"diff {ads}", not ads, src, note)
    tc(cases, f"{cid}-TIME", f"{label}: timestamps", "timestamps",
       f"modified + accessed vs builder time (tolerance {tol}s; FAT access = date); creation/change times are "
       "set by the OS at build time: presence checked", f"{n_times} files", "all equal" if not times
       else f"diff {times[:4]}", not times, src, note)


def _mbr_independent(path: str) -> list[tuple[int, int]]:
    """Minimal MBR + extended-chain parser (second path for the partition table)."""
    out = []
    with open(path, "rb") as f:
        mbr = f.read(512)
        if mbr[510:512] != b"\x55\xaa":
            return out
        ext = None
        for i in range(4):
            e = mbr[446 + 16 * i:462 + 16 * i]
            typ, lba, n = e[4], struct.unpack("<I", e[8:12])[0], struct.unpack("<I", e[12:16])[0]
            if typ in (0x05, 0x0F, 0x85):
                ext = lba
            elif typ and n:
                out.append((lba * 512, n * 512))
        cur = ext
        hops = 0
        while cur is not None and hops < 64:
            f.seek(cur * 512)
            ebr = f.read(512)
            if ebr[510:512] != b"\x55\xaa":
                break
            e1, e2 = ebr[446:462], ebr[462:478]
            lba, n = struct.unpack("<I", e1[8:12])[0], struct.unpack("<I", e1[12:16])[0]
            if e1[4] and n:
                out.append(((cur + lba) * 512, n * 512))
            nxt = struct.unpack("<I", e2[8:12])[0]
            cur = ext + nxt if e2[4] and nxt else None
            hops += 1
    return out


def validate_dfvfs(cases: list, imgdir: str) -> None:
    from analyser.image import open_image
    src = "dfVFS test data (published contents/layout) + independent second path"
    # media identity across containers, independent reference = plain concatenation of the split raw image
    parts = [os.path.join(imgdir, f"ext2.splitraw.00{i}") for i in (0, 1)]
    if all(os.path.isfile(p) for p in parts):
        md5, h = hashlib.md5(), hashlib.sha256()
        size = 0
        for p in parts:
            with open(p, "rb") as f:
                b = f.read()
            md5.update(b)
            h.update(b)
            size += len(b)
        ref_sha, ref_md5 = h.hexdigest(), md5.hexdigest()
        for name in ("ext2.E01", "ext2.split.E01", "ext2.vmdk", "ext2.vhd", "ext2.vhdx", "ext2.qcow2",
                     "ext2.splitraw.000"):
            p = os.path.join(imgdir, name)
            if not os.path.isfile(p):
                continue
            img = open_image(p)
            try:
                hh, pos, tail_zero = hashlib.sha256(), 0, True
                while pos < img.size:                 # first <reference size> bytes; any rest must be zero
                    b = img.read(pos, min(1 << 20, img.size - pos))
                    if not b:
                        break
                    if pos + len(b) <= size:
                        hh.update(b)
                    else:
                        k = max(0, size - pos)
                        hh.update(b[:k])
                        tail_zero = tail_zero and not b[k:].strip(b"\x00")
                    pos += len(b)
                res = {"sha256": hh.hexdigest()}
                vol = img.volumes()[0]
                fs, ents = _walk(vol)
                paths = {e.path for e in ents}
                by = {e.path: e for e in ents}
                bad = [k for k, d in DFVFS_CORE.items() if k not in by or sha(by[k].open().read()) != d]
                ok = img.size >= size and tail_zero and res["sha256"] == ref_sha and paths == DFVFS_EXT_TREE \
                    and not bad
                tc(cases, f"IM-DF-{name}", f"{name} ({img.format}): media + ext2 listing + contents",
                   "listings / sha256 / volume sizes", "media sha256 vs concatenated split raw (containers that round the "
                   "media size up, e.g. VHD geometry, must pad with zeros); listing and contents vs published dfVFS "
                   "test data", f"{size} B, {ref_sha[:16]}, {len(DFVFS_EXT_TREE)} entries",
                   f"{img.size} B, {res['sha256'][:16]}, {len(paths)} entries, bad {bad}", ok, src)
                if img.format == "ewf" and name == "ext2.E01":
                    stored = (img.acquisition().get("md5") or "").lower()
                    tc(cases, "IM-DF-EWF-ACQ", "ext2.E01: stored MD5 + verification", "acquisition hash / "
                       "verification", "EWF stored MD5 vs MD5 of the concatenated split raw (no libewf involved)",
                       ref_md5, stored, stored == ref_md5, src)
            finally:
                img.close()
    # other file systems: core files + contents
    for name, vid, kw, fs_name in (("ext4.raw", None, {}, "ext"), ("gpt.raw", "p1", {}, "ext"),
                                   ("gpt.raw", "p2", {}, "ext"), ("mbr.raw", "p1", {}, "ext"),
                                   ("mbr.raw", "p5", {}, "ext"), ("fat12.raw", None, {}, "fat"),
                                   ("hfsplus.raw", None, {}, "hfs"), ("apfs.raw", None, {}, "apfs"),
                                   ("luks1.raw", None, {"passwords": ["luksde-TEST"]}, "ext"),
                                   ("bdetogo_reduced.raw", None, {"bitlocker_keys": ["bde-TEST"]}, "fat")):
        p = os.path.join(imgdir, name)
        if not os.path.isfile(p):
            continue
        img = open_image(p, **kw)
        try:
            vols = img.volumes()
            vol = vols[0] if vid is None else next(v for v in vols if v.id == vid)
            fs, ents = _walk(vol)
            by = {e.path: e for e in ents}
            bad = [k for k, d in DFVFS_CORE.items() if k not in by or sha(by[k].open().read()) != d]
            notes = [f"{fs_name} support is {MATURITY[fs_name]}"] if fs_name in MATURITY else []
            if "luks" in name:
                notes.append("LUKS support is beta")
            tc(cases, f"IM-DF-{name}-{vol.id}", f"{name} {vol.id} ({vol.fs_type}): published files + contents",
               "listings / sha256", "a_file, another_file, passwords.txt present with the published contents",
               f"{fs_name}, 3 files", f"{vol.fs_type}, bad {bad}", vol.fs_type == fs_name and not bad, src,
               "; ".join(notes))
        finally:
            img.close()
    # GPT vs libvsgpt, MBR vs independent parser
    p = os.path.join(imgdir, "gpt.raw")
    if os.path.isfile(p):
        try:
            import pyvsgpt
            g = pyvsgpt.volume()
            g.open(p)
            lib = [(g.get_partition(i).volume_offset, g.get_partition(i).size) for i in range(g.number_of_partitions)]
            g.close()
            img = open_image(p)
            got = [(v.offset, v.size) for v in img.volumes()]
            img.close()
            tc(cases, "IM-DF-GPT", "gpt.raw: GPT partition table", "partition table / volume sizes",
               "engine vs libvsgpt", str(lib), str(got), lib == got, "libvsgpt (second implementation)")
        except ImportError:
            tc(cases, "IM-DF-GPT", "gpt.raw: GPT partition table", "-", "-", "-", "libvsgpt missing", "SKIP", "-")
    for name in ("mbr.raw", "synth_mbr.raw"):
        p = os.path.join(imgdir, name)
        if os.path.isfile(p):
            ref = _mbr_independent(p)
            img = open_image(p)
            got = [(v.offset, v.size) for v in img.volumes()]
            img.close()
            tc(cases, f"IM-PT-{name}", f"{name}: MBR + extended partitions", "partition table / volume sizes",
               "engine vs independent MBR/EBR parser in this module", str(ref), str(got), ref == got,
               "independent parser")
    # FAT vs libfsfat
    try:
        import pyfsfat
        from analyser.image._io import LibyalFileObject
    except ImportError:
        pyfsfat = None
    for name, vid in (("fat12.raw", None), ("synth_mbr.raw", "p5"), ("synth_mbr.raw", "p7"),
                      ("synth_gpt_fat32.raw", "p1")):
        p = os.path.join(imgdir, name)
        if not os.path.isfile(p) or pyfsfat is None:
            continue
        img = open_image(p)
        try:
            vols = img.volumes()
            v = vols[0] if vid is None else next(x for x in vols if x.id == vid)
            fs, ents = _walk(v)
            ours = {e.path: (e.is_dir, e.size, None if e.is_dir else sha(e.open().read())) for e in ents
                    if not e.deleted}
            lib = {}
            fv = pyfsfat.volume()
            fv.open_file_object(LibyalFileObject(v.source))

            def rec(d, pth):
                for i in range(d.number_of_sub_file_entries):
                    s = d.get_sub_file_entry(i)
                    q = pth.rstrip("/") + "/" + s.name
                    isdir = bool(s.file_attribute_flags & 0x10)
                    lib[q] = (isdir, 0 if isdir else s.size, None if isdir else sha(s.read_buffer(s.size)))
                    if isdir:
                        rec(s, q)
            rec(fv.root_directory, "/")
            diff = sorted(set(ours.items()) ^ set(lib.items()))
            tc(cases, f"IM-FAT-{name}-{v.id}", f"{name} {v.id}: FAT listing + contents", "listings / sizes / sha256",
               "engine (own FAT parser) vs libfsfat", f"{len(lib)} entries", f"{len(ours)} entries, diff {diff[:3]}",
               not diff, "libfsfat (second implementation)")
        finally:
            img.close()
    # NTFS special streams, VSS
    p = os.path.join(imgdir, "ntfs.raw")
    if os.path.isfile(p):
        img = open_image(p)
        try:
            fs, ents = _walk(img.volumes()[0])
            by = {e.path: e for e in ents}
            got = {k: by[k].streams if k in by else None for k in ("/$BadClus", "/$Secure")}
            ok = "$Bad" in (got["/$BadClus"] or []) and "$SDS" in (got["/$Secure"] or [])
            tc(cases, "IM-DF-NTFS-ADS", "ntfs.raw: NTFS named streams", "ADS", "$BadClus:$Bad and $Secure:$SDS "
               "listed (NTFS specification)", "$Bad, $SDS", str(got), ok, "NTFS specification / dfVFS test data")
        finally:
            img.close()
    p = os.path.join(imgdir, "vss.raw")
    if os.path.isfile(p):
        img = open_image(p)
        try:
            ids = [v.id for v in img.volumes(include_vss=True)]
            tc(cases, "IM-DF-VSS", "vss.raw: Volume Shadow Copies as volumes", "VSS", "stores exposed as volumes",
               "p1, vss1, vss2", ", ".join(ids), ids == ["p1", "vss1", "vss2"], "dfVFS test data (2 stores)",
               "VSS support is beta")
        finally:
            img.close()


# ======================================================================================== suite / report
def suite_images(cases: list, work: str, *, progress=None, carving: bool = True, ingest: bool = True,
                 workers: int = 0) -> dict:
    """Append image test cases (validation/engine.py format, suite 'images') and return metrics."""
    def say(msg):
        if progress:
            progress("images", msg)
    imgdir = expand_fixtures(work)
    say("synthetic images vs builder ground truth")
    validate_synthetic(cases, imgdir)
    say("dfVFS images vs published data + independent second paths")
    validate_dfvfs(cases, imgdir)
    metrics: dict = {}
    if carving:
        say("carving: building the planted image")
        out = os.path.join(work, "carve_test.raw")
        truth = build_carving_image(os.path.join(imgdir, "synth_mbr.raw"), out)
        m = evaluate_carving(out, truth, workers=workers)
        metrics["carving"] = m
        say(f"carving: recall {m['intact_recall']} precision {m['precision']}")
        tc(cases, "IM-CV-RECALL", "Carving: intact planted files recovered byte-identical", "carving recall",
           "carve all volumes; carved sha256 == planted sha256 at the planted offset, validation 'valid'",
           ">= 0.95", f"{m['intact_recovered']}/{m['intact_total']} = {m['intact_recall']}",
           (m["intact_recall"] or 0) >= 0.95, "planted ground truth", _fails(m, ("intact", "duplicate")))
        tc(cases, "IM-CV-PARTIAL", "Carving: partially overwritten files flagged 'partial'", "carving",
           "validation 'partial' at the planted offset; carved bytes start with the intact original prefix",
           f"{m['partial_total']}/{m['partial_total']}", f"{m['partial_flagged']}/{m['partial_total']}",
           m["partial_flagged"] == m["partial_total"], "planted ground truth", _fails(m, ("partial",)))
        tc(cases, "IM-CV-PRECISION", "Carving: precision (kept carved files that are real)", "carving precision",
           "kept (valid/partial) carved files at a planted offset / all kept; decoy headers must be dropped",
           ">= 0.9, 0 decoys kept", f"{m['true_positives']}/{m['kept']} = {m['precision']}, decoys kept "
           f"{m['decoys_kept']}/{m['decoys_total']}", (m["precision"] or 0) >= 0.9 and m["decoys_kept"] == 0,
           "planted ground truth", json.dumps(m["false_positives"][:5]) if m["false_positives"] else "")
        if ingest:
            say("carving: full_carve ingest of the planted image")
            try:
                ig = evaluate_carving_ingest(out, truth, work)
                metrics["carving_ingest"] = ig
                ok = (ig["job_status"] == "done" and ig["names_generic"] and ig["metadata_complete"]
                      and ig["duplicate_items"] == ig["duplicates_marked"] >= 1
                      and ig["intact_in_case"] == ig["intact_total"])
                tc(cases, "IM-CV-INGEST", "Carving in processing (profile full_carve)", "carving / provenance",
                   "items under [Carved files] / [File slack] named Carved_<sector>.<ext> / Slack_<sector>_<byte>, "
                   "carve metadata, a carved copy of an allocated file kept but marked 'duplicate of' that file, "
                   "every intact plant present", "all", json.dumps(
                       {k: ig[k] for k in ("job_status", "carved_items", "names_generic", "metadata_complete",
                                           "duplicate_items", "duplicates_marked", "intact_in_case",
                                           "intact_total")}),
                   ok, "planted ground truth")
                tc(cases, "IM-CV-SQLITE", "SQLite deleted-record recovery (carved database)", "record recovery",
                   "recovered records contain the text of deleted rows (best effort; see docs)",
                   f">= 50% of {ig['sqlite_deleted_rows']} deleted rows",
                   f"{ig['sqlite_deleted_rows_recovered']}/{ig['sqlite_deleted_rows']} "
                   f"({ig['sqlite_recovered_records']} records)",
                   ig["sqlite_deleted_rows_recovered"] >= ig["sqlite_deleted_rows"] // 2, "sqlite3-built database",
                   "rows moved by b-tree rebalancing are not recoverable")
            except Exception as e:  # noqa: BLE001
                import traceback
                tc(cases, "IM-CV-INGEST", "Carving in processing (profile full_carve)", "-", "-", "completes",
                   f"error: {type(e).__name__}: {e}", False, "-", traceback.format_exc()[-800:])
    # deleted-data recovery: metadata carving, overwritten detection, signature analysis (recovery_validation.py)
    say("recovery: metadata carving scenario")
    try:
        from validation.recovery_validation import suite_recovery
        metrics["recovery"] = suite_recovery(cases, imgdir, work, tc, ingest=ingest)
    except Exception as e:  # noqa: BLE001
        import traceback
        tc(cases, "IM-MC-ERR", "Metadata carving scenario", "-", "-", "completes",
           f"error: {type(e).__name__}: {e}", False, "-", traceback.format_exc()[-800:])
    return metrics


def _fails(m: dict, kinds) -> str:
    bad = [f"{r['name']}: found={r['found']} validation={r['validation']}" for r in m["plants"]
           if r["kind"] in kinds and not r["ok"]]
    return "; ".join(bad)


def markdown(rep: dict) -> str:
    s = rep["summary"]
    lines = [f"# Disk-image validation report ({rep['report_id']})", "",
             f"Generated {rep['generated_utc']} by {rep['tool']}. Verdict: **{s['verdict']}** - "
             + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items())) + f" ({s['duration_secs']} s).",
             "", "Methodology and acceptance criteria: docs/validation/images.md.", "",
             "| ID | Test | Expected | Actual | Result | Source |", "|---|---|---|---|---|---|"]
    for c in rep["test_cases"]:
        def cell(x):
            return str(x).replace("|", "/").replace("\n", " ")[:160]
        lines.append(f"| {c['id']} | {cell(c['title'])}{(' - ' + cell(c['notes'])) if c['notes'] else ''} | "
                     f"{cell(c['expected'])} | {cell(c['actual'])} | {c['result']} | {cell(c['source'])} |")
    m = (rep.get("metrics") or {}).get("carving")
    if m:
        lines += ["", "## Carving", "",
                  f"* Intact recall: {m['intact_recovered']}/{m['intact_total']} ({m['intact_recall']})",
                  f"* Partial files flagged: {m['partial_flagged']}/{m['partial_total']}",
                  f"* Precision: {m['true_positives']}/{m['kept']} ({m['precision']}); decoys kept "
                  f"{m['decoys_kept']}/{m['decoys_total']}",
                  f"* Scanned {m['bytes_scanned']} bytes in {m['seconds']} s", "",
                  "| Plant | Volume | Offset | Kind | Found | Validation | Carved / planted bytes | OK |",
                  "|---|---|---|---|---|---|---|---|"]
        for r in m["plants"]:
            lines.append(f"| {r['name']} | {r['volume']} | {r['offset']} | {r['kind']} | {r['found']} | "
                         f"{r['validation']} | {r['carved_length']} / {r['planted_length']} | {r['ok']} |")
        if m["false_positives"]:
            lines += ["", "False positives:", ""] + [f"* {json.dumps(x)}" for x in m["false_positives"]]
    ig = (rep.get("metrics") or {}).get("carving_ingest")
    if ig:
        lines += ["", "## Carving during processing (profile full_carve)", ""] + [
            f"* {k}: {v}" for k, v in ig.items() if k != "carve_summary"]
    return "\n".join(lines) + "\n"


def run(out_dir: str, *, carving: bool = True, ingest: bool = True, workers: int = 0, keep: bool = False,
        progress=None) -> dict:
    from analyser.core.version import TOOL_NAME, TOOL_VERSION
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="ca-imgval-")
    t0 = time.time()
    cases: list = []
    try:
        metrics = suite_images(cases, work, progress=progress, carving=carving, ingest=ingest, workers=workers)
        counts = collections.Counter(c["result"] for c in cases)
        verdict = "FAIL" if counts.get("FAIL") else ("PASS" if counts.get("PASS") else "INCOMPLETE")
        gen = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
        rep = {"format": "case-analyser-image-validation", "format_version": 1, "report_id": f"IMGVAL-{stamp}",
               "generated_at": gen, "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(gen)),
               "tool": f"{TOOL_NAME} {TOOL_VERSION}",
               "summary": {"verdict": verdict, "counts": dict(counts), "total": len(cases),
                           "duration_secs": round(time.time() - t0, 1)},
               "test_cases": cases, "metrics": metrics, "maturity": MATURITY}
        base = os.path.join(out_dir, f"image-validation-{stamp}")
        with open(base + ".json", "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1, default=str)
        with open(base + ".md", "w", encoding="utf-8") as f:
            f.write(markdown(rep))
        rep["files"] = [base + ".json", base + ".md"]
        return rep
    finally:
        if keep:
            print("work directory kept:", work, file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Disk-image validation (docs/validation/images.md)")
    ap.add_argument("--out", default=os.path.join(ROOT, "validation", "reports"))
    ap.add_argument("--no-carving", action="store_true")
    ap.add_argument("--no-ingest", action="store_true", help="skip the full_carve processing check")
    ap.add_argument("--workers", type=int, default=0)
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args(argv)
    rep = run(a.out, carving=not a.no_carving, ingest=not a.no_ingest, workers=a.workers, keep=a.keep,
              progress=lambda ph, msg: print(f"[{ph}] {msg}", flush=True))
    for c in rep["test_cases"]:
        if c["result"] != "PASS":
            print(f"  {c['result']:4s} {c['id']}: {c['title']}: expected {c['expected']} / actual {c['actual']}")
    s = rep["summary"]
    print(f"Result: {s['verdict']} " + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items())))
    for p in rep["files"]:
        print(" ", p)
    return 1 if s["counts"].get("FAIL") else 0


if __name__ == "__main__":
    sys.exit(main())
