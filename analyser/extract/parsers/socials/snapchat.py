"""Snapchat "My Data" (``json/*.json``).

Recognised by structure:
* chat_history.json — old layout ``{"Received Saved Chat History": [{"From", "Media Type", "Created", "Text"}],
  "Sent Saved Chat History": [{"To", ...}]}`` and the 2023+ layout keyed by conversation
  ``{"<friend>": [{"From", "Media Type", "Created", "Content", "Conversation Title", "IsSender",
  "Created(microseconds)"}]}``;
* snap_history.json — the same shapes for snaps (no content: media type only);
* friends.json — ``{"Friends": [{"Username", "Display Name", "Creation Timestamp", ...}], "Blocked Users", ...}``;
* location_history.json — ``{"Location History": [{"Time", "Latitude, Longitude"}], "Frequent Locations", ...}``;
* login_history.json / account.json — ``{"Login History": [{"IP", "Country", "Created", "Status", "Device"}]}``,
  ``{"Basic Information": {"Username", "Name", "Creation Date", "Registration IP", ...}, "Device History": ...}``.
Times end in "UTC" and are converted as such.
"""
from __future__ import annotations

import re
from typing import Optional

from ._common import art, comm_fanout, is_ip, latlng, msg_art, num_ts, parse_ts, result

PLATFORM = "Snapchat"
CHAT_KEYS = ("received saved chat history", "sent saved chat history", "received chat history", "sent chat history")
SNAP_KEYS = ("received snap history", "sent snap history")


def detect(hl: str) -> Optional[str]:
    if re.search(r'"(received|sent) (saved )?chat history"', hl) or \
            ('"media type"' in hl and '"created"' in hl and ('"content"' in hl or '"conversation title"' in hl
                                                            or '"issender"' in hl)):
        return "snap_chat"
    if re.search(r'"(received|sent) snap history"', hl) or ('"media type"' in hl and '"created"' in hl):
        return "snap_snaps"
    if re.search(r'"(friends|friend requests sent|blocked users|deleted friends)"\s*:', hl) and \
            ('"username"' in hl or '"display name"' in hl):
        return "snap_friends"
    if '"location history"' in hl and ("latitude, longitude" in hl or '"latitude"' in hl):
        return "snap_locations"
    if re.search(r'"(login history|basic information|device history|registration ip)"', hl):
        return "snap_account"
    return None


def _t(v):
    return parse_ts(v)


def chats(obj, name: str, limit: int, snaps: bool = False) -> Optional[dict]:
    if not isinstance(obj, dict):
        return None
    arts, comms, lines = [], [], []
    owner = "(account owner)"
    for key, recs in obj.items():
        if not isinstance(recs, list):
            continue
        kl = key.lower()
        old = kl in CHAT_KEYS or kl in SNAP_KEYS
        for i, r in enumerate(recs):
            if len(arts) >= limit or not isinstance(r, dict):
                continue
            ts, basis = _t(r.get("Created"))
            if r.get("Created(microseconds)"):
                ts = num_ts(r["Created(microseconds)"]) or ts
            if old:
                sent = kl.startswith("sent")
                other = r.get("To") if sent else r.get("From")
                sender = owner if sent else other
            else:
                other = key
                is_sender = r.get("IsSender")
                sender = owner if is_sender is True or str(is_sender).lower() == "true" else (r.get("From") or key)
            chat = r.get("Conversation Title") or other or "(unknown)"
            text = r.get("Content") if r.get("Content") is not None else r.get("Text")
            media = r.get("Media Type")
            body = text if isinstance(text, str) and text else ("" if not snaps else "")
            extra = {"media_type": media, "time_basis": basis or None, "ts_raw": r.get("Created"),
                     "snap": True if snaps else None,
                     "saved": True if "saved" in kl else None,
                     "chat_type": "group" if r.get("Conversation Title") else "direct"}
            if not body and media and media.upper() != "TEXT":
                body = f"[{media}]"
            idx = len(arts)
            arts.append(msg_art(PLATFORM, chat, sender, body, ts, f"{'snaps' if snaps else 'chat'}:{key};n={i}",
                                **extra))
            comm_fanout(comms, "chat", sender, [owner, other], ts, idx, chat)
            lines.append(f"{r.get('Created')} {sender} -> {chat}: {body}")
    if not arts:
        return None
    return result(PLATFORM, "snap history" if snaps else "chat history", arts, comms, lines)


def friends(obj, name: str, limit: int) -> Optional[dict]:
    if not isinstance(obj, dict):
        return None
    arts = []
    for key, recs in obj.items():
        if not isinstance(recs, list):
            continue
        for i, r in enumerate(recs):
            if len(arts) >= limit or not isinstance(r, dict):
                continue
            ts, basis = _t(r.get("Creation Timestamp") or r.get("Created"))
            u = r.get("Username")
            arts.append(art("social.connection", ts, f"{key}: {u} ({r.get('Display Name') or ''})",
                            {"relation": key, "name": r.get("Display Name") or u, "username": u,
                             "source_added": r.get("Source"), "modified": r.get("Last Modified Timestamp"),
                             "time_basis": basis}, f"friends:{key};n={i}", PLATFORM))
    if not arts:
        return None
    return result(PLATFORM, "friends", arts, None, [a["title"] for a in arts])


_LL = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:±\s*[\d.]+\s*\w*)?\s*,\s*([+-]?\d+(?:\.\d+)?)")


def locations(obj, name: str, limit: int) -> Optional[dict]:
    if not isinstance(obj, dict):
        return None
    arts = []
    for key, recs in obj.items():
        if not isinstance(recs, list):
            continue
        for i, r in enumerate(recs):
            if len(arts) >= limit or not isinstance(r, dict):
                continue
            ll = None
            for k, v in r.items():
                if "latitude" in k.lower() and isinstance(v, str):
                    m = _LL.search(v)
                    if m:
                        ll = latlng({"lat": m.group(1), "lon": m.group(2)})
            ll = ll or latlng(r)
            if not ll:
                continue
            ts, basis = _t(r.get("Time") or r.get("Date"))
            acc = re.search(r"±\s*([\d.]+)", str(r.get("Latitude, Longitude") or ""))
            arts.append(art("media.gps", ts, f"Snapchat location ({key})",
                            {"lat": ll[0], "lon": ll[1], "accuracy_m": float(acc.group(1)) if acc else None,
                             "source": key, "time_basis": basis}, f"locations:{key};n={i}", PLATFORM))
    if not arts:
        return None
    return result(PLATFORM, "location history", arts, None, [f"{a['ts']} {a['data']['lat']},{a['data']['lon']}"
                                                              for a in arts])


def account(obj, name: str, limit: int) -> Optional[dict]:
    if not isinstance(obj, dict):
        return None
    arts, lines = [], []
    bi = obj.get("Basic Information")
    if isinstance(bi, dict):
        ts, _b = _t(bi.get("Creation Date"))
        arts.append(art("social.account", ts, f"Snapchat account {bi.get('Username')}",
                        {"username": bi.get("Username"), "name": bi.get("Name"), "registration_ip":
                         bi.get("Registration IP"), "country": bi.get("Country"), "registered": bi.get("Creation Date"),
                         "phone": (obj.get("Phone Number") or {}).get("Phone Number") if isinstance(
                             obj.get("Phone Number"), dict) else None,
                         "email": (obj.get("Email") or {}).get("Email") if isinstance(obj.get("Email"), dict) else None,
                         "source": "account.json"}, "account", PLATFORM))
        if is_ip(str(bi.get("Registration IP") or "")):
            arts.append(art("account.login", ts, f"Snapchat registration IP {bi['Registration IP']}",
                            {"ip": bi["Registration IP"], "action": "registration"}, "account;registration", PLATFORM))
    for key, recs in obj.items():
        if not isinstance(recs, list):
            continue
        for i, r in enumerate(recs):
            if len(arts) >= limit or not isinstance(r, dict):
                continue
            ts, basis = _t(r.get("Created") or r.get("Start Time") or r.get("Date"))
            ip = r.get("IP")
            if ip or "login" in key.lower():
                arts.append(art("account.login", ts, f"Snapchat {key} {ip or ''}",
                                {"ip": ip, "country": r.get("Country"), "status": r.get("Status"),
                                 "device": r.get("Device"), "action": key, "time_basis": basis},
                                f"account:{key};n={i}", PLATFORM))
            elif "device" in key.lower():
                arts.append(art("account.device", ts, f"Snapchat device {r.get('Make') or ''} {r.get('Model Name') or r.get('Model') or ''}",
                                {"device": " ".join(str(r.get(k)) for k in ("Make", "Model ID", "Model Name", "Model")
                                                    if r.get(k)), "user_agent": r.get("User Agent"),
                                 "time_basis": basis}, f"account:{key};n={i}", PLATFORM))
    if not arts:
        return None
    lines = [a["title"] for a in arts]
    return result(PLATFORM, "account", arts, None, lines)
