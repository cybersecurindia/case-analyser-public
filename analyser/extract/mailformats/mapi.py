"""MAPI items (Outlook .msg, PST/OST via libpff, TNEF) -> RFC 822 / iCalendar / vCard / text.

A *property bag* exposes ``str(tag) / int(tag) / time(tag) / bin(tag) / has(tag)`` where ``tag`` is a
16-bit property id or a named property ``(property-set GUID, LID)``. An *item* wraps a bag ``p`` and
provides ``recipients() -> [(type 1/2/3, name, address)]``, ``bodies() -> (plain, html)`` and an
``identifier``. Both the PST/OST walker (analyser/ingest/pst.py) and the MSG/TNEF parsers use the
builders here so every Outlook item becomes the same kind of child item.

Header provenance: synthesised messages carry ``X-Analyser-Header-Source`` (``transport`` = the
original Internet headers stored with the item, ``properties`` = rebuilt from MAPI properties,
``transport+properties``) and ``X-Analyser-Derived-Headers`` (names of headers rebuilt from properties).
"""
from __future__ import annotations

import codecs
import datetime as _dt
import email.utils
import re

# MAPI property tags (16-bit ids)
P_IMPORTANCE = 0x0017
P_MESSAGE_CLASS = 0x001A
P_ORIG_DELIVERY_REPORT = 0x0023
P_PRIORITY = 0x0026
P_READ_RECEIPT_REQUESTED = 0x0029
P_REPORT_TIME = 0x0032
P_SENSITIVITY = 0x0036
P_SUBJECT = 0x0037
P_CLIENT_SUBMIT = 0x0039
P_RECEIVED_BY_NAME = 0x0040
P_SENT_REPR_NAME = 0x0042
P_ORIGINAL_SUBJECT = 0x0049
P_ORIGINAL_SUBMIT = 0x004E
P_START = 0x0060
P_END = 0x0061
P_SENT_REPR_EMAIL = 0x0065
P_CONV_TOPIC = 0x0070
P_CONV_INDEX = 0x0071
P_RECEIVED_BY_EMAIL = 0x0076
P_TRANSPORT_HEADERS = 0x007D
P_RECIP_TYPE = 0x0C15
P_SENDER_NAME = 0x0C1A
P_SENDER_ADDRTYPE = 0x0C1E
P_SENDER_EMAIL = 0x0C1F
P_DISPLAY_BCC = 0x0E02
P_DISPLAY_CC = 0x0E03
P_DISPLAY_TO = 0x0E04
P_DELIVERY = 0x0E06
P_MESSAGE_FLAGS = 0x0E07
P_MESSAGE_SIZE = 0x0E08
P_HASATTACH = 0x0E1B
P_RTF_IN_SYNC = 0x0E1F
P_BODY = 0x1000
P_REPORT_TEXT = 0x1001
P_RTF_COMPRESSED = 0x1009
P_NATIVE_BODY = 0x1016
P_HTML = 0x1013
P_MESSAGE_ID = 0x1035
P_REFERENCES = 0x1039
P_IN_REPLY_TO = 0x1042
P_DISPLAY_NAME = 0x3001
P_ADDRTYPE = 0x3002
P_EMAIL = 0x3003
P_COMMENT = 0x3004
P_CREATION = 0x3007
P_LAST_MOD = 0x3008
P_SMTP = 0x39FE
P_RECIP_DISPLAY_NAME = 0x5FF6
P_ATTACH_SIZE = 0x0E20
P_ATTACH_DATA = 0x3701
P_ATTACH_ENCODING = 0x3702
P_ATTACH_EXTENSION = 0x3703
P_ATTACH_FILENAME = 0x3704
P_ATTACH_METHOD = 0x3705
P_ATTACH_LONG_FILENAME = 0x3707
P_ATTACH_PATHNAME = 0x3708
P_ATTACH_RENDERING = 0x3709
P_RENDERING_POSITION = 0x370B
P_ATTACH_LONG_PATHNAME = 0x370D
P_ATTACH_MIME = 0x370E
P_ATTACH_CONTENT_ID = 0x3712
P_ATTACH_CONTENT_LOCATION = 0x3713
P_ATTACH_FLAGS = 0x3714
P_ATTACH_HIDDEN = 0x7FFE
P_INTERNET_CPID = 0x3FDE
P_MESSAGE_CPID = 0x3FFD
P_CREATOR_NAME = 0x3FF8
P_LAST_MOD_NAME = 0x3FFA
P_SENDER_SMTP = 0x5D01
P_SENT_REPR_SMTP = 0x5D02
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
P_CONTENT_COUNT = 0x3602
P_CONTENT_UNREAD = 0x3603

# named properties: (property-set GUID, LID)
PSETID_ADDRESS = "00062004-0000-0000-c000-000000000046"
PSETID_APPOINTMENT = "00062002-0000-0000-c000-000000000046"
PSETID_TASK = "00062003-0000-0000-c000-000000000046"
PSETID_COMMON = "00062008-0000-0000-c000-000000000046"
PSETID_NOTE = "0006200e-0000-0000-c000-000000000046"
PSETID_MEETING = "6ed8da90-450b-101b-98da-00aa003f1305"
PS_MAPI = "00020328-0000-0000-c000-000000000046"
PS_PUBLIC_STRINGS = "00020329-0000-0000-c000-000000000046"
PS_INTERNET_HEADERS = "00020386-0000-0000-c000-000000000046"
N_EMAIL1 = (PSETID_ADDRESS, 0x8083)
N_EMAIL1_NAME = (PSETID_ADDRESS, 0x8080)
N_EMAIL2 = (PSETID_ADDRESS, 0x8093)
N_EMAIL3 = (PSETID_ADDRESS, 0x80A3)
N_FILE_UNDER = (PSETID_ADDRESS, 0x8005)
N_BUSY_STATUS = (PSETID_APPOINTMENT, 0x8205)
N_LOCATION = (PSETID_APPOINTMENT, 0x8208)
N_APPT_START = (PSETID_APPOINTMENT, 0x820D)
N_APPT_END = (PSETID_APPOINTMENT, 0x820E)
N_RECURRING = (PSETID_APPOINTMENT, 0x8223)
N_ALL_ATTENDEES = (PSETID_APPOINTMENT, 0x8238)
N_TO_ATTENDEES = (PSETID_APPOINTMENT, 0x823B)
N_CC_ATTENDEES = (PSETID_APPOINTMENT, 0x823C)
N_RECUR_PATTERN = (PSETID_APPOINTMENT, 0x8232)
N_TASK_START = (PSETID_TASK, 0x8104)
N_TASK_DUE = (PSETID_TASK, 0x8105)
N_TASK_STATUS = (PSETID_TASK, 0x8101)
N_TASK_PERCENT = (PSETID_TASK, 0x8102)
N_TASK_COMPLETE = (PSETID_TASK, 0x811C)
N_TASK_OWNER = (PSETID_TASK, 0x811F)
N_NOTE_COLOR = (PSETID_NOTE, 0x8B00)
N_COMMON_START = (PSETID_COMMON, 0x8516)
N_COMMON_END = (PSETID_COMMON, 0x8517)
N_GLOBAL_OBJID = (PSETID_MEETING, 0x0003)

T_INT16, T_INT32, T_FLOAT, T_DOUBLE, T_CURRENCY, T_APPTIME, T_ERROR, T_BOOL, T_OBJECT, T_INT64 = \
    0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x0A, 0x0B, 0x0D, 0x14
T_STRING8, T_UNICODE, T_SYSTIME, T_CLSID, T_BINARY = 0x1E, 0x1F, 0x40, 0x48, 0x102

_UTC = _dt.timezone.utc

RECIP_TYPES = {1: "To", 2: "Cc", 3: "Bcc"}
ATTACH_METHODS = {0: "none", 1: "by value", 2: "by reference", 3: "by reference (resolve)",
                  4: "by reference only", 5: "embedded message", 6: "OLE object", 7: "by web reference"}


def decode_text(b: bytes, cpid: int | None = None) -> str:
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


def strip_subject(s: str) -> str:
    # Normalised-subject marker: '\x01' + prefix-length char + subject
    if s[:1] == "\x01" and len(s) >= 2:
        s = s[2:]
    return s.replace("\r", " ").replace("\n", " ").strip()


def fmt_date(d: _dt.datetime | None) -> str | None:
    if d is None:
        return None
    try:
        return email.utils.format_datetime(d.astimezone(_UTC))
    except Exception:
        return None


def hdr_value(v: str) -> str:
    return re.sub(r"[\r\n]+", " ", v or "").strip()


def encode_hdr(v: str) -> str:
    from analyser.extract.mail import encode_header_value
    return encode_header_value(v)


def fmt_addr(name: str, addr: str) -> str:
    from analyser.extract.mail import encode_header_value, format_addr
    name, addr = hdr_value(name), hdr_value(addr)
    if addr and "@" in addr:
        return format_addr(name, addr)
    # Exchange DN or no address: keep the display name only (searchable, no fake address)
    return encode_header_value(name or addr)


def sender_of(p) -> tuple[str, str]:
    name = p.str(P_SENDER_NAME) or p.str(P_SENT_REPR_NAME)
    addr = ""
    for tag in (P_SENDER_SMTP, P_SENDER_EMAIL, P_SENT_REPR_SMTP, P_SENT_REPR_EMAIL):
        v = p.str(tag)
        if v and "@" in v:
            addr = v
            break
    if not addr and name:
        # Exchange (EX) sender without SMTP: creator / last-modifier SMTP when it is the same person
        for n_tag, a_tag in ((P_CREATOR_NAME, 0x5D0A), (P_LAST_MOD_NAME, 0x5D0B)):
            if p.str(n_tag).strip().lower() == name.strip().lower():
                v = p.str(a_tag)
                if "@" in v:
                    addr = v
                    break
    if not addr:
        addr = p.str(P_SENDER_EMAIL)
    return name, addr


def filter_transport_headers(h: str) -> list[str]:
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


def item_kind(msg_class: str) -> str:
    """Output kind of a MAPI item: eml | vcf | ics | txt."""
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


def item_type_label(msg_class: str) -> str:
    c = (msg_class or "").lower()
    for pre, lab in (("ipm.schedule.meeting.request", "meeting request"),
                     ("ipm.schedule.meeting.canceled", "meeting cancellation"),
                     ("ipm.schedule.meeting.resp", "meeting response"),
                     ("ipm.appointment", "appointment"), ("ipm.contact", "contact"),
                     ("ipm.distlist", "distribution list"), ("ipm.task", "task"),
                     ("ipm.stickynote", "sticky note"), ("ipm.activity", "journal entry"),
                     ("report.ipm.note.ipnrn", "read receipt"), ("report.ipm.note.ipnnrn", "not-read notification"),
                     ("report.ipm.note.dr", "delivery receipt"), ("report.ipm.note.ndr", "non-delivery report"),
                     ("report.", "report"), ("ipm.post", "post"), ("ipm.note.smime.multipartsigned", "signed message"),
                     ("ipm.note.smime", "S/MIME message"), ("ipm.note.secure", "encrypted message"),
                     ("ipm.note", "message"), ("ipm", "item")):
        if c.startswith(pre):
            return lab
    return "item"


def build_eml(p, item, attachments: list, notes: list[str], folder_path: str, msg_class: str,
              source_label: str | None = None, extra_headers: list | None = None) -> bytes:
    """Synthesise an RFC 822 message from MAPI properties (+ transport headers when stored)."""
    subject = strip_subject(p.str(P_SUBJECT))
    th = p.str(P_TRANSPORT_HEADERS)
    hdr_lines = filter_transport_headers(th) if th.strip() else []
    have = {ln.split(":", 1)[0].strip().lower() for ln in hdr_lines if ln[:1] not in (" ", "\t")}
    derived: list[str] = []

    def add(name, value):
        if value and name.lower() not in have:
            hdr_lines.append(f"{name}: {encode_hdr(value)}")
            have.add(name.lower())
            derived.append(name)

    s_name, s_addr = sender_of(p)
    add("From", fmt_addr(s_name, s_addr))
    recips = item.recipients()
    for typ, label in ((1, "To"), (2, "Cc"), (3, "Bcc")):
        lst = [fmt_addr(n, a) for t, n, a in recips if t == typ]
        lst = [x for x in lst if x]
        if not lst:
            disp = p.str({1: P_DISPLAY_TO, 2: P_DISPLAY_CC, 3: P_DISPLAY_BCC}[typ])
            lst = [x.strip() for x in disp.split(";") if x.strip()]
        if lst:
            add(label, ", ".join(lst))
    sent = p.time(P_CLIENT_SUBMIT) or p.time(P_DELIVERY) or p.time(P_CREATION)
    add("Date", fmt_date(sent))
    add("Subject", subject)
    add("Message-ID", hdr_value(p.str(P_MESSAGE_ID)))
    add("In-Reply-To", hdr_value(p.str(P_IN_REPLY_TO)))
    add("References", hdr_value(p.str(P_REFERENCES)))
    ci = p.bin(P_CONV_INDEX)
    if ci:
        import base64
        add("Thread-Index", base64.b64encode(ci).decode("ascii"))
    add("Thread-Topic", hdr_value(p.str(P_CONV_TOPIC)))
    imp = p.int(P_IMPORTANCE)
    if imp in (0, 2):
        add("Importance", {0: "low", 2: "high"}[imp])
    sens = p.int(P_SENSITIVITY)
    if sens in (1, 2, 3):
        add("Sensitivity", {1: "Personal", 2: "Private", 3: "Company-Confidential"}[sens])
    if p.int(P_READ_RECEIPT_REQUESTED) and s_addr and "@" in s_addr:
        add("Disposition-Notification-To", fmt_addr(s_name, s_addr))
    for h in extra_headers or ():
        add(h[0], h[1])
    # provenance (always ours)
    src = "transport" if th.strip() and not derived else ("transport+properties" if th.strip() else "properties")
    hdr_lines.append(f"X-Analyser-Source: {source_label or ('OST' if folder_path.startswith('OST') else 'PST')} "
                     f"message")
    hdr_lines.append(f"X-Analyser-Header-Source: {src}")
    if derived:
        hdr_lines.append(f"X-Analyser-Derived-Headers: {', '.join(derived)}")
    hdr_lines.append(f"X-Outlook-Message-Class: {hdr_value(msg_class) or 'IPM.Note'}")
    if folder_path:
        hdr_lines.append(f"X-Outlook-Folder: {encode_hdr(folder_path)}")
    d = p.time(P_DELIVERY)
    if d:
        hdr_lines.append(f"X-Outlook-Delivery-Time: {fmt_date(d)}")
    for n in notes:
        hdr_lines.append(f"X-Analyser-Note: {encode_hdr(n)}")

    plain, html = item.bodies()
    from analyser.extract.mail import compose_eml
    return compose_eml(hdr_lines, plain, html, attachments)


def _ics_dt(d: _dt.datetime | None) -> str | None:
    return d.astimezone(_UTC).strftime("%Y%m%dT%H%M%SZ") if d else None


def _ics_text(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n") \
        .replace("\n", "\\n")


def fold(line: str) -> str:
    out = []
    b = line
    while len(b) > 74:
        out.append(b[:74])
        b = " " + b[74:]
    out.append(b)
    return "\r\n".join(out)


def _desc(item) -> str | None:
    plain, html = item.bodies()
    desc = plain
    if desc is None and html:
        try:
            from analyser.extract.mail import html_to_text
            desc = html_to_text(html)[0]
        except Exception:
            desc = re.sub(r"<[^>]+>", " ", html)
    return desc


def event_info(p, item, msg_class: str) -> dict:
    """Calendar metadata of an appointment / meeting item (JSON-able)."""
    start = p.time(N_APPT_START) or p.time(N_COMMON_START) or p.time(P_START)
    end = p.time(N_APPT_END) or p.time(N_COMMON_END) or p.time(P_END)
    s_name, s_addr = sender_of(p)
    att = []
    for typ, n, a in item.recipients():
        att.append({"name": n, "address": a, "role": "optional" if typ == 2 else
                    ("resource" if typ == 3 else "required")})
    ev = {"summary": strip_subject(p.str(P_SUBJECT)), "start": start.isoformat() if start else None,
          "end": end.isoformat() if end else None, "location": p.str(N_LOCATION) or None,
          "organizer": {"name": s_name, "address": s_addr} if (s_name or s_addr) else None,
          "attendees": att, "recurring": bool(p.int(N_RECURRING)), "item_class": msg_class}
    for k, tag in (("all_attendees", N_ALL_ATTENDEES), ("recurrence", N_RECUR_PATTERN)):
        v = p.str(tag)
        if v:
            ev[k] = v
    bs = p.int(N_BUSY_STATUS)
    if bs is not None:
        ev["busy_status"] = {0: "free", 1: "tentative", 2: "busy", 3: "out of office", 4: "working elsewhere"}.get(
            bs, str(bs))
    return {k: v for k, v in ev.items() if v not in (None, "", [])}


def build_ics(p, item, msg_class: str, notes: list[str] | None = None) -> bytes:
    start = p.time(N_APPT_START) or p.time(P_START)
    end = p.time(N_APPT_END) or p.time(P_END)
    subject = strip_subject(p.str(P_SUBJECT))
    desc = _desc(item)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Case Analyser//Outlook item export//EN", "BEGIN:VEVENT"]
    uid = p.str(P_MESSAGE_ID) or f"pst-{getattr(item, 'identifier', 0)}"
    lines.append(f"UID:{_ics_text(uid)}")
    for k, v in (("DTSTART", _ics_dt(start)), ("DTEND", _ics_dt(end)),
                 ("DTSTAMP", _ics_dt(p.time(P_CREATION) or p.time(P_CLIENT_SUBMIT)))):
        if v:
            lines.append(f"{k}:{v}")
    lines.append(f"SUMMARY:{_ics_text(subject)}")
    loc = p.str(N_LOCATION)
    if loc:
        lines.append(f"LOCATION:{_ics_text(loc)}")
    s_name, s_addr = sender_of(p)
    if s_addr or s_name:
        cn = f";CN={_ics_text(s_name)}" if s_name else ""
        lines.append(f"ORGANIZER{cn}:mailto:{s_addr}" if "@" in s_addr else
                     f"ORGANIZER{cn}:{_ics_text(s_addr or s_name)}")
    for typ, n, a in item.recipients():
        cn = f";CN={_ics_text(n)}" if n else ""
        role = ";ROLE=OPT-PARTICIPANT" if typ == 2 else ""
        lines.append(f"ATTENDEE{cn}{role}:mailto:{a}" if "@" in a else f"ATTENDEE{cn}{role}:{_ics_text(a or n)}")
    if p.int(N_RECURRING):
        lines.append("X-ANALYSER-RECURRING:TRUE")
    if desc:
        lines.append(f"DESCRIPTION:{_ics_text(desc.strip()[:200000])}")
    lines.append(f"X-OUTLOOK-MESSAGE-CLASS:{_ics_text(msg_class)}")
    for n in notes or ():
        lines.append(f"X-ANALYSER-NOTE:{_ics_text(n)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(fold(x) for x in lines) + "\r\n").encode("utf-8")


def _vc(s: str) -> str:
    return (s or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n") \
        .replace("\n", "\\n")


def build_vcf(p, item, msg_class: str) -> bytes:
    fn = p.str(P_DISPLAY_NAME) or strip_subject(p.str(P_SUBJECT)) or p.str(N_FILE_UNDER) or "(no name)"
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
    plain, _ = item.bodies()
    if plain and plain.strip():
        lines.append(f"NOTE:{_vc(plain.strip()[:20000])}")
    lines.append("END:VCARD")
    return ("\r\n".join(fold(x) for x in lines) + "\r\n").encode("utf-8")


def build_txt(p, item, msg_class: str) -> bytes:
    subject = strip_subject(p.str(P_SUBJECT))
    out = [f"Item class: {msg_class or '(none)'}", f"Item type: {item_type_label(msg_class)}", f"Subject: {subject}"]
    for label, tag in (("Created", P_CREATION), ("Modified", P_LAST_MOD), ("Start", N_TASK_START),
                       ("Due", N_TASK_DUE), ("Completed", N_TASK_COMPLETE), ("Start", P_START), ("End", P_END)):
        d = p.time(tag)
        if d:
            out.append(f"{label}: {d.strftime('%Y-%m-%d %H:%M:%S UTC')}")
    st = p.int(N_TASK_STATUS)
    if st is not None and msg_class.lower().startswith("ipm.task"):
        out.append("Status: " + {0: "Not started", 1: "In progress", 2: "Completed", 3: "Waiting",
                                 4: "Deferred"}.get(st, str(st)))
    pc = p.str(N_TASK_PERCENT)
    if pc and msg_class.lower().startswith("ipm.task"):
        out.append(f"Percent complete: {pc}")
    col = p.int(N_NOTE_COLOR)
    if col is not None and msg_class.lower().startswith("ipm.stickynote"):
        out.append("Colour: " + {0: "blue", 1: "green", 2: "pink", 3: "yellow", 4: "white"}.get(col, str(col)))
    owner = p.str(N_TASK_OWNER)
    if owner:
        out.append(f"Owner: {owner}")
    s_name, s_addr = sender_of(p)
    if s_name or s_addr:
        out.append(f"From: {fmt_addr(s_name, s_addr)}")
    plain = None
    try:
        plain = _desc(item)
    except Exception:
        pass
    out.append("")
    out.append(plain or "")
    return "\r\n".join(out).encode("utf-8")


def build_item(p, item, msg_class: str, attachments: list, notes: list[str], folder_path: str,
               source_label: str | None = None) -> tuple[str, bytes]:
    """(kind, bytes) for one MAPI item. Attachments are embedded only in e-mail output."""
    kind = item_kind(msg_class)
    if kind == "eml":
        return kind, build_eml(p, item, attachments, notes, folder_path, msg_class, source_label)
    if kind == "vcf":
        return kind, build_vcf(p, item, msg_class)
    if kind == "ics":
        return kind, build_ics(p, item, msg_class, notes)
    return kind, build_txt(p, item, msg_class)


# ======================================================================
# generic property bag (MSG, TNEF, PST heap-on-node) + simple item
# ======================================================================
def filetime(v: int) -> _dt.datetime | None:
    if not v or v < 0:
        return None
    try:
        d = _dt.datetime(1601, 1, 1, tzinfo=_UTC) + _dt.timedelta(microseconds=v // 10)
    except (OverflowError, ValueError):
        return None
    if d.year < 1971 or d.year > 4000:
        return None
    return d


class PropBag:
    """Properties as {tag16: (ptype, raw bytes)}; raw = little-endian value or variable-length bytes.

    ``named`` maps (guid, lid-or-name) -> tag16 for named properties (0x8000+)."""

    def __init__(self, props: dict | None = None, named: dict | None = None, cpid: int | None = None):
        self.e: dict = props or {}
        self.named = named or {}
        self.cpid = cpid
        c = self.int(P_INTERNET_CPID) or self.int(P_MESSAGE_CPID)
        if c:
            self.cpid = c

    def _entry(self, tag):
        if isinstance(tag, tuple):
            tag = self.named.get(tag)
            if tag is None:
                return None
        return self.e.get(tag)

    def has(self, tag) -> bool:
        return self._entry(tag) is not None

    def str(self, tag) -> str:
        en = self._entry(tag)
        if en is None:
            return ""
        t, v = en
        if isinstance(v, str):
            return v.replace("\x00", "")
        try:
            if t == T_UNICODE:
                return bytes(v).decode("utf-16-le", "replace").split("\x00", 1)[0]
            if t == T_STRING8:
                return decode_text(bytes(v).split(b"\x00", 1)[0], self.cpid)
            if t == T_BINARY:
                return decode_text(bytes(v), self.cpid).replace("\x00", "")
            if t in (T_INT16, T_INT32, T_INT64, T_BOOL):
                return str(self.int(tag))
            if t == T_SYSTIME:
                d = self.time(tag)
                return d.isoformat() if d else ""
        except Exception:
            return ""
        return ""

    def int(self, tag) -> int | None:
        en = self._entry(tag)
        if en is None:
            return None
        t, v = en
        if isinstance(v, int):
            return v
        try:
            b = bytes(v)
            if t == T_INT16:
                return int.from_bytes(b[:2], "little", signed=True)
            if t in (T_INT32, T_ERROR):
                return int.from_bytes(b[:4], "little", signed=True)
            if t == T_BOOL:
                return 1 if b[:1] not in (b"\x00", b"") else 0
            if t in (T_INT64, T_CURRENCY, T_SYSTIME):
                return int.from_bytes(b[:8], "little", signed=True)
        except Exception:
            return None
        return None

    def time(self, tag) -> _dt.datetime | None:
        en = self._entry(tag)
        if en is None or en[0] != T_SYSTIME:
            return None
        v = en[1]
        if isinstance(v, _dt.datetime):
            return v
        try:
            return filetime(int.from_bytes(bytes(v)[:8], "little"))
        except Exception:
            return None

    def bin(self, tag) -> bytes:
        en = self._entry(tag)
        if en is None:
            return b""
        v = en[1]
        return bytes(v) if isinstance(v, (bytes, bytearray)) else b""

    def tags(self) -> list:
        return sorted(self.e)


class SimpleItem:
    """mapi item over a PropBag with an explicit recipient list and body resolution
    (plain / HTML / compressed RTF -> de-encapsulated HTML or text)."""

    def __init__(self, p: PropBag, recipients: list | None = None, identifier=0):
        self.p = p
        self._r = recipients or []
        self.identifier = identifier
        self._b = None
        self.body_source = None

    def recipients(self):
        return self._r

    def bodies(self):
        if self._b is None:
            self._b = resolve_bodies(self.p)
            self.body_source = self._b[2]
        return self._b[0], self._b[1]


def resolve_bodies(p) -> tuple[str | None, str | None, str | None]:
    """(plain, html, source) from PR_BODY / PR_HTML / PR_RTF_COMPRESSED."""
    plain = p.str(P_BODY) or None
    html = None
    hb = p.bin(P_HTML)
    if hb:
        m = re.search(rb'charset=["\']?([A-Za-z0-9_\-]+)', hb[:4096])
        cs = m.group(1).decode("ascii", "replace") if m else None
        if cs:
            try:
                html = hb.decode(codecs.lookup(cs).name, "replace")
            except LookupError:
                html = None
        if html is None:
            html = decode_text(hb, p.cpid)
    elif p.str(P_HTML):
        html = p.str(P_HTML)
    source = "html" if html else ("plain" if plain else None)
    native = p.int(P_NATIVE_BODY)
    rtfc = p.bin(P_RTF_COMPRESSED)
    if rtfc and (not html or not plain or native == 2):
        try:
            from .lzfu import decompress
            from .rtf import deencapsulate
            kind, val = deencapsulate(decompress(rtfc))
            if kind == "html" and val.strip() and (not html or native == 2):
                html, source = val, "rtf (encapsulated HTML)"
            elif kind != "html" and val.strip() and (native == 2 or (not plain and not html)):
                plain, source = val, ("rtf (encapsulated text)" if kind == "text" else "rtf")
                if native == 2:
                    html = None   # the RTF body is authoritative; stale alternatives are dropped
        except Exception:
            pass
    if plain:
        plain = plain.replace("\x00", "")
    if html:
        html = html.replace("\x00", "")
    return plain, html, source


def attach_name(ap, k: int) -> str:
    name = ap.str(P_ATTACH_LONG_FILENAME) or ap.str(P_ATTACH_FILENAME) or ap.str(P_DISPLAY_NAME)
    name = (name or "").strip().replace("\x00", "")
    if not name:
        ext = ap.str(P_ATTACH_EXTENSION)
        name = f"attachment-{k}{ext if ext.startswith('.') else ''}"
    return name
