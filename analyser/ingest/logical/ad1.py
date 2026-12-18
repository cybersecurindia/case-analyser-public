"""AccessData AD1 logical images ("custom content images" written by FTK Imager) — read-only parser + expander.

Own implementation from public format notes (no code copied; sources in docs/validation/logical-images.md):
P. C. Bjelland's "AccessData Format (AD1)" notes (pyad1, Apache-2.0), SecurityRonin/ad1-forensic docs/format.md
(Apache-2.0), the TRACE Forensic Toolkit AD1 reader description (MIT) and the attribute-key names published in
fox-it/dissect.evidence (read for the constants only; no code taken).

Layout (all little-endian):
* Every segment file (.ad1, .ad2, ...) starts with a 512-byte margin: "ADSEGMENTEDFILE\\0", segment number (u32 @24),
  segment count (u32 @28), segment size incl. margin (u64 @32). Addresses skip every margin, so the payloads of the
  segments form one logical stream.
* Logical address 0: image header "ADLOGICALIMAGE", version (u32 @16, 3 or 4), zlib chunk size (u32 @24), first
  item (u64 @36), source name length (u32 @44); the name is at 48 (v3) or at the address in u64 @52 (v4).
* Item: next sibling, first child, first metadata record, chunk table, decompressed size (5 x u64), item type
  (u32 @40: 0 file, 2 deleted, 5 folder), name length (u32 @44), name, parent address (u64).
* Chunk table: count (u64) and count+1 addresses bounding independent zlib streams of <= chunk size bytes.
* Metadata record: next (u64), category (u32), key (u32), length (u32), value (text): hashes (1/0x5001 MD5,
  1/0x5002 SHA-1), size (3/3), flags (4/...), times (5/7 accessed, 5/8 created, 5/9 modified,
  'YYYYMMDDTHHMMSS[.ffffff]', treated as UTC), NTFS details (0xa0xx).
* Encrypted images start with "ADCRYPT\\0" instead: detected and reported, never opened (see docs).

Image hash (what FTK Imager logs in <name>.ad1.txt): MD5/SHA-1 over the header, the 372-byte trailer of the last
segment (v4), every item's structure and metadata records in file order, then the digest of all decompressed content
in that order. Computed in the same pass as the expansion when items are stored contiguously (they are in FTK output).
"""
from __future__ import annotations

import calendar
import hashlib
import io
import os
import re
import struct
import zlib
from dataclasses import dataclass, field

MARGIN = 512
SEG_MAGIC = b"ADSEGMENTEDFILE\x00"
IMG_MAGIC = b"ADLOGICALIMAGE"
CRYPT_MAGIC = b"ADCRYPT\x00"
TRAILER_V4 = 372

ITEM_FILE, ITEM_DELETED, ITEM_FOLDER = 0, 2, 5
CAT_HASH, CAT_CLASS, CAT_SIZE, CAT_FLAG, CAT_TIME = 1, 2, 3, 4, 5
K_MD5, K_SHA1 = 0x5001, 0x5002
K_ACCESSED, K_CREATED, K_MODIFIED, K_MFT_CHANGED = 0x7, 0x8, 0x9, 0xA002

# attribute keys with a known meaning (category 4 flags are "true"/"false" strings)
FLAG_KEYS = {0xD: "encrypted", 0xE: "compressed", 0x1E: "actual_file", 0x1002: "hidden", 0x1003: "system",
             0x1004: "read_only", 0x1005: "archive", 0xA003: "mft_resident", 0xA004: "offline", 0xA005: "sparse",
             0xA006: "temporary"}
NAMED_KEYS = {0x2: "file_class", 0x3: "size", 0x4: "physical_size", 0x6: "start_cluster", 0x1F: "start_sector",
              0x24: "ads_count", 0x1001: "short_name", 0xA001: "mft_record", 0xA007: "owner_sid",
              0xA008: "owner_name", 0xA009: "group_sid", 0xA00A: "group_name", 0xA020: "fn_size",
              0xA021: "fn_physical_size", 0xA028: "indx_name", 0xA029: "indx_size"}
TIME_KEYS = {K_ACCESSED: "accessed", K_CREATED: "created", K_MODIFIED: "modified", K_MFT_CHANGED: "mft_changed",
             0xA01C: "fn_created", 0xA01D: "fn_modified", 0xA01E: "fn_accessed", 0xA01F: "fn_changed",
             0xA02B: "indx_created", 0xA02C: "indx_modified", 0xA02D: "indx_accessed", 0xA02E: "indx_changed"}

MAX_ITEMS = 20_000_000
MAX_NAME = 1 << 16
MAX_VALUE = 1 << 20
MAX_META_RECORDS = 10_000


class AD1Error(Exception):
    """Structure of the AD1 image is damaged or not readable."""


class AD1Encrypted(AD1Error):
    pass


class AD1MissingSegment(AD1Error):
    pass


# ----------------------------------------------------------------------------------------------- detection
def head_kind(head: bytes) -> str | None:
    """'segment' (ADSEGMENTEDFILE), 'encrypted' (ADCRYPT) or None."""
    if head.startswith(SEG_MAGIC):
        return "segment"
    if head.startswith(CRYPT_MAGIC):
        return "encrypted"
    return None


def segment_info(head: bytes) -> tuple[int, int]:
    """(segment number, segment count) from a segment margin."""
    if len(head) < 32:
        return 0, 0
    return struct.unpack_from("<II", head, 24)


_SEG_EXT = re.compile(r"\.ad(\d+)$", re.I)


def segment_paths(path: str) -> list[str | None]:
    """All segment files of the image that `path` belongs to, by number (None where a segment is missing).
    The count comes from the first segment's margin; names .ad1, .ad2, ... in any letter case."""
    m = _SEG_EXT.search(path)
    folder, base = os.path.split(path)
    if not m:
        return [path]
    stem = base[: -len(m.group(0))]
    found: dict[int, str] = {}
    try:
        names = os.listdir(folder or ".")
    except OSError:
        names = [base]
    for n in names:
        mm = _SEG_EXT.search(n)
        if mm and n[: -len(mm.group(0))] == stem:
            found.setdefault(int(mm.group(1)), os.path.join(folder, n))
    first = found.get(1)
    count = 0
    if first:
        try:
            with open(first, "rb") as f:
                _, count = segment_info(f.read(64))
        except OSError:
            count = 0
    count = max(count, max(found) if found else 1, 1)
    return [found.get(i) for i in range(1, count + 1)]


# ----------------------------------------------------------------------------------------------- values
_TS = re.compile(r"^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(?:\.(\d{1,9}))?$")


def parse_time(text: str | None) -> float | None:
    """'YYYYMMDDTHHMMSS[.ffffff]' (UTC) -> epoch seconds."""
    m = _TS.match((text or "").strip())
    if not m:
        return None
    y, mo, d, h, mi, s = (int(g) for g in m.groups()[:6])
    try:
        t = calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0))
    except (ValueError, OverflowError):
        return None
    frac = m.group(7)
    return float(t) + (int(frac) / 10 ** len(frac) if frac else 0.0)


def _text(raw: bytes) -> str:
    return raw.split(b"\x00", 1)[0].decode("utf-8", "replace")


# ----------------------------------------------------------------------------------------------- stream
class _Stream:
    """Random access to the logical address space (segment payloads without their margins)."""

    def __init__(self, handles: list, payload: int):
        self.handles = handles          # file objects; None = segment missing
        self.payload = payload

    def read(self, addr: int, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            idx, within = divmod(addr, self.payload)
            if idx >= len(self.handles):
                raise AD1Error(f"address {addr} lies beyond the last segment ({len(self.handles)})")
            fh = self.handles[idx]
            if fh is None:
                raise AD1MissingSegment(f"data lies in segment {idx + 1}, which is not present")
            want = min(n, self.payload - within)
            fh.seek(MARGIN + within)
            d = fh.read(want)
            if len(d) != want:
                raise AD1Error(f"segment {idx + 1} ends early (truncated)")
            out += d
            addr += want
            n -= want
        return bytes(out)


@dataclass
class AD1Item:
    addr: int
    path: str                     # '/'-joined original names
    name: str
    kind: int
    size: int
    table: int
    records: list = field(default_factory=list)      # (category, key, raw value bytes, raw record bytes)
    parent_is_file: bool = False
    end: int = 0                  # address right after this item's stored structure (for contiguity)
    struct_bytes: bytes = b""     # header + name + parent (hashed into the image hash)

    @property
    def is_dir(self) -> bool:
        return self.kind == ITEM_FOLDER

    def value(self, cat: int, key: int) -> str | None:
        for c, k, v, _raw in self.records:
            if c == cat and k == key:
                return _text(v)
        return None

    def info(self) -> dict:
        """Times, hashes, attributes as JSON-able dict."""
        times, raw_times, flags, attrs, other = {}, {}, [], {}, {}
        md5 = sha1 = None
        for c, k, v, _raw in self.records:
            t = _text(v)
            if c == CAT_HASH and k == K_MD5:
                md5 = t.strip().lower() or None
            elif c == CAT_HASH and k == K_SHA1:
                sha1 = t.strip().lower() or None
            elif k in TIME_KEYS and (c == CAT_TIME or _TS.match(t.strip() or "-")):
                raw_times[TIME_KEYS[k]] = t
                ts = parse_time(t)
                if ts is not None:
                    times[TIME_KEYS[k]] = ts
            elif c == CAT_FLAG and k in FLAG_KEYS:
                if t.lower() == "true":
                    flags.append(FLAG_KEYS[k])
            elif k in NAMED_KEYS:
                attrs[NAMED_KEYS[k]] = t
            else:
                other[f"{c}/{k:#x}"] = t[:200]
        return {"times": times, "raw_times": raw_times, "flags": flags, "attrs": attrs, "other": other,
                "md5": md5, "sha1": sha1}


class AD1Image:
    """An opened AD1 image (all segments). Use AD1Image.open(path) or AD1Image.from_fileobj(fh)."""

    def __init__(self, handles: list, names: list[str | None], own: bool = True):
        self._own = own
        self.handles = handles
        self.segment_names = names
        first = handles[0]
        if first is None:
            raise AD1MissingSegment("the first segment is missing")
        first.seek(0)
        margin = first.read(MARGIN)
        if margin.startswith(CRYPT_MAGIC):
            raise AD1Encrypted("Encrypted AD1 (ADCRYPT) — not opened")
        if not margin.startswith(SEG_MAGIC):
            raise AD1Error("not an AD1 segment (no ADSEGMENTEDFILE signature)")
        self.segment_number, self.segment_count = segment_info(margin)
        if self.segment_number not in (0, 1):
            raise AD1Error(f"this is segment {self.segment_number} of {self.segment_count}, not the first segment")
        seg_size = struct.unpack_from("<Q", margin, 32)[0]
        self.missing = [i + 1 for i, h in enumerate(handles) if h is None]
        if seg_size <= MARGIN:
            if len(handles) == 1:   # single segment with no size recorded: use the file size
                first.seek(0, os.SEEK_END)
                seg_size = first.tell()
            if seg_size <= MARGIN:
                raise AD1Error(f"invalid segment size {seg_size}")
        self.payload = seg_size - MARGIN
        for i, h in enumerate(handles[1:], start=2):
            if h is None:
                continue
            h.seek(0)
            m = h.read(64)
            if not m.startswith(SEG_MAGIC):
                raise AD1Error(f"segment {i} is not an AD1 segment")
            num, cnt = segment_info(m)
            if num != i:
                raise AD1Error(f"segment file {i} says it is segment {num} of {cnt}")
        self.stream = _Stream(handles, self.payload)
        self.lost: list[str] = []      # folders whose remaining items lie in missing segments
        hdr = self.stream.read(0, 96)
        if not hdr.startswith(IMG_MAGIC):
            raise AD1Error("no logical image header (ADLOGICALIMAGE)")
        self.version = struct.unpack_from("<I", hdr, 16)[0]
        self.chunk_size = struct.unpack_from("<I", hdr, 24)[0]
        if not 0 < self.chunk_size <= 1 << 26:
            raise AD1Error(f"implausible zlib chunk size {self.chunk_size}")
        self.first_item = struct.unpack_from("<Q", hdr, 36)[0]
        name_len = min(struct.unpack_from("<I", hdr, 44)[0], MAX_NAME)
        name_at = struct.unpack_from("<Q", hdr, 52)[0] if self.version >= 4 else 48
        self.name_len = name_len
        self.source = _text(self.stream.read(name_at, name_len)) if name_len else ""
        fields = 48 + (44 if self.version >= 4 else 0)
        self.header_end = fields + name_len
        if self.source != "Custom Content Image([Multi])":
            self.header_end = max(self.header_end, self.first_item)

    # ------------------------------------------------------------------ opening
    @classmethod
    def open(cls, path: str) -> "AD1Image":
        paths = segment_paths(path)
        if not paths or paths[0] is None:
            paths = [path] + paths[1:]
        handles = []
        try:
            for p in paths:
                handles.append(open(p, "rb") if p else None)
            return cls(handles, paths)
        except BaseException:
            for h in handles:
                if h is not None:
                    h.close()
            raise

    @classmethod
    def from_fileobj(cls, fh, name: str = "") -> "AD1Image":
        """A single segment given as a file object (nested in another container). Missing later segments are
        recorded; reads into them fail per item."""
        fh.seek(0)
        _num, cnt = segment_info(fh.read(64))
        handles = [fh] + [None] * max(0, cnt - 1)
        return cls(handles, [name] + [None] * max(0, cnt - 1), own=False)

    def close(self):
        if self._own:
            for h in self.handles:
                if h is not None:
                    try:
                        h.close()
                    except OSError:
                        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # ------------------------------------------------------------------ items
    def _records(self, addr: int) -> tuple[list, int]:
        out = []
        seen = set()
        end = addr
        while addr and addr not in seen and len(out) < MAX_META_RECORDS:
            seen.add(addr)
            head = self.stream.read(addr, 20)
            nxt, cat, key, ln = struct.unpack_from("<QIII", head)
            if ln > MAX_VALUE:
                raise AD1Error(f"metadata record at {addr}: implausible length {ln}")
            val = self.stream.read(addr + 20, ln)
            out.append((cat, key, val, head + val))
            end = addr + 20 + ln
            addr = nxt
        return out, end

    def items(self):
        """Pre-order walk (folder before its content; matches FTK's storage order)."""
        stack = [(self.first_item, "", False)]
        seen = set()
        count = 0
        while stack:
            addr, parent, parent_is_file = stack.pop()
            if not addr:
                continue
            if addr in seen:
                raise AD1Error(f"item at {addr} is referenced twice (damaged tree)")
            seen.add(addr)
            count += 1
            if count > MAX_ITEMS:
                raise AD1Error("too many items (damaged tree)")
            try:
                head = self.stream.read(addr, 48)
                nxt, child, meta, table, size = struct.unpack_from("<5Q", head)
                kind, name_len = struct.unpack_from("<II", head, 40)
                if name_len > MAX_NAME:
                    raise AD1Error(f"item at {addr}: implausible name length {name_len}")
                tail = self.stream.read(addr + 48, name_len + 8)
            except AD1MissingSegment:
                self.lost.append(parent or "/")     # the rest of this branch lies in a missing segment
                continue
            name = _text(tail[:name_len]) or "(unnamed)"
            try:
                records, rec_end = self._records(meta)
            except AD1MissingSegment:
                records, rec_end = [], 0
            path = f"{parent}/{name}" if parent else name
            it = AD1Item(addr=addr, path=path, name=name, kind=kind, size=size, table=table, records=records,
                         parent_is_file=parent_is_file, struct_bytes=head + tail)
            it.end = rec_end if records else addr + 48 + name_len + 8
            # siblings after the subtree: push next first, child second (child is popped first)
            stack.append((nxt, parent, parent_is_file))
            if child:
                stack.append((child, path, kind != ITEM_FOLDER))
            yield it

    def chunk_bounds(self, item: AD1Item) -> tuple:
        if not item.table:
            return ()
        cnt = struct.unpack("<Q", self.stream.read(item.table, 8))[0]
        need = -(-item.size // self.chunk_size)
        if cnt > need + 1 or cnt > (1 << 32):
            raise AD1Error(f"{cnt} chunks recorded for {item.size} bytes")
        return struct.unpack(f"<{cnt + 1}Q", self.stream.read(item.table + 8, (cnt + 1) * 8))

    def chunks(self, item: AD1Item, bounds: tuple | None = None):
        """Decompressed content of a file item, one chunk at a time."""
        if item.size == 0 or not item.table:
            return
        bounds = self.chunk_bounds(item) if bounds is None else bounds
        got = 0
        for i in range(len(bounds) - 1):
            a, b = bounds[i], bounds[i + 1]
            if b <= a or b - a > self.chunk_size * 2 + 4096:
                raise AD1Error(f"chunk {i} has implausible bounds {a}..{b}")
            raw = self.stream.read(a, b - a)
            try:
                d = zlib.decompress(raw)
            except zlib.error as e:
                raise AD1Error(f"chunk {i} of {len(bounds) - 1} could not be decompressed (damaged data): {e}")
            got += len(d)
            yield d
        if got != item.size:
            raise AD1Error(f"content is {got} bytes, the item records {item.size} bytes (truncated or damaged)")

    def trailer(self) -> bytes:
        if self.version < 4:
            return b""
        last = self.handles[-1]
        if last is None:
            raise AD1MissingSegment("last segment missing")
        last.seek(0, os.SEEK_END)
        n = last.tell()
        last.seek(max(0, n - TRAILER_V4))
        return last.read(TRAILER_V4)


class ChunkReader:
    """read(n) over a generator of chunks, also hashing (md5, sha1) and feeding an optional content digest."""

    def __init__(self, gen, extra=()):
        self.gen = gen
        self.buf = b""
        self.md5 = hashlib.md5()
        self.sha1 = hashlib.sha1()
        self.extra = extra
        self.done = False

    def read(self, n: int = -1) -> bytes:
        while not self.done and (n < 0 or len(self.buf) < n):
            try:
                d = next(self.gen)
            except StopIteration:
                self.done = True
                break
            self.md5.update(d)
            self.sha1.update(d)
            for h in self.extra:
                h.update(d)
            self.buf += d
        if n < 0:
            out, self.buf = self.buf, b""
        else:
            out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def drain(self):
        while self.read(1 << 20):
            pass


# ----------------------------------------------------------------------------------------------- companion log
_TXT_FIELDS = {
    "case number": "case_number", "evidence number": "evidence_number", "unique description": "description",
    "examiner": "examiner", "notes": "notes", "acquired using": "acquiry_software",
    "acquisition started": "acquisition_started", "acquisition finished": "acquisition_finished",
    "verification started": "verification_started", "verification finished": "verification_finished",
}


def parse_companion_txt(text: str) -> dict:
    """FTK Imager's '<image>.ad1.txt' log -> acquisition info (case details, source, image hashes, segments)."""
    out: dict = {}
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    m = re.search(r"Created By (.+)", text)
    if m:
        out["created_by"] = m.group(1).strip()
    section = None
    segs: list[str] = []
    for raw in lines:
        line = raw.strip()
        low = line.lower()
        if not line:
            continue
        if low.startswith("[computed hashes]"):
            section = "computed"
            continue
        if low.startswith("image verification results"):
            section = "verify"
            continue
        if low.startswith("segment list"):
            section = "segments"
            continue
        if low.startswith("information for "):
            out["image_path"] = line[len("information for "):].rstrip(":").strip()
            section = None
            continue
        if low.startswith("image information"):
            section = None
            continue
        mh = re.match(r"(MD5|SHA1|SHA-1|SHA256) checksum:\s*([0-9a-fA-F]+)\s*(?::\s*(\w+))?", line)
        if mh:
            algo = mh.group(1).lower().replace("-", "")
            if section == "verify":
                out[f"verify_{algo}"] = mh.group(2).lower()
                if mh.group(3):
                    out[f"verify_{algo}_result"] = mh.group(3).lower()
            else:
                out[f"stored_{algo}"] = mh.group(2).lower()
            continue
        if section == "segments" and ":" not in low[:1] and (line.lower().endswith(tuple(f".ad{i}" for i in range(10)))
                                                             or re.search(r"\.ad\d+$", low)):
            segs.append(line)
            continue
        if ":" in line:
            k, _, v = line.partition(":")
            key = _TXT_FIELDS.get(k.strip().lower())
            if key and v.strip():
                out[key] = v.strip()
            elif k.strip().lower() in ("source", "source data", "evidence source", "source path"):
                out["source"] = v.strip()
    if segs:
        out["segment_list"] = segs
    return out


def read_companion(path: str | None) -> dict:
    if not path:
        return {}
    for cand in (path + ".txt", os.path.splitext(path)[0] + ".txt"):
        try:
            if os.path.isfile(cand) and os.path.getsize(cand) < 4 * 1024 * 1024:
                with open(cand, "rb") as f:
                    raw = f.read()
                for enc in ("utf-8-sig", "utf-16", "cp1252"):
                    try:
                        txt = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        continue
                else:
                    txt = raw.decode("utf-8", "replace")
                info = parse_companion_txt(txt)
                if info:
                    info["log_file"] = os.path.basename(cand)
                return info
        except OSError:
            continue
    return {}


# ----------------------------------------------------------------------------------------------- expander
def _child_meta(item: AD1Item, info: dict, deleted: bool) -> dict:
    m: dict = {"logical_image": "AD1", "ad1_path": item.path}
    if info["raw_times"]:
        m["ad1_times"] = info["raw_times"]
    if info["flags"]:
        m["ad1_attributes"] = info["flags"]
    if info["attrs"]:
        m["ad1_attrs"] = info["attrs"]
    if info["other"]:
        m["ad1_other"] = info["other"]
    if deleted:
        m["deleted"] = True
    for k in ("mft_changed", "fn_created", "fn_modified", "fn_accessed", "fn_changed"):
        if k in info["times"]:
            m[f"ad1_{k}"] = info["times"][k]
    return m


def _verify(info: dict, md5: str, sha1: str) -> tuple[str, str | None, dict]:
    """(check, detail, stored) comparing stored hashes with computed ones."""
    stored = {k: info[k] for k in ("md5", "sha1") if info.get(k) and set(info[k]) != {"0"}}
    if not stored:
        return "not_stored", None, stored
    bad = []
    if stored.get("md5") and stored["md5"] != md5:
        bad.append(f"MD5 stored {stored['md5']}, computed {md5}")
    if stored.get("sha1") and stored["sha1"] != sha1:
        bad.append(f"SHA-1 stored {stored['sha1']}, computed {sha1}")
    if bad:
        return "mismatch", "Stored hash mismatch: " + "; ".join(bad), stored
    return "match", None, stored


def expand_ad1(src, sink, outer_name: str = ""):
    """Container expander for kind 'ad1' (see analyser/ingest/containers.py)."""
    from ..containers import LimitReached  # noqa: F401 - re-raised unchanged

    fh = src.open()
    try:
        head = fh.read(64)
    finally:
        if src.path is not None:
            fh.close()
    kind = head_kind(head)
    if kind == "encrypted":
        sink.item_meta["logical_image"] = "AD1"
        sink.item_meta["ad1_encrypted"] = True
        try:
            ver = struct.unpack_from("<I", head, 8)[0]
            sink.item_meta["adcrypt_version"] = ver
        except struct.error:
            pass
        sink.set_status("encrypted", "Encrypted AD1 — not opened (AccessData ADCRYPT encryption is not supported "
                                     "by this tool; decrypt it in FTK Imager and add the decrypted image)")
        return
    num, cnt = segment_info(head)
    if num > 1:
        base = os.path.basename((outer_name or "").replace("\\", "/"))
        m = _SEG_EXT.search(base)
        first = (base[: -len(m.group(0))] + m.group(0)[:3] + "1") if m else "the first segment (.ad1)"
        sink.item_meta["ad1_segment_of"] = first
        sink.item_meta["ad1_segment"] = f"{num} of {cnt}"
        sink.item_meta["logical_image"] = "AD1"
        return
    if src.path is not None:
        img = AD1Image.open(src.path)
    else:
        img = AD1Image.from_fileobj(io.BytesIO(src.data), outer_name)
    with img:
        _expand_image(img, src, sink)


def _expand_image(img: AD1Image, src, sink):
    from ..containers import LimitReached

    im = sink.item_meta
    im["logical_image"] = "AD1"
    im["ad1_version"] = img.version
    im["ad1_source"] = img.source
    im["ad1_segments"] = img.segment_count or 1
    im["ad1_chunk_size"] = img.chunk_size
    if img.missing:
        im["ad1_missing_segments"] = img.missing
        sink.set_status("corrupt", f"AD1 segment(s) {', '.join(map(str, img.missing))} of {img.segment_count} "
                                   f"missing — items stored there could not be read (truncated)")
    acq = read_companion(src.path)
    if acq:
        im["acquisition"] = acq
    counts = {"files": 0, "folders": 0, "match": 0, "mismatch": 0, "not_stored": 0, "unreadable": 0, "deleted": 0}
    # image hash, computed in the same pass when the items are stored contiguously in file order
    ih_md5, ih_sha1 = hashlib.md5(), hashlib.sha1()
    c_md5, c_sha1 = hashlib.md5(), hashlib.sha1()
    ih_ok = True
    ih_reason = None
    try:
        hdr = img.stream.read(0, img.header_end)
        ih_md5.update(hdr)
        ih_sha1.update(hdr)
        tr = img.trailer()
        ih_md5.update(tr)
        ih_sha1.update(tr)
    except AD1Error as e:
        ih_ok, ih_reason = False, str(e)
    expect = img.header_end
    try:
        for it in img.items():
            info = it.info()
            deleted = it.kind == ITEM_DELETED
            if ih_ok and it.addr != expect:
                ih_ok, ih_reason = False, "items are not stored in tree order"
            if ih_ok:
                ih_md5.update(it.struct_bytes)
                ih_sha1.update(it.struct_bytes)
            member = it.path
            if it.parent_is_file:    # children of a file (e.g. streams): sibling "file:stream" like ADS
                p, _, n = it.path.rpartition("/")
                member = f"{p}:{n}"
            t = info["times"]
            if it.is_dir:
                counts["folders"] += 1
                sink.check_room()
                sink.children.append({"member": member, "name": it.name, "is_dir": True, "mtime": t.get("modified"),
                                      "ctime": t.get("created"), "atime": t.get("accessed"), "size": None,
                                      "data": None, "tmp": None, "status": None, "detail": None,
                                      "meta": _child_meta(it, info, deleted)})
                if ih_ok:
                    _hash_records(it, ih_md5, ih_sha1)
                    expect = it.end
                continue
            counts["files"] += 1
            if deleted:
                counts["deleted"] += 1
            bounds = ()
            comp = None
            read_ok = True
            try:
                bounds = img.chunk_bounds(it)
                comp = (bounds[-1] - bounds[0]) if len(bounds) > 1 else 0
            except AD1Error as e:
                read_ok = False
                sink.add_placeholder(member, "corrupt", f"AD1 item data unreadable: {e}", size=it.size,
                                     mtime=t.get("modified"), name=it.name)
                counts["unreadable"] += 1
                ih_ok, ih_reason = False, ih_reason or f"unreadable item {it.path}"
            if read_ok:
                extra = (c_md5, c_sha1) if ih_ok else ()
                rdr = ChunkReader(img.chunks(it, bounds), extra)
                n_before = len(sink.children)
                try:
                    sink.add_stream(member, rdr.read, mtime=t.get("modified"), comp_size=comp or None,
                                    declared=it.size, name=it.name)
                except LimitReached:
                    raise
                except AD1Error as e:
                    sink.add_placeholder(member, "corrupt", f"AD1 item data unreadable: {e}", size=it.size,
                                         mtime=t.get("modified"), name=it.name)
                    counts["unreadable"] += 1
                    ih_ok, ih_reason = False, ih_reason or f"unreadable item {it.path}"
                ch = sink.children[-1] if len(sink.children) > n_before else None
                if ch is not None and ch.get("status") is None:
                    check, detail, stored = _verify(info, rdr.md5.hexdigest(), rdr.sha1.hexdigest())
                    counts[check] += 1
                    meta = _child_meta(it, info, deleted)
                    meta["ad1_hash_check"] = check
                    if stored:
                        meta["ad1_stored_hashes"] = stored
                    if check == "mismatch":
                        ch["content_status"] = "corrupt"
                        ch["content_detail"] = detail
                    ch["meta"] = meta
                elif ch is not None:
                    if ch.get("status") == "limit" and ih_ok:
                        ih_ok, ih_reason = False, "not all content was read (safety limits)"
                    ch["meta"] = _child_meta(it, info, deleted)
                if ch is not None:
                    ch["ctime"], ch["atime"] = t.get("created"), t.get("accessed")
            if ih_ok:
                end = bounds[-1] if len(bounds) > 1 else (it.table + 16 if it.table else
                                                           it.addr + len(it.struct_bytes))
                if it.records:
                    if it.records and _first_record_addr(it) != end:
                        ih_ok, ih_reason = False, "unexpected layout between content and metadata"
                    _hash_records(it, ih_md5, ih_sha1)
                    expect = it.end
                else:
                    expect = end
    finally:
        if img.lost:
            im["ad1_lost_branches"] = sorted(set(img.lost))[:100]
        counts = {k: v for k, v in counts.items() if v}
        im["ad1_items"] = counts
        if counts.get("mismatch"):
            im["ad1_hash_mismatches"] = counts["mismatch"]
    # image-level hash (as FTK Imager logs it)
    if ih_ok:
        ih_md5.update(c_md5.digest())
        ih_sha1.update(c_sha1.digest())
        comp = {"md5": ih_md5.hexdigest(), "sha1": ih_sha1.hexdigest()}
        im["ad1_image_hash_computed"] = comp
        stored = {k: acq.get(f"stored_{k}") for k in ("md5", "sha1") if acq.get(f"stored_{k}")}
        if not stored:
            im["ad1_image_hash_check"] = "not_stored"
        elif all(comp[k] == v for k, v in stored.items()):
            im["ad1_image_hash_check"] = "match"
        else:
            im["ad1_image_hash_check"] = "mismatch"
    else:
        im["ad1_image_hash_check"] = "not_computed"
        if ih_reason:
            im["ad1_image_hash_note"] = ih_reason[:300]


def _first_record_addr(it: AD1Item) -> int:
    # records are chained; the first record follows the content directly in FTK output
    return it.end - sum(len(r[3]) for r in it.records)


def _hash_records(it: AD1Item, *hs):
    for _c, _k, _v, raw in it.records:
        for h in hs:
            h.update(raw)
