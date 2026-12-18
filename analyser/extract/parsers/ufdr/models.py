"""Cellebrite decoded data models -> case artifacts / comms (see analyser/extract/parsers/ufdr/__init__.py).

Every artifact keeps the UFDR model type and id (``data.ufdr_model`` / ``data.ufdr_id`` and the locator
``ufdr:<Type>;id=<model id>``) so each record can be traced back to the exact element of report.xml. Records the
extraction tool marked deleted (``deleted_state`` Deleted/Trash) keep that state in ``data.deleted_state`` and are
labelled "recovered by the extraction tool" - the analyser did not carve them itself.
"""
from __future__ import annotations

import datetime as _dt
import re

from ....core import timezones as tzs
from ..chats import normalise_party

DEVICE_OWNER = "(device owner)"
RECOVERED_NOTE = "Deleted record recovered by the extraction tool (Cellebrite); not carved by the analyser"
DELETED_STATES = {"deleted", "trash"}

# artifact type -> category (types not in analyser/core/categories.py carry their category here)
CATEGORY = {
    "phone.device": "Data File", "phone.call": "Log", "phone.email": "Email", "phone.app": "Executable",
    "phone.wifi": "Log", "phone.account": "Contacts", "phone.cookie": "Web History", "phone.event": "Log",
    "phone.record": "Data File", "phone.chat": "Chat",
    "chat.message": "Chat", "contact": "Contacts", "calendar.event": "Calendar", "media.gps": "Data File",
    "web.visit": "Web History", "web.bookmark": "Web History", "web.search": "Web History", "note": "Text",
}


# ------------------------------------------------------------------ values
_TS_ALT = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]M)?\s*"
                     r"(?:\((?:UTC|GMT)\s*([+-]\d{1,2}(?::?\d{2})?)?\))?$", re.I)


def parse_time(v) -> tuple[float | None, dict]:
    """UFDR time values -> (epoch, time-basis keys). ISO 8601 with offset (normal), or the Reader's
    'M/D/YYYY h:mm:ss AM(UTC+5)' display form. No offset -> local clock, zone unknown."""
    if v is None:
        return None, {}
    s = str(v).strip()
    if not s:
        return None, {}
    try:
        iso_s = s.replace("Z", "+00:00") if s.endswith("Z") else s
        m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})(\.\d+)?(.*)$", iso_s)
        if m:   # Python wants at most 6 fractional digits
            iso_s = m.group(1) + ((m.group(2) or "")[:7]) + m.group(3)
        d = _dt.datetime.fromisoformat(iso_s)
        return _stamp(s, d)
    except ValueError:
        pass
    m = _TS_ALT.match(s)
    if m:
        mo, da, yr, hh, mi, ss, ampm, off = m.groups()
        hh = int(hh)
        if ampm:
            hh = hh % 12 + (12 if ampm.upper() == "PM" else 0)
        try:
            d = _dt.datetime(int(yr), int(mo), int(da), hh, int(mi), int(ss or 0))
        except ValueError:
            return None, {"ts_raw": s}
        if off is not None or "(UTC)" in s.upper() or "(GMT)" in s.upper():
            mins = tzs.parse_offset(off) if off else 0
            d = d.replace(tzinfo=_dt.timezone(_dt.timedelta(minutes=mins or 0)))
        return _stamp(s, d)
    return None, {"ts_raw": s}


def _stamp(raw: str, d: _dt.datetime) -> tuple[float, dict]:
    if d.tzinfo is None:
        epoch = d.replace(tzinfo=_dt.timezone.utc).timestamp()
        return epoch, tzs.stamp(raw, d, tzs.LOCAL_UNKNOWN)
    off = d.utcoffset()
    mins = int(off.total_seconds() // 60) if off is not None else 0
    st = tzs.stamp(raw, d.replace(tzinfo=None), tzs.UTC, tzs.fixed_offset_label(mins) if mins else None,
                   "record" if mins else None)
    return d.timestamp(), st


def parse_duration(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    m = re.match(r"^(?:(\d+)\.)?(\d{1,3}):(\d{2}):(\d{2})(?:\.(\d+))?$", s)
    if m:
        days, h, mi, se, fr = m.groups()
        return int(days or 0) * 86400 + int(h) * 3600 + int(mi) * 60 + int(se) + (float("0." + fr) if fr else 0.0)
    try:
        return float(s)
    except ValueError:
        return None


def _s(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, list):
        v = ", ".join(str(x) for x in v if x is not None)
    v = str(v).strip()
    return v or None


def _bool(v) -> bool | None:
    if v is None:
        return None
    s = str(v).strip().lower()
    if s in ("true", "yes", "1"):
        return True
    if s in ("false", "no", "0"):
        return False
    return None


def _first(fields: dict, *names):
    for n in names:
        v = fields.get(n)
        if v not in (None, "", []):
            return v
    return None


# ------------------------------------------------------------------ parties
def party(m: dict) -> dict:
    f = m.get("fields") or {}
    p = {"identifier": _s(f.get("Identifier")), "name": _s(f.get("Name")), "role": _s(f.get("Role")),
         "is_owner": _bool(f.get("IsPhoneOwner"))}
    return {k: v for k, v in p.items() if v is not None}


def party_key(p: dict) -> str:
    """Normalised identifier for comms (phone numbers E.164-ish, e-mail lowercase, else the name)."""
    ident = p.get("identifier") or ""
    if ident:
        if "@" in ident and " " not in ident and not ident.endswith("@s.whatsapp.net"):
            return ident.lower()
        if ident.endswith("@s.whatsapp.net"):
            ident = "+" + ident.split("@", 1)[0]
        return normalise_party(ident)
    return (p.get("name") or "").strip()


def party_label(p: dict) -> str:
    ident, name = p.get("identifier"), p.get("name")
    if ident and name and name != ident:
        return f"{name} ({ident})"
    return name or ident or ""


# ------------------------------------------------------------------ context
class Ctx:
    """Per-report state: device owner identifiers, chat name collisions, counts."""

    def __init__(self):
        self.owner_ids: set[str] = set()
        self.chat_names: dict[str, str] = {}   # chat key -> unique display name
        self.used_names: dict[str, str] = {}   # display name -> chat key
        self.counts: dict[str, int] = {}
        self.deleted = 0

    @property
    def owner(self) -> str:
        ids = sorted(self.owner_ids)
        return ids[0] if len(ids) == 1 else DEVICE_OWNER

    def chat_label(self, key: str, name: str) -> str:
        if key in self.chat_names:
            return self.chat_names[key]
        lab = name or "(unnamed chat)"
        if lab in self.used_names and self.used_names[lab] != key:
            lab = f"{lab} [{key[-6:]}]"
        self.used_names[lab] = key
        self.chat_names[key] = lab
        return lab


def _base(m: dict, kind: str) -> dict:
    d = {"ufdr_model": m.get("type"), "ufdr_id": m.get("id")}
    ds = m.get("deleted_state")
    if ds:
        d["deleted_state"] = ds
        if ds.lower() in DELETED_STATES:
            d["deleted"] = True
            d["recovered_by"] = "extraction tool"
            d["recovered_note"] = RECOVERED_NOTE
    if m.get("confidence"):
        d["decoding_confidence"] = m["confidence"]
    if m.get("extraction") is not None:
        d["extraction_id"] = m["extraction"]
    f = m.get("fields") or {}
    src = _s(f.get("Source"))
    if src:
        d["app"] = src
    acc = _s(f.get("Account"))
    if acc:
        d["account"] = acc
    return d


def _art(type_: str, ts, title: str, data: dict, m: dict, ctx: Ctx) -> dict:
    if data.get("deleted"):
        ctx.deleted += 1
        title = f"[Deleted] {title}"
    ctx.counts[type_] = ctx.counts.get(type_, 0) + 1
    clean = {k: v for k, v in data.items() if v not in (None, "", [], {})}
    return {"type": type_, "category": CATEGORY.get(type_, "Data File"), "ts": ts, "title": (title or "")[:300],
            "data": clean, "locator": f"ufdr:{m.get('type')};id={m.get('id')}"}


def _attachments(m: dict) -> tuple[list[str], list[dict]]:
    names, refs = [], []
    for key in ("Attachments", "Attachment"):
        for a in (m.get("models") or {}).get(key, []):
            f = a.get("fields") or {}
            fn = _s(f.get("Filename")) or _s(f.get("Title")) or _s(f.get("URL"))
            ref = {"filename": fn, "content_type": _s(f.get("ContentType")), "url": _s(f.get("URL")),
                   "local_path": (_s(f.get("attachment_extracted_path")) or "").replace("\\", "/") or None,
                   "ufdr_id": a.get("id"), "file_ids": [j["id"] for j in a.get("jump") or [] if not j["is_model"]]}
            refs.append({k: v for k, v in ref.items() if v})
            if fn:
                names.append(fn)
    jumps = [j["id"] for j in m.get("jump") or [] if not j["is_model"]] + list((m.get("multi") or {}).get("JumpTargetId") or [])
    for fid in jumps:
        if not any(fid in r.get("file_ids", []) for r in refs):
            refs.append({"file_ids": [fid]})
    return names, refs


# ------------------------------------------------------------------ converters
def convert(m: dict, ctx: Ctx, chat: dict | None = None) -> tuple[list[dict], list[dict]]:
    """One model -> (artifacts, comms); comms reference artifacts by index in the returned list."""
    t = m.get("type") or ""
    fn = _CONVERTERS.get(t)
    if fn is None:
        if t in _IGNORE:
            return [], []
        return _generic(m, ctx), []
    return fn(m, ctx, chat) if t in ("InstantMessage", "SMS", "MMS", "Email", "Call") else (fn(m, ctx), [])


def _message(m: dict, ctx: Ctx, chat: dict | None):
    t = m["type"]
    f = m.get("fields") or {}
    models = m.get("models") or {}
    d = _base(m, "chat.message")
    ts, st = parse_time(_first(f, "TimeStamp", "DateSent", "DateDelivered"))
    frm = [party(p) for p in models.get("From", [])]
    to = [party(p) for p in models.get("To", [])]
    for p in (party(p) for p in models.get("Parties", [])):
        (frm if (p.get("role") or "").lower() == "from" else to).append(p)
    folder = (_s(f.get("Folder")) or "").lower()
    typ = (_s(f.get("Type")) or "").lower()
    from_owner = _bool(f.get("FromIsOwner"))
    if from_owner is None and frm:
        from_owner = frm[0].get("is_owner")
    if from_owner is None:
        if folder in ("sent", "outbox", "sent items") or typ == "outgoing":
            from_owner = True
        elif folder in ("inbox",) or typ == "incoming":
            from_owner = False
    app = d.get("app") or ("SMS" if t == "SMS" else "MMS" if t == "MMS" else "Instant message")
    d["app"] = app
    # chat identity
    parts_chat = [party(p) for p in (chat or {}).get("participants", [])]
    if chat is not None:
        cf = chat.get("fields") or {}
        others = [p for p in parts_chat if not p.get("is_owner")]
        name = _s(cf.get("Name")) or ", ".join(party_label(p) for p in others[:4]) or _s(cf.get("Id")) or ""
        key = f"{app}|{chat.get('id') or _s(cf.get('Id')) or name}"
        ctype = _s(cf.get("ChatType")) or ""
        group = "group" in ctype.lower() or "broadcast" in ctype.lower() or len(others) > 1
        d["chat_type"] = "group" if group else "personal_chat"
        d["ufdr_chat_id"] = chat.get("id")
        if chat.get("deleted_state") and chat["deleted_state"].lower() in DELETED_STATES:
            d["chat_deleted"] = True
    else:
        counter = (to if from_owner else frm) or (frm if from_owner else to)
        cp = counter[0] if counter else {}
        name = party_label(cp) if cp.get("name") else (cp.get("identifier") or "(unknown)")
        name = normalise_party(name) if not cp.get("name") else name
        key = f"{app}|{party_key(cp)}"
        d["chat_type"] = "personal_chat"
    d["chat"] = ctx.chat_label(key, name)
    sender_p = frm[0] if frm else {}
    if from_owner:
        sender = party_label(sender_p) or ctx.owner
        d["direction"] = "out"
    else:
        sender = party_label(sender_p) or (_s(f.get("From")) or "")
        if from_owner is False:
            d["direction"] = "in"
    d["sender"] = sender or "(unknown)"
    if to:
        d["recipients"] = [party_label(p) for p in to]
    body = _s(f.get("Body")) or _s(f.get("Snippet"))
    d["text"] = body or ""
    subj = _s(f.get("Subject"))
    if subj:
        d["subject"] = subj
    for k_src, k_dst in (("Status", "status"), ("Folder", "folder"), ("Platform", "platform"),
                         ("Identifier", "message_id"), ("ChatId", "chat_id"), ("SMSC", "smsc")):
        v = _s(f.get(k_src))
        if v:
            d[k_dst] = v
    for k_src, k_dst in (("DateRead", "read"), ("DateDelivered", "delivered"), ("DateDeleted", "deleted_at")):
        tv, _ = parse_time(f.get(k_src))
        if tv:
            d[k_dst + "_ts"] = tv
    names, refs = _attachments(m)
    if names:
        d["attachment"] = names
    if refs:
        d["attachment_refs"] = refs
    if ts is not None:
        d.update(st)
    a = _art("chat.message", ts, f"{d['sender']}: {(body or ', '.join(names) or '')[:120]}", d, m, ctx)
    # comms: owner id <-> others
    owner = ctx.owner
    channel = "sms" if t in ("SMS", "MMS") or app.upper() in ("SMS", "MMS", "IMESSAGE") else "chat"
    comms = []
    s_key = owner if from_owner else (party_key(sender_p) if sender_p else "")
    if from_owner:
        rcpts = [party_key(p) for p in to if not p.get("is_owner")] or \
            [party_key(p) for p in parts_chat if not p.get("is_owner")]
    else:
        rcpts = [owner]
    rcpts = [r for r in rcpts if r and r != s_key]
    if s_key:
        if len(rcpts) > 10:
            rcpts = [f"group:{d['chat']}"]
        for r in rcpts:
            comms.append({"channel": channel, "sender": s_key, "recipient": r, "ts": ts, "artifact_index": 0})
    return [a], comms


def _call(m: dict, ctx: Ctx, chat=None):
    f = m.get("fields") or {}
    d = _base(m, "phone.call")
    ts, st = parse_time(f.get("TimeStamp"))
    parties = [party(p) for p in (m.get("models") or {}).get("Parties", [])]
    raw_dir = _s(f.get("Direction")) or _s(f.get("Type")) or ""
    status = _s(f.get("Status")) or ""
    rd, rs = raw_dir.lower(), status.lower()
    if "missed" in rd or "missed" in rs:
        direction = "missed"
    elif "outgoing" in rd or rd == "out":
        direction = "out"
    elif "incoming" in rd or rd == "in" or "reject" in rd or "reject" in rs:
        direction = "in"
    else:
        direction = None
    others = [p for p in parties if not p.get("is_owner")] or parties
    other = others[0] if others else {}
    dur = parse_duration(f.get("Duration"))
    d.update({"direction": direction, "direction_raw": raw_dir, "status": status, "duration_s": dur,
              "duration_raw": _s(f.get("Duration")), "video": _bool(f.get("VideoCall")),
              "number": (party_key(other) if other.get("identifier") else None), "number_raw": other.get("identifier"),
              "name": other.get("name"), "parties": parties,
              "network": _s(f.get("NetworkName")), "country_code": _s(f.get("CountryCode"))})
    if ts is not None:
        d.update(st)
    app = d.get("app") or "Phone"
    d["app"] = app
    label = party_label(other) or "(unknown number)"
    arrow = {"out": "Outgoing call to", "in": "Incoming call from", "missed": "Missed call from"}.get(direction or "",
                                                                                                    "Call with")
    dtxt = f" ({int(dur // 60)}:{int(dur % 60):02d})" if dur else ""
    a = _art("phone.call", ts, f"{arrow} {label}{dtxt}" + (f" · {app}" if app not in ("Phone", "Native") else ""),
             d, m, ctx)
    comms = []
    ok = party_key(other) if other else ""
    if ok:
        s, r = (ctx.owner, ok) if direction == "out" else (ok, ctx.owner)
        comms.append({"channel": "call", "sender": s, "recipient": r, "ts": ts, "artifact_index": 0})
    return [a], comms


def _email(m: dict, ctx: Ctx, chat=None):
    f = m.get("fields") or {}
    models = m.get("models") or {}
    d = _base(m, "phone.email")
    ts, st = parse_time(f.get("TimeStamp"))
    frm = [party(p) for p in models.get("From", [])]
    lists = {k: [party(p) for p in models.get(k, [])] for k in ("To", "Cc", "Bcc")}
    names, refs = _attachments(m)
    d.update({"subject": _s(f.get("Subject")), "body": _s(f.get("Body")) or _s(f.get("Snippet")),
              "from": party_label(frm[0]) if frm else None, "to": [party_label(p) for p in lists["To"]],
              "cc": [party_label(p) for p in lists["Cc"]], "bcc": [party_label(p) for p in lists["Bcc"]],
              "folder": _s(f.get("Folder")), "status": _s(f.get("Status")), "attachment": names,
              "attachment_refs": refs})
    if ts is not None:
        d.update(st)
    a = _art("phone.email", ts, f"{d.get('from') or '(unknown)'}: {d.get('subject') or '(no subject)'}", d, m, ctx)
    comms = []
    s = party_key(frm[0]) if frm else ""
    if s:
        for p in lists["To"] + lists["Cc"] + lists["Bcc"]:
            r = party_key(p)
            if r and r != s:
                comms.append({"channel": "email", "sender": s, "recipient": r, "ts": ts, "artifact_index": 0})
    return [a], comms[:20]


def _contact(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    models = m.get("models") or {}
    d = _base(m, "contact")
    phones, emails, entries = [], [], []
    for e in models.get("Entries", []):
        ef = e.get("fields") or {}
        val = _s(ef.get("Value"))
        if not val:
            continue
        et = (e.get("type") or "").lower()
        entries.append({"kind": e.get("type"), "category": _s(ef.get("Category")), "value": val})
        if "phone" in et:
            phones.append(val)
        elif "email" in et or ("@" in val and " " not in val):
            emails.append(val)
    orgs = [_s((o.get("fields") or {}).get("Name")) for o in models.get("Organizations", [])]
    tc, st = parse_time(_first(f, "TimeContacted", "TimeModified", "TimeCreated"))
    d.update({"name": _s(f.get("Name")), "phones": phones, "emails": emails, "entries": entries,
              "org": ", ".join(o for o in orgs if o) or None, "group": _s(f.get("Group")),
              "times_contacted": _s(f.get("TimesContacted")), "notes": _s(f.get("Notes"))})
    if tc is not None:
        d.update(st)
    title = d.get("name") or (phones or emails or ["(no name)"])[0]
    return [_art("contact", tc, title + (f" · {d['app']}" if d.get("app") else ""), d, m, ctx)]


def _calendar(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "calendar.event")
    ts, st = parse_time(f.get("StartDate"))
    end, _ = parse_time(f.get("EndDate"))
    d.update({"summary": _s(f.get("Subject")), "start": ts, "end": end, "location": _s(f.get("Location")),
              "description": _s(f.get("Details")), "category": _s(f.get("Category")), "status": _s(f.get("Status")),
              "attendees": [party_label(party(p)) for p in (m.get("models") or {}).get("Attendees", [])]})
    if ts is not None:
        d.update(st)
    return [_art("calendar.event", ts, d.get("summary") or "(no title)", d, m, ctx)]


def _coord(m: dict) -> tuple[float | None, float | None, float | None]:
    for key in ("Position", "Coordinate"):
        for c in (m.get("models") or {}).get(key, []):
            cf = c.get("fields") or {}
            try:
                lat, lon = float(cf.get("Latitude")), float(cf.get("Longitude"))
            except (TypeError, ValueError):
                continue
            try:
                alt = float(cf.get("Elevation")) if cf.get("Elevation") not in (None, "") else None
            except (TypeError, ValueError):
                alt = None
            return lat, lon, alt
    f = m.get("fields") or {}
    try:
        return float(f.get("Latitude")), float(f.get("Longitude")), None
    except (TypeError, ValueError):
        return None, None, None


def _location(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    lat, lon, alt = _coord(m)
    d = _base(m, "media.gps")
    ts, st = parse_time(_first(f, "TimeStamp", "StartTime"))
    if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return _generic(m, ctx)
    addr = None
    for a in (m.get("models") or {}).get("Address", []):
        af = a.get("fields") or {}
        addr = ", ".join(x for x in (_s(af.get(k)) for k in ("HouseNumber", "Street1", "Street", "City", "State",
                                                               "PostalCode", "Country")) if x) or None
    d.update({"lat": lat, "lon": lon, "alt": alt, "name": _s(f.get("Name")), "description": _s(f.get("Description")),
              "location_type": _s(f.get("Type")), "category": _s(f.get("Category")),
              "precision": _s(f.get("Precision")) or _s(f.get("GpsHorizontalAccuracy")),
              "origin": _s(f.get("Origin")) or _s(f.get("LocationOrigin")), "address": addr,
              "source_label": "Cellebrite decoded location"})
    if ts is not None:
        d.update(st)
    label = d.get("name") or d.get("description") or f"{lat:.5f}, {lon:.5f}"
    return [_art("media.gps", ts, f"Location: {label}" + (f" · {d['app']}" if d.get("app") else ""), d, m, ctx)]


def _visited(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "web.visit")
    ts, st = parse_time(f.get("LastVisited"))
    d.update({"url": _s(f.get("Url")), "title": _s(f.get("Title")), "visit_count": _s(f.get("VisitCount"))})
    if ts is not None:
        d.update(st)
    return [_art("web.visit", ts, d.get("title") or d.get("url") or "(no url)", d, m, ctx)]


def _bookmark(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "web.bookmark")
    ts, st = parse_time(_first(f, "TimeStamp", "LastVisited"))
    d.update({"url": _s(f.get("Url")), "title": _s(f.get("Title")), "folder": _s(f.get("Path"))})
    if ts is not None:
        d.update(st)
    return [_art("web.bookmark", ts, d.get("title") or d.get("url") or "(no url)", d, m, ctx)]


def _search(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "web.search")
    ts, st = parse_time(f.get("TimeStamp"))
    d.update({"query": _s(f.get("Value")), "origin": _s(f.get("Origin"))})
    if ts is not None:
        d.update(st)
    return [_art("web.search", ts, f"Search: {d.get('query') or ''}", d, m, ctx)]


def _cookie(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "phone.cookie")
    ts, st = parse_time(_first(f, "LastAccessTime", "CreationTime"))
    created, _ = parse_time(f.get("CreationTime"))
    expiry, _ = parse_time(f.get("Expiry"))
    d.update({"name": _s(f.get("Name")), "value": _s(f.get("Value")), "domain": _s(f.get("Domain")),
              "path": _s(f.get("Path")), "created": created, "expiry": expiry})
    if ts is not None:
        d.update(st)
    return [_art("phone.cookie", ts, f"Cookie {d.get('name') or ''} @ {d.get('domain') or ''}", d, m, ctx)]


def _app(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "phone.app")
    ts, st = parse_time(_first(f, "InstallDate", "PurchaseDate"))
    last, _ = parse_time(f.get("LastLaunched"))
    deleted_date, _ = parse_time(f.get("DeletedDate"))
    multi = m.get("multi") or {}
    d.update({"name": _s(f.get("Name")), "identifier": _s(f.get("Identifier")), "version": _s(f.get("Version")),
              "install_ts": ts, "last_launched": last, "deleted_date": deleted_date,
              "categories": multi.get("Categories") or None, "permissions": (multi.get("Permissions") or [])[:100]})
    if ts is not None:
        d.update(st)
    return [_art("phone.app", ts, f"{d.get('name') or d.get('identifier') or '(app)'}"
                 + (f" {d['version']}" if d.get("version") else ""), d, m, ctx)]


def _wifi(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "phone.wifi")
    ts, st = parse_time(_first(f, "LastConnection", "TimeStamp", "LastAutoConnection"))
    lat, lon, _alt = _coord(m)
    d.update({"ssid": _s(f.get("SSId")), "bssid": _s(f.get("BSSId")), "security": _s(f.get("SecurityMode")),
              "password": _s(f.get("Password")), "last_connection": ts, "lat": lat, "lon": lon})
    if ts is not None:
        d.update(st)
    return [_art("phone.wifi", ts, f"Wi-Fi {d.get('ssid') or d.get('bssid') or '(hidden)'}", d, m, ctx)]


def _account(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "phone.account")
    ts, st = parse_time(f.get("TimeCreated"))
    entries = []
    for e in (m.get("models") or {}).get("Entries", []):
        v = _s((e.get("fields") or {}).get("Value"))
        if v:
            entries.append({"kind": e.get("type"), "value": v})
    d.update({"name": _s(f.get("Name")), "username": _s(f.get("Username")), "service": _s(f.get("ServiceType")),
              "server": _s(f.get("ServerAddress")), "password": _s(f.get("Password")), "entries": entries})
    if ts is not None:
        d.update(st)
    label = d.get("username") or d.get("name") or "(account)"
    return [_art("phone.account", ts, f"{label} · {d.get('service') or d.get('app') or 'account'}", d, m, ctx)]


def _note(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "note")
    ts, st = parse_time(_first(f, "Creation", "Modification"))
    mod, _ = parse_time(f.get("Modification"))
    d.update({"title": _s(f.get("Title")), "text": _s(f.get("Body")) or _s(f.get("Summary")), "modified": mod,
              "folder": _s(f.get("Folder"))})
    if ts is not None:
        d.update(st)
    return [_art("note", ts, d.get("title") or (d.get("text") or "(note)")[:80], d, m, ctx)]


def _event(m: dict, ctx: Ctx):
    f = m.get("fields") or {}
    d = _base(m, "phone.event")
    ts, st = parse_time(_first(f, "StartTime", "TimeStamp", "Timestamp", "DateTime", "Date"))
    end, _ = parse_time(f.get("EndTime"))
    flat = {k: v for k, v in f.items() if v is not None and k not in ("UserMapping",)}
    d.update({"event": _s(f.get("EventType")) or _s(f.get("Type")) or _s(f.get("Event")) or m.get("type"),
              "value": _s(f.get("Value")) or _s(f.get("Message")) or _s(f.get("Description")), "end": end,
              "fields": flat})
    if ts is not None:
        d.update(st)
    return [_art("phone.event", ts, f"{m.get('type')}: {d.get('event') or ''} {d.get('value') or ''}".strip(),
                 d, m, ctx)]


def _generic(m: dict, ctx: Ctx) -> list[dict]:
    f = m.get("fields") or {}
    d = _base(m, "phone.record")
    ts, st = None, {}
    for k, v in f.items():
        if v and any(x in k.lower() for x in ("time", "date")):
            ts, st = parse_time(v)
            if ts is not None:
                break
    d["fields"] = {k: v for k, v in f.items() if v is not None and k != "UserMapping"}
    if m.get("multi"):
        d["multi"] = m["multi"]
    nested = {k: len(v) for k, v in (m.get("models") or {}).items() if v}
    if nested:
        d["nested_models"] = nested
    lat, lon, _alt = _coord(m)
    if lat is not None:
        d["lat"], d["lon"] = lat, lon
    if ts is not None:
        d.update(st)
    label = next((str(v) for k, v in f.items() if v and k in ("Name", "Title", "Value", "Body", "Identifier")), "")
    return [_art("phone.record", ts, f"{m.get('type')}: {label[:150]}".strip(": "), d, m, ctx)]


_CONVERTERS = {
    "InstantMessage": _message, "SMS": _message, "MMS": _message, "Email": _email, "Call": _call,
    "Contact": _contact, "CalendarEntry": _calendar, "Location": _location, "CellTower": _location,
    "VisitedPage": _visited, "WebBookmark": _bookmark, "SearchedItem": _search, "Cookie": _cookie,
    "InstalledApplication": _app, "WirelessNetwork": _wifi, "UserAccount": _account, "Note": _note,
    "DeviceEvent": _event, "PoweringEvent": _event, "LogEntry": _event, "ApplicationUsage": _event,
    "Notification": _event, "DeviceConnectivity": _event, "TimelineEvent": _event, "Journey": _event,
}
# Models folded into the device profile, not separate artifacts
_IGNORE = {"DeviceInfoEntry", "SIMData"}
