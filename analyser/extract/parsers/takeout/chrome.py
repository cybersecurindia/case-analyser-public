"""Google Takeout · Chrome: autofill ('Addresses and more.json' / 'Autofill.json'), browser history
('BrowserHistory.json' / 'History.json'), bookmarks (Netscape 'Bookmarks.html'), extensions, search engines,
device information, reading list, custom dictionary and other settings JSON."""
from __future__ import annotations

import html as _html
import re

from . import autofill as af
from ._common import art, clip, iso, parse_ts, ts_of, webkit_ts

P = "Chrome"


# ------------------------------------------------------------------ autofill
def _profile_value(v):
    """New-style profile fields are {'value': .., 'metadata': {...}}; old-style are plain values or lists."""
    if isinstance(v, dict):
        return v.get("value"), (v.get("metadata") or {}).get("status")
    if isinstance(v, list):
        vals = [x for x in v if isinstance(x, (str, int, float)) and str(x).strip()]
        return (", ".join(map(str, vals)) if vals else None), None
    return v, None


PROFILE_GROUPS = {
    "name": ("name_full", "name_first", "name_middle", "name_last", "alternative_full_name", "name_on_card"),
    "email": ("email_address", "email"),
    "phone": ("phone_home_whole_number", "phone_number", "phone"),
    "company": ("company_name", "company"),
    "address": ("address_street_address", "address_home_street_address", "address_home_line1",
                "address_home_line2", "address_dependent_locality", "address_landmark", "address_city",
                "address_home_city", "address_state", "address_home_state", "address_zip", "address_home_zip",
                "address_country", "address_home_country"),
}


def autofill(obj: dict, limit: int) -> dict:
    arts, lines, travel_events = [], [], []
    entries = []
    for key in ("Autofill", "autofill", "Autocomplete"):
        if isinstance(obj.get(key), list):
            entries = obj[key]
            break
    counts: dict = {}
    for i, e in enumerate(entries):
        if len(arts) >= limit or not isinstance(e, dict):
            continue
        field = str(e.get("name") or e.get("field") or "")
        value = e.get("value")
        if value is None:
            continue
        value = str(value)
        raw = e.get("usage_timestamp") or e.get("usage_timestamps") or []
        if not isinstance(raw, list):
            raw = [raw]
        times = sorted(t for t in (webkit_ts(x) if isinstance(x, (int, float)) or str(x).isdigit() else ts_of(x)
                                   for x in raw) if t is not None)
        for k in ("date_created", "date_last_used"):
            if e.get(k):
                t = ts_of(e[k])
                if t is not None and t not in times:
                    times.append(t)
        times.sort()
        c = af.classify(field, value)
        counts[c["class"]] = counts.get(c["class"], 0) + 1
        first, last = (times[0], times[-1]) if times else (None, None)
        data = {"field": field, "value": value, "class": c["class"], "class_label": af.CLASS_LABEL[c["class"]],
                "subtype": c.get("subtype"), "basis": c["basis"], "first_used": iso(first), "last_used": iso(last),
                "use_count": e.get("count") or len(raw) or None, "usages": [iso(t) for t in times[:50]],
                "time_basis": "Chrome usage_timestamp (WebKit µs since 1601, UTC)", "derived": ["class", "subtype"]}
        idx = len(arts)
        arts.append(art("chrome.autofill", first, f"Autofill [{af.CLASS_LABEL[c['class']]}] {field} = {clip(value, 120)}",
                        data, f"chrome-autofill;entry={i}", P))
        for j, t in enumerate(times[1:], 1):
            if len(arts) >= limit:
                break
            arts.append(art("chrome.autofill.use", t, f"Autofill used again: {field} = {clip(value, 120)}",
                            {"field": field, "value": value, "class": c["class"], "entry_index": idx,
                             "usage_no": j + 1}, f"chrome-autofill;entry={i};use={j + 1}", P))
        if c["class"] == "travel":
            for t in times:
                travel_events.append({"ts": t, "role": c["role"], "value": value, "field": field, "index": idx})
        lines.append(f"{iso(first) or '-'}  {iso(last) or '-'}  [{c['class']}] {field}: {value}")
    # address / contact profiles (old 'Autofill Profile', new 'Contact Info'), cards, IBANs
    for key in ("Autofill Profile", "Contact Info", "Addresses", "Credit Cards", "Masked Credit Cards", "IBANs",
                "Masked IBANs", "Payment Instruments", "Wallet"):
        for i, p in enumerate(obj.get(key) or []):
            if not isinstance(p, dict) or len(arts) >= limit:
                continue
            a = profile(p, key, i)
            if a:
                arts.append(a)
                d = a["data"]
                lines.append(f"[{key}] " + "; ".join(f"{k}: {v}" for k, v in d.get("fields", {}).items()))
    journeys = af.reconstruct_journeys(travel_events)
    for k, j in enumerate(journeys):
        ts = j.pop("_ts", None)
        arts.append(art("travel.journey", ts, af.journey_title(j),
                        {**j, "derived": True,
                         "basis": f"travel autofill fields used within {j['window_minutes']} min of each other "
                                  "(DERIVED reconstruction; check the source autofill entries)"},
                        f"chrome-autofill;journey={k + 1}", P))
        lines.append("Journey: " + af.journey_title(j))
    meta = {"takeout_product": P, "takeout_kind": "chrome.autofill", "autofill_entries": len(entries),
            "autofill_classes": counts, "journeys": len(journeys)}
    text = "Google Takeout · Chrome autofill (values typed into web forms)\n" + "\n".join(lines)
    return {"artifacts": arts, "text": text, "meta": meta}


def profile(p: dict, key: str, i: int):
    fields, statuses = {}, {}
    for k, v in p.items():
        if k in ("guid", "use_count", "language_code", "initial_creator_id", "last_modifier_id", "profile_label",
                 "date_modified_unix_epoch_seconds", "use_date_unix_epoch_seconds", "address_type", "origin",
                 "date_modified", "use_date", "record_type", "billing_address_id"):
            continue
        val, st = _profile_value(v)
        if val is None or str(val).strip() == "":
            continue
        fields[k] = str(val)
        if st:
            statuses[k] = st
    if not fields:
        return None
    t_used = ts_of(p.get("use_date_unix_epoch_seconds") or p.get("use_date") or p.get("date_last_used"))
    t_mod = ts_of(p.get("date_modified_unix_epoch_seconds") or p.get("date_modified"))
    grouped = {}
    for g, ks in PROFILE_GROUPS.items():
        vals = [fields[k] for k in ks if fields.get(k)]
        if g == "name" and fields.get("name_full"):
            vals = [fields["name_full"]]
        if g == "address":
            vals = list(dict.fromkeys(vals))
        if vals:
            grouped[g] = ", ".join(vals) if g == "address" else vals[0]
    kind = "card" if "Card" in key or "card_number" in fields or "name_on_card" in fields else \
        "iban" if "IBAN" in key else "address"
    if kind == "card":
        num = fields.get("card_number") or fields.get("last_four_digits") or fields.get("number") or ""
        digits = re.sub(r"\D", "", num)
        grouped["card"] = ("•••• " + digits[-4:]) if digits else None
        for k in ("card_number", "number"):
            if k in fields and len(re.sub(r"\D", "", fields[k])) > 4:
                fields[k] = "•••• " + re.sub(r"\D", "", fields[k])[-4:]     # never keep full PANs in derived text
    title = {"card": "Saved payment card", "iban": "Saved IBAN"}.get(kind, "Autofill address profile")
    summary = " · ".join(str(v) for v in grouped.values() if v)
    return art("chrome.autofill.profile", t_used or t_mod, f"{title}: {clip(summary, 200)}",
               {"section": key, "kind": kind, "fields": fields, "field_status": statuses, **grouped,
                "use_count": p.get("use_count"), "last_used": iso(t_used), "modified": iso(t_mod)},
               f"chrome-autofill;{key.replace(' ', '_').lower()}={i}", P)


def is_autofill(obj) -> bool:
    return isinstance(obj, dict) and any(k in obj for k in ("Autofill", "Autofill Profile", "Contact Info",
                                                             "Credit Cards", "Masked Credit Cards"))


# ------------------------------------------------------------------ history
def history_items(it, limit: int) -> tuple[list, list, int]:
    arts, lines, n = [], [], 0
    for i, e in enumerate(it):
        n += 1
        if len(arts) >= limit or not isinstance(e, dict):
            continue
        url = e.get("url")
        if not url:
            continue
        t = webkit_ts(e.get("time_usec")) if e.get("time_usec") is not None else ts_of(e.get("time"))
        if e.get("time_usec") is not None and t is None:
            t = ts_of(e.get("time_usec"))
        title = e.get("title") or url
        arts.append(art("web.visit", t, title,
                        {"url": url, "title": e.get("title"), "visit_time": t, "transition": e.get("page_transition"),
                         "browser": "Chrome (Google Takeout, synced history)", "client_id": e.get("client_id"),
                         "time_basis": "time_usec: Unix µs UTC"},
                        f"chrome-history;entry={i}", P))
        if len(lines) < 20000:
            lines.append(f"{iso(t) or '-'}  {url}  {e.get('title') or ''}")
    return arts, lines, n


# ------------------------------------------------------------------ other Chrome JSON
def settings(obj: dict, name: str, limit: int) -> dict | None:
    arts, lines = [], []
    if isinstance(obj.get("Extensions"), list):
        for i, e in enumerate(obj["Extensions"][:limit]):
            if isinstance(e, dict):
                arts.append(art("chrome.extension", None, f"Extension: {e.get('name') or e.get('id')}",
                                {k: e.get(k) for k in ("name", "id", "version", "enabled", "incognito_enabled",
                                                       "remote_install", "disable_reasons")},
                                f"chrome-extensions;entry={i}", P))
                lines.append(f"Extension {e.get('name')} {e.get('version') or ''} id={e.get('id')}")
    for key in ("Search Engines", "Search engines"):
        for i, e in enumerate((obj.get(key) or [])[:limit]):
            if isinstance(e, dict):
                arts.append(art("chrome.setting", ts_of(e.get("last_modified")), f"Search engine: {e.get('short_name')}",
                                {"kind": "search_engine", "name": e.get("short_name"), "keyword": e.get("keyword"),
                                 "url": e.get("url"), "created_by_policy": e.get("created_by_policy")},
                                f"chrome-search-engines;entry={i}", P))
                lines.append(f"Search engine {e.get('short_name')} {e.get('url')}")
    for key in ("Device Info", "Devices"):
        for i, e in enumerate((obj.get(key) or [])[:limit]):
            if isinstance(e, dict):
                t = ts_of(e.get("last_updated_timestamp") or e.get("last_updated"))
                label = " ".join(str(x) for x in (e.get("client_name") or e.get("device_name"), e.get("model"),
                                                   e.get("os_type") or e.get("device_type")) if x)
                arts.append(art("account.device", t, f"Chrome sync device: {label}",
                                {"device": label, "client_name": e.get("client_name"), "device_type": e.get("device_type"),
                                 "os": e.get("os_type"), "chrome_version": e.get("chrome_version"),
                                 "manufacturer": e.get("manufacturer"), "model": e.get("model"),
                                 "cache_guid": e.get("cache_guid"), "last_updated": iso(t), "source": "Chrome Device Info"},
                                f"chrome-devices;entry={i}", P))
                lines.append(f"Device {label} last updated {iso(t)}")
    for key in ("Reading List", "ReadingList"):
        for i, e in enumerate((obj.get(key) or [])[:limit]):
            if isinstance(e, dict) and e.get("url"):
                t = ts_of(e.get("creation_time_us") or e.get("creation_time") or e.get("update_time_us"))
                arts.append(art("web.bookmark", t, f"Reading list: {e.get('title') or e.get('url')}",
                                {"url": e["url"], "title": e.get("title"), "folder": "Reading list",
                                 "browser": "Chrome (Google Takeout)"}, f"chrome-reading-list;entry={i}", P))
    words = obj.get("Dictionary") or obj.get("Custom Dictionary") or obj.get("words")
    if isinstance(words, list):
        ws = [str(w if not isinstance(w, dict) else w.get("word") or w.get("value")) for w in words if w]
        if ws:
            arts.append(art("chrome.setting", None, f"Custom spell-check dictionary ({len(ws)} words)",
                            {"kind": "dictionary", "words": ws[:5000]}, "chrome-dictionary", P))
            lines.append("Dictionary words: " + ", ".join(ws[:5000]))
    if not arts:
        return None
    return {"artifacts": arts, "text": f"Google Takeout · Chrome ({name})\n" + "\n".join(lines),
            "meta": {"takeout_product": P, "takeout_kind": "chrome.settings"}}


def is_settings(obj) -> bool:
    return isinstance(obj, dict) and any(k in obj for k in ("Extensions", "Search Engines", "Device Info",
                                                             "Reading List", "Dictionary", "Custom Dictionary"))


# ------------------------------------------------------------------ bookmarks (Netscape HTML)
_A = re.compile(r'<A\s+([^>]*)>(.*?)</A>', re.I | re.S)
_H3 = re.compile(r'<H3[^>]*>(.*?)</H3>', re.I | re.S)
_ATTR = re.compile(r'([A-Z_]+)="([^"]*)"', re.I)


def bookmarks(text: str, limit: int, product: str = P) -> dict:
    arts, lines, folders = [], [], []
    pos = 0
    tokens = re.finditer(r'<H3[^>]*>.*?</H3>|<A\s+[^>]*>.*?</A>|</DL>', text, re.I | re.S)
    for m in tokens:
        tok = m.group(0)
        if tok[:3].upper() == "<H3":
            folders.append(_html.unescape(re.sub(r"<[^>]+>", "", _H3.match(tok).group(1))).strip())
            continue
        if tok.upper() == "</DL>":
            if folders:
                folders.pop()
            continue
        if len(arts) >= limit:
            continue
        am = _A.match(tok)
        attrs = {k.upper(): v for k, v in _ATTR.findall(am.group(1))}
        url = _html.unescape(attrs.get("HREF", ""))
        title = _html.unescape(re.sub(r"<[^>]+>", "", am.group(2))).strip()
        t = ts_of(attrs.get("ADD_DATE"))
        arts.append(art("web.bookmark", t, title or url,
                        {"url": url, "title": title, "folder": " / ".join(f for f in folders if f),
                         "added": iso(t), "modified": iso(ts_of(attrs.get("LAST_MODIFIED"))),
                         "browser": "Chrome (Google Takeout)"}, f"bookmarks;n={len(arts) + 1}", product))
        lines.append(f"{iso(t) or '-'}  {' / '.join(folders)}  {title}  {url}")
        pos += 1
    return {"artifacts": arts, "text": "Google Takeout · Chrome bookmarks\n" + "\n".join(lines),
            "meta": {"takeout_product": product, "takeout_kind": "chrome.bookmarks", "bookmarks": len(arts)}}


__all__ = ["autofill", "is_autofill", "history_items", "settings", "is_settings", "bookmarks", "parse_ts"]
