"""Best-effort recovery of deleted SQLite table records (no SQLite library involved: raw page parsing).

Sources, per page of a database image (bytes):
  freelist_page     table-leaf pages on the freelist (whole pages freed by DELETE / VACUUM-less shrinking):
                    every cell is still intact -> rowid + all values.
  freeblock         freeblocks inside live table-leaf pages (deleted cells): SQLite overwrites the first 4 bytes of
                    the freed cell (payload length + rowid, often the record-header length) with the freeblock
                    header, so the record header is re-synchronised using the table's column count; the rowid is
                    usually lost; further cells merged into the same freeblock are intact.
  unallocated_area  the gap between the cell pointer array and the cell content area of live leaf pages.
Every returned record is marked ``recovered: True`` with its source, page and byte offset; ``complete`` is False
when values had to be guessed/are cut off. Records identical to live rows are not reported.
"""
from __future__ import annotations

import re
import struct

SIG = b"SQLite format 3\x00"


def varint(b: bytes, i: int) -> tuple[int, int]:
    """(value, new index); raises IndexError at the end of data."""
    v = 0
    for k in range(8):
        c = b[i + k]
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i + k + 1
    return (v << 8) | b[i + 8], i + 9


def serial_len(t: int) -> int:
    if t < 0:
        return -1
    if t <= 4:
        return (0, 1, 2, 3, 4)[t]
    if t == 5:
        return 6
    if t in (6, 7):
        return 8
    if t in (8, 9):
        return 0
    if t in (10, 11):
        return -1
    return (t - 12) // 2 if t % 2 == 0 else (t - 13) // 2


def decode_value(t: int, raw: bytes, enc: str):
    if t == 0:
        return None
    if 1 <= t <= 6:
        return int.from_bytes(raw, "big", signed=True)
    if t == 7:
        return struct.unpack(">d", raw)[0]
    if t == 8:
        return 0
    if t == 9:
        return 1
    if t >= 12 and t % 2 == 0:
        return {"blob_hex": raw[:256].hex(), "blob_len": len(raw)}
    return raw.decode(enc)          # strict: invalid text = not a real record


def _columns(sql: str) -> list[str]:
    m = re.search(r"\((.*)\)", sql or "", re.S)
    if not m:
        return []
    body, depth, cur, parts = m.group(1), 0, "", []
    for ch in body:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    parts.append(cur)
    cols = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        first = p.split()[0].strip('"`[]')
        if first.upper() in ("CONSTRAINT", "PRIMARY", "UNIQUE", "CHECK", "FOREIGN"):
            continue
        rowid_alias = bool(re.match(r'^\S+\s+INTEGER\s+PRIMARY\s+KEY', p, re.I))
        cols.append((first, rowid_alias))
    return cols


class _DB:
    def __init__(self, data: bytes):
        if data[:16] != SIG:
            raise ValueError("not an SQLite database")
        self.data = data
        ps = struct.unpack(">H", data[16:18])[0]
        self.ps = 65536 if ps == 1 else ps
        self.usable = self.ps - data[20]
        self.npages = len(data) // self.ps
        hdr_pages = struct.unpack(">I", data[28:32])[0]
        if hdr_pages and struct.unpack(">I", data[92:96])[0] == struct.unpack(">I", data[24:28])[0]:
            self.npages = min(self.npages, hdr_pages)
        self.enc = {1: "utf-8", 2: "utf-16-le", 3: "utf-16-be"}.get(struct.unpack(">I", data[56:60])[0], "utf-8")

    def page(self, n: int) -> bytes:
        return self.data[(n - 1) * self.ps:n * self.ps] if 1 <= n <= self.npages else b""

    @staticmethod
    def hdr_off(n: int) -> int:
        return 100 if n == 1 else 0

    # ------------------------------------------------------------------ cells
    def max_local(self) -> int:
        return self.usable - 35

    def local_size(self, p: int) -> int:
        x = self.max_local()
        if p <= x:
            return p
        m = ((self.usable - 12) * 32 // 255) - 23
        k = m + (p - m) % (self.usable - 4)
        return k if k <= x else m

    def payload(self, pg: bytes, i: int, plen: int) -> tuple[bytes, bool]:
        """(payload bytes, complete) for a table-leaf cell payload starting at pg[i]."""
        loc = self.local_size(plen)
        if loc == plen:
            return pg[i:i + plen], len(pg) >= i + plen
        out = bytearray(pg[i:i + loc])
        nxt = struct.unpack(">I", pg[i + loc:i + loc + 4])[0] if i + loc + 4 <= len(pg) else 0
        hops = 0
        while len(out) < plen and nxt and hops < 100000:
            op = self.page(nxt)
            if not op:
                break
            nxt = struct.unpack(">I", op[:4])[0]
            out += op[4:self.usable][:plen - len(out)]
            hops += 1
        return bytes(out), len(out) >= plen

    def record(self, buf: bytes, i: int, end: int, ncols: int | None = None):
        """Parse a record at buf[i:] (header length varint first). Returns (values, serials, next_index) or None."""
        try:
            hlen, j = varint(buf, i)
            if hlen < 2 or hlen > 512 or i + hlen > end:
                return None
            serials = []
            while j < i + hlen:
                t, j = varint(buf, j)
                serials.append(t)
            if j != i + hlen or not serials or (ncols is not None and len(serials) != ncols):
                return None
            k = i + hlen
            vals = []
            for t in serials:
                n = serial_len(t)
                if n < 0 or k + n > end:
                    return None
                vals.append(decode_value(t, buf[k:k + n], self.enc))
                k += n
            return vals, serials, k
        except (IndexError, UnicodeDecodeError, struct.error):
            return None

    def leaf_cells(self, n: int):
        """(rowid, values, offset, complete) of the live cells of table-leaf page n."""
        pg = self.page(n)
        h = self.hdr_off(n)
        if not pg or pg[h] != 0x0D:
            return
        ncell = struct.unpack(">H", pg[h + 3:h + 5])[0]
        for c in range(ncell):
            try:
                ptr = struct.unpack(">H", pg[h + 8 + 2 * c:h + 10 + 2 * c])[0]
                plen, i = varint(pg, ptr)
                rowid, i = varint(pg, i)
            except (IndexError, struct.error):
                continue
            pl, complete = self.payload(pg, i, plen)
            r = self.record(pl, 0, len(pl))
            if r:
                yield rowid, r[0], ptr, complete

    def table_pages(self, root: int) -> tuple[list[int], list[int]]:
        """(leaf pages, all pages) of the table b-tree rooted at ``root``."""
        leaves, allp, stack, seen = [], [], [root], set()
        while stack:
            n = stack.pop()
            if n in seen or not (1 <= n <= self.npages):
                continue
            seen.add(n)
            allp.append(n)
            pg = self.page(n)
            h = self.hdr_off(n)
            t = pg[h]
            if t == 0x0D:
                leaves.append(n)
            elif t == 0x05:
                ncell = struct.unpack(">H", pg[h + 3:h + 5])[0]
                stack.append(struct.unpack(">I", pg[h + 8:h + 12])[0])
                for c in range(ncell):
                    ptr = struct.unpack(">H", pg[h + 12 + 2 * c:h + 14 + 2 * c])[0]
                    stack.append(struct.unpack(">I", pg[ptr:ptr + 4])[0])
        return leaves, allp

    def freelist(self) -> list[int]:
        first, total = struct.unpack(">II", self.data[32:40])
        out, t, seen = [], first, set()
        while t and t not in seen and len(out) <= total + 1:
            seen.add(t)
            pg = self.page(t)
            if not pg:
                break
            nxt, cnt = struct.unpack(">II", pg[:8])
            cnt = min(cnt, (self.usable - 8) // 4)
            out += list(struct.unpack(f">{cnt}I", pg[8:8 + 4 * cnt]))
            t = nxt
        return [p for p in out if 1 <= p <= self.npages]


def recover_records(data: bytes, *, max_records: int = 100_000) -> dict:
    db = _DB(data)
    tables: dict[str, dict] = {}
    for rowid, vals, _, _ in _tree_cells(db, 1):
        if len(vals) >= 5 and vals[0] == "table" and isinstance(vals[3], int):
            cols = _columns(vals[4] or "")
            tables[vals[1]] = {"rootpage": vals[3], "columns": [c for c, _ in cols],
                               "rowid_alias": [a for _, a in cols]}
    page_table: dict[int, str] = {}
    live: dict[str, set] = {}
    for name, t in tables.items():
        leaves, allp = db.table_pages(t["rootpage"])
        for p in allp:
            page_table[p] = name
        s = live.setdefault(name, set())
        for p in leaves:
            for rowid, vals, _, _ in db.leaf_cells(p):
                s.add(_key(rowid, vals, t))
    for p in _tree_pages(db, 1):
        page_table.setdefault(p, "sqlite_master")
    records: list[dict] = []
    seen_rec: set = set()

    def add(rec):
        t = tables.get(rec["table"])
        k = (rec["table"], _key(None, rec["values"], t) if t else _vkey(rec["values"]))
        if t is not None and k[1] in live.get(rec["table"], ()):
            return
        if k in seen_rec or len(records) >= max_records:
            return
        seen_rec.add(k)
        rec["recovered"] = True
        records.append(rec)

    def by_ncols(n):
        c = [name for name, t in tables.items() if len(t["columns"]) == n]
        return c[0] if len(c) == 1 else None

    # 1. whole freed leaf pages
    for p in db.freelist():
        pg = db.page(p)
        if pg[:1] != b"\x0d":
            continue
        for rowid, vals, off, complete in db.leaf_cells(p):
            tname = by_ncols(len(vals))
            add({"table": tname, "rowid": rowid, "values": _named(vals, tables.get(tname), rowid),
                 "source": "freelist_page", "page": p, "offset": (p - 1) * db.ps + off, "complete": complete})
    # 2. freeblocks + unallocated area of live leaf pages
    for p, tname in sorted(page_table.items()):
        if tname == "sqlite_master":
            continue
        t = tables[tname]
        ncols = len(t["columns"])
        pg = db.page(p)
        h = db.hdr_off(p)
        if not pg or pg[h] != 0x0D:
            continue
        ncell, content = struct.unpack(">HH", pg[h + 3:h + 7])
        content = content or 65536
        fb = struct.unpack(">H", pg[h + 1:h + 3])[0]
        hops = 0
        while fb and fb + 4 <= len(pg) and hops < 1000:
            nxt, size = struct.unpack(">HH", pg[fb:fb + 4])
            for vals, off, complete, rowid in _scan_freeblock(db, pg, fb, min(fb + size, db.usable), t):
                add({"table": tname, "rowid": rowid, "values": _named(vals, t, rowid), "source": "freeblock",
                     "page": p, "offset": (p - 1) * db.ps + off, "complete": complete})
            if nxt <= fb:
                break
            fb = nxt
            hops += 1
        gap_start = h + 8 + 2 * ncell
        for vals, off, rowid in _scan_intact(db, pg, gap_start, min(content, db.usable), ncols):
            add({"table": tname, "rowid": rowid, "values": _named(vals, t, rowid), "source": "unallocated_area",
                 "page": p, "offset": (p - 1) * db.ps + off, "complete": True})
    return {"page_size": db.ps, "pages": db.npages, "encoding": db.enc,
            "tables": {k: {"columns": v["columns"], "live_rows": len(live.get(k, ()))} for k, v in tables.items()},
            "freelist_pages": len(db.freelist()), "records": records,
            "by_source": {s: sum(1 for r in records if r["source"] == s)
                          for s in ("freelist_page", "freeblock", "unallocated_area")}}


def _tree_cells(db: _DB, root: int):
    leaves, _ = db.table_pages(root)
    for p in leaves:
        yield from db.leaf_cells(p)


def _tree_pages(db: _DB, root: int):
    return db.table_pages(root)[1]


def _vkey(vals) -> str:
    return repr(vals if isinstance(vals, list) else sorted(vals.items()) if isinstance(vals, dict) else vals)


def _key(rowid, vals, t):
    if isinstance(vals, dict):
        vals = list(vals.values())
    vals = list(vals)
    for i, alias in enumerate(t.get("rowid_alias") or []):
        if alias and i < len(vals):
            vals[i] = None      # rowid alias: stored as NULL in the record, lost in freeblocks
    return repr(vals)


def _named(vals, t, rowid):
    if not t:
        return {f"col{i}": v for i, v in enumerate(vals)}
    out = {}
    for i, v in enumerate(vals):
        name = t["columns"][i] if i < len(t["columns"]) else f"col{i}"
        if v is None and i < len(t["rowid_alias"]) and t["rowid_alias"][i] and rowid is not None:
            v = rowid
        out[name] = v
    return out


def _scan_intact(db: _DB, pg: bytes, start: int, end: int, ncols: int):
    """Intact cells (payload length, rowid, record) in pg[start:end]."""
    i = start
    while i < end - 3:
        try:
            plen, j = varint(pg, i)
            rowid, k = varint(pg, j)
        except IndexError:
            break
        if 2 <= plen <= end - k and rowid > 0:
            r = db.record(pg, k, k + plen, ncols)
            if r and r[2] == k + plen and any(v is not None for v in r[0]):
                yield r[0], i, rowid
                i = k + plen
                continue
        i += 1


_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _score(db: _DB, pg: bytes, vals: list, nxt: int, end: int, ncols: int) -> tuple:
    clean = all(not (isinstance(v, str) and _CTRL.search(v)) for v in vals)
    fits = nxt == end or _starts_cell(db, pg, nxt, end, ncols)
    return (clean, fits, sum(v is not None for v in vals))


def _starts_cell(db: _DB, pg: bytes, i: int, end: int, ncols: int) -> bool:
    for _vals, off, _r in _scan_intact(db, pg, i, end, ncols):
        return off == i
    return False


def _first_damaged(db: _DB, pg: bytes, fb: int, end: int, t: dict):
    """Best re-synchronised record of a cell at fb whose first 4 bytes were overwritten by a freeblock header:
    every plausible header position is tried; the best one (clean text, ends at the freeblock end or at the next
    intact cell, most non-NULL values) wins. Returns [(values, offset, complete, next_index)] or []."""
    ncols = len(t["columns"])
    alias = t["rowid_alias"]
    cands = []
    # (a) record header intact after the 4 overwritten bytes (long payload length / rowid varints)
    for h in range(fb + 4, min(fb + 8, end)):
        r = db.record(pg, h, end, ncols)
        if r and any(v is not None for v in r[0]):
            cands.append((r[0], h, True, r[2]))
    # (b) header-length byte (and serial types of leading rowid-alias columns) overwritten: rebuild it, assuming
    #     1-byte serial types
    hlen = 1 + ncols
    for h in range(fb + 1, fb + 4):
        unknown = fb + 3 - h                   # serial types inside the overwritten 4 bytes
        if unknown > ncols or any(not alias[c] for c in range(unknown) if c < len(alias)) or \
                any(c >= len(alias) for c in range(unknown)):
            continue
        serials = [0] * unknown + list(pg[fb + 4:h + hlen])
        if len(serials) != ncols or any(s >= 0x80 for s in serials):
            continue
        k = h + hlen
        vals = []
        ok = True
        try:
            for st in serials:
                n = serial_len(st)
                if n < 0 or k + n > end:
                    ok = False
                    break
                vals.append(decode_value(st, pg[k:k + n], db.enc))
                k += n
        except (UnicodeDecodeError, struct.error):
            ok = False
        if ok and any(v is not None for v in vals):
            cands.append((vals, h, False, k))
    if not cands:
        return []
    return [max(cands, key=lambda c: _score(db, pg, c[0], c[3], end, ncols))]


def _scan_freeblock(db: _DB, pg: bytes, fb: int, end: int, t: dict):
    """Records inside one freeblock [fb, end)."""
    ncols = len(t["columns"])
    first = _first_damaged(db, pg, fb, end, t)
    if not first:
        return
    vals, h, complete, nxt = first[0]
    yield vals, h, complete, None
    # further deleted cells merged into this freeblock: intact, or damaged the same way when they were freed
    # (and became a freeblock) before their neighbour
    pos = nxt
    while pos + 4 < end:
        intact = next(iter(_scan_intact(db, pg, pos, end, ncols)), None)
        if intact and intact[1] == pos:
            yield intact[0], pos, True, intact[2]
            r = db.record(pg, varint(pg, varint(pg, pos)[1])[1], end, ncols)
            pos = r[2] if r else end
            continue
        sub = _first_damaged(db, pg, pos, end, t)
        if sub:
            v2, h2, c2, n2 = sub[0]
            yield v2, h2, c2, None
            pos = n2
            continue
        if intact:                      # an intact cell further on (gap of unknown bytes before it)
            yield intact[0], intact[1], True, intact[2]
            r = db.record(pg, varint(pg, varint(pg, intact[1])[1])[1], end, ncols)
            pos = r[2] if r else end
            continue
        break
