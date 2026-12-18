"""Shared helpers for the account-data-export parsers (analyser/extract/parsers/socials).

Every artifact carries ``data.platform`` (canonical platform name) and a locator beginning with
``socials:<platform-slug>:`` so the Socials feature (analyser/features/socials.py) can find and group them.
Timestamps re-use the Takeout helpers (number-of-unknown-unit, ISO and human dates, streaming JSON).
"""
from __future__ import annotations

import re
from typing import Optional

from .. import art as _art
from .. import comm_fanout  # noqa: F401  (re-exported for the platform modules)
from ..takeout._common import clip, iso, iter_json, latlng, num_ts, parse_ts, ts_of  # noqa: F401

SLUG = {"Facebook": "facebook", "Instagram": "instagram", "Meta": "meta", "WhatsApp": "whatsapp", "X": "x",
        "Snapchat": "snapchat", "Telegram": "telegram", "iMessage": "imessage", "Signal": "signal"}

IP_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b"
                   r"|(?<![\w:])(?:[0-9a-fA-F]{0,4}:){2,7}[0-9a-fA-F]{0,4}(?![\w:])")
UA_RE = re.compile(r"(?i)mozilla/|dalvik/|okhttp|cfnetwork|\b(?:android|iphone|ipad|windows nt|macintosh)\b|"
                   r"instagram \d|fban/|fbav/")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"^\+?[\d][\d \-().]{6,}\d$")


def art(type_: str, ts, title: str, data: dict, locator: str, platform: str) -> dict:
    data = {"platform": platform, **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ts, title, data, f"socials:{SLUG.get(platform, platform.lower())}:{locator}")


# ------------------------------------------------------------------ mojibake (Meta exports)
_MOJI_HINT = re.compile("[\u00c2-\u00f4][\u0080-\u00bf]")


def fix_mojibake(s: str) -> str:
    """Meta "Download your information" JSON writes each UTF-8 byte as a separate \\u00XX escape (UTF-8 bytes read
    as Latin-1). Standard repair: when every character is < U+0100 and the Latin-1 bytes are valid UTF-8, decode them
    as UTF-8. Text that is already correct (contains characters above U+00FF, or is not valid UTF-8) is unchanged."""
    if not s or not isinstance(s, str) or not _MOJI_HINT.search(s):
        return s
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def fix_tree(o):
    """fix_mojibake applied to every string (keys included) of a decoded JSON value."""
    if isinstance(o, str):
        return fix_mojibake(o)
    if isinstance(o, list):
        return [fix_tree(x) for x in o]
    if isinstance(o, dict):
        return {fix_mojibake(k) if isinstance(k, str) else k: fix_tree(v) for k, v in o.items()}
    return o


# ------------------------------------------------------------------ small helpers
def first(d: dict, *keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) not in (None, "", [], {}):
            return d[k]
    return default


def is_ip(v) -> bool:
    if not isinstance(v, str) or not v.strip() or len(v) > 45:
        return False
    import ipaddress
    try:
        ipaddress.ip_address(v.strip().strip("[]"))
        return True
    except ValueError:
        return False


def is_ua(v) -> bool:
    return isinstance(v, str) and len(v) > 12 and bool(UA_RE.search(v))


def ts_utc(v) -> Optional[float]:
    return ts_of(v)


def msg_art(platform: str, chat: str, sender: str, text: str, ts, locator: str, **extra) -> dict:
    data = {"chat": chat, "sender": sender or "(unknown)", "text": text or "", "ts": ts, "app": platform, **extra}
    if ts is not None and "time_basis" not in data:
        data["time_basis"] = "utc"
    body = (text or "").replace("\n", " ")
    if not body and extra.get("attachments"):
        body = "[attachment] " + ", ".join(str(a) for a in extra["attachments"][:3])
    return art("chat.message", ts, f"{sender or '?'}: {body[:120]}", data, locator, platform)


def result(platform: str, kind: str, arts: list, comms: list | None = None, lines: list | None = None,
           meta: dict | None = None, **extra) -> dict:
    ts = [a["ts"] for a in arts if a.get("ts")]
    m = {"social_platform": platform, "social_kind": kind, "records": len(arts), **(meta or {})}
    if ts:
        m["first_record"], m["last_record"] = iso(min(ts)), iso(max(ts))
    r = {"artifacts": arts, "comms": comms or [], "meta": m,
         "text": f"{platform} account data export · {kind}\n" + "\n".join(lines or [])}
    if ts:
        r["doc_time"] = min(ts)
    r.update(extra)
    return r
