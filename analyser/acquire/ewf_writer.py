"""Pure-Python writer for EWF version 1 images (E01, EnCase 6 layout) - docs/validation/acquisition.md.

Why our own writer: the bundled libewf-python (pyewf) wheel is compiled without zlib and refuses write access
("write access currently not supported - compiled without zlib"), and no GPL code may be used. The format is
implemented from the public libewf documentation "Expert Witness Compression Format (EWF)" (Joachim Metz) and
cross-checked against images written by ewfacquire 20140814 (section order, header text layout, table layout).
Every image this writer produces is re-opened and re-hashed with libewf (pyewf) in the verification step, so an
independent implementation confirms that what was written can be read back bit for bit.

Layout written (same as ewfacquire -f encase6):

  segment 1 : header2, header2, header, volume, { sectors, table, table2 }..., next | (last segment trailer)
  segment n : data, { sectors, table, table2 }..., next | (last segment trailer)
  trailer   : [data (only when the image has one segment)], [error2], digest, hash, done

* chunks: ``sectors_per_chunk * bytes_per_sector`` bytes (default 64 x 512 = 32 KiB); a chunk is stored
  zlib-compressed when that is smaller (table entry MSB set), otherwise as-is followed by its Adler-32.
* table entries are 31-bit offsets relative to the start of the sectors section; a group (sectors + table +
  table2) holds at most 16375 chunks and stays below 2 GiB.
* ``hash`` section: MD5; ``digest`` section: MD5 + SHA-1 (EWF1 has no place for SHA-256 - it is recorded in the
  acquisition log and record instead).
* ``error2`` section: read-error ranges (first sector, sector count) - zero-filled in the image.
* segment files are named .E01 ... .E99, .EAA ... .EZZ, .FAA ... (libewf naming); the configured segment size is
  a soft limit: a segment file can exceed it by its trailing metadata (a few KiB).

Nothing here reads evidence; it only writes the files it is asked to create and refuses to overwrite any file.
"""
from __future__ import annotations

import hashlib
import os
import struct
import time
import zlib

SIGNATURE = b"EVF\x09\x0d\x0a\xff\x00"
_DESC = struct.Struct("<16sQQ40sI")
DESC_SIZE = _DESC.size            # 76
MAX_TABLE_ENTRIES = 16375         # EnCase 6 limit per table section
MAX_GROUP_BYTES = 0x7FFFFFFF - (1 << 20)   # table offsets are 31-bit relative to the sectors section
VOLUME_SIZE = 1052

MEDIA_TYPES = {"removable": 0x00, "fixed": 0x01, "optical": 0x03, "logical": 0x0E, "memory": 0x10}
MIN_SEGMENT = 1024 * 1024
DEFAULT_SEGMENT = 1500 * 1024 * 1024   # FTK Imager's default "image fragment size" (1500 MB)


class EwfWriteError(Exception):
    pass


def adler32(b: bytes) -> int:
    return zlib.adler32(b) & 0xFFFFFFFF


def segment_extension(n: int, first: str = "E") -> str:
    """libewf segment naming: 1..99 -> E01..E99, then EAA..EZZ, FAA..., up to ZZZ."""
    if n < 1:
        raise ValueError("segment numbers start at 1")
    if n <= 99:
        return f"{first}{n:02d}"
    k = n - 100
    a, rest = divmod(k, 26 * 26)
    b, c = divmod(rest, 26)
    first_ord = ord(first) + a
    if first_ord > ord("Z"):
        raise EwfWriteError("too many segment files (more than the EWF naming scheme allows)")
    return chr(first_ord) + chr(ord("A") + b) + chr(ord("A") + c)


def segment_paths(base: str, count: int) -> list[str]:
    return [f"{base}.{segment_extension(i)}" for i in range(1, count + 1)]


def _desc(typ: str, offset_next: int, size: int) -> bytes:
    raw = struct.pack("<16sQQ40s", typ.encode("ascii"), offset_next, size, b"\0" * 40)
    return raw + struct.pack("<I", adler32(raw))


def _clean(v) -> str:
    s = "" if v is None else str(v)
    return s.replace("\t", " ").replace("\r", " ").replace("\n", " ")


def header_texts(meta: dict, acquired: float, system: float, software_version: str, os_name: str):
    """(header2 bytes, header bytes) - uncompressed, in the layout ewfacquire writes for EnCase 6."""
    m = {k: _clean(meta.get(k)) for k in ("description", "case_number", "evidence_number", "examiner", "notes",
                                          "model", "serial")}
    av, ov = _clean(software_version)[:12], _clean(os_name)[:24]
    h2 = ("3\nmain\na\tc\tn\te\tt\tmd\tsn\tav\tov\tm\tu\tp\tdc\n"
          f"{m['description']}\t{m['case_number']}\t{m['evidence_number']}\t{m['examiner']}\t{m['notes']}\t"
          f"{m['model']}\t{m['serial']}\t{av}\t{ov}\t{int(acquired)}\t{int(system)}\t0\t\n\n"
          "srce\n0\t1\np\tn\tid\tev\ttb\tlo\tpo\tah\tgu\taq\n0\t0\n\t\t\t\t\t-1\t-1\t\t\t\n\n"
          "sub\n0\t1\np\tn\tid\tnu\tco\tgu\n0\t0\n\t\t\t\t1\t\n\n")
    header2 = b"\xff\xfe" + h2.encode("utf-16-le")

    def ts(t):
        return time.strftime("%Y %m %d %H %M %S", time.localtime(t))
    h1 = ("1\r\nmain\r\nc\tn\ta\te\tt\tav\tov\tm\tu\tp\r\n"
          f"{m['case_number']}\t{m['evidence_number']}\t{m['description']}\t{m['examiner']}\t{m['notes']}\t"
          f"{av}\t{ov}\t{ts(acquired)}\t{ts(system)}\t0\r\n\r\n")
    header = h1.encode("ascii", "replace")
    return header2, header


class EwfWriter:
    """Streaming E01 writer. ``write(data)`` any number of times (total must equal ``media_size``), then
    ``close(md5_hex, sha1_hex, error_ranges)``. ``media_size`` must be a multiple of ``bytes_per_sector``."""

    def __init__(self, base_path: str, *, media_size: int, bytes_per_sector: int = 512,
                 sectors_per_chunk: int = 64, compression_level: int = 6, segment_size: int = DEFAULT_SEGMENT,
                 metadata: dict | None = None, media_type: str = "fixed", physical: bool = True,
                 acquired_at: float | None = None, system_at: float | None = None,
                 software_version: str = "", os_name: str = "", compress_pool=None):
        if bytes_per_sector <= 0 or bytes_per_sector % 512:
            raise EwfWriteError("bytes per sector must be a positive multiple of 512")
        if media_size % bytes_per_sector:
            raise EwfWriteError("the media size must be a whole number of sectors")
        if sectors_per_chunk not in (16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384, 32768):
            raise EwfWriteError("sectors per chunk must be a power of two between 16 and 32768")
        if not 0 <= int(compression_level) <= 9:
            raise EwfWriteError("compression level must be 0 (none) to 9 (best)")
        if segment_size < MIN_SEGMENT:
            raise EwfWriteError("segment size must be at least 1 MiB")
        self.base = base_path
        self.media_size = media_size
        self.bps = bytes_per_sector
        self.spc = sectors_per_chunk
        self.chunk_size = bytes_per_sector * sectors_per_chunk
        self.level = int(compression_level)
        self.segment_size = int(segment_size)
        self.meta = dict(metadata or {})
        self.media_type = MEDIA_TYPES.get(media_type, 0x01)
        self.media_flags = 0x01 | (0x02 if physical else 0)
        self.acquired = acquired_at if acquired_at is not None else time.time()
        self.system = system_at if system_at is not None else self.acquired
        self.software_version = software_version
        self.os_name = os_name
        self.pool = compress_pool
        self.n_chunks = (media_size + self.chunk_size - 1) // self.chunk_size
        self.paths: list[str] = []
        self._f = None
        self._seg_no = 0
        self._group = None          # dict(start=offset, entries=[...], bytes=n)
        self._pending = bytearray()
        self._written = 0
        self._chunks_written = 0
        self._closed = False
        if os.path.exists(f"{base_path}.E01"):
            raise EwfWriteError(f"{base_path}.E01 already exists - an existing image is never overwritten")
        seed = f"{self.meta.get('case_number')}|{self.meta.get('evidence_number')}|{self.acquired}|{media_size}"
        self.guid = hashlib.sha256(seed.encode("utf-8")).digest()[:16]
        self._new_segment()

    # ------------------------------------------------------------------ sections
    def _volume_body(self) -> bytes:
        b = bytearray(VOLUME_SIZE)
        struct.pack_into("<B", b, 0, self.media_type)
        struct.pack_into("<III", b, 4, self.n_chunks, self.spc, self.bps)
        struct.pack_into("<Q", b, 16, self.media_size // self.bps)
        struct.pack_into("<B", b, 36, self.media_flags)
        comp = 0 if self.level == 0 else (1 if self.level <= 5 else 2)
        struct.pack_into("<B", b, 52, comp)
        struct.pack_into("<I", b, 56, self.spc)             # error granularity = one chunk
        b[64:80] = self.guid
        struct.pack_into("<I", b, VOLUME_SIZE - 4, adler32(bytes(b[:VOLUME_SIZE - 4])))
        return bytes(b)

    def _section(self, typ: str, body: bytes, last: bool = False):
        off = self._f.tell()
        size = DESC_SIZE + len(body)
        self._f.write(_desc(typ, off if last else off + size, size if not last else 0) + body)

    def _new_segment(self):
        self._seg_no += 1
        self._seg_chunks = 0
        path = f"{self.base}.{segment_extension(self._seg_no)}"
        if os.path.exists(path):
            raise EwfWriteError(f"{path} already exists - an existing image is never overwritten")
        self._f = open(path, "xb")
        self.paths.append(path)
        self._f.write(SIGNATURE + struct.pack("<BHH", 1, self._seg_no, 0))
        if self._seg_no == 1:
            h2, h1 = header_texts(self.meta, self.acquired, self.system, self.software_version, self.os_name)
            c2 = zlib.compress(h2, 9)
            self._section("header2", c2)
            self._section("header2", c2)
            self._section("header", zlib.compress(h1, 9))
            self._section("volume", self._volume_body())
        else:
            self._section("data", self._volume_body())

    def _start_group(self):
        start = self._f.tell()
        self._f.write(b"\0" * DESC_SIZE)        # sectors descriptor, rewritten when the group is closed
        self._group = {"start": start, "entries": [], "bytes": DESC_SIZE}

    def _end_group(self):
        g = self._group
        if g is None:
            return
        self._group = None
        end = self._f.tell()
        self._f.seek(g["start"])
        self._f.write(_desc("sectors", end, end - g["start"]))
        self._f.seek(end)
        n = len(g["entries"])
        hdr = struct.pack("<IIQI", n, 0, g["start"], 0)
        hdr += struct.pack("<I", adler32(hdr))
        ent = struct.pack(f"<{n}I", *g["entries"])
        body = hdr + ent + struct.pack("<I", adler32(ent))
        self._section("table", body)
        self._section("table2", body)

    def _reserve(self, entries: int) -> int:
        return 2 * (DESC_SIZE + 28 + 4 * entries) + 64 * 1024

    def _store(self, chunk: bytes, comp: bytes | None):
        if comp is not None and len(comp) < len(chunk):
            data, flag = comp, 0x80000000
        else:
            data, flag = chunk + struct.pack("<I", adler32(chunk)), 0
        g = self._group
        if g is not None and (len(g["entries"]) >= MAX_TABLE_ENTRIES or g["bytes"] + len(data) > MAX_GROUP_BYTES):
            self._end_group()
            g = None
        pos = self._f.tell()
        entries = len(g["entries"]) if g else 0
        if self._seg_chunks and pos + len(data) + DESC_SIZE + self._reserve(entries + 1) > self.segment_size:
            self._end_group()
            self._f.write(_desc("next", self._f.tell(), 0))
            self._f.close()
            self._new_segment()
            g = None
        if g is None:
            self._start_group()
            g = self._group
        rel = self._f.tell() - g["start"]
        self._f.write(data)
        g["entries"].append(rel | flag)
        g["bytes"] += len(data)
        self._chunks_written += 1
        self._seg_chunks += 1

    def _flush(self, final: bool = False):
        cs = self.chunk_size
        n = len(self._pending) // cs
        if final and len(self._pending) % cs:
            n += 1
        if not n:
            return
        chunks = [bytes(self._pending[i * cs:(i + 1) * cs]) for i in range(n)]
        del self._pending[:n * cs]
        if self.level == 0:
            comps = [None] * len(chunks)
        elif self.pool is not None and len(chunks) > 1:
            comps = list(self.pool.map(lambda c: zlib.compress(c, self.level), chunks))
        else:
            comps = [zlib.compress(c, self.level) for c in chunks]
        for c, z in zip(chunks, comps):
            self._store(c, z)

    # ------------------------------------------------------------------ API
    def write(self, data: bytes):
        if self._closed:
            raise EwfWriteError("writer is closed")
        if self._written + len(data) > self.media_size:
            raise EwfWriteError("more data than the declared media size")
        self._pending += data
        self._written += len(data)
        if len(self._pending) >= self.chunk_size * 32:
            self._flush()

    def close(self, md5_hex: str, sha1_hex: str | None = None, error_ranges=()) -> list[str]:
        """Finish the image. ``error_ranges``: iterable of (first_sector, sector_count)."""
        if self._closed:
            return self.paths
        if self._written != self.media_size:
            raise EwfWriteError(f"image incomplete: {self._written} of {self.media_size} bytes written")
        self._flush(final=True)
        self._end_group()
        if self._seg_no == 1:
            self._section("data", self._volume_body())
        errs = [(int(s), int(c)) for s, c in error_ranges]
        if errs:
            hdr = struct.pack("<I", len(errs)) + b"\0" * 512
            hdr += struct.pack("<I", adler32(hdr))
            ent = b"".join(struct.pack("<II", s, c) for s, c in errs)
            self._section("error2", hdr + ent + struct.pack("<I", adler32(ent)))
        md5 = bytes.fromhex(md5_hex)
        if sha1_hex:
            body = md5 + bytes.fromhex(sha1_hex) + b"\0" * 40
            self._section("digest", body + struct.pack("<I", adler32(body)))
        body = md5 + b"\0" * 16
        self._section("hash", body + struct.pack("<I", adler32(body)))
        self._section("done", b"", last=True)
        self._f.flush()
        os.fsync(self._f.fileno())
        self._f.close()
        self._closed = True
        return self.paths

    def abort(self) -> list[str]:
        """Close without finishing (cancel / failure); returns the (incomplete) files written."""
        try:
            if self._f and not self._f.closed:
                self._f.close()
        finally:
            self._closed = True
        return self.paths
