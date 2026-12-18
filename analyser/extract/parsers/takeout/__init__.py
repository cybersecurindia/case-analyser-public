"""Google Takeout parser suite (analyser/extract/parsers/takeout).

``run(opener, name, size, ti, opts)`` is called by analyse() for JSON / HTML / CSV objects. It recognises Takeout
files by their STRUCTURE (keys, markup, CSV headers) — Takeout folder and file names are localised, so names are only
a secondary hint — and returns an analyse-result dict ``{text, meta, artifacts, comms, doc_time}`` or None when the
object is not a Takeout file. Large files (Records.json, MyActivity, Timeline) are streamed.

Modules: chrome (autofill, history, bookmarks, settings), autofill (classification + journey reconstruction),
activity (My Activity JSON/HTML), location (Records / Semantic / Timeline), products (Pay, Account, Keep, Maps,
YouTube, Drive, Photos, Hangouts / Google Chat, Fit, archive_browser).
"""
from __future__ import annotations

import re
from typing import Optional

HEAD = 64 * 1024
SMALL_JSON = 64 * 1024 * 1024      # whole-document parse limit for non-streamed Takeout JSON
TEXT_KINDS = {"json", "html", "csv", "txt", "tsv", ""}


def _head(opener) -> bytes:
    with opener() as f:
        return f.read(HEAD)


def read_text(opener, limit: int) -> str:
    with opener() as f:
        data = f.read(limit)
    from ...textutil import decode_bytes
    return decode_bytes(data)[0].lstrip("\ufeff")


def detect(name: str, head: bytes, ext: str = "") -> Optional[str]:
    """Takeout kind of an object from its name and first 64 KiB, or None."""
    low = (name or "").lower()
    h = head.decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
    hl = h[:HEAD].lower()
    if not h:
        return None
    c0 = h[:1]
    if c0 in "{[":
        if '"browser history"' in hl:
            return "chrome_history"
        if c0 == "{" and re.search(r'"(autofill|autofill profile|contact info|credit cards|masked credit cards)"\s*:', hl):
            return "chrome_autofill"
        if '"latitudee7"' in hl and '"locations"' in hl:
            return "records"
        if '"timelineobjects"' in hl:
            return "semantic"
        if '"semanticsegments"' in hl or '"rawsignals"' in hl or '"userlocationprofile"' in hl:
            return "timeline"
        if c0 == "[" and '"starttime"' in hl and re.search(r'"(visit|activity|timelinepath)"\s*:', hl):
            return "timeline_ios"
        if c0 == "[" and '"header"' in hl and '"time"' in hl and ('"title"' in hl or '"products"' in hl):
            return "activity_json"
        if c0 == "[" and h.strip() in ("[]", "[ ]") and re.search(r"activity|history|गतिविधि", low):
            return "activity_json"
        if '"phototakentime"' in hl or '"geodata"' in hl:
            return "photo"
        if ('"textcontent"' in hl or '"listcontent"' in hl) and ("timestampusec" in hl or '"istrashed"' in hl):
            return "keep"
        if '"featurecollection"' in hl:
            return "saved_places"
        if '"conversations"' in hl and ('"participant_data"' in hl or '"conversation_id"' in hl or '"events"' in hl):
            return "hangouts"
        if '"messages"' in hl and '"creator"' in hl:
            return "google_chat"
        if re.search(r'"(extensions|search engines|device info|reading list|dictionary|custom dictionary)"\s*:', hl):
            return "chrome_settings"
        if re.search(r'"(owners|permissions|lastmodifyinguser|sharinguser)"\s*:', hl) and \
                re.search(r'"(title|name|originalfilename)"\s*:', hl):
            return "drive"
        return None
    if "<" in h[:2048]:
        if "netscape-bookmark-file" in hl:
            return "bookmarks"
        if "archive_browser" in low:
            return "archive_browser"
        if "outer-cell" in hl and "mdl-" in hl:
            return "activity_html"
        if "subscriberinfo" in low or ("account recovery" in hl and "@" in hl) or "terms of service ip" in hl:
            return "subscriber"
        if re.search(r"activities|changehistory|access log|login|security", low) and \
                re.search(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", h):
            return "login_html"
        return None
    if ext in ("csv", "tsv") or low.endswith((".csv", ".tsv")):
        from .products import _norm, csv_kind
        first = h.splitlines()[0] if h else ""
        delim = max(",;\t", key=first.count)
        return ("csv:" + k) if (k := csv_kind([_norm(x.strip('"')) for x in first.split(delim)])) else None
    return None


def run(opener, name: str, size: int, ti, opts) -> Optional[dict]:
    ext = getattr(ti, "ext", "") or ""
    if ext not in TEXT_KINDS and getattr(ti, "category", "") not in ("Data File", "Text", "Web Page"):
        return None
    if getattr(ti, "category", "") == "Chat":
        return None   # Telegram / WhatsApp exports have their own parsers
    kind = detect(name, _head(opener), ext)
    if not kind:
        return None
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    r = _dispatch(kind, opener, name, size, limit)
    if r is None:
        return None
    r.setdefault("meta", {})
    r["meta"]["google_takeout"] = kind
    r["meta"].setdefault("support_level", "full")
    r["meta"].setdefault("support_note", "Google Takeout file parsed by the Takeout parser suite "
                                          "(records stored as artifacts).")
    return r


def _dispatch(kind: str, opener, name: str, size: int, limit: int) -> Optional[dict]:
    from . import activity, chrome, location, products
    from ._common import load_json
    if kind == "chrome_history":
        from ._common import iter_json
        with opener() as f:
            items = (v for k, v, el in iter_json(f) if el and isinstance(v, dict))
            arts, lines, n = chrome.history_items(items, limit)
        return {"artifacts": arts, "text": "Google Takeout · Chrome browser history (synced)\n" + "\n".join(lines),
                "meta": {"takeout_product": "Chrome", "takeout_kind": "chrome.history", "history_entries": n}}
    if kind in ("records", "semantic", "timeline", "timeline_ios"):
        with opener() as f:
            return location.parse_stream(f, kind, limit)
    if kind == "activity_json":
        with opener() as f:
            return activity.parse_json_stream(f, limit)
    if kind == "activity_html":
        with opener() as f:
            return activity.parse_html_stream(f, limit)
    if kind.startswith("csv:"):
        return products.parse_csv(read_text(opener, SMALL_JSON), kind[4:], limit)
    if kind in ("bookmarks", "archive_browser", "subscriber", "login_html"):
        text = read_text(opener, SMALL_JSON)
        if kind == "bookmarks":
            return chrome.bookmarks(text, limit)
        if kind == "archive_browser":
            r = products.archive_browser(text, limit)
            r["text"] = products._txt(text)
            return r
        if kind == "subscriber":
            return products.subscriber_info(text, name) or None
        r = products.login_html(text, limit)
        if r:
            r["text"] = products._txt(text)
        return r
    obj = load_json(opener, SMALL_JSON)
    if obj is None:
        return None
    if kind == "chrome_autofill" and chrome.is_autofill(obj):
        return chrome.autofill(obj, limit)
    if kind == "chrome_settings" and chrome.is_settings(obj):
        return chrome.settings(obj, name, limit)
    if kind == "photo" and products.is_photo_sidecar(obj):
        return products.photo_sidecar(obj, name)
    if kind == "keep" and products.is_keep(obj):
        return products.keep(obj, name)
    if kind == "saved_places" and products.is_saved_places(obj):
        return products.saved_places(obj, limit)
    if kind == "hangouts" and products.is_hangouts(obj):
        return products.hangouts(obj, limit)
    if kind == "google_chat" and products.is_google_chat(obj):
        return products.google_chat(obj, name, limit)
    if kind == "drive" and products.is_drive_meta(obj):
        return products.drive_meta(obj, name)
    return None
