"""Rule-driven line-log engine shared by the per-app remote-access parsers.

A ``Profile`` says how to read one vendor log: how a line's timestamp is written (and its time basis), and a list of
``Rule``s. Each rule is a regex on the message part of a line with a ``kind``:

  start  a session begins (closes any session still open without an end time - its end stays ABSENT)
  info   adds facts (remote id / ip / auth ...) to the open session; with ``opens=True`` it starts one when none is open
  end    the open session ends
  xfer   one file transfer (path / name from the match or from the paths found in the message)
  tool   facts about the local installation (own ID, version) -> one remote.tool summary per file

Named groups understood: rid, ip, port, name, user, auth, lid, ver, path, src, dst, dir (folder), count, size, os.
Rule attributes give fixed values (direction, xdir, status, method, session_type). Nothing that the line does not
say is filled in.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from ..windows._common import Capped
from ._base import (IP_RX, T, base_name, duration, find_paths, generic_time, looks_like_file, rart, session_key,
                    user_of)


@dataclass
class Rule:
    rx: re.Pattern
    kind: str
    direction: Optional[str] = None       # session direction for start/info
    xdir: Optional[str] = None            # transfer direction
    status: Optional[str] = None
    method: Optional[str] = None
    session_type: Optional[str] = None
    opens: bool = False
    note: Optional[str] = None
    auth: Optional[str] = None            # fixed auth value for start/info rules


def R(pattern: str, kind: str, **kw) -> Rule:
    return Rule(re.compile(pattern, re.I), kind, **kw)


@dataclass
class Profile:
    app: str
    basis: str = "local:unknown"                 # basis of times written WITHOUT an explicit offset
    line_rx: Optional[re.Pattern] = None         # groups: t (time), tz?, msg  - when None, generic_time() is used
    time_fmt: str = "%Y-%m-%d %H:%M:%S"
    rules: list = field(default_factory=list)
    generic_xfer: bool = True                    # also catch "file ... <absolute path>" lines no rule claims
    confidence: str = "medium"                   # parser confidence for this app's format (documented)
    basis_note: Optional[str] = None
    time_basis_assumed: bool = False
    decode_line: Optional[Callable[[str], str]] = None
    scan_ids: bool = False                       # start/info lines: take an IP / 'ID nnn' from the message too


GENERIC_XFER = re.compile(r"\b(?:file|files|upload\w*|download\w*|transfer\w*|send(?:ing)?|sent|receiv\w*|copy|"
                          r"copied|paste\w*)\b", re.I)
GENERIC_IN = re.compile(r"\b(?:download\w*|receiv\w*|incoming|written|write|saved?|paste\w*)\b", re.I)
GENERIC_OUT = re.compile(r"\b(?:upload\w*|send(?:ing)?|sent|outgoing|read(?:ing)?)\b", re.I)


def _time(p: Profile, line: str) -> tuple[Optional[T], str]:
    if p.line_rx is not None:
        m = p.line_rx.match(line)
        if not m:
            return None, ""
        from ._base import mk_time
        g = m.groupdict()
        t = mk_time(re.sub(r"[.,]\d+$", "", g["t"]).replace("T", " "), p.time_fmt, p.basis, g.get("tz"))
        return t, g.get("msg") or ""
    t, end = generic_time(line, p.basis)
    if t is None:
        return None, ""
    return t, line[end:].strip(" \t-:|]")


def run(p: Profile, text: str, name: str, path: str, platform: str, limit: int) -> dict:
    """Parse a whole log text. Returns {artifacts, meta, entities, stats}."""
    arts = Capped(limit)
    ips: list[str] = []
    cur: Optional[dict] = None
    tool: dict = {}
    n_sess = n_xfer = 0
    first: Optional[T] = None
    last: Optional[T] = None
    common = {"app": p.app, "platform": platform, "source": "log", "log_path": path or name,
              "parser_confidence": p.confidence}
    if p.time_basis_assumed:
        common["time_basis_assumed"] = True
    if p.basis_note:
        common["time_basis_note"] = p.basis_note

    def close(s: Optional[dict]) -> None:
        nonlocal n_sess
        if not s:
            return
        st: T = s.pop("_start")
        en: Optional[T] = s.pop("_end", None)
        d = dict(common, **s)
        d.update(start_ts=st.iso, start_recorded=st.recorded, time_basis=st.basis)
        d.setdefault("session_key", session_key(p.app, d.get("remote_id") or d.get("remote_ip"), st))
        if en is not None:
            d.update(end_ts=en.iso, end_recorded=en.recorded, duration_s=duration(st, en))
        who = d.get("remote_id") or d.get("remote_ip") or d.get("remote_name") or "?"
        title = f"{p.app} {d.get('direction', 'unknown')} session: {who}"
        if d.get("remote_ip") and d.get("remote_ip") != who:
            title += f" ({d['remote_ip']})"
        if arts.add(rart("remote.session", st.epoch, title, d, p.app, name, d["line"])) is not None:
            n_sess += 1

    for i, raw in enumerate(text.splitlines()):
        line = p.decode_line(raw) if p.decode_line else raw
        if not line.strip():
            continue
        t, msg = _time(p, line)
        if t is None or not msg:
            continue
        first = first or t
        last = t
        claimed = False
        for rule in p.rules:
            m = rule.rx.search(msg)
            if not m:
                continue
            g = {k: (v.strip() if isinstance(v, str) else v) for k, v in m.groupdict().items() if v}
            if g.get("ip"):
                g["ip"] = _norm_ip(g["ip"])
            if p.scan_ids and rule.kind in ("start", "info", "end"):
                if not g.get("ip") and ip_in(msg):
                    g["ip"] = ip_in(msg)
                mi = _ID_RX.search(msg)
                if mi and not g.get("rid"):
                    g["rid"] = re.sub(r"[\s-]", "", mi.group(1))
            if rule.auth and not g.get("auth"):
                g["auth"] = rule.auth
            if g.get("ip"):
                ips.append(g["ip"])
            if rule.kind == "tool":
                if g.get("lid"):
                    tool.setdefault("local_id", g["lid"])
                if g.get("ver"):
                    tool.setdefault("version", g["ver"])
                claimed = True
                break
            if rule.kind == "start" or (rule.kind == "info" and rule.opens and cur is None):
                close(cur)
                cur = {"_start": t, "line": i + 1, "raw_line": raw.strip()[:1000],
                       "direction": rule.direction or "unknown"}
                if rule.session_type:
                    cur["session_type"] = rule.session_type
                _fill(cur, g, rule)
                claimed = True
                break
            if rule.kind == "info":
                if cur is not None:
                    _fill(cur, g, rule)
                claimed = True
                break
            if rule.kind == "end":
                if cur is not None:
                    cur["_end"] = t
                    _fill(cur, g, rule)
                    close(cur)
                    cur = None
                claimed = True
                break
            if rule.kind == "xfer":
                n_xfer += _xfer(arts, p, common, cur, t, g, rule, msg, raw, name, i + 1)
                claimed = True
                break
        if not claimed and p.generic_xfer and GENERIC_XFER.search(msg):
            paths = [x for x in find_paths(msg) if looks_like_file(x)]
            if paths:
                xd = "to_this_device" if GENERIC_IN.search(msg) and not GENERIC_OUT.search(msg) else \
                    "from_this_device" if GENERIC_OUT.search(msg) and not GENERIC_IN.search(msg) else "unknown"
                rule = Rule(GENERIC_XFER, "xfer", xdir=xd, note="generic: file keyword + absolute path in a "
                                                              "log line (direction from verbs; verify)")
                n_xfer += _xfer(arts, p, common, cur, t, {"path": paths[0]}, rule, msg, raw, name, i + 1)
    close(cur)
    if tool or n_sess or n_xfer:
        d = dict(common, kind="log_evidence", install_evidence=path or name, user=user_of(path), **tool,
                 sessions_in_log=n_sess, transfers_in_log=n_xfer,
                 first_entry=first.iso if first else None, last_entry=last.iso if last else None,
                 time_basis=first.basis if first else None)
        d.pop("source", None)
        d["source"] = "log"
        arts.add(rart("remote.tool", last.epoch if last else None,
                      f"{p.app} present (log {base_name(name)})" + (f", ID {tool['local_id']}" if tool.get("local_id")
                                                                   else ""), d, p.app, name, "tool"))
    return {"artifacts": arts.items, "entities": [("ip", x, x) for x in dict.fromkeys(ips)],
            "stats": {"sessions": n_sess, "transfers": n_xfer, "dropped": arts.dropped}}


def _fill(s: dict, g: dict, rule: Rule) -> None:
    for k, dk in (("rid", "remote_id"), ("ip", "remote_ip"), ("port", "remote_port"), ("name", "remote_name"),
                  ("user", "user"), ("auth", "auth"), ("lid", "local_id"), ("os", "remote_os"),
                  ("ver", "remote_version")):
        if g.get(k) and not s.get(dk):
            s[dk] = g[k]
    if rule.direction and s.get("direction") in (None, "unknown"):
        s["direction"] = rule.direction
    if rule.session_type and not s.get("session_type"):
        s["session_type"] = rule.session_type


def _unesc(v: Optional[str]) -> Optional[str]:
    """JSON-escaped Windows paths ('C:\\\\Users\\\\x') as written by some loggers -> 'C:\\Users\\x'."""
    if v and re.match(r"^[A-Za-z]:\\\\", v):
        return v.replace("\\\\", "\\")
    return v


def _xfer(arts, p: Profile, common: dict, cur: Optional[dict], t: T, g: dict, rule: Rule, msg: str, raw: str,
          name: str, line: int) -> int:
    src, dst, pth, folder = (_unesc(g.get(k)) for k in ("src", "dst", "path", "dir"))
    if not (src or dst or pth or folder):
        paths = find_paths(msg)
        if paths:
            pth = paths[0]
    d = dict(common, direction=rule.xdir or "unknown", ts=t.iso, ts_recorded=t.recorded, time_basis=t.basis,
             status=rule.status or "unknown", method=rule.method, raw_line=raw.strip()[:1000], line=line,
             inferred=False, inference_rule=rule.note)
    if src:
        d["src_path"] = src
    if dst:
        d["dst_path"] = dst
    if pth:
        if d["direction"] == "to_this_device":
            d.setdefault("dst_path", pth)
        elif d["direction"] == "from_this_device":
            d.setdefault("src_path", pth)
        else:
            d["path"] = pth
    fname = g.get("fname") or base_name(pth or src or dst or "") if (pth or src or dst or g.get("fname")) else None
    if fname and (looks_like_file(fname) or g.get("fname")):
        d["file_name"] = fname
    if folder:
        d["folder"] = folder
        d["scope"] = "folder (the log names the folder, not the individual files)"
    if g.get("count"):
        d["files_count"] = g["count"]
    if g.get("size"):
        d["size"] = g["size"]
    if cur is not None:
        d["session_key"] = cur.setdefault("session_key", session_key(p.app, cur.get("remote_id") or
                                                                     cur.get("remote_ip"), cur["_start"]))
        for k in ("remote_id", "remote_ip"):
            if cur.get(k):
                d["session_" + k] = cur[k]
    if not (d.get("file_name") or folder):
        if not (pth or src or dst):
            return 0
    arrow = {"to_this_device": "received", "from_this_device": "sent"}.get(d["direction"], "transferred")
    if d.get("file_name"):
        title = f"{p.app}: file {arrow}: {d['file_name']}"
    elif folder:
        title = f"{p.app}: files {arrow} from folder {folder}" + (f" ({g['count']} files)" if g.get("count") else "")
    else:
        title = f"{p.app}: {arrow}: {pth or src or dst}"
    return 1 if arts.add(rart("remote.file_transfer", t.epoch, title, d, p.app, name, line)) is not None else 0


_ID_RX = re.compile(r"\b(?:partner\s*)?ID\s*[:=#]?\s*(\d{3}[\s-]?\d{3}[\s-]?\d{3,4})\b", re.I)


def _norm_ip(v: str) -> str:
    v = v.strip().strip("[]")
    if v.lower().startswith("::ffff:"):
        v = v[7:]
    return v


def ip_in(s: str) -> Optional[str]:
    m = IP_RX.search(s or "")
    return m.group(1) if m else None
