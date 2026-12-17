"""Self-check for the generated demo dataset.

    python -m demo.verify_demo_data DIR
Opens every archive (recursively, with the demo password), parses every e-mail,
reads EXIF GPS, opens SQLite / Office / PDF files, validates IBANs and Luhn.
Exit code 0 if all checks pass.
"""
from __future__ import annotations

import collections
import email
import email.policy
import gzip
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tarfile
import zipfile

from .story import iban_valid, luhn_ok

PASSWORDS = ["Harbour2024!"]
EXPECTED_FILES = [
    "Seized_USB_Drive/Scans/BL_AURL2403117_surrendered_scan.pdf",
    "Seized_USB_Drive/Scans/scan_note_0313.pdf",
    "Seized_USB_Drive/Scans/hisaab_mai_2024_scan.pdf",
    "Custodian_B_Laura_Finch/Finance/Scans/Payment_approval_BRC-2024-019_signed.pdf",
    "Custodian_B_Laura_Finch/Finance/Scans/cash_deposit_slips_2024-03.tif",
    "Phone_Extraction_Sam_Okoro/Pictures/Screenshots/Screenshot_20240314-061602.png",
    "Custodian_A_Ravi_Mehta/AppData/Thunderbird/Profiles/k3x9q2ty.default-release/Mail/Local Folders/Inbox",
    "Custodian_B_Laura_Finch/Mail/Private/laura_home.mboxrd",
    "Custodian_B_Laura_Finch/Mail/Archive/mail_backup_2024-04.zip",
    "Seized_USB_Drive/Backups/mail_export.7z",
]
IBAN_RE = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?)\b")
CARD_RE = re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b")
CONT_RE = re.compile(r"\b[A-Z]{3}U\d{7}\b")


class Checker:
    def __init__(self):
        self.counts = collections.Counter()
        self.problems: list[str] = []
        self.expected: list[str] = []
        self.msgids: set[str] = set()
        self.replies: list[str] = []
        self.ibans = collections.Counter()
        self.cards = collections.Counter()
        self.containers = collections.Counter()
        self.hashes = collections.defaultdict(list)
        self.gps = 0
        self.max_depth = 0

    def text_scan(self, text: str):
        for m in IBAN_RE.finditer(text):
            v = m.group(1).replace(" ", "")
            if len(v) >= 15 and v[:2] in ("GB", "DE", "AE"):
                self.ibans[v] += 1
                if not iban_valid(v):
                    self.problems.append(f"invalid IBAN {v}")
        for m in CARD_RE.finditer(IBAN_RE.sub(" ", text)):  # don't read IBAN digit groups as cards
            v = re.sub(r"\D", "", m.group(0))
            self.cards[v] += 1
            if not luhn_ok(v):
                self.problems.append(f"card fails Luhn {v}")
        for m in CONT_RE.finditer(text):
            self.containers[m.group(0)] += 1

    def eml(self, data: bytes, where: str, depth: int):
        msg = email.message_from_bytes(data, policy=email.policy.default)
        self.counts["email parsed"] += 1
        mid = msg["Message-ID"]
        if not mid or not msg["Date"] or not msg["From"]:
            self.problems.append(f"email missing headers: {where}")
        self.msgids.add(str(mid))
        if msg["In-Reply-To"]:
            self.replies.append(str(msg["In-Reply-To"]))
        body = msg.get_body(preferencelist=("plain",))
        if body:
            self.text_scan(body.get_content())
        for part in msg.iter_attachments():
            self.counts["email attachments"] += 1
            self.item(part.get_filename(), part.get_payload(decode=True), f"{where}!/{part.get_filename()}", depth + 1)

    def mbox(self, data: bytes, where: str, depth: int, rd: bool = False):
        """Split an mbox (mboxo / mboxrd, with or without extension) and parse each message."""
        msgs, cur = [], None
        prev_blank = True
        for ln in data.split(b"\n"):
            if ln.startswith(b"From ") and prev_blank:
                cur = []
                msgs.append(cur)
            elif cur is not None:
                if ln.startswith(b">") and ln.lstrip(b">").startswith(b"From "):
                    ln = ln[1:]  # mboxrd un-escaping (one level)
                cur.append(ln)
            prev_blank = ln.strip() == b""
        for i, m in enumerate(msgs):
            raw = b"\n".join(m)
            self.eml(raw, f"{where}!/{i + 1:04d}", depth + 1)
        self.counts["mbox messages"] += len(msgs)
        self.counts["mbox files" + (" (no extension)" if "." not in where.rsplit("/", 1)[-1].rsplit("!/", 1)[-1] else "")] += 1
        if rd:
            if not any(b">From the April" in b"\n".join(m) for m in msgs):
                self.problems.append(f"mboxrd un-escaping check failed: {where}")
            else:
                self.counts["mboxrd '>From' escaping verified"] += 1
        return len(msgs)

    def item(self, name: str, data: bytes, where: str, depth: int = 0):
        self.max_depth = max(self.max_depth, depth)
        self.hashes[hashlib.sha256(data).hexdigest()].append(where)
        ext = os.path.splitext(name)[1].lower()
        try:
            if ext == ".eml":
                self.eml(data, where, depth)
            elif ext == ".zip":
                try:
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        for n in z.namelist():
                            self.item(n, z.read(n), f"{where}!/{n}", depth + 1)
                    self.counts["zip opened"] += 1
                except zipfile.BadZipFile:
                    self.counts["zip corrupt (expected trap)"] += 1
                    self.expected.append(f"corrupt zip: {where}")
            elif ext == ".7z":
                import py7zr
                ok = False
                for pw in [None] + PASSWORDS:
                    try:
                        with py7zr.SevenZipFile(io.BytesIO(data), "r", password=pw) as z:
                            files = z.readall() if hasattr(z, "readall") else None
                            if files is None:
                                import tempfile
                                with tempfile.TemporaryDirectory() as td:
                                    z.extractall(td)
                                    files = {}
                                    for r, _, fs in os.walk(td):
                                        for fn in fs:
                                            files[os.path.relpath(os.path.join(r, fn), td)] = open(os.path.join(r, fn), "rb")
                            for n, bio in files.items():
                                self.item(n, bio.read(), f"{where}!/{n}", depth + 1)
                        ok = True
                        self.counts["7z opened" + (" (with password)" if pw else "")] += 1
                        break
                    except Exception:
                        continue
                if not ok:
                    self.counts["7z encrypted, password unknown (expected trap)"] += 1
                    self.expected.append(f"unknown-password 7z: {where}")
            elif name.endswith(".tar.gz"):
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                    for m in tf.getmembers():
                        if m.isfile():
                            self.item(m.name, tf.extractfile(m).read(), f"{where}!/{m.name}", depth + 1)
                self.counts["tar.gz opened"] += 1
            elif ext == ".gz":
                self.item(name[:-3], gzip.decompress(data), f"{where}!/{name[:-3]}", depth + 1)
                self.counts["gz opened"] += 1
            elif ext in (".mbox", ".mboxrd") or (ext == "" and data[:5] == b"From "):
                self.mbox(data, where, depth, rd=(ext == ".mboxrd"))
            elif ext in (".tif", ".tiff"):
                from PIL import Image
                im = Image.open(io.BytesIO(data))
                self.counts["scanned TIFF pages (need OCR)"] += getattr(im, "n_frames", 1)
            elif ext in (".jpg", ".jpeg", ".png"):
                if data[:4] == b"%PDF":
                    self.counts["PDF disguised as image (expected trap)"] += 1
                    self.expected.append(f"extension mismatch: {where}")
                    return
                from PIL import Image
                im = Image.open(io.BytesIO(data))
                im.verify()
                im = Image.open(io.BytesIO(data))
                ex = im.getexif()
                g = ex.get_ifd(0x8825)
                if g and 2 in g and 4 in g:
                    lat = sum(float(v) / d for v, d in zip(g[2], (1, 60, 3600))) * (1 if g[1] == "N" else -1)
                    lon = sum(float(v) / d for v, d in zip(g[4], (1, 60, 3600))) * (1 if g[3] == "E" else -1)
                    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                        self.problems.append(f"bad GPS {where}")
                    self.gps += 1
                self.counts[f"image {im.format}"] += 1
            elif ext == ".docx":
                import docx
                d = docx.Document(io.BytesIO(data))
                self.text_scan("\n".join(p.text for p in d.paragraphs))
                self.counts["docx opened"] += 1
            elif ext == ".xlsx":
                import openpyxl
                wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
                for ws in wb.worksheets:
                    for row in ws.iter_rows(values_only=True):
                        self.text_scan(" | ".join("" if c is None else str(c) for c in row))
                self.counts["xlsx opened"] += 1
            elif ext == ".pptx":
                from pptx import Presentation
                Presentation(io.BytesIO(data))
                self.counts["pptx opened"] += 1
            elif ext == ".pdf":
                from pypdf import PdfReader
                r = PdfReader(io.BytesIO(data))
                texts = [p.extract_text() or "" for p in r.pages]
                t = "\n".join(texts)
                img_pages = sum(1 for p in r.pages if len(p.images) and len((p.extract_text() or "").strip()) < 20)
                if img_pages == len(r.pages):
                    self.counts["scanned PDF, image-only (needs OCR)"] += 1
                    return
                if img_pages:
                    self.counts["mixed PDF (text + scanned pages)"] += 1
                if len(t) < 50:
                    self.problems.append(f"pdf has no text {where}")
                self.text_scan(t)
                self.counts["pdf text extracted"] += 1
            elif ext in (".txt", ".csv", ".html", ".log", ".vcf", ".ics", ".rtf", ".json"):
                t = data.decode("utf-8")
                if ext == ".json":
                    j = json.loads(t)
                    self.counts["telegram messages"] += len(j.get("messages", []))
                self.text_scan(t)
                self.counts[f"text {ext}"] += 1
        except Exception as e:  # noqa: BLE001
            self.problems.append(f"{where}: {type(e).__name__}: {e}")


def main(root: str) -> int:
    c = Checker()
    by_ext = collections.Counter()
    total = 0
    for r, _, fs in os.walk(root):
        for fn in fs:
            full = os.path.join(r, fn)
            rel = os.path.relpath(full, root)
            total += os.path.getsize(full)
            by_ext[os.path.splitext(fn)[1].lower() or fn] += 1
            data = open(full, "rb").read()
            if fn in ("History", "places.sqlite"):
                con = sqlite3.connect(f"file:{full}?mode=ro", uri=True)
                tabs = ["urls", "visits", "downloads", "keyword_search_terms"] if fn == "History" else \
                       ["moz_places", "moz_historyvisits", "moz_bookmarks"]
                for t in tabs:
                    c.counts[f"sqlite {fn}.{t} rows"] += con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                if fn == "History":
                    for (u,) in con.execute("SELECT url FROM urls"):
                        c.text_scan(u)
                con.close()
            elif fn.endswith(".exe"):
                if data[:2] == b"MZ":
                    c.counts["MZ stub (harmless)"] += 1
            else:
                c.item(fn, data, rel)
    for rel in EXPECTED_FILES:
        if not os.path.exists(os.path.join(root, *rel.split("/"))):
            c.problems.append(f"missing expected file {rel}")
    if c.counts["scanned PDF, image-only (needs OCR)"] < 3:
        c.problems.append("expected >= 3 image-only scanned PDFs")
    if c.counts["mixed PDF (text + scanned pages)"] < 1:
        c.problems.append("expected a mixed text+scan PDF")
    dups = {h: w for h, w in c.hashes.items() if len(w) > 1}
    missing = [x for x in c.replies if x not in c.msgids]
    print(f"Files on disk: {sum(by_ext.values())}  ({total / 1e6:.1f} MB)")
    print("By extension:", dict(by_ext.most_common()))
    print("\nChecks:")
    for k, v in sorted(c.counts.items()):
        print(f"  {k:50s} {v}")
    print(f"  {'images with EXIF GPS':50s} {c.gps}")
    print(f"  {'max nesting depth (archive/attachment levels)':50s} {c.max_depth}")
    print(f"  {'duplicate content groups (sha256)':50s} {len(dups)}")
    print(f"  {'distinct IBANs (all checksum-valid)':50s} {len(c.ibans)}")
    print(f"  {'distinct card numbers (all Luhn-valid)':50s} {len(c.cards)}")
    print(f"  {'distinct container numbers':50s} {len(c.containers)}")
    print(f"  {'replies whose parent Message-ID exists':50s} {len(c.replies) - len(missing)}/{len(c.replies)}")
    print("\nExpected traps found:")
    for e in c.expected:
        print("  -", e)
    if c.problems:
        print("\nPROBLEMS:")
        for p in c.problems:
            print("  !", p)
        return 1
    print("\nALL CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "./demo_data"))
