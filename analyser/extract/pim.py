"""vCard contacts and iCalendar events."""
from __future__ import annotations

import datetime as _dt
import quopri
import re
from typing import Optional

from .textutil import iso, to_epoch


def _unfold(text: str) -> list[str]:
    out: list[str] = []
    for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if ln[:1] in (" ", "\t") and out:
            out[-1] += ln[1:]
        elif out and out[-1].endswith("=") and "QUOTED-PRINTABLE" in out[-1].upper():
            out[-1] = out[-1][:-1] + ln
        else:
            out.append(ln)
    return out


def _prop(line: str):
    if ":" not in line:
        return None
    left, value = line.split(":", 1)
    parts = left.split(";")
    name = parts[0].split(".")[-1].upper()
    params = {}
    for p in parts[1:]:
        if "=" in p:
            k, v = p.split("=", 1)
            params[k.upper()] = v
        else:
            params.setdefault("TYPE", p)
    if params.get("ENCODING", "").upper() in ("QUOTED-PRINTABLE", "QP"):
        cs = params.get("CHARSET", "utf-8")
        try:
            value = quopri.decodestring(value.encode("latin-1", "replace")).decode(cs, "replace")
        except LookupError:
            value = quopri.decodestring(value.encode("latin-1", "replace")).decode("utf-8", "replace")
    return name, params, value


def _unesc(v: str) -> str:
    return v.replace("\\n", "\n").replace("\\N", "\n").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def parse_vcf(text: str, limit: int = 100_000) -> tuple[list[dict], str]:
    arts, lines_out = [], []
    cur: Optional[dict] = None
    start = 0
    for i, ln in enumerate(_unfold(text), 1):
        up = ln.strip().upper()
        if up == "BEGIN:VCARD":
            cur = {"name": None, "phones": [], "emails": [], "org": None, "note": None}
            start = i
            continue
        if up == "END:VCARD" and cur is not None:
            if len(arts) < limit:
                title = cur["name"] or (cur["phones"] or cur["emails"] or ["(no name)"])[0]
                cur = {k: v for k, v in cur.items() if v}
                arts.append({"type": "contact", "category": "Contacts", "ts": None, "title": title,
                             "data": cur, "locator": f"line={start}"})
                lines_out.append(" | ".join([title] + cur.get("phones", []) + cur.get("emails", []) +
                                            ([cur["org"]] if cur.get("org") else [])))
            cur = None
            continue
        if cur is None:
            continue
        p = _prop(ln)
        if not p:
            continue
        name, params, value = p
        value = _unesc(value.strip())
        if name == "FN" and value:
            cur["name"] = value
        elif name == "N" and not cur["name"]:
            parts = [x for x in value.split(";") if x]
            if parts:
                cur["name"] = " ".join(reversed(parts[:2])) if len(parts) >= 2 else parts[0]
        elif name == "TEL" and value:
            cur["phones"].append(value.replace("tel:", ""))
        elif name == "EMAIL" and value:
            cur["emails"].append(value.lower())
        elif name == "ORG" and value:
            cur["org"] = value.replace(";", " ").strip()
        elif name == "NOTE" and value:
            cur["note"] = value[:2000]
        elif name == "BDAY" and value:
            cur["birthday"] = value
        elif name == "ADR" and value:
            cur["address"] = ", ".join(x for x in value.split(";") if x)
    return arts, "\n".join(lines_out)


def _ics_time(value: str, params: dict) -> Optional[float]:
    v = value.strip()
    m = re.match(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})?(Z)?)?", v)
    if not m:
        return None
    y, mo, d, hh, mi, ss, z = m.groups()
    try:
        dt = _dt.datetime(int(y), int(mo), int(d), int(hh or 0), int(mi or 0), int(ss or 0))
    except ValueError:
        return None
    tzid = params.get("TZID")
    if not z and tzid:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.replace(tzinfo=ZoneInfo(tzid.strip('"')))
        except Exception:
            pass
    return to_epoch(dt)


def parse_ics(text: str, limit: int = 100_000) -> tuple[list[dict], str]:
    arts, out = [], []
    cur: Optional[dict] = None
    start = 0
    for i, ln in enumerate(_unfold(text), 1):
        up = ln.strip().upper()
        if up in ("BEGIN:VEVENT", "BEGIN:VTODO"):
            cur = {"attendees": []}
            start = i
            continue
        if up in ("END:VEVENT", "END:VTODO") and cur is not None:
            if len(arts) < limit:
                cur = {k: v for k, v in cur.items() if v}
                title = cur.get("summary") or "(no title)"
                arts.append({"type": "calendar.event", "category": "Calendar", "ts": cur.get("start"),
                             "title": title, "data": cur, "locator": f"line={start}"})
                out.append(" | ".join(str(x) for x in (title, iso(cur.get("start")), cur.get("location"),
                                                       cur.get("organizer"), cur.get("description")) if x))
            cur = None
            continue
        if cur is None:
            continue
        p = _prop(ln)
        if not p:
            continue
        name, params, value = p
        if name == "SUMMARY":
            cur["summary"] = _unesc(value)
        elif name == "DTSTART":
            cur["start"] = _ics_time(value, params)
        elif name == "DTEND":
            cur["end"] = _ics_time(value, params)
        elif name == "LOCATION":
            cur["location"] = _unesc(value)
        elif name == "DESCRIPTION":
            cur["description"] = _unesc(value)[:4000]
        elif name == "ORGANIZER":
            cur["organizer"] = re.sub(r"(?i)^mailto:", "", value).lower()
        elif name == "ATTENDEE":
            cur["attendees"].append(re.sub(r"(?i)^mailto:", "", value).lower())
        elif name == "UID":
            cur["uid"] = value
    return arts, "\n".join(out)
