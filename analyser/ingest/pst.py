"""Outlook PST / OST expansion.

Primary engine: ``libpff-python`` (module ``pypff``; wheels for Windows, Linux
and macOS, CPython 3.10+). The file is opened by path and walked folder by
folder, message by message, so memory stays flat for multi-GB stores.

Every message becomes a synthesised RFC 822 ``.eml`` (transport headers when
present, otherwise headers rebuilt from MAPI properties; plain + HTML body;
attachments as MIME parts) so the normal e-mail pipeline (threading, dedup,
comms graph, attachment expansion) applies unchanged. Contacts -> ``.vcf``,
appointments / meeting items -> ``.ics``, tasks / notes / journal and other
item classes -> ``.txt``. Orphan (recovered) items go under ``[Recovered]/``.

Fallback when pypff is missing: the ``readpst`` CLI (libpst, Linux/macOS).
"""
from __future__ import annotations

import datetime as _dt
import os
import re
import shutil
import struct
import tempfile

from analyser.extract.mailformats.mapi import *  # noqa: F401,F403  (tags, builders)
from analyser.extract.mailformats.mapi import (build_eml, build_ics, build_txt, build_vcf, decode_text,
                                               item_kind, strip_subject)
from analyser.extract.mailformats.recon import reconciliation

from .options import safe_name

# Attachments bigger than this are not embedded in the synthesised .eml (memory);
# they are emitted next to it as '<NNNN subject> (attachments)/<name>'.
EMBED_MAX = 64 * 1024 * 1024
READ_CHUNK = 4 * 1024 * 1024


_decode_text = decode_text
_strip_subject = strip_subject
_kind_of = item_kind
_UTC = _dt.timezone.utc


class PstUnsupported(Exception):
    pass


# ======================================================================
# property helpers
# ======================================================================
class Props:
    """MAPI properties of one item (first record set), keyed by 16-bit tag."""

    __slots__ = ("e", "cpid", "named")

    def __init__(self, item, named: dict | None = None, cpid: int | None = None):
        self.e: dict = {}
        self.named = named or {}
        try:
            n = item.number_of_record_sets
            for i in range(min(n, 1)):
                rs = item.get_record_set(i)
                for j in range(rs.number_of_entries):
                    try:
                        en = rs.get_entry(j)
                        self.e.setdefault(en.entry_type, en)
                    except Exception:
                        continue
        except Exception:
            pass
        self.cpid = cpid
        c = self.int(P_INTERNET_CPID)
        if c:
            self.cpid = c

    def has(self, tag) -> bool:
        return tag in self.e

    def _entry(self, tag):
        if isinstance(tag, tuple):
            tag = self.named.get(tag)
            if tag is None:
                return None
        return self.e.get(tag)

    def str(self, tag) -> str:
        en = self._entry(tag)
        if en is None:
            return ""
        try:
            vt = en.value_type
            if vt in (T_UNICODE, T_STRING8):
                s = en.data_as_string
                return (s or "").replace("\x00", "")
            if vt == T_BINARY:
                return _decode_text(en.data or b"", self.cpid)
            if vt in (T_INT32, T_INT64):
                return str(en.data_as_integer)
        except Exception:
            try:
                return _decode_text(en.data or b"", self.cpid)
            except Exception:
                return ""
        return ""

    def int(self, tag) -> int | None:
        en = self._entry(tag)
        if en is None:
            return None
        try:
            if en.value_type == T_BOOL:
                return 1 if en.data_as_boolean else 0
            return int(en.data_as_integer)
        except Exception:
            return None

    def time(self, tag) -> _dt.datetime | None:
        en = self._entry(tag)
        if en is None or en.value_type != T_SYSTIME:
            return None
        try:
            d = en.data_as_datetime
        except Exception:
            return None
        if d is None or d.year < 1971 or d.year > 4000:
            return None
        return d.replace(tzinfo=_UTC) if d.tzinfo is None else d

    def bin(self, tag) -> bytes:
        en = self._entry(tag)
        if en is None:
            return b""
        try:
            return en.data or b""
        except Exception:
            return b""


def named_map(pf) -> dict:
    """{(guid, lid): prop_tag} from the PST name-to-id map (PidTagNameidStream*)."""
    out: dict = {}
    try:
        m = pf.name_to_id_map
    except Exception:
        return out
    if m is None:
        return out
    guids, entries = b"", b""
    try:
        rs = m.get_record_set(0)
        for j in range(rs.number_of_entries):
            en = rs.get_entry(j)
            if en.entry_type == 0x0002:
                guids = en.data or b""
            elif en.entry_type == 0x0003:
                entries = en.data or b""
    except Exception:
        return out
    std = {1: "00020328-0000-0000-c000-000000000046", 2: "00020329-0000-0000-c000-000000000046"}
    for off in range(0, len(entries) - 7, 8):
        ident, flags, idx = struct.unpack_from("<IHH", entries, off)
        if flags & 1:  # string-named property: not needed
            continue
        gi = flags >> 1
        if gi in std:
            g = std[gi]
        else:
            p = (gi - 3) * 16
            if p < 0 or p + 16 > len(guids):
                continue
            g = str(_uuid_le(guids[p:p + 16]))
        out[(g, ident)] = 0x8000 + idx
    return out


def _uuid_le(b: bytes):
    import uuid
    return uuid.UUID(bytes_le=bytes(b))


# ======================================================================
# synthesised outputs
# ======================================================================
def _recipients(msg) -> list[tuple[int, str, str]]:
    """[(type 1=To 2=Cc 3=Bcc, name, address)]"""
    out = []
    try:
        r = msg.recipients
    except Exception:
        return out
    if r is None:
        return out
    try:
        n = r.number_of_record_sets
    except Exception:
        return out
    for i in range(n):
        try:
            rs = r.get_record_set(i)
        except Exception:
            continue
        d = {}
        for j in range(rs.number_of_entries):
            try:
                en = rs.get_entry(j)
                d.setdefault(en.entry_type, en)
            except Exception:
                continue

        def s(tag):
            en = d.get(tag)
            if en is None:
                return ""
            try:
                return (en.data_as_string or "").replace("\x00", "") if en.value_type in (T_UNICODE, T_STRING8) \
                    else ""
            except Exception:
                return ""
        typ = 1
        en = d.get(P_RECIP_TYPE)
        if en is not None:
            try:
                typ = int(en.data_as_integer) & 0x0F or 1
            except Exception:
                typ = 1
        addr = s(P_SMTP)
        if not addr or "@" not in addr:
            e2 = s(P_EMAIL)
            if "@" in e2:
                addr = e2
            elif not addr:
                addr = e2
        out.append((typ, s(P_DISPLAY_NAME), addr))
    return out


def _bodies(p: Props, msg) -> tuple[str | None, str | None]:
    plain = html = None
    try:
        b = msg.plain_text_body
        if b:
            plain = _decode_text(b, p.cpid) if isinstance(b, (bytes, bytearray)) else str(b)
    except Exception:
        plain = None
    if plain is None:
        s = p.str(P_BODY)
        plain = s or None
    try:
        h = msg.html_body
        if h:
            html = _decode_text(h, p.cpid) if isinstance(h, (bytes, bytearray)) else str(h)
    except Exception:
        html = None
    if plain is None and html is None:
        try:
            r = msg.rtf_body
            if r:
                from analyser.extract.mailformats.rtf import deencapsulate
                kind, val = deencapsulate(bytes(r) if isinstance(r, (bytes, bytearray)) else str(r))
                if kind == "html":
                    html = val or None
                else:
                    plain = val if val and val.strip() else None
        except Exception:
            pass
    return (plain.replace("\x00", "") if plain else plain), (html.replace("\x00", "") if html else html)


class PffItem:
    """mapi item protocol (recipients / bodies / identifier) over a pypff item."""

    def __init__(self, msg, p: Props):
        self.msg, self.p = msg, p
        self._b = None
        try:
            self.identifier = msg.identifier
        except Exception:
            self.identifier = 0

    def recipients(self):
        return _recipients(self.msg)

    def bodies(self):
        if self._b is None:
            self._b = _bodies(self.p, self.msg)
        return self._b


def _attachment_bytes(att, size: int) -> bytes:
    att.seek_offset(0)
    chunks, left = [], size
    while left > 0:
        b = att.read_buffer(min(READ_CHUNK, left))
        if not b:
            break
        chunks.append(b)
        left -= len(b)
    return b"".join(chunks)


def _uniq(seen: dict, name: str) -> str:
    key = name.lower()
    if key in seen:
        seen[key] += 1
        root, dot, ext = name.rpartition(".")
        return f"{root} ({seen[key]}).{ext}" if dot else f"{name} ({seen[key]})"
    seen[key] = 1
    return name


def expand_pst_pypff(path: str, sink, outer_name: str):
    import pypff
    from .containers import LimitReached
    pf = pypff.file()
    try:
        pf.open(path)
    except Exception as e1:
        fh = None
        try:
            fh = open(path, "rb")
            pf.open_file_object(fh)
        except Exception as e2:
            if fh is not None:
                fh.close()
            raise PstUnsupported(f"libpff cannot open this PST/OST (possibly an unsupported OST variant or "
                                 f"damaged file): {type(e1).__name__}: {str(e1)[:200]}; {str(e2)[:100]}")
    try:
        try:
            ctype = pf.content_type
        except Exception:
            ctype = None
        store = "OST" if (ctype == 111 or outer_name.lower().endswith(".ost")) else "PST"
        sink.item_meta.update({"mail_store": store, "pst_engine": f"libpff {pypff.get_version()}"})
        try:
            enc = pf.encryption_type
            if enc:
                sink.item_meta["pst_encryption"] = {1: "compressible (permute)", 2: "high (cyclic)"}.get(enc, enc)
        except Exception:
            pass
        named = named_map(pf)
        counts = {"messages": 0, "contacts": 0, "calendar": 0, "other": 0, "folders": 0, "errors": 0,
                  "recovered": 0, "expected": 0, "orphans": 0, "mismatch": []}
        stack = [(pf.get_root_folder(), "")]
        try:
            while stack:
                folder, prefix = stack.pop()
                counts["folders"] += 1
                _emit_folder_items(folder, prefix, sink, named, store, counts)
                subs = []
                try:
                    nf = folder.number_of_sub_folders
                except Exception:
                    nf = 0
                for fi in range(nf):
                    try:
                        sf = folder.get_sub_folder(fi)
                        nm = safe_name((sf.name or "").strip() or f"folder-{fi + 1}", 120)
                    except Exception as e:
                        counts["errors"] += 1
                        sink.add_placeholder(f"{prefix}/folder-{fi + 1}" if prefix else f"folder-{fi + 1}",
                                             "corrupt", f"cannot open folder: {type(e).__name__}: {e}")
                        continue
                    subs.append((sf, f"{prefix}/{nm}" if prefix else nm))
                stack.extend(reversed(subs))
            # orphan / recovered items
            try:
                n_orph = pf.number_of_orphan_items
            except Exception:
                n_orph = 0
            seen: dict = {}
            counts["orphans"] = n_orph
            for i in range(n_orph):
                try:
                    it = pf.get_orphan_item(i)
                except Exception:
                    counts["errors"] += 1
                    continue
                if _emit_item(it, i + 1, "[Recovered]", sink, named, store, seen, counts):
                    counts["recovered"] += 1
        except LimitReached:
            raise
        finally:
            mism = counts.pop("mismatch")
            expected, orphans = counts.pop("expected"), counts.pop("orphans")
            sink.item_meta["pst_counts"] = counts
            extracted = counts["messages"] + counts["contacts"] + counts["calendar"] + counts["other"]
            sink.item_meta["mail_reconciliation"] = reconciliation(
                "PST/OST folder item counts (libpff)", expected + orphans, extracted, counts["errors"],
                {"folders": counts["folders"], "recovered_items": counts["recovered"],
                 "orphan_items_in_store": orphans, "folders_with_differences": mism[:200]})
    finally:
        try:
            pf.close()
        except Exception:
            pass


def _emit_folder_items(folder, prefix, sink, named, store, counts):
    try:
        n = folder.number_of_sub_messages
    except Exception:
        n = 0
    counts["expected"] += n
    declared = None
    try:
        declared = Props(folder).int(P_CONTENT_COUNT)
    except Exception:
        declared = None
    seen: dict = {}
    ok = 0
    for mi in range(n):
        try:
            msg = folder.get_sub_message(mi)
        except Exception as e:
            counts["errors"] += 1
            sink.add_placeholder(f"{prefix}/{mi + 1:04d} (unreadable item).eml" if prefix
                                 else f"{mi + 1:04d} (unreadable item).eml", "corrupt",
                                 f"cannot read item: {type(e).__name__}: {e}")
            continue
        if _emit_item(msg, mi + 1, prefix, sink, named, store, seen, counts):
            ok += 1
    if ok != n or (declared is not None and declared != n):
        d = {"folder": prefix or "(root)", "content_count": declared, "items_listed": n, "extracted": ok}
        if ok == n:
            d["note"] = "all listed items extracted; PR_CONTENT_COUNT differs (search folder or stale count)"
        counts["mismatch"].append(d)


def _emit_item(msg, idx, prefix, sink, named, store, seen, counts) -> bool:
    from .containers import LimitReached
    try:
        p = Props(msg, named)
        item = PffItem(msg, p)
        msg_class = p.str(P_MESSAGE_CLASS) or ("IPM.Note" if hasattr(msg, "subject") else "")
        kind = _kind_of(msg_class)
        subject = _strip_subject(p.str(P_SUBJECT))
        if kind == "vcf":
            subject = p.str(P_DISPLAY_NAME) or subject
        label = safe_name(subject, 80) if subject else ("(no subject)" if kind == "eml" else "(untitled)")
        if label == "unnamed":
            label = "(no subject)"
        base = f"{idx:04d} {label}"
        mtime = p.time(P_CLIENT_SUBMIT) or p.time(P_DELIVERY) or p.time(P_LAST_MOD) or p.time(P_CREATION)
        mt = mtime.timestamp() if mtime else None
        notes: list[str] = []
        atts: list = []
        big: list = []
        if hasattr(msg, "number_of_attachments"):
            atts, big = _collect_attachments(msg, sink, notes, named)
        if kind == "eml":
            data = build_eml(p, item, atts, notes, (store + ":" + prefix) if prefix else store, msg_class)
            counts["messages"] += 1
        elif kind == "vcf":
            data = build_vcf(p, item, msg_class)
            counts["contacts"] += 1
        elif kind == "ics":
            data = build_ics(p, item, msg_class, notes)
            counts["calendar"] += 1
        else:
            data = build_txt(p, item, msg_class)
            counts["other"] += 1
        name = _uniq(seen, f"{base}.{kind}")
        member = f"{prefix}/{name}" if prefix else name
        sink.add_bytes(member, data, mt, name=name)
        # attachments of non-mail items and attachments too large to embed: next to the item
        extra = ([] if kind == "eml" else atts) + big
        if extra:
            adir = f"{prefix}/{base} (attachments)" if prefix else f"{base} (attachments)"
            aseen: dict = {}
            for a in extra:
                an = _uniq(aseen, a[0])
                if a[1] is None:  # too big: stream
                    att = a[4]
                    pos = [0]

                    def rd(n, att=att, pos=pos, size=a[5]):
                        if pos[0] >= size:
                            return b""
                        if pos[0] == 0:
                            att.seek_offset(0)
                        b = att.read_buffer(min(n, size - pos[0]))
                        pos[0] += len(b or b"")
                        return b or b""
                    sink.add_stream(f"{adir}/{an}", rd, mt, declared=a[5], name=an)
                else:
                    sink.add_bytes(f"{adir}/{an}", a[1], mt, name=an)
        return True
    except LimitReached:
        raise
    except Exception as e:
        counts["errors"] += 1
        nm = f"{idx:04d} (damaged item).eml"
        sink.add_placeholder(f"{prefix}/{nm}" if prefix else nm, "corrupt", f"{type(e).__name__}: {str(e)[:300]}")
        return False


def _collect_attachments(msg, sink, notes, named=None, depth: int = 0) -> tuple[list, list]:
    out, big = [], []
    try:
        n = msg.number_of_attachments
    except Exception:
        return out, big
    for k in range(n):
        try:
            att = msg.get_attachment(k)
            ap = Props(att)
            method = ap.int(P_ATTACH_METHOD)
            name = ap.str(P_ATTACH_LONG_FILENAME) or ap.str(P_ATTACH_FILENAME) or ap.str(P_DISPLAY_NAME)
            name = (name or "").strip() or f"attachment-{k + 1}"
            mime = ap.str(P_ATTACH_MIME) or "application/octet-stream"
            cid = ap.str(P_ATTACH_CONTENT_ID) or None
            try:
                size = int(att.size or 0)
            except Exception:
                size = 0
            if method == 5:
                emb = _embedded_item(att, size, named, notes, k + 1, name, depth)
                if emb is not None:
                    out.append(emb)
                continue
            if method == 6:
                data = _attachment_bytes(att, size) if 0 < size <= EMBED_MAX else b""
                if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
                    nm = name if "." in name else name + ".ole"
                    out.append((safe_name(nm), data, "application/x-ole-storage", cid))
                    notes.append(f"attachment {k + 1} '{name}' (OLE object) extracted as compound file")
                    continue
                notes.append(f"attachment {k + 1} '{name}' (OLE object) not extracted: storage not exposed by libpff")
                continue
            if size == 0 and method not in (1, None, 0):
                what = {2: "by-reference link", 3: "by-reference link", 4: "by-reference link",
                        7: "web reference"}.get(method, f"method {method}")
                path = ap.str(P_ATTACH_LONG_PATHNAME) or ap.str(P_ATTACH_PATHNAME)
                notes.append(f"attachment {k + 1} '{name}' ({what}{': ' + path if path else ''}) has no content "
                             f"in the store")
                continue
            if size > EMBED_MAX:
                big.append((safe_name(name), None, mime, cid, att, size))
                notes.append(f"attachment {k + 1} '{name}' ({size} bytes) stored next to the message")
                continue
            data = _attachment_bytes(att, size) if size else b""
            out.append((safe_name(name), data, mime, cid))
        except Exception as e:
            notes.append(f"attachment {k + 1} unreadable: {type(e).__name__}: {str(e)[:120]}")
    return out, big


def _embedded_item(att, size, named, notes, k, name, depth):
    """Embedded Outlook item (attach method 5): libpff exposes it as a sub-item on some stores; otherwise
    its raw property-context sub-node is parsed directly (pstheap)."""
    from analyser.extract.mailformats.mapi import PropBag, SimpleItem, build_item
    from analyser.extract.mailformats.pstheap import HeapError, parse_pc
    try:
        if getattr(att, "number_of_sub_items", 0):
            sub = att.get_sub_item(0)
            p = Props(sub, named)
            msg_class = p.str(P_MESSAGE_CLASS) or "IPM.Note"
            sub_atts, _big = ([], [])
            sub_notes: list[str] = []
            if hasattr(sub, "number_of_attachments") and depth < 8:
                sub_atts, _big = _collect_attachments(sub, None, sub_notes, named, depth + 1)
            kind, data = build_item(p, PffItem(sub, p), msg_class, sub_atts, sub_notes, "", "PST embedded")
            subj = _strip_subject(p.str(P_SUBJECT)) or name
            notes.append(f"attachment {k} '{name}' (embedded Outlook item) extracted as .{kind}")
            return (safe_name(subj, 80) + "." + kind, data, "application/octet-stream", None)
        if not size or size > EMBED_MAX:
            raise HeapError("no data")
        buf = _attachment_bytes(att, size)
        props, missing = parse_pc(buf)
        p = PropBag(props, named)
        msg_class = p.str(P_MESSAGE_CLASS) or "IPM.Note"
        part = "recipient table, attachments" + (" and large properties" if missing else "")
        sub_notes = [f"embedded item rebuilt from its property context; {part} not exposed by libpff"]
        kind, data = build_item(p, SimpleItem(p), msg_class, [], sub_notes, "", "PST embedded")
        subj = _strip_subject(p.str(P_SUBJECT)) or name
        notes.append(f"attachment {k} '{name}' (embedded Outlook item) rebuilt from its property context (partial)")
        return (safe_name(subj or "embedded item", 80) + "." + kind, data, "application/octet-stream", None)
    except Exception as e:
        notes.append(f"attachment {k} '{name}' (embedded Outlook item) not extracted: "
                     f"{type(e).__name__}: {str(e)[:100]}")
        return None


# ======================================================================
# readpst fallback
# ======================================================================
def expand_pst_readpst(exe: str, path: str, sink, outer_name: str):
    from .archivetools import _run
    from .containers import _subject_of
    out = tempfile.mkdtemp(prefix="readpst-", dir=sink.tmp_dir)
    try:
        rc, txt = _run([exe, "-e", "-D", "-b", "-j", "0", "-q", "-o", out, path], timeout=6 * 3600)
        if rc != 0:
            raise PstUnsupported(f"readpst failed (exit {rc}): {txt.decode('utf-8', 'replace')[:300]}")
        sink.item_meta.update({"mail_store": "OST" if outer_name.lower().endswith(".ost") else "PST",
                               "pst_engine": "readpst (libpst)"})
        tops = os.listdir(out)
        root = os.path.join(out, tops[0]) if len(tops) == 1 and os.path.isdir(os.path.join(out, tops[0])) else out
        for dpath, dnames, fnames in os.walk(root):
            dnames.sort()
            rel = os.path.relpath(dpath, root).replace(os.sep, "/")
            rel = "" if rel == "." else rel

            def key(n):
                m = re.match(r"(\d+)", n)
                return (int(m.group(1)) if m else 1 << 30, n)
            seen: dict = {}
            for i, fn in enumerate(sorted(fnames, key=key), 1):
                fp = os.path.join(dpath, fn)
                name = fn
                if fn.lower().endswith(".eml"):
                    with open(fp, "rb") as fh:
                        head = fh.read(65536)
                    subj = _subject_of(head.split(b"\n\n", 1)[0])
                    label = safe_name(subj, 80) if subj else "(no subject)"
                    name = _uniq(seen, f"{i:04d} {label}.eml")
                sink.add_file(f"{rel}/{name}" if rel else name, fp, name=name)
    finally:
        shutil.rmtree(out, ignore_errors=True)


def expand_pst(src, sink, outer_name: str):
    from . import archivetools
    try:
        import pypff  # noqa: F401
        have = True
    except ImportError:
        have = False
    rp = None if have else archivetools.find_readpst()
    if not have and not rp:
        sink.set_status("unsupported", "PST/OST support requires the 'libpff-python' package "
                                       "(pip install libpff-python) or the readpst tool (libpst)")
        return
    if src.path is None:
        fd, path = tempfile.mkstemp(prefix="pst-", suffix=".ost" if outer_name.lower().endswith(".ost") else ".pst",
                                    dir=sink.tmp_dir)
        with os.fdopen(fd, "wb") as fh:
            fh.write(src.data)
        own = True
    else:
        path, own = src.path, False
    try:
        try:
            if have:
                expand_pst_pypff(path, sink, outer_name)
            else:
                expand_pst_readpst(rp, path, sink, outer_name)
        except PstUnsupported as e:
            if have and not sink.children:
                rp = archivetools.find_readpst()
                if rp:
                    try:
                        expand_pst_readpst(rp, path, sink, outer_name)
                        return
                    except PstUnsupported:
                        pass
            sink.set_status("unsupported", str(e))
    finally:
        if own:
            try:
                os.remove(path)
            except OSError:
                pass
