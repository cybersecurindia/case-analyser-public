"""Media-player history -> ``media.played`` artifacts (path / URL, time when recorded, player, provenance).

Files (registry MRUs are in analyser/extract/parsers/windows/media_mru.py):
  VLC     vlc-qt-interface.ini [RecentsMRL] list= (comma separated MRLs, most recent first), times= (resume positions
          in ms - a PLAYBACK POSITION, not a date); ml.xspf (media library playlist: location, title, duration);
          media library databases: libvlc medialibrary (tables Media + File; Android / desktop 'medialibrary.db',
          'vlc_media.db'), legacy Android 'media_table', iOS VLC MediaLibrary.sqlite (ZMLFILE)
  MPC-HC / MPC-BE   mpc-hc*.ini / mpc-be*.ini [Recent File List] File1..N (portable mode; installed copies use the
          registry)
  PotPlayer         PotPlayerMini*.ini / PotPlayer*.ini [RememberFiles] / [Playlist] (best effort: values that look
          like paths or URLs)
Times: only values the player recorded as times are used as artifact times. An MRU position is an order, not a time.
"""
from __future__ import annotations

import re
import urllib.parse
from typing import Optional

from .. import art
from ..os_common import iso, mac_abs, unix_any

T = "media.played"
INI_NAMES = re.compile(r"^(vlc-qt-interface\.ini|mpc-hc(64)?\.ini|mpc-be(64)?\.ini|potplayer(mini)?(64)?\.ini)$", re.I)
XSPF = re.compile(r"^ml\.xspf$|\.xspf$", re.I)


def _mrl(s: str) -> str:
    s = s.strip().strip('"')
    if s.lower().startswith("file://"):
        p = urllib.parse.unquote(s[7:])
        if re.match(r"^/[A-Za-z]:/", p):
            p = p[1:].replace("/", "\\")
        return p
    return urllib.parse.unquote(s) if "%" in s else s


def _rec(player: str, target: str, ts, data: dict, loc: str, source: str) -> dict:
    d = {"player": player, "target": target, "source": source, **{k: v for k, v in data.items() if v not in (None, "")}}
    title = f"{player}: {target}"
    return art(T, ts, title, d, loc)


def _ini_sections(text: str) -> dict:
    sec, out = None, {}
    for ln in text.splitlines():
        s = ln.strip()
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            sec = m.group(1)
            out.setdefault(sec, [])
            continue
        if sec is not None and "=" in s and not s.startswith(";"):
            k, v = s.split("=", 1)
            out[sec].append((k.strip(), v.strip()))
    return out


def _split_list(v: str) -> list[str]:
    """Qt string list: 'a, b, "c, d"' -> ['a', 'b', 'c, d']."""
    out, cur, q = [], "", False
    for ch in v:
        if ch == '"':
            q = not q
            continue
        if ch == "," and not q:
            out.append(cur.strip())
            cur = ""
            continue
        cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def parse_ini(text: str, name: str, mtime_note: Optional[str] = None) -> list[dict]:
    low = name.lower()
    secs = _ini_sections(text)
    out = []
    if low.startswith("vlc"):
        rec = dict(secs.get("RecentsMRL") or [])
        items = _split_list(rec.get("list", ""))
        times = _split_list(rec.get("times", ""))
        for i, mrl in enumerate(items):
            pos = times[i] if i < len(times) else None
            try:
                pos_s = round(int(pos) / 1000, 1) if pos not in (None, "") else None
            except ValueError:
                pos_s = None
            out.append(_rec("VLC", _mrl(mrl), None,
                            {"mrl": mrl, "mru_position": i + 1, "resume_position_s": pos_s,
                             "time_note": "VLC records no date for recent media; 'times' are resume positions "
                                          "(playback offsets), most recent first"},
                            f"ini:[RecentsMRL]list#{i + 1}", "vlc-qt-interface.ini"))
        return out
    player = "MPC-HC" if low.startswith("mpc-hc") else "MPC-BE" if low.startswith("mpc-be") else "PotPlayer"
    for sec, kv in secs.items():
        sl = sec.lower()
        if player.startswith("MPC") and sl == "recent file list":
            for k, v in sorted(kv, key=lambda x: int(re.sub(r"\D", "", x[0]) or 0)):
                if v:
                    out.append(_rec(player, _mrl(v), None, {"mru_entry": k, "mru_position": int(re.sub(r"\D", "", k) or 0)},
                                    f"ini:[{sec}]{k}", name))
        elif player == "PotPlayer" and sl in ("rememberfiles", "playlist", "recentfiles", "remember files"):
            for k, v in kv:
                for cand in (v.split("*")[0], k):
                    if re.match(r"^([A-Za-z]:\\|\\\\|/|[a-z]+://)", cand or ""):
                        out.append(_rec(player, _mrl(cand), None, {"entry": k, "value": v[:300],
                                                                   "support": "best effort"},
                                        f"ini:[{sec}]{k}", name))
                        break
    return out


def parse_xspf(text: str, name: str) -> list[dict]:
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(text.encode("utf-8") if isinstance(text, str) else text)
    except ET.ParseError:
        return []
    out = []
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    for i, tr in enumerate(root.iter(f"{ns}track")):
        loc = (tr.findtext(f"{ns}location") or "").strip()
        if not loc:
            continue
        dur = tr.findtext(f"{ns}duration")
        out.append(_rec("VLC", _mrl(loc), None,
                        {"mrl": loc, "title": (tr.findtext(f"{ns}title") or "").strip() or None,
                         "duration_s": round(int(dur) / 1000, 1) if dur and dur.isdigit() else None,
                         "list": "media library playlist (ml.xspf): listed, not necessarily played"},
                        f"xspf:track#{i + 1}", name))
    return out


# ============================================================================================ SQLite
def sqlite_kind(tables: set) -> Optional[str]:
    t = {x.lower() for x in tables}
    if {"media", "file"} <= t and ("folder" in t or "playlist" in t or "settings" in t):
        return "medialibrary"
    if "media_table" in t:
        return "vlc_android_legacy"
    if "zmlfile" in t:
        return "vlc_ios"
    return None


def _cols(conn, t):
    return {r[1].lower(): r[1] for r in conn.execute(f'PRAGMA table_info("{t}")')}


def parse_sqlite(conn, kind: str, name: str, limit: int = 200_000) -> list[dict]:
    out = []
    if kind == "medialibrary":
        mc, fc = _cols(conn, "Media"), _cols(conn, "File")
        mid = mc.get("id_media") or "rowid"
        fmid = fc.get("media_id")
        sel = [c for c in ("title", "filename", "duration", "play_count", "last_played_date", "real_last_played_date",
                           "insertion_date", "progress", "last_position", "last_time", "type") if c in mc]
        q = f"SELECT m.{mid}, {', '.join('m.' + mc[c] for c in sel)}{', f.' + fc['mrl'] if 'mrl' in fc else ''} " \
            f"FROM Media m" + (f" LEFT JOIN File f ON f.{fmid} = m.{mid}" if fmid and "mrl" in fc else "") + \
            f" ORDER BY m.{mid} LIMIT ?"
        for r in conn.execute(q, (limit,)):
            d = dict(zip(sel, r[1:1 + len(sel)]))
            mrl = r[1 + len(sel)] if len(r) > 1 + len(sel) else None
            played = unix_any(d.get("real_last_played_date") or d.get("last_played_date"))
            target = _mrl(mrl) if mrl else (d.get("filename") or d.get("title") or f"media {r[0]}")
            if not played and not d.get("play_count"):
                continue   # library entry never played
            out.append(_rec("VLC", target, played,
                            {"title": d.get("title"), "play_count": d.get("play_count"),
                             "last_played": iso(played), "added": iso(unix_any(d.get("insertion_date"))),
                             "duration_s": round(d["duration"] / 1000, 1) if isinstance(d.get("duration"), int)
                             and d["duration"] > 0 else None,
                             "progress": d.get("progress"), "time_basis": "last_played_date (unix, UTC)"},
                            f"table=Media;rowid={r[0]}", name))
    elif kind == "vlc_android_legacy":
        c = _cols(conn, "media_table")
        sel = [x for x in ("uri", "time", "length", "title", "type", "last_modified") if x in c]
        for i, r in enumerate(conn.execute(f"SELECT rowid, {', '.join(c[x] for x in sel)} FROM media_table "
                                           "ORDER BY rowid LIMIT ?", (limit,))):
            d = dict(zip(sel, r[1:]))
            if not d.get("uri"):
                continue
            out.append(_rec("VLC", _mrl(d["uri"]), None,
                            {"title": d.get("title"), "resume_position_s": round(d["time"] / 1000, 1)
                             if isinstance(d.get("time"), int) and d["time"] > 0 else None,
                             "file_modified": iso(unix_any(d.get("last_modified"))),
                             "list": "VLC media table: known media; a resume position > 0 indicates playback"},
                            f"table=media_table;rowid={r[0]}", name))
    elif kind == "vlc_ios":
        c = _cols(conn, "ZMLFILE")
        sel = [x for x in ("zurl", "ztitle", "zlastposition", "zduration", "zunread", "zlastaccessdate",
                           "zcreationdate") if x in c]
        for r in conn.execute(f"SELECT Z_PK, {', '.join(c[x] for x in sel)} FROM ZMLFILE ORDER BY Z_PK LIMIT ?",
                              (limit,)):
            d = dict(zip(sel, r[1:]))
            acc = mac_abs(d.get("zlastaccessdate"))
            unread = d.get("zunread")
            if not acc and unread not in (0, False) and not d.get("zlastposition"):
                continue
            out.append(_rec("VLC (iOS)", _mrl(d.get("zurl") or d.get("ztitle") or f"file {r[0]}"), acc,
                            {"title": d.get("ztitle"), "last_position_fraction": d.get("zlastposition"),
                             "unread": unread, "time_basis": "ZLASTACCESSDATE (Mac absolute time, UTC)" if acc else None},
                            f"table=ZMLFILE;Z_PK={r[0]}", name))
    return out
