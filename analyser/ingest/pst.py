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

import codecs
import datetime as _dt
import email.utils
import os
import re
import shutil
import struct
import tempfile

from .options import safe_name

# Attachments bigger than this are not embedded in the synthesised .eml (memory);
# they are emitted next to it as '<NNNN subject> (attachments)/<name>'.
EMBED_MAX = 64 * 1024 * 1024
READ_CHUNK = 4 * 1024 * 1024

# MAPI property tags (16-bit ids)
P_MESSAGE_CLASS = 0x001A
P_SUBJECT = 0x0037
P_CLIENT_SUBMIT = 0x0039
P_SENT_REPR_NAME = 0x0042
P_SENT_REPR_EMAIL = 0x0065
P_START = 0x0060
P_END = 0x0061
P_CONV_TOPIC = 0x0070
P_CONV_INDEX = 0x0071
P_TRANSPORT_HEADERS = 0x007D
P_RECIP_TYPE = 0x0C15
P_SENDER_NAME = 0x0C1A
P_SENDER_ADDRTYPE = 0x0C1E
P_SENDER_EMAIL = 0x0C1F
P_DISPLAY_BCC = 0x0E02
P_DISPLAY_CC = 0x0E03
P_DISPLAY_TO = 0x0E04
P_DELIVERY = 0x0E06
P_IMPORTANCE = 0x0017
P_BODY = 0x1000
P_HTML = 0x1013
P_MESSAGE_ID = 0x1035
P_REFERENCES = 0x1039
P_IN_REPLY_TO = 0x1042
P_DISPLAY_NAME = 0x3001
P_ADDRTYPE = 0x3002
P_EMAIL = 0x3003
P_CREATION = 0x3007
P_LAST_MOD = 0x3008
P_SMTP = 0x39FE
P_ATTACH_SIZE = 0x0E20
P_ATTACH_FILENAME = 0x3704
P_ATTACH_METHOD = 0x3705
P_ATTACH_LONG_FILENAME = 0x3707
P_ATTACH_MIME = 0x370E
P_ATTACH_CONTENT_ID = 0x3712
P_SENDER_SMTP = 0x5D01
P_SENT_REPR_SMTP = 0x5D02
P_INTERNET_CPID = 0x3FDE
P_GIVEN = 0x3A06
P_SURNAME = 0x3A11
P_COMPANY = 0x3A16
P_TITLE = 0x3A17
P_DEPARTMENT = 0x3A18
P_BUS_PHONE = 0x3A08
P_HOME_PHONE = 0x3A09
P_MOBILE = 0x3A1C
P_BUS_FAX = 0x3A24
P_STREET = 0x3A29
P_CITY = 0x3A27
P_COUNTRY = 0x3A26
P_POSTAL = 0x3A2A
P_BIRTHDAY = 0x3A42
P_NICKNAME = 0x3A4F

# named properties: (property-set GUID, LID)
PSETID_ADDRESS = "00062004-0000-0000-c000-000000000046"
PSETID_APPOINTMENT = "00062002-0000-0000-c000-000000000046"
PSETID_TASK = "00062003-0000-0000-c000-000000000046"
PSETID_COMMON = "00062008-0000-0000-c000-000000000046"
N_EMAIL1 = (PSETID_ADDRESS, 0x8083)
N_EMAIL1_NAME = (PSETID_ADDRESS, 0x8080)
N_EMAIL2 = (PSETID_ADDRESS, 0x8093)
N_EMAIL3 = (PSETID_ADDRESS, 0x80A3)
N_FILE_UNDER = (PSETID_ADDRESS, 0x8005)
N_LOCATION = (PSETID_APPOINTMENT, 0x8208)
N_APPT_START = (PSETID_APPOINTMENT, 0x820D)
N_APPT_END = (PSETID_APPOINTMENT, 0x820E)
N_TASK_START = (PSETID_TASK, 0x8104)
N_TASK_DUE = (PSETID_TASK, 0x8105)
N_TASK_STATUS = (PSETID_TASK, 0x8101)
N_TASK_PERCENT = (PSETID_TASK, 0x8102)
N_TASK_COMPLETE = (PSETID_TASK, 0x811C)
N_TASK_OWNER = (PSETID_TASK, 0x811F)

T_UNICODE, T_STRING8, T_SYSTIME, T_INT32, T_INT64, T_BOOL, T_BINARY = 0x1F, 0x1E, 0x40, 0x03, 0x14, 0x0B, 0x102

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


def _decode_text(b: bytes, cpid: int | None = None) -> str:
    if not b:
        return ""
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if cpid and cpid not in (65001, 1200):
        try:
            return b.decode(codecs.lookup(f"cp{cpid}").name, "replace")
        except LookupError:
            pass
    return b.decode("cp1252", "replace")


def _strip_subject(s: str) -> str:
    # Normalised-subject marker: '\x01' + prefix-length char + subject
    if s[:1] == "\x01" and len(s) >= 2:
        s = s[2:]
    return s.replace("\r", " ").replace("\n", " ").strip()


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
def _fmt_date(d: _dt.datetime | None) -> str | None:
    if d is None:
        return None
    try:
        return email.utils.format_datetime(d.astimezone(_UTC))
    except Exception:
        return None


def _hdr_value(v: str) -> str:
    v = re.sub(r"[\r\n]+", " ", v or "").strip()
    return v


def _addr(name: str, addr: str) -> str:
    from analyser.extract.mail import encode_header_value, format_addr
    name, addr = _hdr_value(name), _hdr_value(addr)
    if addr and "@" in addr:
        return format_addr(name, addr)
    # Exchange DN or no address: keep the display name only (searchable, no fake address)
    return encode_header_value(name or addr)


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


def _sender(p: Props) -> tuple[str, str]:
    name = p.str(P_SENDER_NAME) or p.str(P_SENT_REPR_NAME)
    addr = ""
    for tag in (P_SENDER_SMTP, P_SENDER_EMAIL, P_SENT_REPR_SMTP, P_SENT_REPR_EMAIL):
        v = p.str(tag)
        if v and "@" in v:
            addr = v
            break
    if not addr and name:
        # Exchange (EX) sender without SMTP: creator / last-modifier SMTP when it is the same person
        for n_tag, a_tag in ((0x3FF8, 0x5D0A), (0x3FFA, 0x5D0B)):
            if p.str(n_tag).strip().lower() == name.strip().lower():
                v = p.str(a_tag)
                if "@" in v:
                    addr = v
                    break
    if not addr:
        addr = p.str(P_SENDER_EMAIL)
    return name, addr


def _filter_transport_headers(h: str) -> list[str]:
    """Keep header lines (with continuations) except MIME/content ones (we generate those)."""
    out: list[str] = []
    skip = False
    h = h.replace("\r\n", "\n").replace("\r", "\n")
    for ln in h.split("\n"):
        if not ln.strip():
            if out:
                break  # end of header block
            continue
        if ln[:1] in (" ", "\t"):
            if not skip and out:
                out.append(ln)
            continue
        name = ln.split(":", 1)[0].strip().lower()
        if ":" not in ln or not re.match(r"^[!-9;-~]+$", ln.split(":", 1)[0]):
            skip = True
            continue
        skip = name.startswith("content-") or name == "mime-version"
        if not skip:
            out.append(ln)
    return out


def build_eml(p: Props, msg, attachments: list[tuple[str, bytes, str, str | None]], notes: list[str],
              folder_path: str, msg_class: str) -> bytes:
    """Synthesise an RFC 822 message from MAPI properties (+ transport headers)."""
    subject = _strip_subject(p.str(P_SUBJECT))
    th = p.str(P_TRANSPORT_HEADERS)
    hdr_lines = _filter_transport_headers(th) if th.strip() else []
    have = {ln.split(":", 1)[0].strip().lower() for ln in hdr_lines if ln[:1] not in (" ", "\t")}

    def add(name, value):
        if value and name.lower() not in have:
            hdr_lines.append(f"{name}: {_encode_hdr(value)}")
            have.add(name.lower())

    s_name, s_addr = _sender(p)
    add("From", _addr(s_name, s_addr))
    recips = _recipients(msg)
    for typ, label in ((1, "To"), (2, "Cc"), (3, "Bcc")):
        lst = [_addr(n, a) for t, n, a in recips if t == typ]
        lst = [x for x in lst if x]
        if not lst:
            disp = p.str({1: P_DISPLAY_TO, 2: P_DISPLAY_CC, 3: P_DISPLAY_BCC}[typ])
            lst = [x.strip() for x in disp.split(";") if x.strip()]
        if lst:
            add(label, ", ".join(lst))
    sent = p.time(P_CLIENT_SUBMIT) or p.time(P_DELIVERY) or p.time(P_CREATION)
    add("Date", _fmt_date(sent))
    add("Subject", subject)
    add("Message-ID", _hdr_value(p.str(P_MESSAGE_ID)))
    add("In-Reply-To", _hdr_value(p.str(P_IN_REPLY_TO)))
    add("References", _hdr_value(p.str(P_REFERENCES)))
    ci = p.bin(P_CONV_INDEX)
    if ci:
        import base64
        add("Thread-Index", base64.b64encode(ci).decode("ascii"))
    add("Thread-Topic", _hdr_value(p.str(P_CONV_TOPIC)))
    # provenance (always ours)
    hdr_lines.append(f"X-Analyser-Source: {'OST' if folder_path.startswith('OST') else 'PST'} message")
    hdr_lines.append(f"X-Outlook-Message-Class: {_hdr_value(msg_class) or 'IPM.Note'}")
    if folder_path:
        hdr_lines.append(f"X-Outlook-Folder: {_encode_hdr(folder_path)}")
    d = p.time(P_DELIVERY)
    if d:
        hdr_lines.append(f"X-Outlook-Delivery-Time: {_fmt_date(d)}")
    for n in notes:
        hdr_lines.append(f"X-Analyser-Note: {_encode_hdr(n)}")

    plain, html = _bodies(p, msg)
    from analyser.extract.mail import compose_eml
    return compose_eml(hdr_lines, plain, html, attachments)


def _encode_hdr(v: str) -> str:
    from analyser.extract.mail import encode_header_value
    return encode_header_value(v)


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
                rt = r.decode("latin-1", "replace") if isinstance(r, (bytes, bytearray)) else str(r)
                try:
                    from analyser.extract.docs import rtf_to_text
                    plain = rtf_to_text(rt)
                except Exception:
                    plain = re.sub(r"\\[a-z]+-?\d* ?|[{}]", "", rt)
                plain = plain if plain and plain.strip() else None
        except Exception:
            pass
    return (plain.replace("\x00", "") if plain else plain), (html.replace("\x00", "") if html else html)


def _ics_dt(d: _dt.datetime | None) -> str | None:
    return d.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ") if d else None


def _ics_text(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n") \
        .replace("\n", "\\n")


def _fold(line: str) -> str:
    out = []
    b = line
    while len(b) > 74:
        out.append(b[:74])
        b = " " + b[74:]
    out.append(b)
    return "\r\n".join(out)


def build_ics(p: Props, msg, msg_class: str, notes: list[str] | None = None) -> bytes:
    start = p.time(N_APPT_START) or p.time(P_START)
    end = p.time(N_APPT_END) or p.time(P_END)
    subject = _strip_subject(p.str(P_SUBJECT))
    plain, html = _bodies(p, msg)
    desc = plain
    if desc is None and html:
        try:
            from analyser.extract.mail import html_to_text
            desc = html_to_text(html)[0]
        except Exception:
            desc = re.sub(r"<[^>]+>", " ", html)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Case Analyser//PST export//EN", "BEGIN:VEVENT"]
    uid = p.str(P_MESSAGE_ID) or f"pst-{getattr(msg, 'identifier', 0)}"
    lines.append(f"UID:{_ics_text(uid)}")
    for k, v in (("DTSTART", _ics_dt(start)), ("DTEND", _ics_dt(end)),
                 ("DTSTAMP", _ics_dt(p.time(P_CREATION) or p.time(P_CLIENT_SUBMIT)))):
        if v:
            lines.append(f"{k}:{v}")
    lines.append(f"SUMMARY:{_ics_text(subject)}")
    loc = p.str(N_LOCATION)
    if loc:
        lines.append(f"LOCATION:{_ics_text(loc)}")
    s_name, s_addr = _sender(p)
    if s_addr or s_name:
        cn = f";CN={_ics_text(s_name)}" if s_name else ""
        lines.append(f"ORGANIZER{cn}:mailto:{s_addr}" if "@" in s_addr else f"ORGANIZER{cn}:{_ics_text(s_addr or s_name)}")
    for typ, n, a in _recipients(msg):
        cn = f";CN={_ics_text(n)}" if n else ""
        role = ";ROLE=OPT-PARTICIPANT" if typ == 2 else ""
        lines.append(f"ATTENDEE{cn}{role}:mailto:{a}" if "@" in a else f"ATTENDEE{cn}{role}:{_ics_text(a or n)}")
    if desc:
        lines.append(f"DESCRIPTION:{_ics_text(desc.strip()[:200000])}")
    lines.append(f"X-OUTLOOK-MESSAGE-CLASS:{_ics_text(msg_class)}")
    for n in notes or ():
        lines.append(f"X-ANALYSER-NOTE:{_ics_text(n)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(_fold(x) for x in lines) + "\r\n").encode("utf-8")


def _vc(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n") \
        .replace("\n", "\\n")


def build_vcf(p: Props, msg, msg_class: str) -> bytes:
    fn = p.str(P_DISPLAY_NAME) or _strip_subject(p.str(P_SUBJECT)) or p.str(N_FILE_UNDER) or "(no name)"
    lines = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_vc(fn)}",
             f"N:{_vc(p.str(P_SURNAME))};{_vc(p.str(P_GIVEN))};;;"]
    if msg_class.lower().startswith("ipm.distlist"):
        lines.append("X-ADDRESSBOOKSERVER-KIND:group")
    nick = p.str(P_NICKNAME)
    if nick:
        lines.append(f"NICKNAME:{_vc(nick)}")
    org = p.str(P_COMPANY)
    if org or p.str(P_DEPARTMENT):
        lines.append(f"ORG:{_vc(org)};{_vc(p.str(P_DEPARTMENT))}")
    if p.str(P_TITLE):
        lines.append(f"TITLE:{_vc(p.str(P_TITLE))}")
    seen = set()
    for tag in (N_EMAIL1, N_EMAIL2, N_EMAIL3, P_EMAIL):
        e = p.str(tag).strip()
        if e and "@" in e and e.lower() not in seen:
            seen.add(e.lower())
            lines.append(f"EMAIL;TYPE=INTERNET:{e}")
    for tag, typ in ((P_MOBILE, "CELL"), (P_BUS_PHONE, "WORK"), (P_HOME_PHONE, "HOME"), (P_BUS_FAX, "FAX")):
        v = p.str(tag).strip()
        if v:
            lines.append(f"TEL;TYPE={typ}:{v}")
    adr = [p.str(P_STREET), p.str(P_CITY), p.str(P_POSTAL), p.str(P_COUNTRY)]
    if any(adr):
        lines.append(f"ADR;TYPE=WORK:;;{_vc(adr[0])};{_vc(adr[1])};;{_vc(adr[2])};{_vc(adr[3])}")
    bd = p.time(P_BIRTHDAY)
    if bd:
        lines.append(f"BDAY:{bd.strftime('%Y-%m-%d')}")
    plain, _ = _bodies(p, msg)
    if plain and plain.strip():
        lines.append(f"NOTE:{_vc(plain.strip()[:20000])}")
    lines.append("END:VCARD")
    return ("\r\n".join(_fold(x) for x in lines) + "\r\n").encode("utf-8")


def build_txt(p: Props, msg, msg_class: str) -> bytes:
    subject = _strip_subject(p.str(P_SUBJECT))
    out = [f"Item class: {msg_class or '(none)'}", f"Subject: {subject}"]
    for label, tag in (("Created", P_CREATION), ("Modified", P_LAST_MOD), ("Start", N_TASK_START),
                       ("Due", N_TASK_DUE), ("Completed", N_TASK_COMPLETE), ("Start", P_START), ("End", P_END)):
        d = p.time(tag)
        if d:
            out.append(f"{label}: {d.strftime('%Y-%m-%d %H:%M:%S UTC')}")
    st = p.int(N_TASK_STATUS)
    if st is not None and msg_class.lower().startswith("ipm.task"):
        out.append("Status: " + {0: "Not started", 1: "In progress", 2: "Completed", 3: "Waiting",
                                 4: "Deferred"}.get(st, str(st)))
    owner = p.str(N_TASK_OWNER)
    if owner:
        out.append(f"Owner: {owner}")
    s_name, s_addr = _sender(p)
    if s_name or s_addr:
        out.append(f"From: {_addr(s_name, s_addr)}")
    plain, html = (None, None)
    try:
        plain, html = _bodies(p, msg)
    except Exception:
        pass
    if plain is None and html:
        try:
            from analyser.extract.mail import html_to_text
            plain = html_to_text(html)[0]
        except Exception:
            plain = re.sub(r"<[^>]+>", " ", html)
    out.append("")
    out.append(plain or "")
    return "\r\n".join(out).encode("utf-8")


# ======================================================================
# walking
# ======================================================================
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


def _kind_of(msg_class: str) -> str:
    c = (msg_class or "").lower()
    if c.startswith("ipm.contact") or c.startswith("ipm.distlist"):
        return "vcf"
    if c.startswith("ipm.appointment"):
        return "ics"
    if c.startswith(("ipm.task", "ipm.stickynote", "ipm.activity")):
        return "txt"
    if c.startswith(("ipm", "report.", "ipm.schedule")) or not c:
        return "eml"
    return "txt"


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
                  "recovered": 0}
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
            sink.item_meta["pst_counts"] = counts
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
    seen: dict = {}
    for mi in range(n):
        try:
            msg = folder.get_sub_message(mi)
        except Exception as e:
            counts["errors"] += 1
            sink.add_placeholder(f"{prefix}/{mi + 1:04d} (unreadable item).eml" if prefix
                                 else f"{mi + 1:04d} (unreadable item).eml", "corrupt",
                                 f"cannot read item: {type(e).__name__}: {e}")
            continue
        _emit_item(msg, mi + 1, prefix, sink, named, store, seen, counts)


def _emit_item(msg, idx, prefix, sink, named, store, seen, counts) -> bool:
    from .containers import LimitReached
    try:
        p = Props(msg, named)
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
            atts, big = _collect_attachments(msg, sink, notes)
        if kind == "eml":
            data = build_eml(p, msg, atts, notes, (store + ":" + prefix) if prefix else store, msg_class)
            counts["messages"] += 1
        elif kind == "vcf":
            data = build_vcf(p, msg, msg_class)
            counts["contacts"] += 1
        elif kind == "ics":
            data = build_ics(p, msg, msg_class, notes)
            counts["calendar"] += 1
        else:
            data = build_txt(p, msg, msg_class)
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


def _collect_attachments(msg, sink, notes) -> tuple[list, list]:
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
            if method == 5 or method == 6 or (size == 0 and method not in (1, None, 0)):
                what = {5: "embedded Outlook item", 6: "OLE object", 2: "by-reference link", 3: "by-reference link",
                        4: "by-reference link"}.get(method, f"method {method}")
                notes.append(f"attachment {k + 1} '{name}' ({what}) not extracted: not exposed by libpff")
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
