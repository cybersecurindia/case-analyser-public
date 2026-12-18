"""Chrome autofill classification and travel (journey) reconstruction.

Every autofill entry is a value the account holder TYPED into a web form field (Chrome stores field name, value and
the times it was used). The class is DERIVED from the field name and a validation of the value; the rule that
decided it is recorded in ``basis`` so the examiner can check it.
"""
from __future__ import annotations

import datetime as _dt
import re
from typing import Optional

from ._common import iso, parse_date_text

CLASSES = ("identity", "contact", "account", "credential_hint", "payment", "address", "travel", "parcel", "search",
           "email_subject", "other")
CLASS_LABEL = {"identity": "Identity", "contact": "Contact", "account": "Username / account",
               "credential_hint": "Credential hint", "payment": "Payment", "address": "Address", "travel": "Travel",
               "parcel": "Parcel tracking", "search": "Search", "email_subject": "Email draft subject",
               "other": "Other"}

EMAIL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}$")
UPI_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,254}@[A-Za-z][A-Za-z0-9]{1,63}$")
PHONE_RE = re.compile(r"^\+?[\d\s\-().]{8,18}$")


def _n(field: str) -> str:
    """Normalised field name: camelCase split, separators -> '_', lower."""
    f = re.sub(r"([a-z])([A-Z])", r"\1_\2", field or "")
    return re.sub(r"[^a-z0-9]+", "_", f.lower()).strip("_")


# (role, regex over normalised field name) — first match wins; order matters.
TRAVEL_ROLES = [
    ("from", re.compile(r"(^|_)(from|origin|source|src|depart(ure)?_(city|station|airport)|boarding(_point|_station)?)"
                        r"(_city|_station|_airport|_stn|_code|_place)?($|_)")),
    ("to", re.compile(r"(^|_)(to|dest(ination)?|arrival_(city|station|airport)|dropping(_point)?)"
                      r"(_city|_station|_airport|_stn|_code|_place)?($|_)")),
    ("date", re.compile(r"(^|_)(departure|depart|onward|journey|travel|return|check_?in)(_date|_on)?($|_)|"
                        r"(^|_)(doj|date_of_journey)($|_)")),
    ("pnr", re.compile(r"(^|_)pnr")),
    ("flight", re.compile(r"(^|_)flight(_no|_number|_num)?($|_)")),
    ("train", re.compile(r"(^|_)train(_no|_number|_num|_name)?($|_)")),
    ("bus", re.compile(r"(^|_)bus(_no|_number|_operator)?($|_)")),
    ("travellers", re.compile(r"(^|_)(travell?ers?|passengers?|pax|adults?)($|_)")),
    ("ref", re.compile(r"(^|_)(booking_?(id|ref|reference|no)|ref_?(no|number)?|reference(_no)?|ticket(_no|_number)?)($|_)")),
]

NAME_RULES = [
    ("parcel", re.compile(r"(^|_)(track(ing)?(_no|_number|_id|_input)?|awb|consignment|shipment|docket)($|_)")),
    ("email_subject", re.compile(r"(^|_)subject($|_)")),
    ("search", re.compile(r"^(q|s|_q|query|kw|keyword|keywords|term|text_search)$|(^|_)(search|ofsearch|query)")),
    ("credential_hint", re.compile(r"(^|_)(pass(word|wd|code)?|pwd|otp|secret|security_?(question|answer)|"
                                   r"mother_?maiden|captcha|answer\d*|hint)($|_)|dev_?init_?answer")),
    ("account", re.compile(r"(^|_)(user(name|_?id|_?login_?id)?|login(_?name|_?id|fmt|_hint)?|identifier|"
                           r"nick(name)?|handle|account(_?name|_?id)?|sign_?in|usr|uid|screen_?name)($|_)|"
                           r"login_dialog_username|username_entry")),
    ("payment", re.compile(r"(^|_)(upi|vpa|card|cc_?(num|number|name|exp)|iban|ifsc|bank|acc(oun)?t_?(no|number)|"
                           r"gst(in|name|_?no)?|amount|price|ctc|salary|pay(ment|ee)?|wallet|txn|utr|cvv)($|_)")),
    ("identity", re.compile(r"(^|_)(name|first|last|middle|f_?name|l_?name|full_?name|given_?name|family_?name|"
                            r"surname|dob|birth(_?date|day)?|date_of_birth|gender|sex|father|mother|spouse|"
                            r"aadh?aar|pan(_?no|_?number)?|passport|voter|licen[cs]e|trainee_?name|age|"
                            r"nationality|title|salutation)($|_)|^tx?t_?dob$|first_?name|last_?name")),
    ("contact", re.compile(r"(^|_)(e_?mail|mail|phone|mobile|mob|m_?no|cell|tel(ephone)?|contact|whatsapp|"
                           r"push_?email|user_?email|trainee_?email|fax)($|_)|email")),
    ("address", re.compile(r"(^|_)(address|addr|street|house|flat|apt|building|city|town|village|state|province|"
                           r"zip|zip_?code|pin_?code|pin|postal(_?code)?|post_?code|locality|landmark|district|"
                           r"country|region|area|sector|colony)($|_)|address_ui_widgets|enter_?address|lead_?form_?city")),
]


def _upi_handles():
    try:
        from ...pii_in import upi_handles
        return upi_handles()
    except Exception:  # noqa: BLE001
        return frozenset()


def validate(value: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """(class, subtype, validation) for values that identify themselves regardless of the field name."""
    v = (value or "").strip()
    if not v or len(v) > 300:
        return None, None, None
    from ...entities import norm_phone, valid_card
    if EMAIL_RE.match(v):
        return "contact", "email", "email address syntax"
    if UPI_RE.match(v) and v.rsplit("@", 1)[1].lower() in _upi_handles():
        return "payment", "upi", "UPI ID: handle in bundled PSP list"
    compact = re.sub(r"[\s-]", "", v)
    if compact.isdigit() and 13 <= len(compact) <= 19 and valid_card(compact):
        return "payment", "card", "card number: Luhn checksum + issuer prefix"
    try:
        from ...pii_in import detect
        for h in detect(v):
            if h.end - h.start >= len(v) - 2:
                cls = {"gstin": "payment", "ifsc": "payment", "upi": "payment", "bank_account": "payment",
                       "pan": "identity", "aadhaar": "identity", "aadhaar_vid": "identity", "passport": "identity",
                       "voter_id": "identity", "driving_licence": "identity", "vehicle": "identity",
                       "pincode": "address", "imei": "other"}.get(h.type)
                if cls:
                    return cls, h.type, h.validation
    except Exception:  # noqa: BLE001
        pass
    if PHONE_RE.match(v) and sum(ch.isdigit() for ch in v) >= 10:
        p = norm_phone(v)
        if p:
            return "contact", "phone", "phone number (digits / country code)"
    return None, None, None


def travel_role(field: str) -> Optional[str]:
    n = _n(field)
    for role, rx in TRAVEL_ROLES:
        if rx.search(n):
            return role
    return None


def classify(field: str, value: str) -> dict:
    """{class, subtype, role?, basis} for one autofill entry."""
    n = _n(field)
    vcls, vsub, vbasis = validate(value)
    role = travel_role(field)
    # 'to'/'from' alone are too generic for travel unless a city-like or station-code value appears
    if role in ("from", "to") and n in ("to", "from") and (vcls or "@" in (value or "")):
        role = None
    if role == "date" and not parse_date_text(value or ""):
        role = None if not re.search(r"depart|journey|travel|onward", n) else role
    if role:
        return {"class": "travel", "subtype": role, "role": role,
                "basis": f"field name '{field}' matches travel role '{role}'"}
    name_cls = None
    for cls, rx in NAME_RULES:
        if rx.search(n):
            name_cls = cls
            break
    if vcls:
        # a value that validates as an identifier wins, but keep the field's intent for accounts
        if name_cls == "account" and vsub in ("email", "phone"):
            return {"class": "account", "subtype": vsub, "basis": f"field '{field}' is a login field; {vbasis}"}
        if name_cls == "search" and vcls not in ("payment", "identity"):
            return {"class": "search", "subtype": vsub, "basis": f"field name '{field}' (search box); {vbasis}"}
        return {"class": vcls, "subtype": vsub, "basis": vbasis + f" (field '{field}')"}
    if name_cls:
        sub = None
        if name_cls == "address" and re.search(r"city|town|village", n):
            sub = "city"
        elif name_cls == "address" and re.search(r"zip|pin|postal|post_code", n):
            sub = "postal_code"
        elif name_cls == "identity" and re.search(r"dob|birth", n):
            sub = "date_of_birth"
        elif name_cls == "identity" and re.search(r"name", n):
            sub = "name"
        return {"class": name_cls, "subtype": sub, "basis": f"field name '{field}'"}
    return {"class": "other", "subtype": None, "basis": "no rule matched"}


# ------------------------------------------------------------------ travel reconstruction
# Indian railway station codes and airport IATA codes commonly typed in booking forms (bundled, partial).
STATION_CODES = frozenset("""NDLS DLI NZM ANVT DEE DSA FZR FZP ASR JUC LDH UMB CDG KLK SML JAT BCT CSMT LTT DR BDTS MMCT
PUNE PNBE PNC HWH SDAH KOAA MAS MS MSB SBC YPR UBL MAQ MAJN ERS ERN TVC CBE ADI ST BRC RTM JP AII JU BKN UDZ BPL
HBJ ET NGP JBP BSB ALD PRYJ CNB LKO LJN GKP DDU MGS GHY NJP KYN TNA BZA SC HYB KCG VSKP BBS PURI CTC RNC TATA DHN ASN
GAYA DBG MFP AGC AGA MTJ GWL JHS BINA KOTA SWM RE GGN BTI RPJ JSM BME GDG DWR VAPI SURAT NK MMR BSL AK AMI WR
""".split())
AIRPORT_CODES = frozenset("""DEL BOM BLR MAA CCU HYD COK AMD PNQ GOI GOX JAI LKO IXC ATQ SXR GAU PAT BBI TRV IXB VNS
IDR NAG BHO RPR IXR VTZ CJB IXM IXE STV UDR DED JDH IXJ IXL KUU DHM IXA IXZ BDQ RAJ TIR VGA IXU IXG HBX AGR GWL JLR
KNU DBR IMF AJL SHL DXB AUH SHJ DOH MCT BAH KWI JED RUH LHR JFK SFO SIN BKK KUL HKG NRT CDG FRA AMS YYZ SYD KTM CMB DAC
""".split())

JOURNEY_WINDOW = 15 * 60


def _code_of(v: str) -> Optional[str]:
    """Leading 2-5 letter code in values such as 'NDLS, New Delhi' / 'DEL - Delhi' / 'New Delhi (NDLS)'."""
    m = re.match(r"^\s*([A-Z]{2,5})\b\s*[,\-–(:]", v or "") or re.search(r"\(([A-Z]{2,5})\)", v or "")
    if m:
        return m.group(1)
    t = (v or "").strip()
    return t if re.fullmatch(r"[A-Z]{3,5}", t) else None


def _mode(fields: list[str], froms: list[str], tos: list[str], refs: dict) -> tuple[Optional[str], str]:
    names = " ".join(_n(f) for f in fields)
    if refs.get("train") or "train" in names or "irctc" in names:
        return "train", "train field used (" + ", ".join(f for f in fields if "train" in _n(f)) + ")"
    if refs.get("flight") or "flight" in names or "airport" in names:
        return "flight", "flight field used"
    if "bus" in names or "boarding_point" in names:
        return "bus", "bus field used"
    for p in refs.get("pnr") or []:
        if re.fullmatch(r"\d{10}", p):
            return "train", "10-digit PNR (Indian Railways format)"
        if re.fullmatch(r"[A-Z0-9]{6}", p.upper()) and re.search(r"[A-Z]", p.upper()):
            return "flight", "6-character alphanumeric PNR (airline format)"
    codes = [c for c in (_code_of(v) for v in froms + tos) if c]
    if codes:
        st = [c for c in codes if c in STATION_CODES]
        ap = [c for c in codes if c in AIRPORT_CODES]
        if st and len(st) >= len(ap):
            return "train", "railway station code(s) " + ", ".join(sorted(set(st)))
        if ap:
            return "flight", "airport code(s) " + ", ".join(sorted(set(ap)))
        if any(len(c) >= 4 for c in codes):
            return "train", "4-5 letter station-style code(s) " + ", ".join(sorted(set(codes)))
    return None, "not determined"


def reconstruct_journeys(events: list[dict], window: float = JOURNEY_WINDOW) -> list[dict]:
    """Group travel-field usages into journeys.

    events: [{ts, role, value, field, index}] where index is the autofill artifact index.
    Usages within ``window`` seconds of the previous one form a booking session; inside a session a role seen again
    with a different value starts a new journey (the user searched another route). Returns journeys
    {from, to, travel_date, travel_date_text, booked_at, session_start, session_end, refs, travellers, mode,
    mode_basis, fields, source_indexes}."""
    evs = sorted((e for e in events if e.get("ts") is not None), key=lambda e: (e["ts"], e.get("index", 0)))
    sessions: list[list[dict]] = []
    for e in evs:
        if sessions and e["ts"] - sessions[-1][-1]["ts"] <= window:
            sessions[-1].append(e)
        else:
            sessions.append([e])
    out = []
    for sess in sessions:
        cur: dict = {"_ev": []}
        js = []

        def flush():
            if cur.get("from") or cur.get("to"):
                js.append(dict(cur))

        for e in sess:
            role, val = e["role"], (e["value"] or "").strip()
            if role in ("from", "to", "date", "travellers"):
                if role in cur and cur[role][0].lower() != val.lower() and (cur.get("from") or cur.get("to")):
                    # the same field typed again with another value: another search/booking in this session;
                    # the other route fields carry over (the form keeps them)
                    flush()
                    cur = {k: v for k, v in cur.items() if k != "_ev"}
                    cur["_ev"] = []
                cur[role] = (val, e)
            cur["_ev"].append(e)
        flush()
        if not js and any(e["role"] in ("pnr", "ref", "flight", "train", "bus") for e in sess):
            js.append({"_ev": sess})
        # session-level refs that appear outside the from/to block are attached to every journey of the session
        sess_refs: dict = {}
        for e in sess:
            if e["role"] in ("pnr", "flight", "train", "bus", "ref"):
                sess_refs.setdefault(e["role"], [])
                if e["value"] not in sess_refs[e["role"]]:
                    sess_refs[e["role"]].append(e["value"])
        for j in js:
            evj = j.get("_ev") or sess
            refs = {k: list(v) for k, v in sess_refs.items()}
            frm = j.get("from", ("", None))[0]
            to = j.get("to", ("", None))[0]
            dtext = j.get("date", ("", None))[0]
            if not dtext:
                ds = [e for e in sess if e["role"] == "date"]
                if ds:
                    dtext = min(ds, key=lambda e: abs(e["ts"] - evj[0]["ts"]))["value"]
            trav = j.get("travellers", ("", None))[0] or next(
                (e["value"] for e in sess if e["role"] == "travellers"), "")
            day = parse_date_text(dtext) if dtext else None
            fields = sorted({e["field"] for e in sess})
            mode, basis = _mode(fields, [frm] if frm else [], [to] if to else [], refs)
            t0, t1 = sess[0]["ts"], sess[-1]["ts"]
            out.append({
                "from": frm or None, "to": to or None,
                "from_code": _code_of(frm) if frm else None, "to_code": _code_of(to) if to else None,
                "travel_date": day.isoformat() if day else None, "travel_date_text": dtext or None,
                "booked_at": iso(min(e["ts"] for e in evj)), "session_start": iso(t0), "session_end": iso(t1),
                "_ts": min(e["ts"] for e in evj),
                "refs": refs, "travellers": trav or None, "mode": mode, "mode_basis": basis,
                "fields": fields, "source_indexes": sorted({e["index"] for e in sess if e.get("index") is not None}),
                "window_minutes": int(window // 60),
            })
    return out


def journey_title(j: dict) -> str:
    route = f"{j.get('from') or '?'} → {j.get('to') or '?'}"
    when = j.get("travel_date") or j.get("travel_date_text") or "date unknown"
    mode = j.get("mode")
    pnr = ", ".join((j.get("refs") or {}).get("pnr") or [])
    return f"Journey ({mode or 'mode ?'}): {route} on {when}" + (f" · PNR {pnr}" if pnr else "")


def date_from_iso(s: Optional[str]) -> Optional[_dt.date]:
    try:
        return _dt.date.fromisoformat(s) if s else None
    except ValueError:
        return None
