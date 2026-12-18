"""Google Takeout · smaller products: Google Pay transactions CSV, Google Account (subscriber info, login/access
activity, devices), Keep notes, Maps saved places (GeoJSON), YouTube (comments / subscriptions CSV), Drive and
Photos metadata sidecars, Hangouts / Google Chat messages, Google Fit daily metrics, archive_browser.html."""
from __future__ import annotations

import csv
import html as _html
import io
import re

from .. import comm_fanout
from ._common import art, clip, iso, latlng, parse_ts, ts_of

_TAG = re.compile(r"<[^>]+>")


def _txt(s: str) -> str:
    return " ".join(_html.unescape(_TAG.sub(" ", s or "")).replace("\xa0", " ").split())


def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (h or "").strip().lower()).strip("_")


def read_csv(text: str):
    text = text.lstrip("\ufeff")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    r = csv.reader(io.StringIO(text), dialect)
    rows = list(r)
    if not rows:
        return [], []
    return [_norm(h) for h in rows[0]], rows[1:]


def _get(row: dict, *names):
    for n in names:
        if row.get(n):
            return row[n]
    return None


# ------------------------------------------------------------------ CSV family
def csv_kind(headers: list[str]) -> str | None:
    h = set(headers)
    if {"transaction_id", "amount"} <= h or ({"time", "description", "amount"} <= h and
                                              ("payment_method" in h or "status" in h)):
        return "pay"
    if "ip_address" in h or "ip" in h and ("activity_timestamp" in h or "timestamp" in h):
        return "logins"
    if "comment_id" in h or ("comment_text" in h and "video_id" in h):
        return "yt_comments"
    if "channel_id" in h and ("channel_title" in h or "channel_url" in h):
        return "yt_subscriptions"
    if "date" in h and any(x in h for x in ("step_count", "move_minutes_count", "calories_kcal", "distance_m")):
        return "fit"
    return None


def parse_csv(text: str, kind: str, limit: int) -> dict:
    headers, rows = read_csv(text)
    arts, lines = [], []
    for i, r in enumerate(rows):
        if len(arts) >= limit:
            break
        row = {headers[k]: (v or "").strip() for k, v in enumerate(r) if k < len(headers)}
        if not any(row.values()):
            continue
        loc = f"csv;row={i + 2}"
        if kind == "pay":
            ts = ts_of(_get(row, "time", "date", "transaction_time"))
            amt = _get(row, "amount", "total")
            m = re.search(r"(-?[\d,]+(?:\.\d+)?)", amt or "")
            cur = re.search(r"(₹|INR|USD|\$|EUR|€|GBP|£)", amt or "") or re.search(r"([A-Z]{3})", _get(row, "currency") or "")
            data = {"transaction_id": _get(row, "transaction_id"), "description": _get(row, "description"),
                    "counterparty": _get(row, "description", "merchant", "recipient"),
                    "product": _get(row, "product"), "instrument": _get(row, "payment_method"),
                    "status": _get(row, "status"), "amount": m.group(1).replace(",", "") if m else amt,
                    "currency": ({"₹": "INR", "$": "USD", "€": "EUR", "£": "GBP"}.get(cur.group(1), cur.group(1))
                                 if cur else None), "source": "Google Pay transactions CSV", "row": row}
            arts.append(art("payment.transaction", ts, f"Google Pay: {amt or ''} {clip(data['description'], 120)}",
                            data, loc, "Google Pay"))
        elif kind == "logins":
            ts = ts_of(_get(row, "activity_timestamp", "timestamp", "time", "date"))
            ip = _get(row, "ip_address", "ip")
            ua = _get(row, "user_agent_string", "user_agent")
            dev = _get(row, "device", "device_name", "device_type") or _ua_device(ua)
            data = {"ip": ip, "user_agent": ua, "device": dev, "country": _get(row, "activity_country", "country"),
                    "region": _get(row, "activity_region", "region"), "city": _get(row, "activity_city", "city"),
                    "service": _get(row, "product_name", "sub_product_name", "service"),
                    "activity_type": _get(row, "activity_type", "event", "type"), "gaia_id": _get(row, "gaia_id"),
                    "isp": _get(row, "isp"), "source": "Google Account access log CSV"}
            arts.append(art("account.login", ts, f"Account access from {ip or '?'} ({dev or ua or 'unknown device'})",
                            data, loc, "Google Account"))
        elif kind == "yt_comments":
            ts = ts_of(_get(row, "comment_create_timestamp", "timestamp", "created"))
            txt = _get(row, "comment_text", "text") or ""
            try:
                import json
                obj = json.loads(txt) if txt.startswith("{") else None
                if isinstance(obj, dict):
                    txt = " ".join(str(x.get("text", "")) for x in obj.get("takeoutSegments", []) if isinstance(x, dict)) \
                        or obj.get("text") or txt
            except ValueError:
                pass
            data = {"comment_id": _get(row, "comment_id"), "video_id": _get(row, "video_id"),
                    "channel_id": _get(row, "channel_id"), "parent_comment_id": _get(row, "parent_comment_id"),
                    "text": txt, "url": (f"https://www.youtube.com/watch?v={row['video_id']}" if row.get("video_id") else None)}
            arts.append(art("youtube.comment", ts, f"YouTube comment: {clip(txt, 160)}", data, loc, "YouTube"))
        elif kind == "yt_subscriptions":
            data = {"channel_id": _get(row, "channel_id"), "url": _get(row, "channel_url"),
                    "channel": _get(row, "channel_title")}
            arts.append(art("youtube.subscription", None, f"YouTube subscription: {data['channel'] or data['channel_id']}",
                            data, loc, "YouTube"))
        elif kind == "fit":
            ts = ts_of(_get(row, "date"))
            data = {k: v for k, v in row.items() if v}
            arts.append(art("fit.daily", ts, f"Google Fit {row.get('date')}: {row.get('step_count') or '-'} steps",
                            data, loc, "Google Fit"))
        lines.append(" | ".join(f"{k}: {v}" for k, v in row.items() if v))
    product = {"pay": "Google Pay", "logins": "Google Account", "yt_comments": "YouTube", "yt_subscriptions": "YouTube",
               "fit": "Google Fit"}[kind]
    return {"artifacts": arts, "text": f"Google Takeout · {product}\n" + "\n".join(lines),
            "meta": {"takeout_product": product, "takeout_kind": f"csv.{kind}", "rows": len(rows)}}


_UA = [("Android", r"Android ([\d.]+)"), ("iPhone", r"iPhone OS ([\d_]+)"), ("iPad", r"iPad"),
       ("Windows", r"Windows NT ([\d.]+)"), ("macOS", r"Mac OS X ([\d_]+)"), ("Linux", r"Linux"), ("ChromeOS", r"CrOS")]


def _ua_device(ua: str | None) -> str | None:
    if not ua:
        return None
    for name, rx in _UA:
        m = re.search(rx, ua)
        if m:
            ver = m.group(1).replace("_", ".") if m.groups() else ""
            mm = re.search(r";\s*([^;()]+?)\s+Build/", ua)
            return " ".join(x for x in (name, ver, f"({mm.group(1)})" if mm else "") if x)
    return clip(ua, 60)


# ------------------------------------------------------------------ Google Account HTML
_KV = re.compile(r"^\s*([^:：]{2,60})[:：]\s*(.+?)\s*$")


def subscriber_info(text_html: str, name: str) -> dict:
    """'<email>.SubscriberInfo.html': Name, e-mail, created on, recovery e-mail / SMS, ToS IP ..."""
    body = re.sub(r"(?i)<br\s*/?>|</(li|p|div|tr|h\d)>", "\n", text_html)
    pairs = []
    for line in _html.unescape(_TAG.sub(" ", body)).splitlines():
        line = " ".join(line.split())
        m = _KV.match(line)
        if m:
            pairs.append((m.group(1).strip(), m.group(2).strip()))
    fields = {}
    for k, v in pairs:
        fields.setdefault(k, v)
    if not fields:
        return {}
    created = None
    for k, v in fields.items():
        if re.search(r"created|बनाया", k, re.I):
            created = ts_of(v)
    emails = sorted(set(re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", " ".join(fields.values()))))
    ips = sorted(set(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){3,7}\b",
                                " ".join(fields.values()), re.I)))
    phones = sorted(set(re.findall(r"\+?\d[\d \-]{8,16}\d", " ".join(v for k, v in fields.items()
                                                                      if re.search(r"phone|sms|mobile|फ़ोन", k, re.I)))))
    a = art("account.info", created, f"Google Account subscriber info: {fields.get('Name') or (emails[0] if emails else name)}",
            {"fields": fields, "name": fields.get("Name") or fields.get("नाम"), "emails": emails, "phones": phones,
             "ips": ips, "created": iso(created), "source": name}, "subscriber-info", "Google Account")
    return {"artifacts": [a], "text": "Google Takeout · Google Account subscriber info\n" +
            "\n".join(f"{k}: {v}" for k, v in fields.items()),
            "meta": {"takeout_product": "Google Account", "takeout_kind": "account.subscriber"}}


def login_html(text_html: str, limit: int) -> dict | None:
    """Security / access-log HTML tables ('Activities - ...html', 'ChangeHistory'): any table row with an IP."""
    arts = []
    for i, tr in enumerate(re.findall(r"<tr[^>]*>(.*?)</tr>", text_html, re.S | re.I)):
        cells = [_txt(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)]
        line = " | ".join(cells)
        ip = re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", line)
        if not ip or len(arts) >= limit:
            continue
        ts = None
        for c in cells:
            ts = ts_of(c)
            if ts:
                break
        arts.append(art("account.login", ts, f"Account activity from {ip.group(0)}",
                        {"ip": ip.group(0), "row": cells, "source": "Google Account HTML table"},
                        f"html;tr={i + 1}", "Google Account"))
    if not arts:
        return None
    return {"artifacts": arts, "meta": {"takeout_product": "Google Account", "takeout_kind": "account.activity"}}


# ------------------------------------------------------------------ Keep
def is_keep(o) -> bool:
    return isinstance(o, dict) and ("textContent" in o or "listContent" in o) and \
        any(k in o for k in ("userEditedTimestampUsec", "createdTimestampUsec", "isTrashed", "isArchived"))


def keep(o: dict, name: str) -> dict:
    created = ts_of(o.get("createdTimestampUsec"))
    edited = ts_of(o.get("userEditedTimestampUsec"))
    items = [f"[{'x' if x.get('isChecked') else ' '}] {x.get('text', '')}" for x in o.get("listContent") or []
             if isinstance(x, dict)]
    body = (o.get("textContent") or "") + ("\n" + "\n".join(items) if items else "")
    labels = [x.get("name") for x in o.get("labels") or [] if isinstance(x, dict)]
    sharees = [x.get("email") for x in o.get("sharees") or [] if isinstance(x, dict) and x.get("email")]
    data = {"title": o.get("title"), "text": body, "labels": labels, "pinned": o.get("isPinned"),
            "archived": o.get("isArchived"), "trashed": o.get("isTrashed"), "color": o.get("color"),
            "created": iso(created), "edited": iso(edited), "sharees": sharees,
            "links": [x.get("url") for x in o.get("annotations") or [] if isinstance(x, dict) and x.get("url")],
            "attachments": [x.get("filePath") for x in o.get("attachments") or [] if isinstance(x, dict)]}
    a = art("note", created or edited, f"Keep note: {clip(o.get('title') or body, 160)}", data, "keep-note", "Keep")
    text = f"{o.get('title') or ''}\n\n{body}\n\nLabels: {', '.join(labels)}\nShared with: {', '.join(sharees)}"
    return {"artifacts": [a], "text": text, "doc_time": created or edited,
            "meta": {"takeout_product": "Keep", "takeout_kind": "keep.note", "title": o.get("title"),
                     "created": iso(created), "modified": iso(edited)}}


# ------------------------------------------------------------------ Maps saved places (GeoJSON)
def is_saved_places(o) -> bool:
    return isinstance(o, dict) and o.get("type") == "FeatureCollection" and isinstance(o.get("features"), list)


def saved_places(o: dict, limit: int) -> dict:
    arts, lines = [], []
    for i, f in enumerate(o.get("features") or []):
        if len(arts) >= limit or not isinstance(f, dict):
            continue
        pr = f.get("properties") or {}
        loc = pr.get("location") or pr.get("Location") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        pos = None
        if isinstance(coords, list) and len(coords) >= 2:
            pos = latlng({"latitude": coords[1], "longitude": coords[0]})
        if not pos and isinstance(loc, dict):
            pos = latlng(loc.get("Geo Coordinates") or {})
        name = loc.get("name") or loc.get("Business Name") or pr.get("Title") or pr.get("name")
        addr = loc.get("address") or loc.get("Address")
        ts = ts_of(pr.get("date") or pr.get("Published") or pr.get("Updated"))
        data = {"name": name, "address": addr, "url": pr.get("google_maps_url") or pr.get("Google Maps URL"),
                "comment": pr.get("Comment") or pr.get("comment"), "country_code": loc.get("country_code"),
                "updated": iso(ts_of(pr.get("Updated")))}
        if pos:
            data["lat"], data["lon"] = pos
        arts.append(art("maps.place", ts, f"Saved place: {name or addr or (pos and f'{pos[0]:.5f}, {pos[1]:.5f}')}",
                        data, f"saved-places;feature={i}", "Maps"))
        lines.append(f"{iso(ts) or '-'}  {name or ''}  {addr or ''}  {pos or ''}")
    return {"artifacts": arts, "text": "Google Takeout · Maps saved places\n" + "\n".join(lines),
            "meta": {"takeout_product": "Maps", "takeout_kind": "maps.saved"}}


# ------------------------------------------------------------------ Photos / Drive sidecars
def is_photo_sidecar(o) -> bool:
    return isinstance(o, dict) and any(k in o for k in ("photoTakenTime", "geoData", "geoDataExif")) and "title" in o


def photo_sidecar(o: dict, name: str) -> dict:
    taken, basis = parse_ts(o.get("photoTakenTime"))
    created = ts_of(o.get("creationTime"))
    geo = latlng(o.get("geoData") or {}) or None
    geo_exif = latlng(o.get("geoDataExif") or {}) or None
    target = o.get("title") or re.sub(r"(\.supplemental-metadata|\.supp[a-z-]*)?(\(\d+\))?\.json$", "", name)
    data = {"photo": target, "sidecar": name, "description": o.get("description"),
            "taken": iso(taken), "uploaded": iso(created), "views": o.get("imageViews"),
            "people": [p.get("name") for p in o.get("people") or [] if isinstance(p, dict) and p.get("name")],
            "url": o.get("url"), "origin": o.get("googlePhotosOrigin"), "favorited": o.get("favorited"),
            "trashed": o.get("trashed"), "archived": o.get("archived"),
            "app_source": ((o.get("appSource") or {}).get("androidPackageName") if isinstance(o.get("appSource"), dict) else None)}
    if geo:
        data["lat"], data["lon"] = geo
        data["altitude_m"] = (o.get("geoData") or {}).get("altitude")
    if geo_exif:
        data["exif_lat"], data["exif_lon"] = geo_exif
    a = art("photos.metadata", taken or created, f"Photos metadata for {target}", data, "photos-sidecar", "Google Photos")
    return {"artifacts": [a], "doc_time": taken,
            "text": f"Google Photos metadata: {target}\nTaken: {iso(taken)}\nPeople: {', '.join(data['people'])}\n"
                    f"Description: {o.get('description') or ''}\nGeo: {geo or '-'}",
            "meta": {"takeout_product": "Google Photos", "takeout_kind": "photos.sidecar", "sidecar_for": target}}


def is_album_meta(o) -> bool:
    return isinstance(o, dict) and "albumData" in o or (isinstance(o, dict) and {"title", "date", "access"} <= set(o))


def is_drive_meta(o) -> bool:
    return isinstance(o, dict) and any(k in o for k in ("owners", "permissions", "sharingUser", "sharing", "lastModifyingUser")) \
        and any(k in o for k in ("title", "name", "originalFilename"))


def drive_meta(o: dict, name: str) -> dict:
    owners = o.get("owners") or ([o["owner"]] if o.get("owner") else [])
    owner_s = [x.get("emailAddress") or x.get("displayName") if isinstance(x, dict) else str(x) for x in owners]
    perms = o.get("permissions") or o.get("sharing") or []
    shared = []
    for p in perms if isinstance(perms, list) else []:
        if isinstance(p, dict):
            shared.append({"who": p.get("emailAddress") or p.get("displayName") or p.get("domain") or p.get("type"),
                           "role": p.get("role"), "type": p.get("type")})
    mod = ts_of(o.get("modifiedTime") or o.get("modifiedDate") or o.get("modified"))
    created = ts_of(o.get("createdTime") or o.get("createdDate") or o.get("created"))
    target = o.get("title") or o.get("name") or o.get("originalFilename")
    data = {"file": target, "sidecar": name, "owners": owner_s, "shared_with": shared, "modified": iso(mod),
            "created": iso(created), "mime": o.get("mimeType"), "size": o.get("size") or o.get("fileSize"),
            "drive_id": o.get("id"), "last_modifying_user": (o.get("lastModifyingUser") or {}).get("emailAddress")
            if isinstance(o.get("lastModifyingUser"), dict) else None, "starred": o.get("starred"),
            "description": o.get("description")}
    a = art("drive.metadata", mod or created, f"Drive metadata for {target}", data, "drive-sidecar", "Drive")
    return {"artifacts": [a], "text": f"Google Drive metadata: {target}\nOwners: {', '.join(map(str, owner_s))}\n"
            f"Shared with: {', '.join(str(s['who']) for s in shared)}\nModified: {iso(mod)}",
            "meta": {"takeout_product": "Drive", "takeout_kind": "drive.sidecar", "sidecar_for": target}}


# ------------------------------------------------------------------ Hangouts / Google Chat
def is_hangouts(o) -> bool:
    return isinstance(o, dict) and isinstance(o.get("conversations"), list) and \
        (not o["conversations"] or isinstance(o["conversations"][0], dict) and
         ("conversation" in o["conversations"][0] or "events" in o["conversations"][0]))


def hangouts(o: dict, limit: int) -> dict:
    arts, comms, lines = [], [], []
    for ci, c in enumerate(o.get("conversations") or []):
        conv = (c.get("conversation") or {}).get("conversation") or c.get("conversation") or {}
        names = {}
        for p in conv.get("participant_data") or []:
            pid = ((p.get("id") or {}).get("gaia_id")) or ((p.get("id") or {}).get("chat_id"))
            names[pid] = p.get("fallback_name") or pid
        chat = conv.get("name") or ", ".join(sorted(str(v) for v in names.values())) or f"conversation {ci + 1}"
        parts = list(names.values())
        lines.append(f"=== Hangouts: {chat} ===")
        for ei, ev in enumerate(c.get("events") or []):
            if len(arts) >= limit:
                break
            sid = (ev.get("sender_id") or {}).get("gaia_id")
            sender = names.get(sid) or sid or "(unknown)"
            ts = ts_of(ev.get("timestamp"))
            segs = ((ev.get("chat_message") or {}).get("message_content") or {}).get("segment") or []
            text = "".join(s.get("text", "") for s in segs if isinstance(s, dict))
            att = ((ev.get("chat_message") or {}).get("message_content") or {}).get("attachment") or []
            if not text and not att:
                continue
            idx = len(arts)
            arts.append(art("chat.message", ts, f"{sender}: {clip(text, 120)}",
                            {"chat": chat, "sender": sender, "text": text, "ts": ts, "app": "Google Hangouts",
                             "chat_type": conv.get("type"), "attachments": len(att) or None},
                            f"hangouts;conv={ci};event={ei}", "Hangouts"))
            comm_fanout(comms, "chat", sender, parts, ts, idx, chat)
            lines.append(f"[{iso(ts)}] {sender}: {text}")
    return {"artifacts": arts, "comms": comms, "text": "\n".join(lines),
            "meta": {"takeout_product": "Hangouts", "takeout_kind": "hangouts", "messages": len(arts)}}


def is_google_chat(o) -> bool:
    if not (isinstance(o, dict) and isinstance(o.get("messages"), list)):
        return False
    m = next((x for x in o["messages"] if isinstance(x, dict)), None)
    return m is None or ("creator" in m and ("created_date" in m or "text" in m))


def google_chat(o: dict, name: str, limit: int) -> dict:
    msgs = [m for m in o.get("messages") or [] if isinstance(m, dict)]
    people = []
    for m in msgs:
        cr = m.get("creator") or {}
        who = cr.get("email") or cr.get("name")
        if who and who not in people:
            people.append(who)
    names = sorted({(m.get("creator") or {}).get("name") for m in msgs if (m.get("creator") or {}).get("name")})
    chat = o.get("name") or o.get("group_name") or ", ".join(names) or "Google Chat"
    arts, comms, lines = [], [], []
    for i, m in enumerate(msgs):
        if len(arts) >= limit:
            break
        cr = m.get("creator") or {}
        sender = cr.get("email") or cr.get("name") or "(unknown)"
        ts, basis = parse_ts(m.get("created_date") or m.get("updated_date"))
        text = m.get("text") or ""
        files = [a.get("export_name") or a.get("original_name") for a in m.get("attached_files") or []
                 if isinstance(a, dict)]
        idx = len(arts)
        arts.append(art("chat.message", ts, f"{cr.get('name') or sender}: {clip(text, 120)}",
                        {"chat": chat, "sender": sender, "sender_name": cr.get("name"), "text": text, "ts": ts,
                         "app": "Google Chat", "topic_id": m.get("topic_id"), "message_id": m.get("message_id"),
                         "attachments": files or None, "time_basis": basis or None}, f"google-chat;msg={i}",
                        "Google Chat"))
        comm_fanout(comms, "chat", sender, people, ts, idx, chat)
        lines.append(f"[{iso(ts)}] {cr.get('name') or sender}: {text}")
    return {"artifacts": arts, "comms": comms, "text": "\n".join(lines),
            "meta": {"takeout_product": "Google Chat", "takeout_kind": "google_chat", "messages": len(arts)}}


# ------------------------------------------------------------------ archive_browser.html
PRODUCT_NAMES = ["Access Log Activity", "Android Device Configuration Service", "Blogger", "Calendar", "Chrome",
                 "Contacts", "Discover", "Drive", "Fit", "Google Account", "Google Chat", "Google Pay", "Google Photos",
                 "Google Play Store", "Google Store", "Groups", "Hangouts", "Home App", "Keep", "Location History",
                 "Timeline", "Mail", "Maps", "Maps (your places)", "My Activity", "News", "Profile", "Saved",
                 "Search Contributions", "Tasks", "YouTube and YouTube Music", "Google Shopping", "Assistant",
                 "Google Business Profile", "Google Wallet", "Messages", "Gmail"]


def archive_browser(text_html: str, limit: int) -> dict:
    t = _txt(text_html)
    emails = sorted(set(e.lower() for e in re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", t)))
    found = []
    # product headings: <h1 class="data-folder-name">Chrome</h1> or service list items
    heads = [_txt(h) for h in re.findall(r"<h[1-3][^>]*>(.*?)</h[1-3]>", text_html, re.S | re.I)]
    for h in heads:
        if h and len(h) < 60 and h not in found and not re.search(r"takeout|archive|google data", h, re.I):
            found.append(h)
    for p in PRODUCT_NAMES:
        if p in t and p not in found:
            found.append(p)
    a = art("takeout.archive", None, f"Google Takeout archive index ({len(found)} products)",
            {"products": found[:200], "emails": emails[:20], "kind": "archive_browser"}, "archive_browser",
            "Takeout")
    return {"artifacts": [a], "meta": {"takeout_product": "Takeout", "takeout_kind": "archive_browser",
                                       "takeout_products": found[:200], "takeout_emails": emails[:20]}}
