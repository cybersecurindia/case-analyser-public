"""Best-effort readers for mail stores without an open full reader.

Each ``*_expand`` function receives a buffer (bytes / mmap) and an ``emit(member, data, mtime)`` callback and
returns a metadata dict (support_level, support_note, mail_reconciliation, store details). Nothing is
skipped silently: what cannot be decoded is stated in ``support_note`` and the readable text of the store
is always emitted as a ``[... extracted text].txt`` child so it is searchable.

* Lotus Notes NSF: file header / ODS version, carving of RFC 822 / MIME content that Notes keeps for
  Internet mail ($Body MIME parts, $RFC822 items), text runs (ASCII/LMBCS and UTF-16).
* Exchange / ESE EDB: tables and record counts via libesedb (LGPL, optional), message tables counted as
  expected items, readable string columns dumped; Exchange property blobs/bodies are not decoded.
* GroupWise: store identification + text runs + carved MIME.
* Outlook Express 4 ``.mbx``: message records carved; ``.idx`` index counted.
* Eudora ``.toc`` and Thunderbird ``.msf``: mailbox index summaries (analysis only).
"""
from __future__ import annotations

import re
import struct

from .recon import reconciliation

TEXT_MAX = 64 * 1024 * 1024
_ASCII_RUN = re.compile(rb"[\x20-\x7e\t\r\n\x80-\xfe]{6,}")
_UTF16_RUN = re.compile(rb"(?:[\x20-\x7e\t\r\n]\x00){6,}")
_MAIL_HDR = re.compile(rb"(?im)^(from|to|cc|subject|date|message-id|received|sendto|posteddate|"
                       rb"mime-version|content-type|return-path|reply-to|in-reply-to)[ \t]*:")
_START = re.compile(rb"(?m)^(Received|Return-Path|From|Message-ID|MIME-Version|Date|Subject|To|"
                    rb"Delivered-To)[ \t]*:", re.I)


def text_runs(buf, limit: int = TEXT_MAX) -> str:
    """Readable ASCII / 8-bit and UTF-16LE runs (strings fallback for binary stores)."""
    out: list[str] = []
    total = 0
    for m in _ASCII_RUN.finditer(buf):
        s = m.group(0)
        try:
            t = s.decode("utf-8")
        except UnicodeDecodeError:
            t = s.decode("cp1252", "replace")
        out.append(t)
        total += len(t)
        if total > limit:
            break
    for m in _UTF16_RUN.finditer(buf):
        t = m.group(0).decode("utf-16-le", "replace")
        out.append(t)
        total += len(t)
        if total > limit * 1.5:
            break
    return "\n".join(out)


def carve_rfc822(buf, min_headers: int = 3, max_size: int = 64 * 1024 * 1024) -> list[bytes]:
    """RFC 822 messages embedded in a binary store: header blocks with >= min_headers known headers,
    up to the next run of NULs or the next header block that starts a new message."""
    found: list[bytes] = []
    pos = 0
    n = len(buf)
    while True:
        m = _START.search(buf, pos)
        if not m:
            break
        s = m.start()
        e1 = buf.find(b"\r\n\r\n", s, s + 65536)
        e2 = buf.find(b"\n\n", s, s + 65536)
        cands = [x for x in (e1, e2) if x != -1]
        if not cands:
            pos = m.end()
            continue
        hdr_end = min(cands)
        head = bytes(buf[s:hdr_end])
        if b"\x00" in head or len(_MAIL_HDR.findall(head)) < min_headers:
            pos = m.end()
            continue
        end = buf.find(b"\x00\x00\x00\x00", hdr_end, min(n, hdr_end + max_size))
        if end == -1:
            end = min(n, hdr_end + max_size)
        # next message start inside: a blank line followed by a header block with >= min_headers headers
        q = hdr_end + 2
        while True:
            nx = _START.search(buf, q, end)
            if nx is None:
                break
            pre = bytes(buf[max(0, nx.start() - 2):nx.start()])
            if pre.endswith(b"\n\n") or bytes(buf[max(0, nx.start() - 4):nx.start()]) == b"\r\n\r\n":
                b1 = buf.find(b"\n\n", nx.start(), nx.start() + 65536)
                b2 = buf.find(b"\r\n\r\n", nx.start(), nx.start() + 65536)
                bb = min([x for x in (b1, b2) if x != -1] or [-1])
                if bb != -1 and len(_MAIL_HDR.findall(bytes(buf[nx.start():bb]))) >= min_headers:
                    end = nx.start()
                    break
            q = nx.end()
        found.append(bytes(buf[s:end]).rstrip(b"\x00"))
        pos = max(end, m.end())
    return found


# ----------------------------------------------------------------- Lotus Notes NSF

ODS = {16: "R3", 17: "R3", 20: "R4", 41: "R5", 43: "R6/R7", 48: "R8", 51: "R8.5", 52: "R9", 53: "R9/R10",
       55: "R10/R11", 56: "R12"}


def nsf_info(buf) -> dict:
    d: dict = {"signature": "NSF (0x1A00)"}
    for off in (6, 10, 0x56):
        try:
            v = struct.unpack_from("<H", buf, off)[0]
        except struct.error:
            continue
        if v in ODS:
            d.update(ods_version=v, notes_release=ODS[v], ods_offset=off,
                     ods_note="ODS version read best-effort from the file header")
            break
    head = bytes(buf[:8 << 20])
    if b"$Body" not in head and "$Body".encode("utf-16-le") not in head:
        d["note"] = "no $Body item names in the first 8 MiB (database may be locally encrypted or empty)"
    return d


def nsf_expand(buf, emit) -> dict:
    info = nsf_info(buf)
    msgs = carve_rfc822(buf)
    for i, m in enumerate(msgs, 1):
        emit(f"[Carved MIME messages]/{i:04d}.eml", m, None)
    emit("[NSF extracted text].txt", text_runs(buf).encode("utf-8"), None)
    return {"mail_store": "Lotus Notes NSF", "nsf": info, "support_level": "partial", "extraction": "strings",
            "support_note": ("Lotus Notes NSF has no open full reader: Internet (MIME) messages stored in the "
                             f"database were carved ({len(msgs)} found) and all readable text was extracted; "
                             "Notes rich text (CD records), views/folders and $FILE attachments are not decoded"),
            "mail_reconciliation": reconciliation("none (NSF note count not decoded)", None, len(msgs), 0,
                                                  {"carved_mime_messages": len(msgs)})}


# ----------------------------------------------------------------- Exchange / ESE EDB

_EXCH_MSG_TABLE = re.compile(r"^(Msg|Message_\d+|Messages?)$", re.I)


def edb_expand(fileobj, emit, buf=None) -> dict:
    meta: dict = {"mail_store": "ESE database (EDB)"}
    try:
        import pyesedb
    except ImportError:
        if buf is not None:
            emit("[EDB extracted text].txt", text_runs(buf).encode("utf-8"), None)
        meta.update(support_level="partial", extraction="strings", support_note=(
            "ESE/EDB tables need the optional 'libesedb-python' package (LGPL, Windows wheels available); "
            "only readable text runs were extracted"),
            mail_reconciliation=reconciliation("libesedb not installed", None, 0))
        return meta
    f = pyesedb.file()
    f.open_file_object(fileobj)
    tables, expected, rows_out, lines = [], 0, 0, []
    exchange = False
    try:
        for ti in range(f.number_of_tables):
            t = f.get_table(ti)
            name = t.name or f"table-{ti}"
            try:
                nrec = t.number_of_records
            except Exception:
                nrec = None
            cols = []
            for ci in range(t.number_of_columns):
                try:
                    c = t.get_column(ci)
                    cols.append((c.name, c.type))
                except Exception:
                    cols.append((f"col{ci}", None))
            tables.append({"name": name, "records": nrec, "columns": len(cols)})
            is_msg = bool(_EXCH_MSG_TABLE.match(name))
            if is_msg or name.lower() in ("mailbox", "folders") or name.startswith("Folder_"):
                exchange = True
            if is_msg and nrec:
                expected += nrec
            if nrec and len(lines) < 2_000_000:
                lines.append(f"=== table {name} ({nrec} records) ===")
                for ri in range(min(nrec, 200_000)):
                    try:
                        rec = t.get_record(ri)
                    except Exception:
                        continue
                    vals = []
                    for ci, (cn, ct) in enumerate(cols):
                        if ct not in (10, 12):  # text / long text
                            continue
                        try:
                            v = rec.get_value_data_as_string(ci)
                        except Exception:
                            v = None
                        if v and v.strip():
                            vals.append(f"{cn}={v.strip()[:2000]}")
                    if vals:
                        lines.append(" | ".join(vals))
                        rows_out += 1
    finally:
        try:
            f.close()
        except Exception:
            pass
    emit("[EDB tables].txt", "\n".join(lines).encode("utf-8"), None)
    meta.update({"edb_tables": tables[:500], "exchange_schema": exchange})
    if exchange:
        meta.update(mail_store="Microsoft Exchange EDB", support_level="partial", support_note=(
            "Exchange EDB: tables and message counts read with libesedb and readable text columns extracted; "
            "message property blobs and bodies use Exchange-proprietary compression and are not rebuilt"),
            mail_reconciliation=reconciliation("Exchange message table record counts", expected, 0, 0,
                                               {"text_rows_extracted": rows_out}))
    else:
        meta.update(support_level="partial", support_note=(
            "ESE database without an Exchange mail schema: tables listed and text columns extracted"),
            mail_reconciliation=reconciliation("not a mail schema", None, 0, 0, {"text_rows_extracted": rows_out}))
    return meta


# ----------------------------------------------------------------- GroupWise

def groupwise_expand(buf, emit, name: str = "") -> dict:
    msgs = carve_rfc822(buf)
    for i, m in enumerate(msgs, 1):
        emit(f"[Carved MIME messages]/{i:04d}.eml", m, None)
    emit("[GroupWise extracted text].txt", text_runs(buf).encode("utf-8"), None)
    return {"mail_store": "GroupWise", "support_level": "detected", "extraction": "strings", "support_note": (
        "GroupWise store file identified (" + (name or "database") + "); the GroupWise record format is not "
        "decoded: readable text extracted" + (f" and {len(msgs)} embedded MIME message(s) carved" if msgs else "")),
        "mail_reconciliation": reconciliation("none (GroupWise index not decoded)", None, len(msgs))}


# ----------------------------------------------------------------- Outlook Express 4

OE4_MAGIC = b"\x00\x7f\x00\x7f"   # LE 0x7F007F00 record marker


def oe4_expand(buf, emit) -> dict:
    if bytes(buf[:4]) == b"JMF9":
        n = None
        try:
            n = struct.unpack_from("<I", buf, 8)[0] or None
        except struct.error:
            pass
        return {"mail_store": "Outlook Express 4 index (.idx)", "support_level": "detected", "support_note":
                "OE4 .idx is the index of the matching .mbx; messages are extracted from the .mbx",
                "mail_reconciliation": reconciliation("OE4 .idx header (unverified)", n, 0)}
    msgs: list[bytes] = []
    pos = buf.find(OE4_MAGIC, 4)
    while pos != -1 and pos + 16 <= len(buf):
        _m, _num, total, tlen = struct.unpack_from("<IIII", buf, pos)
        if 0 < tlen <= total and pos + 16 + tlen <= len(buf):
            msgs.append(bytes(buf[pos + 16:pos + 16 + tlen]))
            nxt = pos + max(total, 16)
        else:
            nxt = pos + 4
        pos = buf.find(OE4_MAGIC, nxt)
    how = "record markers"
    if not msgs:
        msgs = carve_rfc822(buf)
        how = "header carving"
    for i, m in enumerate(msgs, 1):
        emit(f"{i:04d}.eml", m, None)
    return {"mail_store": "Outlook Express 4 (.mbx)", "support_level": "partial",
            "support_note": f"OE4 mailbox: {len(msgs)} message(s) extracted by {how}; flags/folder index not read",
            "mail_reconciliation": reconciliation("none (OE4 count not verified)", None, len(msgs))}


# ----------------------------------------------------------------- Eudora .toc / Thunderbird .msf

def eudora_toc(data: bytes) -> dict:
    name = data[2:34].split(b"\x00", 1)[0].decode("cp1252", "replace")
    entries = []
    rec = 218
    for off in range(104, len(data) - rec + 1, rec):
        e = data[off:off + rec]
        strs = [s.decode("cp1252", "replace") for s in re.findall(rb"[\x20-\x7e\x80-\xff]{3,}", e[8:])]
        entries.append({"offset": struct.unpack_from("<I", e, 0)[0], "length": struct.unpack_from("<I", e, 4)[0],
                        "fields": strs[:4]})
    lines = [f"Eudora table of contents: {name} ({len(entries)} entries)"]
    for i, e in enumerate(entries[:100000], 1):
        lines.append(f"{i:5d}  @{e['offset']}  {' | '.join(e['fields'])}")
    meta = {"source_format": "Eudora .toc (mailbox index)", "mailbox": name, "messages_indexed": len(entries),
            "support_level": "partial",
            "support_note": "index entries listed (offset, length, date, sender, subject); messages are in the .mbx",
            "mail_index": {"messages_indexed": len(entries),
                           "note": "compare with the message count of the matching .mbx mail store"}}
    return {"text": "\n".join(lines), "meta": meta}


_MORK_ROW = re.compile(r"\[-?[0-9A-Fa-f]+(?::\^?[0-9A-Fa-f]+|:m)?((?:\([^()]*\))+)\]")


def mork_summary(text: str) -> dict:
    """Thunderbird .msf (Mork): message rows (subject / sender / flags) and folder info."""
    atoms: dict = {}
    for m in re.finditer(r"\(([0-9A-Fa-f]+)=([^)]*)\)", text):
        atoms.setdefault(m.group(1).upper(), m.group(2))
    cols: dict = {}
    for m in re.finditer(r"<\s*<\s*\(a=c\)\s*>(.*?)>", text, re.S):
        for c in re.finditer(r"\(([0-9A-Fa-f]+)=([^)]*)\)", m.group(0)):
            cols[c.group(1).upper()] = c.group(2)
    rows = []
    for m in _MORK_ROW.finditer(text):
        r = {}
        for cell in re.finditer(r"\(\^([0-9A-Fa-f]+)([=^])([^)]*)\)", m.group(1)):
            col = cols.get(cell.group(1).upper(), cell.group(1))
            val = cell.group(3) if cell.group(2) == "=" else atoms.get(cell.group(3).upper(), cell.group(3))
            r[col] = val
        if "message-id" in r or "subject" in r:
            rows.append(r)
    folder = {k: v for k, v in (("folder_name", next((a for a in atoms.values() if a and len(a) < 80
                                                      and re.match(r"^[\w .-]+$", a)), None)),) if v}
    return {"rows": rows, "folder": folder}


def msf_analysis(data: bytes) -> dict:
    text = data.decode("utf-8", "replace")
    s = mork_summary(text)
    rows = s["rows"]
    lines = [f"Thunderbird mail summary (.msf): {len(rows)} message row(s)"]
    for r in rows[:100000]:
        flags = r.get("flags")
        try:
            fl = int(flags, 16) if flags else 0
        except ValueError:
            fl = 0
        st = [n for b, n in ((1, "read"), (2, "replied"), (4, "marked"), (8, "expunged"), (0x1000, "forwarded"))
              if fl & b]
        lines.append(" | ".join(x for x in (r.get("subject", ""), r.get("sender", ""), r.get("message-id", ""),
                                            ",".join(st)) if x))
    meta = {"source_format": "Thunderbird .msf (Mork summary)", "messages_indexed": len(rows),
            "support_level": "full" if rows else "partial",
            "mail_index": {"messages_indexed": len(rows),
                           "note": "compare with the message count of the matching mbox mail store"}}
    if not rows:
        meta["support_note"] = "no message rows decoded from the Mork summary"
    return {"text": "\n".join(lines), "meta": meta}
