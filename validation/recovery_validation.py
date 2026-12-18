"""Deleted-data recovery validation: metadata carving, deleted-file status (overwritten detection), signature
analysis - against ground truth written by the scenario builder (never by the code under test).

Scenario image: a copy of tests/fixtures/images/synth_mbr.raw, patched the way real deletions / reuse leave a disk:

  p1 NTFS   MFT entries 70 (deleted_secret.txt, non-resident) and 74 (orphan_me.txt, resident) are wiped from the
            MFT; earlier copies of both FILE records lie in unallocated clusters (as after MFT relocation /
            defragmentation), plus two copies whose data runs point at clusters now allocated to other files
            (one fully, one 4 of 5 clusters). An orphan INDX record in unallocated space holds an index entry for a
            live file under an earlier name, a live entry (duplicate), and an entry in its slack for a file whose
            MFT entry is gone.
  p5 FAT16  folder /Docs deleted recursively (entries 0xE5, FAT chains zeroed) and its root entry reused by a new
            file: the folder is only reachable as orphan directory clusters. One cluster of A.TXT is reallocated
            (FAT entry set, new bytes written) -> overwritten.
  p6 exFAT  two file entry sets (valid SetChecksum) planted in free clusters: one in use pointing at planted free
            content (recoverable), one deleted pointing at an allocated cluster (overwritten).
  p2 ext4   deleted inode 16 (gone.bin) has its extents cleared and size zeroed as the kernel does; the JBD2 journal
            holds the earlier copy of its inode-table block (links 1, extents intact).

    from validation.recovery_validation import build_recovery_image, evaluate_metacarve, suite_recovery
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

T_EPOCH = 1683356889
FT = lambda t: int(t * 10_000_000) + 116444736000000000  # noqa: E731


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _rd(f, off: int, n: int) -> bytes:
    f.seek(off)
    return f.read(n)


def _wr(f, off: int, data: bytes) -> None:
    f.seek(off)
    f.write(data)


# ------------------------------------------------------------------------------------------- NTFS builders
def fn_key(parent: int, pseq: int, name: str, size: int, t: int = T_EPOCH, flags: int = 0x20) -> bytes:
    nm = name.encode("utf-16-le")
    return struct.pack("<QQQQQQQII", parent | (pseq << 48), FT(t), FT(t), FT(t), FT(t), (size + 4095) & ~4095,
                       size, flags, 0) + bytes([len(name), 1]) + nm


def index_entry(mft: int, seq: int, key: bytes, flags: int = 0) -> bytes:
    ln = (16 + len(key) + 7) & ~7
    return struct.pack("<QHHI", mft | (seq << 48), ln, len(key), flags) + key + b"\0" * (ln - 16 - len(key))


def make_indx(entries: list[bytes], slack: list[bytes] = (), size: int = 4096, usn: int = 0x0007) -> bytes:
    """An INDX record (fixups applied for disk) with in-use entries + an end entry, and entries in its slack."""
    b = bytearray(size)
    nsec = size // 512
    b[0:4] = b"INDX"
    struct.pack_into("<HHQQ", b, 4, 0x28, nsec + 1, 0x1234, 0)
    start = 0x40
    p = start
    for e in entries:
        b[p:p + len(e)] = e
        p += len(e)
    end = struct.pack("<QHHI", 0, 16, 0, 2)
    b[p:p + 16] = end
    p += 16
    struct.pack_into("<IIII", b, 0x18, start - 0x18, p - 0x18, size - 0x18, 0)
    q = (p + 7) & ~7
    for e in slack:
        b[q:q + len(e)] = e
        q += len(e)
    return _fixup(b, 0x28, nsec, usn)


def _fixup(b: bytearray, usa_ofs: int, nsec: int, usn: int) -> bytes:
    struct.pack_into("<H", b, usa_ofs, usn)
    for i in range(nsec):
        end = (i + 1) * 512 - 2
        b[usa_ofs + 2 + 2 * i:usa_ofs + 4 + 2 * i] = b[end:end + 2]
        struct.pack_into("<H", b, end, usn)
    return bytes(b)


def _unfix(raw: bytes) -> bytearray:
    """Record bytes with the fixups undone (editable), keeping the USA."""
    b = bytearray(raw)
    usa_ofs, cnt = struct.unpack_from("<HH", b, 4)
    for i in range(cnt - 1):
        end = (i + 1) * 512 - 2
        b[end:end + 2] = b[usa_ofs + 2 + 2 * i:usa_ofs + 4 + 2 * i]
    return b


def _refix(b: bytearray) -> bytes:
    usa_ofs, cnt = struct.unpack_from("<HH", b, 4)
    usn = struct.unpack_from("<H", b, usa_ofs)[0]
    return _fixup(b, usa_ofs, cnt - 1, usn)


def _patch_runs(rec: bytes, lcn: int, count: int) -> bytes:
    """Replace the (single-run) $DATA mapping pairs of a FILE record by one run (lcn, count)."""
    b = _unfix(rec)
    p = struct.unpack_from("<H", b, 0x14)[0]
    while True:
        t, ln = struct.unpack_from("<II", b, p)
        if t == 0xFFFFFFFF:
            raise ValueError("no non-resident $DATA")
        if t == 0x80 and b[p + 8]:
            ro = struct.unpack_from("<H", b, p + 32)[0]
            run = bytes([0x21, count]) + struct.pack("<H", lcn) + b"\0"
            b[p + ro:p + ro + len(run)] = run
            struct.pack_into("<Q", b, p + 24, count - 1)          # last VCN
            break
        p += ln
    return _refix(b)


def _rename(rec: bytes, old: str, new: str) -> bytes:
    assert len(old) == len(new)
    b = _unfix(rec)
    o, n = old.encode("utf-16-le"), new.encode("utf-16-le")
    assert o in b
    b = bytearray(bytes(b).replace(o, n))
    return _refix(b)


# ------------------------------------------------------------------------------------------- exFAT builders
def _dos_ts(t: int) -> int:
    import time as _t
    tm = _t.gmtime(t)
    d = ((tm.tm_year - 1980) << 9) | (tm.tm_mon << 5) | tm.tm_mday
    tt = (tm.tm_hour << 11) | (tm.tm_min << 5) | (tm.tm_sec // 2)
    return (d << 16) | tt


def exfat_entry_set(name: str, first_cluster: int, size: int, t: int = T_EPOCH, deleted: bool = False,
                    no_fat_chain: bool = True) -> bytes:
    nm = name.encode("utf-16-le")
    nnames = -(-len(name) // 15)
    prim = bytearray(32)
    prim[0] = 0x85
    prim[1] = 1 + nnames
    struct.pack_into("<H", prim, 4, 0x20)
    ts = _dos_ts(t)
    struct.pack_into("<III", prim, 8, ts, ts, ts)
    prim[22] = prim[23] = prim[24] = 0x80
    st = bytearray(32)
    st[0] = 0xC0
    st[1] = 0x01 | (0x02 if no_fat_chain else 0)
    st[3] = len(name)
    struct.pack_into("<Q", st, 8, size)
    struct.pack_into("<IQ", st, 20, first_cluster, size)
    names = b""
    for k in range(nnames):
        e = bytearray(32)
        e[0] = 0xC1
        chunk = nm[k * 30:(k + 1) * 30]
        e[2:2 + len(chunk)] = chunk
        names += bytes(e)
    blob = bytearray(bytes(prim) + bytes(st) + names)
    cs = 0
    for i, b in enumerate(blob):
        if i in (2, 3):
            continue
        cs = (((cs & 1) << 15) | (cs >> 1)) + b & 0xFFFF
    struct.pack_into("<H", blob, 2, cs)
    if deleted:
        for k in range(len(blob) // 32):
            blob[k * 32] &= 0x7F
    return bytes(blob)


# ------------------------------------------------------------------------------------------- the scenario
def build_recovery_image(src_raw: str, out_path: str) -> dict:
    """Copy synth_mbr.raw and apply the scenario (module doc). Returns ground truth (+ writes out_path.truth.json)."""
    from analyser.image import open_image
    shutil.copyfile(src_raw, out_path)
    img = open_image(out_path)
    try:
        vols = {v.id: v for v in img.volumes()}
        fs1 = vols["p1"].open_fs()
        by1 = {e.path: e for e in fs1.walk()}
        with fs1.lock:
            m0 = fs1.v.get_file_entry(0)
            mft_off = m0.get_extent(0)[0]
        free1 = list(fs1.unallocated_ranges())
        fs5 = vols["p5"].open_fs()
        by5 = {e.path: e for e in fs5.walk()}
        g5 = {"heap": fs5.heap_offset, "cs": fs5.cluster_size, "fat": fs5.fat_offset}
        fs6 = vols["p6"].open_fs()
        g6 = {"heap": fs6.heap_offset, "cs": fs6.cluster_size}
        free6 = list(fs6.unallocated_ranges())
        by6 = {e.path: e for e in fs6.walk()}
        fs2 = vols["p2"].open_fs()
        with fs2.lock:
            je = fs2.v.get_file_entry_by_inode(8)
            jext = [je.get_extent(i) for i in range(je.number_of_extents)]
            i16 = fs2.v.get_file_entry_by_inode(16)
            i16_ext = [i16.get_extent(i) for i in range(i16.number_of_extents)]
            i16_size = i16.size
        sb2 = fs2._sb
        voff = {k: v.offset for k, v in vols.items()}
    finally:
        img.close()
    truth: dict = {"volumes": {}}
    with open(out_path, "r+b") as f:
        # ================================================================ p1 NTFS
        vo = voff["p1"]
        rs = 1024
        rec70 = _rd(f, vo + mft_off + 70 * rs, rs)
        rec74 = _rd(f, vo + mft_off + 74 * rs, rs)
        assert rec70[:4] == b"FILE" and rec74[:4] == b"FILE"
        secret = by1["/Users/Ravi/deleted_secret.txt"]
        notes = by1["/Users/Ravi/Documents/notes.txt"]
        # a free 64 KiB region well away from the deleted file's clusters
        region = next(o for o, n in free1 if o >= 4 * 1024 * 1024 and n >= 65536)
        report_lcn = (2002944 // 4096)              # report.docx clusters 489-491, notes.txt 492 (allocated)
        partial = _rename(_patch_runs(rec70, report_lcn, 5), "deleted_secret.txt", "partial_secret.txt")
        over = _rename(_patch_runs(rec70, report_lcn, 3), "deleted_secret.txt", "overwr_secret1.txt")
        _wr(f, vo + region, rec70)
        _wr(f, vo + region + 1024, rec74)
        _wr(f, vo + region + 2048, partial)
        _wr(f, vo + region + 3072, over)
        # wipe the MFT entries (walk can no longer list them)
        _wr(f, vo + mft_off + 70 * rs, b"\0" * rs)
        _wr(f, vo + mft_off + 74 * rs, b"\0" * rs)
        # orphan INDX record
        indx = make_indx(
            [index_entry(68, notes.ids["mft_sequence"], fn_key(66, 1, "old_name_of_notes.txt", 1360)),
             index_entry(68, notes.ids["mft_sequence"], fn_key(66, 1, "notes.txt", 1360))],
            slack=[index_entry(70, 2, fn_key(65, 1, "ghost_report.docx", 22222))])
        _wr(f, vo + region + 8192, indx)
        t1 = {
            "deleted_secret.txt": {"sha256": "ed87a445638767956d113eeb1ca6249495633506ad15b5d1b6c0145a2e22b6fb",
                                   "size": 20480, "parent": "/Users/Ravi", "status": "recoverable",
                                   "source_offset": region, "mtime": T_EPOCH, "kind": "ntfs.file_record"},
            "orphan_me.txt": {"sha256": "f7ba828e1c3e80de32f27ff9d386c533d916ecf9ddecd0657bae036d491e99d0",
                              "size": 570, "parent": None, "status": "resident", "source_offset": region + 1024,
                              "kind": "ntfs.file_record"},
            "partial_secret.txt": {"sha256": None, "size": 20480, "parent": "/Users/Ravi",
                                   "status": "partially_overwritten", "overwritten_pct": 80.0,
                                   "source_offset": region + 2048, "kind": "ntfs.file_record"},
            "overwr_secret1.txt": {"sha256": None, "size": 20480, "parent": "/Users/Ravi", "status": "overwritten",
                                   "source_offset": region + 3072, "kind": "ntfs.file_record", "content": False},
            "old_name_of_notes.txt": {"size": 1360, "parent": "/Users/Ravi/Documents", "kind": "ntfs.index_record",
                                      "content": False},
            "ghost_report.docx": {"size": 22222, "parent": "/Users/Ravi", "kind": "ntfs.index_record",
                                  "content": False},
        }
        truth["volumes"]["p1"] = {"expect": t1, "absent": ["notes.txt"],
                                  "walk_absent": ["/Users/Ravi/deleted_secret.txt", "/[Orphaned files]/orphan_me.txt"]}
        del secret
        # ================================================================ p5 FAT16
        vo = voff["p5"]
        bs = _rd(f, vo, 512)
        bps, spc, reserved, nfats = struct.unpack_from("<HBHB", bs, 11)
        fatsz = struct.unpack_from("<H", bs, 22)[0]

        def set_fat(c, v):
            for k in range(nfats):
                _wr(f, vo + reserved * bps + k * fatsz * bps + c * 2, struct.pack("<H", v))

        heap, cs = g5["heap"], g5["cs"]

        def coff(c):
            return heap + (c - 2) * cs
        letter = _rd(f, vo + coff(by5["/Docs/Long File Name Letter.txt"].ids["first_cluster"]), 1020)
        deep = _rd(f, vo + coff(by5["/Docs/Sub Folder/deep.bin"].ids["first_cluster"]), 5000)
        pdfb = _rd(f, vo + coff(26), 9009)
        for c in (2, 3):                      # mark every entry of Docs and Sub Folder deleted
            d = bytearray(_rd(f, vo + coff(c), cs))
            for p in range(64, cs, 32):
                if d[p] == 0:
                    break
                d[p] = 0xE5
            _wr(f, vo + coff(c), bytes(d))
        for c in (2, 3, 5, 6, 7, 8, 9):
            set_fat(c, 0)
        set_fat(6, 0xFFFF)                    # A.TXT's cluster reused by another file
        _wr(f, vo + coff(6), b"NEW CONTENT OF ANOTHER FILE".ljust(cs, b"\0"))
        de = by5["/Docs"]._key["de"]
        ent = bytearray(_rd(f, vo + de, 32))
        p = de - 32
        while p >= 0 and _rd(f, vo + p + 11, 1) == b"\x0f":
            _wr(f, vo + p, b"\xe5")
            p -= 32
        ent[0:11] = b"NEWFILE TXT"
        ent[11] = 0x20
        ent[12] = 0
        struct.pack_into("<HHI", ent, 20, 0, 0, 0)
        struct.pack_into("<H", ent, 26, 0)
        struct.pack_into("<I", ent, 28, 0)
        _wr(f, vo + de, bytes(ent))
        t5 = {
            "Long File Name Letter.txt": {"sha256": sha(letter), "size": 1020, "parent": "/[folder at cluster 2]",
                                          "status": "recoverable", "kind": "fat.dir_entry"},
            "_eep.bin": {"sha256": sha(deep), "size": 5000, "parent": "/[folder at cluster 2]/Sub Folder",
                         "status": "recoverable", "kind": "fat.dir_entry"},
            "deleted long name report.pdf": {"sha256": sha(pdfb), "size": 9009, "parent": "/[folder at cluster 2]",
                                             "status": "recoverable", "kind": "fat.dir_entry"},
            "_.TXT": {"sha256": None, "size": 16, "parent": "/[folder at cluster 2]", "status": "overwritten",
                      "kind": "fat.dir_entry", "content": False},
        }
        truth["volumes"]["p5"] = {"expect": t5, "absent": ["Photos", "holiday photo 2023.jpg"],
                                  "walk_absent": ["/Docs/Long File Name Letter.txt"]}
        # ================================================================ p6 exFAT
        vo = voff["p6"]
        heap, cs = g6["heap"], g6["cs"]
        big = next((o, n) for o, n in free6 if n >= 16 * cs)
        c_data = (big[0] - heap) // cs + 2
        content = (b"exFAT recovered report - metadata carving validation\n" * 200)[:6000]
        _wr(f, vo + big[0], content)
        keep = by6["/folder/keep.txt"]
        set1 = exfat_entry_set("lost exfat report.txt", c_data, len(content))
        set2 = exfat_entry_set("overwritten exfat.bin", keep.ids["first_cluster"], 3000, deleted=True)
        _wr(f, vo + big[0] + 8 * cs, set1 + set2)
        truth["volumes"]["p6"] = {"expect": {
            "lost exfat report.txt": {"sha256": sha(content), "size": 6000, "status": "recoverable",
                                      "kind": "exfat.entry_set", "source_offset": big[0] + 8 * cs},
            "overwritten exfat.bin": {"sha256": None, "size": 3000, "status": "overwritten",
                                      "kind": "exfat.entry_set", "content": False}}, "absent": ["keep.txt"]}
        # ================================================================ p2 ext4 journal
        vo = voff["p2"]
        bsz = 1024 << struct.unpack_from("<I", sb2, 24)[0]
        ipg = struct.unpack_from("<I", sb2, 40)[0]
        isz = struct.unpack_from("<H", sb2, 88)[0]
        first_data = struct.unpack_from("<I", sb2, 20)[0]
        gd = _rd(f, vo + (first_data + 1) * bsz, 64)
        itab = struct.unpack_from("<I", gd, 8)[0]
        idx = (16 - 1) % ipg
        blk = itab + (idx * isz) // bsz
        within = (idx * isz) % bsz
        orig_block = bytearray(_rd(f, vo + blk * bsz, bsz))
        gone = _rd(f, vo + i16_ext[0][0], i16_size) if i16_ext else b""
        live_copy = bytearray(orig_block)
        struct.pack_into("<H", live_copy, within + 26, 1)      # links 1
        struct.pack_into("<I", live_copy, within + 20, 0)      # no dtime
        cur = bytearray(orig_block)
        struct.pack_into("<I", cur, within + 4, 0)              # size 0
        struct.pack_into("<H", cur, within + 40 + 2, 0)         # eh_entries 0 (extents cleared)
        cur[within + 40 + 12:within + 100] = b"\0" * (60 - 12)
        _wr(f, vo + blk * bsz, bytes(cur))

        def jphys(jb):
            off = jb * bsz
            acc = 0
            for o, n, _fl in jext:
                if off < acc + n:
                    return o + off - acc
                acc += n
            raise ValueError("journal block outside the journal")
        desc = bytearray(bsz)
        struct.pack_into(">III", desc, 0, 0xC03B3998, 1, 77)
        struct.pack_into(">IHH", desc, 12, blk, 0, 0x8 | 0x2)
        _wr(f, vo + jphys(1), bytes(desc))
        _wr(f, vo + jphys(2), bytes(live_copy))
        truth["volumes"]["p2"] = {"expect": {
            "gone.bin": {"sha256": sha(gone), "size": i16_size, "status": "recoverable",
                         "kind": "ext.journal_inode"}}, "absent": []}
    truth["sha256_after"] = None
    with open(out_path + ".truth.json", "w", encoding="utf-8") as fh:
        json.dump(truth, fh, indent=1)
    return truth


# ------------------------------------------------------------------------------------------- evaluation
def evaluate_metacarve(image_path: str, truth: dict) -> dict:
    """Run metadata carving on every scenario volume; compare with the truth. Returns per-volume checks."""
    from analyser.image import open_image
    from analyser.image.metacarve import MetaCarver, open_recovered, recovered_locator
    out: dict = {"volumes": {}, "ok": True}
    img = open_image(image_path)
    try:
        vols = {v.id: v for v in img.volumes()}
        for vid, t in truth["volumes"].items():
            fs = vols[vid].open_fs()
            walk_paths = {e.path for e in fs.walk()}
            mc = MetaCarver(fs)
            res = list(mc.run())
            byname: dict = {}
            for r in res:
                byname.setdefault(r["name"], r)
            checks = []
            for name, exp in t["expect"].items():
                r = byname.get(name)
                c = {"name": name, "found": r is not None, "problems": []}
                if r is not None:
                    if exp.get("kind") and r["kind"] != exp["kind"]:
                        c["problems"].append(f"kind {r['kind']} != {exp['kind']}")
                    if exp.get("size") is not None and r["size"] != exp["size"]:
                        c["problems"].append(f"size {r['size']} != {exp['size']}")
                    if "parent" in exp and r["parent_path"] != exp["parent"]:
                        c["problems"].append(f"parent {r['parent_path']} != {exp['parent']}")
                    if exp.get("source_offset") is not None and r["source_offset"] != exp["source_offset"]:
                        c["problems"].append(f"offset {r['source_offset']} != {exp['source_offset']}")
                    st = (r.get("allocation") or {}).get("status")
                    if exp.get("status") and st != exp["status"]:
                        c["problems"].append(f"status {st} != {exp['status']}")
                    if exp.get("overwritten_pct") is not None and \
                            (r.get("allocation") or {}).get("overwritten_pct") != exp["overwritten_pct"]:
                        c["problems"].append(f"pct {(r.get('allocation') or {}).get('overwritten_pct')}")
                    if exp.get("mtime") is not None and abs((r["times"].get("modified") or 0) - exp["mtime"]) > 2:
                        c["problems"].append(f"mtime {r['times'].get('modified')} != {exp['mtime']}")
                    loc = recovered_locator(image_path, vid, r)
                    if exp.get("content") is False:
                        if loc is not None and exp.get("status") == "overwritten":
                            c["problems"].append("overwritten content offered")
                    if exp.get("sha256"):
                        if loc is None:
                            c["problems"].append("no content")
                        else:
                            with open_recovered(loc) as fh:
                                got = sha(fh.read())
                            if got != exp["sha256"]:
                                c["problems"].append("content sha256 differs")
                c["ok"] = c["found"] and not c["problems"]
                checks.append(c)
            dup = [n for n in t.get("absent", []) if n in byname]
            wa = [p for p in t.get("walk_absent", []) if p in walk_paths]
            ok = all(c["ok"] for c in checks) and not dup and not wa
            out["volumes"][vid] = {"checks": checks, "duplicates_reported": dup, "walk_still_lists": wa, "ok": ok,
                                   "stats": {k: mc.stats[k] for k in ("results", "duplicates", "valid", "invalid",
                                                                      "bytes_scanned")}}
            out["ok"] = out["ok"] and ok
    finally:
        img.close()
    return out


def evaluate_ingest(image_path: str, truth: dict, work: str) -> dict:
    """Process the scenario image with metadata carving on; check items, provenance, hashes, statuses."""
    from analyser.core.case import Case
    from analyser.image.metacarve import MC_DIR
    from analyser.ingest import add_evidence, run_job
    case = Case.create(os.path.join(work, "recovery-case"), "Recovery validation", examiner="validation")
    cp = case.path
    try:
        ev, job = add_evidence(case, image_path, "recovery image", None,
                               {"kind": "image", "image_profile": "full", "metadata_carving": True, "workers": 0,
                                "ocr": False, "thumbnails": False}, "validation", kind="image")
    finally:
        case.close()
    run_job(cp, job)
    con = sqlite3.connect(os.path.join(cp, "case.db"))
    con.row_factory = sqlite3.Row
    try:
        job_status = con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0]
        rows = con.execute(
            "SELECT i.id, i.vpath, i.name, i.sha256, i.size, i.meta, r.status rs, r.content rc FROM items i "
            "LEFT JOIN recovery_status r ON r.item_id=i.id WHERE i.evidence_id=? AND i.vpath LIKE ?",
            (ev, f"%/{MC_DIR}/%")).fetchall()
        sig = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM sig_analysis GROUP BY status")}
        dels = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM recovery_status GROUP BY status")}
    finally:
        con.close()
    by = {r["name"]: r for r in rows}
    checks = []
    for vid, t in truth["volumes"].items():
        for name, exp in t["expect"].items():
            r = by.get(name)
            prob = []
            if r is None:
                prob.append("missing")
            else:
                m = json.loads(r["meta"] or "{}")
                if "metacarved" not in m:
                    prob.append("no provenance")
                if exp.get("sha256") and r["sha256"] != exp["sha256"]:
                    prob.append(f"sha256 {r['sha256']}")
                if exp.get("status") and r["rs"] != exp["status"]:
                    prob.append(f"status {r['rs']}")
                if exp.get("status") == "overwritten" and r["sha256"]:
                    prob.append("overwritten content was hashed / extracted")
            checks.append({"volume": vid, "name": name, "ok": not prob, "problems": prob})
    return {"job_status": job_status, "items": len(rows), "checks": checks,
            "ok": job_status == "done" and all(c["ok"] for c in checks), "sig_status": sig, "deleted_status": dels}


def suite_recovery(cases: list, imgdir: str, work: str, tc, ingest: bool = True) -> dict:
    """Append recovery test cases (suite 'images') to ``cases``; returns metrics."""
    out = os.path.join(work, "recovery_test.raw")
    truth = build_recovery_image(os.path.join(imgdir, "synth_mbr.raw"), out)
    m = evaluate_metacarve(out, truth)
    labels = {"p1": "NTFS (FILE records, INDX entries)", "p5": "FAT16 (orphan directory clusters)",
              "p6": "exFAT (entry sets)", "p2": "ext4 (journal inode copy)"}
    for vid, v in m["volumes"].items():
        bad = [f"{c['name']}: {'not found' if not c['found'] else '; '.join(c['problems'])}" for c in v["checks"]
               if not c["ok"]]
        if v["duplicates_reported"]:
            bad.append(f"duplicates of listed entries reported: {v['duplicates_reported']}")
        tc(cases, f"IM-MC-{vid.upper()}", f"Metadata carving: {labels.get(vid, vid)}", "deleted-data recovery",
           "recovered names, sizes, parent paths, times, content sha256 and overwritten status vs scenario truth",
           f"{len(v['checks'])} expected entries", f"{sum(c['ok'] for c in v['checks'])}/{len(v['checks'])} "
           f"correct; {v['stats']['duplicates']} duplicates skipped", v["ok"], "scenario ground truth",
           "; ".join(bad))
    if not ingest:
        return {"metacarve": m}
    ig = evaluate_ingest(out, truth, work)
    bad = [f"{c['volume']}/{c['name']}: {', '.join(c['problems'])}" for c in ig["checks"] if not c["ok"]]
    tc(cases, "IM-MC-INGEST", "Metadata carving + deleted-file status in processing", "recovery / provenance",
       "items under [Recovered by metadata carving] with provenance; content hashes; overwritten content never "
       "hashed or extracted; signature analysis recorded", "all", f"{sum(c['ok'] for c in ig['checks'])}/"
       f"{len(ig['checks'])}; job {ig['job_status']}; sig {json.dumps(ig['sig_status'])}",
       ig["ok"] and bool(ig["sig_status"]), "scenario ground truth", "; ".join(bad))
    return {"metacarve": m, "ingest": ig}
