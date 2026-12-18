"""Account data exports of social / messaging platforms (analyser/extract/parsers/socials).

``run(opener, name, size, ti, opts)`` is called by analyse() before the Takeout parsers. Objects are recognised by
CONTENT (keys, markup, binary headers) - exports are localised and renamed, so file names are at most a secondary
hint - and an analyse-result dict ``{text, meta, artifacts, comms, doc_time, status?}`` is returned, or None.
Large files (Meta message threads, X archives) are streamed.

Platforms / modules:
  meta       Facebook, Messenger, Instagram "Download your information" (JSON + HTML; mojibake repaired)
  whatsapp   WhatsApp account-information reports (in-app request, provider records) - HTML / text / JSON
  twitter    X / Twitter archive data/*.js (window.YTD.*)
  snapchat   Snapchat "My Data" json/*.json
  telegram   Telegram Desktop full export (account sections; chats via parsers/chats.py)
  imessage   Apple Messages chat.db / sms.db (called from analyse._sqlite via parse_sqlite())
  signal     Signal Android .backup (decrypted with the passphrase from the case password list), Signal Desktop
             config.json + SQLCipher db.sqlite (decrypted when the key is supplied)

Artifacts: chat.message (+ comms), contact, social.connection, account.login, account.device, social.account,
social.post, social.comment, social.search, social.group, social.record, media.gps (-> Locations page). Every
locator starts with ``socials:<platform>:`` and every data dict carries ``platform``.
"""
from __future__ import annotations

import json
from typing import Optional

HEAD = 64 * 1024
MAX_JSON = 512 * 1024 * 1024
TEXT_KINDS = {"json", "html", "htm", "txt", "js", "xml", ""}


def _head(opener, n: int = HEAD) -> bytes:
    with opener() as f:
        return f.read(n)


def detect(name: str, head: bytes, ext: str = "", size: int = 0, category: str = "") -> Optional[str]:
    from . import meta, signal, snapchat, telegram, twitter, whatsapp
    if not head:
        return None
    if signal.parse_header(head):
        return "signal_backup"
    if signal.is_desktop_db(name, head, size):
        return "signal_desktop_db"
    k = twitter.detect(head[:4096])
    if k:
        return k
    if ext not in TEXT_KINDS and category not in ("Data File", "Text", "Web Page", "Chat"):
        return None
    h = head.decode("utf-8", "replace").lstrip("\ufeff \t\r\n")
    hl = h.lower()
    if h[:1] in "{[":
        return (telegram.detect(hl) or meta.detect_json(hl) or snapchat.detect(hl) or whatsapp.detect_json(hl)
                or signal.detect_config(hl))
    if "<" in h[:4096]:
        return meta.detect_html(name, hl) or whatsapp.detect_text(hl)
    return whatsapp.detect_text(hl)


def candidate(ti) -> bool:
    """Cheap pre-filter: kinds worth reading a head for."""
    ext = getattr(ti, "ext", "") or ""
    cat = getattr(ti, "category", "") or ""
    return ext in TEXT_KINDS or cat in ("Data File", "Text", "Web Page", "Chat", "Unknown", "Encrypted")


def run(opener, name: str, size: int, ti, opts) -> Optional[dict]:
    if not candidate(ti):
        return None
    ext, cat = getattr(ti, "ext", "") or "", getattr(ti, "category", "") or ""
    texty = ext in TEXT_KINDS or cat in ("Data File", "Text", "Web Page", "Chat")
    kind = detect(name, _head(opener, HEAD if texty else 4096), ext, size or 0, cat)
    if cat == "Chat" and kind and kind != "tg_account":
        return None      # WhatsApp / Telegram chat exports keep their own parsers
    if not kind:
        return None
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    r = _dispatch(kind, opener, name, size, limit, list(getattr(opts, "passwords", None) or []))
    if r is None:
        return None
    m = r.setdefault("meta", {})
    m["social_export"] = kind
    m.setdefault("support_level", "full")
    m.setdefault("support_note", "Account data export parsed by the socials parser suite (records stored as "
                                 "artifacts).")
    return r


def _load(opener, limit: int = MAX_JSON):
    from ..takeout._common import load_json
    return load_json(opener, limit)


def _text(opener, limit: int = 64 * 1024 * 1024) -> str:
    from ..takeout import read_text
    return read_text(opener, limit)


def _dispatch(kind: str, opener, name: str, size: int, limit: int, passwords: list) -> Optional[dict]:
    from . import meta, signal, snapchat, telegram, twitter, whatsapp
    if kind == "signal_backup":
        return signal.parse_backup(opener, name, passwords, limit)
    if kind == "signal_desktop_db":
        return signal.parse_desktop_db(opener, name, passwords, limit)
    if kind.startswith("x:"):
        return twitter.parse(opener, kind[2:], name, limit)
    if kind == "meta_messages":
        hl = _head(opener).decode("utf-8", "replace").lower()
        plat, basis = meta.platform_of(hl)
        with opener() as f:
            r = meta.messages_json(f, plat, limit)
        r["meta"]["platform_basis"] = basis
        return r
    if kind in ("meta_html_messages", "meta_html_records"):
        text = _text(opener)
        plat, basis = meta.platform_of(text[:HEAD].lower())
        r = meta.messages_html(text, plat, limit) if kind == "meta_html_messages" else \
            meta.records_html(text, name, plat, limit)
        if r:
            r["meta"]["platform_basis"] = basis
        return r
    if kind == "wa_report":
        return whatsapp.parse_report(_text(opener), name, limit)
    obj = _load(opener)
    if obj is None:
        return None
    if kind in ("meta_records", "meta_posts"):
        plat, basis = meta.platform_of(json.dumps(obj, ensure_ascii=False)[:HEAD].lower())
        r = meta.records_json(obj, name, plat, limit) if kind == "meta_records" else \
            meta.posts_json(obj, name, plat, limit)
        if r:
            r["meta"]["platform_basis"] = basis
        return r
    if kind == "tg_account":
        return telegram.parse(obj, name, limit)
    if kind == "snap_chat":
        return snapchat.chats(obj, name, limit)
    if kind == "snap_snaps":
        return snapchat.chats(obj, name, limit, snaps=True)
    if kind == "snap_friends":
        return snapchat.friends(obj, name, limit)
    if kind == "snap_locations":
        return snapchat.locations(obj, name, limit)
    if kind == "snap_account":
        return snapchat.account(obj, name, limit)
    if kind == "wa_json":
        return whatsapp.parse_json(obj, name, limit)
    if kind == "signal_config":
        if not isinstance(obj, dict) or set(obj) - {"key", "encryptedKey", "safeStorageBackend",
                                                    "mediaPermissions", "mediaCameraPermissions"}:
            return None
        return signal.parse_config(obj, name)
    return None


def parse_sqlite(conn, tables: set, limit: int):
    """Hook for analyse._sqlite: (artifacts, comms, meta) for databases parsed here (Apple Messages), else None."""
    from . import imessage
    if imessage.is_chat_db(tables):
        return imessage.parse(conn, tables, limit)
    return None
