"""Fact chronology (Case-Dynamics-style): dated statements of fact built from findings or entered by the examiner.

  GET    /api/cases/{c}/chronology/facts            ?person=&issue=&status=&significance=  -> {items, people, issues, counts}
  POST   /api/cases/{c}/chronology/facts            Fact body -> Fact
  PUT    /api/cases/{c}/chronology/facts/{id}       partial Fact body -> Fact
  DELETE /api/cases/{c}/chronology/facts/{id}
  GET    /api/cases/{c}/chronology/proposals        -> {items: Proposal[]}  facts proposed from findings not yet used
  POST   /api/cases/{c}/chronology/from-findings    {finding_ids: []} -> {items: Fact[]}
  GET    /api/cases/{c}/chronology/people           -> {items: [name]}  suggestions (custodians, e-mail names, chat senders)
  POST   /api/cases/{c}/chronology/export           {format: docx|pdf|xlsx, filters?, timezone?, title?}
                                                    -> {file, sha256, bytes, format, facts}

Fact body: {date?: '2024-03-13T09:32' | '2024-03-13' | '2024-03' (wall clock in `zone`), zone?: IANA | 'UTC+05:30'
(default: case time zone, else UTC), precision: exact|day|month|approx, description, significance: key|supporting|
background, status: agreed|disputed|under_review, people: [str | {name, entity_id}], issues: [str], notes,
finding_ids: [int], item_ids: [int]}.

Forensic rules: a fact is the examiner's work product (labelled as such in every export); it never changes item
data; each linked finding / item is listed with its virtual path and SHA-256; every write is audited
(chronology.create / update / delete / from_findings / export with the file SHA-256).

``report_section(con, settings)`` returns report-model blocks for the optional "Fact chronology" annex of the court
report (report builder include option ``chronology``).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response  # noqa: F401

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION

router = APIRouter()

PRECISIONS = ("exact", "day", "month", "approx")
SIGNIFICANCE = ("key", "supporting", "background")
STATUSES = ("agreed", "disputed", "under_review")
STATUS_LABEL = {"agreed": "Agreed", "disputed": "Disputed", "under_review": "Under review"}
SIG_LABEL = {"key": "Key", "supporting": "Supporting", "background": "Background"}
PREC_LABEL = {"exact": "Exact", "day": "Day", "month": "Month", "approx": "Approximate"}
MAX_DESC = 4000
MAX_NOTES = 20000
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})(?:-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?)?$")
LABEL = ("Examiner work product: each fact is the examiner's statement, based on the linked findings and items; "
         "it is not itself evidence. Dates of facts marked 'Day', 'Month' or 'Approximate' are stated to that "
         "precision only.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ============================================================================ dates
def _zone(con, name: str | None):
    from .report_render.common import resolve_tz
    if not name:
        r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
        name = r[0] if r and r[0] else "UTC"
    tz, label = resolve_tz(name)
    if tz is None:
        _bad(f"Unknown time zone: {name}")
    return tz, label


def parse_date(con, date: str | None, zone: str | None, precision: str) -> tuple[float | None, str | None, str | None]:
    """(utc epoch, normalised local date text, zone label) for a fact date entered as wall-clock time in zone."""
    if date in (None, ""):
        return None, None, None
    s = str(date).strip()
    if s.endswith("Z") or re.search(r"[+-]\d{2}:\d{2}$", s):     # absolute time: keep the instant, show in zone
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            _bad(f"Invalid date: {s}")
        tz, label = _zone(con, zone)
        loc = dt.astimezone(tz)
        return dt.timestamp(), _local_text(loc, precision), label
    m = _DATE_RE.match(s)
    if not m:
        _bad(f"Invalid date: {s} (use YYYY-MM, YYYY-MM-DD or YYYY-MM-DDTHH:MM)")
    y, mo, d, hh, mi, ss = (int(x) if x else None for x in m.groups())
    if precision == "month":
        d, hh, mi, ss = 1, None, None, None
    try:
        loc = datetime(y, mo, d or 1, hh or 0, mi or 0, ss or 0)
    except ValueError as e:
        _bad(f"Invalid date: {s} ({e})")
    tz, label = _zone(con, zone)
    aware = loc.replace(tzinfo=tz)
    if precision == "exact" and hh is None:
        precision = "day"
    return aware.timestamp(), _local_text(loc, precision if (hh is not None or precision != "exact") else "day"), label


def _local_text(dt: datetime, precision: str) -> str:
    if precision == "month":
        return dt.strftime("%Y-%m")
    if precision == "day":
        return dt.strftime("%Y-%m-%d")
    if precision == "approx" and dt.hour == 0 and dt.minute == 0 and dt.second == 0:
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


_MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def display_date(f: dict) -> str:
    """Court-friendly date text at the fact's precision, with its zone ('13 Mar 2024, 09:32 (UTC)')."""
    loc = f.get("date_local")
    if not loc:
        return "Undated"
    zone = f.get("zone") or "UTC"
    m = _DATE_RE.match(loc)
    if not m:
        return loc
    y, mo, d, hh, mi, _ss = m.groups()
    prec = f.get("precision") or "exact"
    if prec == "month" or d is None:
        txt = f"{_MON[int(mo) - 1]} {y}"
    else:
        txt = f"{int(d)} {_MON[int(mo) - 1]} {y}"
        if hh is not None and prec in ("exact", "approx"):
            txt += f", {hh}:{mi}"
    if prec == "approx":
        txt = "c. " + txt
    return f"{txt} ({zone})" if (hh is not None and prec in ("exact", "approx")) else txt


def day_key(f: dict) -> str:
    loc = f.get("date_local")
    return loc[:10] if loc and len(loc) >= 10 else (loc[:7] if loc else "")


# ============================================================================ read
def _fact_rows(con, ids: list[int] | None = None) -> list[dict]:
    w, p = "", []
    if ids is not None:
        if not ids:
            return []
        w, p = f" WHERE id IN ({qmarks(len(ids))})", list(ids)
    rows = [dict(r) for r in con.execute(f"SELECT * FROM chrono_facts{w} ORDER BY ts IS NULL, ts, id", p)]
    fids = [r["id"] for r in rows]
    people: dict[int, list] = {}
    links: dict[int, dict] = {}
    for part in chunks(fids):
        for fid, person, eid in con.execute(
                f"SELECT fact_id, person, entity_id FROM chrono_fact_people WHERE fact_id IN ({qmarks(len(part))}) "
                f"ORDER BY person COLLATE NOCASE", part):
            people.setdefault(fid, []).append({"name": person, "entity_id": eid})
        for fid, kind, ref in con.execute(
                f"SELECT fact_id, kind, ref_id FROM chrono_fact_links WHERE fact_id IN ({qmarks(len(part))}) "
                f"ORDER BY kind, ref_id", part):
            links.setdefault(fid, {"finding": [], "item": []}).setdefault(kind, []).append(ref)
    for r in rows:
        r["issues"] = jloads(r["issues"], []) or []
        r["people"] = people.get(r["id"], [])
        lk = links.get(r["id"], {})
        r["finding_ids"] = lk.get("finding", [])
        r["item_ids"] = lk.get("item", [])
    return rows


def _link_details(con, facts: list[dict]):
    """Adds `findings` [{id, title, vpath, sha256}] and `items` [{id, name, vpath, sha256}] to each fact."""
    fids = sorted({x for f in facts for x in f["finding_ids"]})
    iids = sorted({x for f in facts for x in f["item_ids"]})
    fd, idd = {}, {}
    for part in chunks(fids):
        for r in con.execute(f"SELECT id, title, item_id, provenance FROM findings WHERE id IN ({qmarks(len(part))})",
                             part):
            pv = jloads(r[3], {}) or {}
            fd[r[0]] = {"id": r[0], "title": r[1], "item_id": r[2], "vpath": pv.get("vpath"),
                        "sha256": pv.get("sha256")}
    for part in chunks(iids):
        for r in con.execute(f"SELECT id, name, vpath, sha256 FROM items WHERE id IN ({qmarks(len(part))})", part):
            idd[r[0]] = {"id": r[0], "name": r[1], "vpath": r[2], "sha256": r[3]}
    for f in facts:
        f["findings"] = [fd.get(x, {"id": x, "title": "(finding deleted)", "missing": True}) for x in f["finding_ids"]]
        f["items"] = [idd.get(x, {"id": x, "name": "(item not found)", "missing": True}) for x in f["item_ids"]]


def _public(f: dict) -> dict:
    out = dict(f)
    out["ts"] = iso(f.get("ts"))
    out["created_at"] = iso(f.get("created_at"))
    out["updated_at"] = iso(f.get("updated_at"))
    out["display_date"] = display_date(f)
    out["day"] = day_key(f)
    return out


def query_facts(con, filters: dict | None = None) -> list[dict]:
    f = filters or {}
    facts = _fact_rows(con)

    def lst(k):
        v = f.get(k)
        if v in (None, "", []):
            return []
        return [str(x) for x in (v if isinstance(v, list) else str(v).split(","))if str(x).strip()]
    persons = {x.strip().lower() for x in lst("person")}
    issues = {x.strip().lower() for x in lst("issue")}
    sts = set(lst("status"))
    sigs = set(lst("significance"))
    if persons:
        facts = [x for x in facts if any(p["name"].lower() in persons for p in x["people"])]
    if issues:
        facts = [x for x in facts if any(i.lower() in issues for i in x["issues"])]
    if sts:
        facts = [x for x in facts if x["status"] in sts]
    if sigs:
        facts = [x for x in facts if x["significance"] in sigs]
    _link_details(con, facts)
    return facts


# ============================================================================ write
def _clean_list(v, name: str, maxlen: int = 200) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list):
        _bad(f"{name} must be a list")
    out = []
    for x in v:
        s = " ".join(str(x.get("name") if isinstance(x, dict) else x or "").split())[:maxlen]
        if s and s.lower() not in {o.lower() for o in out}:
            out.append(s)
    return out


def _ints(v, name: str) -> list[int]:
    if v is None:
        return []
    if not isinstance(v, list):
        _bad(f"{name} must be a list of ids")
    try:
        return sorted({int(x) for x in v})
    except (TypeError, ValueError):
        _bad(f"{name} must be a list of ids")


def _validate(con, body: dict, current: dict | None = None) -> dict:
    if not isinstance(body, dict):
        _bad("Body must be an object")
    cur = current or {}
    out: dict = {}
    prec = body.get("precision", cur.get("precision") or "exact")
    if prec not in PRECISIONS:
        _bad(f"precision must be one of {', '.join(PRECISIONS)}")
    out["precision"] = prec
    if "date" in body or "zone" in body or "precision" in body or current is None:
        date = body.get("date", cur.get("date_local"))
        zone = body.get("zone", cur.get("zone"))
        ts, loc, label = parse_date(con, date, zone, prec)
        out.update(ts=ts, date_local=loc, zone=label)
        if loc and prec == "exact" and "T" not in loc:
            out["precision"] = "day"
    if "description" in body or current is None:
        desc = str(body.get("description") or "").strip()
        if not desc:
            _bad("description is required")
        if len(desc) > MAX_DESC:
            _bad(f"description is too long (maximum {MAX_DESC} characters)")
        out["description"] = desc
    for key, allowed in (("significance", SIGNIFICANCE), ("status", STATUSES)):
        if key in body or current is None:
            v = body.get(key) or {"significance": "supporting", "status": "under_review"}[key]
            if v not in allowed:
                _bad(f"{key} must be one of {', '.join(allowed)}")
            out[key] = v
    if "notes" in body:
        n = body.get("notes")
        n = str(n).strip() if n not in (None, "") else None
        if n and len(n) > MAX_NOTES:
            _bad(f"notes are too long (maximum {MAX_NOTES} characters)")
        out["notes"] = n
    if "issues" in body:
        out["issues"] = _clean_list(body.get("issues"), "issues", 80)
    if "people" in body:
        raw = body.get("people") or []
        if not isinstance(raw, list):
            _bad("people must be a list")
        ppl, seen = [], set()
        for x in raw:
            name = " ".join(str((x.get("name") if isinstance(x, dict) else x) or "").split())[:200]
            eid = x.get("entity_id") if isinstance(x, dict) else None
            if name and name.lower() not in seen:
                seen.add(name.lower())
                ppl.append((name, int(eid) if eid not in (None, "") else None))
        out["people"] = ppl
    for key, kind in (("finding_ids", "finding"), ("item_ids", "item")):
        if key in body:
            ids = _ints(body.get(key), key)
            table = "findings" if kind == "finding" else "items"
            have = set()
            for part in chunks(ids):
                have |= {r[0] for r in con.execute(f"SELECT id FROM {table} WHERE id IN ({qmarks(len(part))})", part)}
            missing = [x for x in ids if x not in have]
            if missing:
                _bad(f"{'Finding' if kind == 'finding' else 'Item'} not found: {', '.join(map(str, missing[:10]))}", 404)
            out[key] = ids
    return out


def _write(con, fid: int, v: dict):
    if "people" in v:
        con.execute("DELETE FROM chrono_fact_people WHERE fact_id=?", (fid,))
        con.executemany("INSERT INTO chrono_fact_people(fact_id, person, entity_id) VALUES (?,?,?)",
                        [(fid, n, e) for n, e in v["people"]])
    for key, kind in (("finding_ids", "finding"), ("item_ids", "item")):
        if key in v:
            con.execute("DELETE FROM chrono_fact_links WHERE fact_id=? AND kind=?", (fid, kind))
            con.executemany("INSERT INTO chrono_fact_links(fact_id, kind, ref_id) VALUES (?,?,?)",
                            [(fid, kind, x) for x in v[key]])


_COLS = ("ts", "date_local", "zone", "precision", "description", "significance", "status", "issues", "notes")


def create_fact(case, body: dict, actor: str | None, source: str = "manual") -> int:
    con = case.db
    v = _validate(con, body)
    now = time.time()
    v.setdefault("issues", [])
    cur = con.execute(
        "INSERT INTO chrono_facts(ts, date_local, zone, precision, description, significance, status, issues, notes, "
        "source, created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (v.get("ts"), v.get("date_local"), v.get("zone"), v["precision"], v["description"], v["significance"],
         v["status"], json.dumps(v["issues"], ensure_ascii=False), v.get("notes"), source, now, actor))
    fid = cur.lastrowid
    _write(con, fid, v)
    case.audit("chronology.create", actor=actor, target=str(fid), detail=_audit_detail(v, source))
    return fid


def _audit_detail(v: dict, source: str | None = None) -> dict:
    d = {k: (iso(v[k]) if k == "ts" else v[k]) for k in _COLS if k in v}
    if "people" in v:
        d["people"] = [n for n, _ in v["people"]]
    for k in ("finding_ids", "item_ids"):
        if k in v:
            d[k] = v[k]
    if source:
        d["source"] = source
    return d


# ============================================================================ proposals from findings
def _first_sentence(text: str | None, limit: int = 300) -> str:
    from .report_render.common import first_sentence
    return first_sentence(text or "", limit)


def propose(con) -> list[dict]:
    used = {r[0] for r in con.execute("SELECT ref_id FROM chrono_fact_links WHERE kind='finding'")}
    rows = con.execute("SELECT * FROM findings ORDER BY id").fetchall()
    out = []
    for r in rows:
        if r["id"] in used:
            continue
        out.append(_proposal(con, r))
    out.sort(key=lambda p: (p["ts"] is None, p["ts"] or 0, p["finding_id"]))
    for p in out:
        p["ts"] = iso(p["ts"])
    return out


def _proposal(con, r) -> dict:
    pv = jloads(r["provenance"], {}) or {}
    ex = jloads(r["excerpt"], {}) or {}
    times = pv.get("times") or {}
    from .report_render.common import to_epoch
    ts, basis = None, None
    msgs = ex.get("messages") or []
    if msgs:
        ts, basis = to_epoch(msgs[0].get("ts")), "first quoted message"
    if ts is None and r["artifact_id"]:
        a = con.execute("SELECT ts FROM artifacts WHERE id=?", (r["artifact_id"],)).fetchone()
        if a and a[0]:
            ts, basis = a[0], "record time"
    if ts is None and times.get("sent_at"):
        ts, basis = to_epoch(times["sent_at"]), "e-mail sent"
    if ts is None and times.get("doc_time"):
        ts, basis = to_epoch(times["doc_time"]), "document date"
    people: list[str] = []

    def add(n):
        n = " ".join(str(n or "").split())
        if n and n.lower() not in {x.lower() for x in people} and n not in ("(system)", "(device owner)"):
            people.append(n)
    for m in msgs:
        add(m.get("sender"))
    if r["item_id"]:
        e = con.execute("SELECT from_name, from_addr, to_addrs FROM emails WHERE item_id=?", (r["item_id"],)).fetchone()
        if e:
            add(e[0] or e[1])
            names = _names_for(con, jloads(e[2], []) or [])
            for n in names:
                add(n)
    if not people and pv.get("custodian"):
        add(pv.get("custodian"))
    desc = _first_sentence(r["comment"]) if r["comment"] else r["title"]
    sig = {"key": "key", "supporting": "supporting"}.get(r["significance"], "background")
    item_ids = [r["item_id"]] if r["item_id"] else []
    return {"finding_id": r["id"], "title": r["title"], "ts": ts, "date_basis": basis, "description": desc,
            "people": people, "significance": sig, "item_ids": item_ids,
            "vpath": pv.get("vpath"), "sha256": pv.get("sha256")}


def _names_for(con, addrs: list[str]) -> list[str]:
    out = []
    for a in addrs[:12]:
        r = con.execute("SELECT from_name FROM emails WHERE from_addr=? AND from_name IS NOT NULL AND from_name<>'' "
                        "LIMIT 1", (a,)).fetchone()
        out.append(r[0] if r else a)
    return out


def facts_from_findings(case, finding_ids: list[int], actor: str | None) -> list[int]:
    con = case.db
    tz_name = (con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone() or [None])[0] or "UTC"
    from .report_render.common import resolve_tz
    tz, _label = resolve_tz(tz_name)
    tz = tz or timezone.utc
    made = []
    for fid in finding_ids:
        r = con.execute("SELECT * FROM findings WHERE id=?", (fid,)).fetchone()
        if r is None:
            _bad(f"Finding not found: {fid}", 404)
        p = _proposal(con, r)
        date = datetime.fromtimestamp(p["ts"], tz).strftime("%Y-%m-%dT%H:%M:%S") if p["ts"] is not None else None
        body = {"date": date, "zone": tz_name, "precision": "exact" if date else "approx",
                "description": p["description"] or p["title"], "significance": p["significance"],
                "status": "under_review", "people": p["people"], "finding_ids": [fid], "item_ids": p["item_ids"],
                "notes": f"Proposed from finding {fid} (date basis: {p['date_basis'] or 'none'})."}
        made.append(create_fact(case, body, actor, source="finding"))
    return made


def people_suggestions(con) -> list[str]:
    out: dict[str, None] = {}
    for (n,) in con.execute("SELECT person FROM chrono_fact_people GROUP BY person ORDER BY COUNT(*) DESC"):
        out.setdefault(n, None)
    for (n,) in con.execute("SELECT name FROM custodians ORDER BY name"):
        out.setdefault(n, None)
    for (n,) in con.execute("SELECT from_name FROM emails WHERE from_name IS NOT NULL AND from_name<>'' "
                            "GROUP BY from_name ORDER BY COUNT(*) DESC LIMIT 200"):
        out.setdefault(n, None)
    try:
        for (n,) in con.execute("SELECT json_extract(data,'$.sender') s FROM artifacts WHERE type='chat.message' "
                                "AND s IS NOT NULL GROUP BY s ORDER BY COUNT(*) DESC LIMIT 200"):
            if n and not str(n).startswith("("):
                out.setdefault(str(n), None)
    except Exception:  # noqa: BLE001
        pass
    return list(out)[:500]


# ============================================================================ exports
TABLE_HEAD = ["Date", "Fact", "People", "Status", "Significance", "Source (findings / items)", "Examiner notes"]


def _source_text(f: dict) -> str:
    parts = [f"Finding {x['id']}: {x.get('title') or ''}" + (f" — {x['vpath']} (SHA-256 {x['sha256']})"
                                                             if x.get("vpath") else "") for x in f.get("findings", [])]
    covered = {x.get("item_id") for x in f.get("findings", [])}
    parts += [f"Item {x['id']}: {x.get('vpath') or x.get('name')}" + (f" (SHA-256 {x['sha256']})"
                                                                      if x.get("sha256") else "")
              for x in f.get("items", []) if x["id"] not in covered]
    return "\n".join(parts) or "—"


def table_rows(facts: list[dict]) -> list[list[str]]:
    return [[display_date(f), f["description"], ", ".join(p["name"] for p in f["people"]) or "—",
             STATUS_LABEL[f["status"]], SIG_LABEL[f["significance"]], _source_text(f), f.get("notes") or ""]
            for f in facts]


def _case_info(con) -> dict:
    return {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}


def _filter_text(filters: dict | None) -> str:
    f = {k: v for k, v in (filters or {}).items() if v not in (None, "", [])}
    return "; ".join(f"{k}: {', '.join(v) if isinstance(v, list) else v}" for k, v in sorted(f.items())) or "all facts"


def render_docx(con, facts: list[dict], title: str, filters: dict | None, gen: float) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Mm, Pt, RGBColor

    from .report_render import docx_render as DR
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Mm(297), Mm(210)
    for side in ("left_margin", "right_margin"):
        setattr(sec, side, Mm(15))
    sec.top_margin = sec.bottom_margin = Mm(15)
    st = doc.styles["Normal"]
    DR._style_font(st, size=9)
    ci = _case_info(con)
    h = doc.add_heading(title, level=1)
    for run in h.runs:
        run.font.color.rgb = RGBColor.from_string("1B3A5C")
    meta = doc.add_paragraph()
    meta.add_run(f"Case: {ci.get('name') or '—'}").bold = True
    meta.add_run(f"   ·   Generated {datetime.fromtimestamp(gen, timezone.utc):%Y-%m-%d %H:%M UTC} by {TOOL_NAME} "
                 f"{TOOL_VERSION}   ·   Facts: {len(facts)}   ·   Filter: {_filter_text(filters)}")
    note = doc.add_paragraph(LABEL)
    for run in note.runs:
        run.italic = True
        run.font.size = Pt(8)
    widths = [30, 72, 30, 19, 22, 62, 32]
    t = doc.add_table(rows=1, cols=len(TABLE_HEAD))
    DR._table_props(t, {k: (4, "#C8D0DB") for k in ("top", "left", "bottom", "right", "insideH", "insideV")})
    for cell, txt in zip(t.rows[0].cells, TABLE_HEAD):
        cell.text = ""
        r = cell.paragraphs[0].add_run(txt)
        r.bold = True
        DR._cell_shade(cell, "#EAF0F6")
    DR._repeat_header(t.rows[0])
    for f, row in zip(facts, table_rows(facts)):
        cells = t.add_row().cells
        for i, (cell, txt) in enumerate(zip(cells, row)):
            cell.text = ""
            lines = str(txt).split("\n")
            p = cell.paragraphs[0]
            for j, ln in enumerate(lines):
                run = p.add_run(ln)
                if i == 5:
                    run.font.size = Pt(7.5)
                if j < len(lines) - 1:
                    run.add_break()
            if i == 3 and f["status"] == "disputed":
                for run in p.runs:
                    run.bold = True
        if f["significance"] == "key":
            DR._cell_shade(cells[0], "#F5F7FA")
    DR._widths(t, widths)
    buf = io.BytesIO()
    doc.core_properties.title = title
    doc.save(buf)
    return buf.getvalue()


def render_pdf(con, facts: list[dict], title: str, filters: dict | None, gen: float) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    from .report_render import pdf_render as PR
    PR.register_fonts()
    ci = _case_info(con)
    body = ParagraphStyle("b", fontName=PR.SANS, fontSize=8, leading=10)
    small = ParagraphStyle("s", parent=body, fontSize=7, leading=8.6)
    head = ParagraphStyle("h", parent=body, fontName=PR.SANS_B, textColor=colors.HexColor("#1B3A5C"))
    h1 = ParagraphStyle("h1", fontName=PR.SANS_B, fontSize=15, leading=19, textColor=colors.HexColor("#1B3A5C"))

    def P(text, style=body):
        return Paragraph(PR.markup(text, style.fontName)[0], style)
    buf = io.BytesIO()
    gtxt = datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with PR._LOCK:
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                                topMargin=12 * mm, bottomMargin=14 * mm, title=title, author=TOOL_NAME,
                                invariant=1)
        story = [P(title, h1), Spacer(1, 2 * mm),
                 P(f"Case: {ci.get('name') or '—'}  ·  Generated {gtxt} by {TOOL_NAME} {TOOL_VERSION}  ·  "
                   f"Facts: {len(facts)}  ·  Filter: {_filter_text(filters)}", small),
                 P(LABEL, small), Spacer(1, 3 * mm)]
        widths = [32, 76, 32, 19, 22, 62, 30]
        data = [[P(h, head) for h in TABLE_HEAD]]
        styles = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C8D0DB")),
                  ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF0F6")), ("VALIGN", (0, 0), (-1, -1), "TOP")]
        for i, (f, row) in enumerate(zip(facts, table_rows(facts)), 1):
            data.append([P(row[0]), P(row[1]), P(row[2]), P(row[3]), P(row[4]), P(row[5], small), P(row[6], small)])
            if f["significance"] == "key":
                styles.append(("BACKGROUND", (0, i), (0, i), colors.HexColor("#F5F7FA")))
        if not facts:
            data.append([P("No facts match.")] + [P("")] * 6)
        tbl = LongTable(data, colWidths=[w * mm for w in widths], repeatRows=1)
        tbl.setStyle(TableStyle(styles))
        story.append(tbl)

        def footer(canvas, d):
            canvas.saveState()
            canvas.setFont(PR.SANS, 7)
            canvas.drawString(12 * mm, 7 * mm, f"{ci.get('name') or ''} — {title}")
            canvas.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"Page {d.page}")
            canvas.restoreState()
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def xlsx_sheet(book, con, facts: list[dict]):
    from .xlsx_export import col
    sh = book.sheet("Chronology", [
        col("id", "Fact ID", "int", 8), col("date", "Date (as stated)", "text", 24), col("ts", "Date-time", "date"),
        col("prec", "Precision", "short", 11), col("desc", "Fact", "long", 60), col("people", "People", "text", 30),
        col("issues", "Issues", "text", 20), col("status", "Status", "short", 13),
        col("sig", "Significance", "short", 12), col("src", "Source (findings / items)", "long", 60),
        col("notes", "Examiner notes", "long", 40), col("origin", "Created from", "short", 12),
        col("by", "Created by", "text", 14), col("updated", "Last updated", "date")])
    for f, row in zip(facts, table_rows(facts)):
        sh.append([f["id"], row[0], f.get("ts"), PREC_LABEL[f["precision"]], f["description"],
                   [p["name"] for p in f["people"]], f["issues"], row[3], row[4], row[5], f.get("notes"),
                   f["source"], f.get("created_by"), f.get("updated_at") or f.get("created_at")])


def export(case, fmt: str, filters: dict | None, title: str | None, actor: str | None, tz: str | None = None) -> dict:
    con = case.db
    if fmt not in ("docx", "pdf", "xlsx"):
        _bad("format must be docx, pdf or xlsx")
    title = " ".join(str(title or "").split())[:160] or "Fact chronology"
    gen = time.time()
    if fmt == "xlsx":
        from . import xlsx_export as X
        spec = X.normalise({"kind": "chronology", "params": dict(filters or {}), "timezone": tz, "title": title})
        res = X.export_file(case, spec, actor)
        return {"file": res["file"], "sha256": res["sha256"], "bytes": res["bytes"], "format": "xlsx",
                "facts": res["rows"]}
    facts = query_facts(con, filters)
    data = render_docx(con, facts, title, filters, gen) if fmt == "docx" else render_pdf(con, facts, title, filters,
                                                                                            gen)
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    name = f"chronology-{datetime.fromtimestamp(gen, timezone.utc):%Y%m%d-%H%M%S}.{fmt}"
    path = os.path.join(out_dir, name)
    with open(path + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(path + ".tmp", path)
    sha = hashlib.sha256(data).hexdigest()
    case.audit("chronology.export", actor=actor, target=name, detail={
        "format": fmt, "file": name, "sha256": sha, "bytes": len(data), "facts": len(facts),
        "filters": filters or {}, "tool_version": TOOL_VERSION})
    return {"file": name, "sha256": sha, "bytes": len(data), "format": fmt, "facts": len(facts)}


# ============================================================================ report annex
def report_section(con, settings: dict) -> list[dict]:
    """Report-model blocks for the 'Fact chronology' annex (settings: the report settings; optional
    settings['chronology_filters'] narrows the facts)."""
    facts = query_facts(con, (settings or {}).get("chronology_filters") or {})
    blocks: list[dict] = [{"t": "p", "text": (
        "The examiner's chronology of facts, in date order. " + LABEL + " Each fact lists the findings and items it "
        "rests on with their virtual paths and SHA-256 values; status 'Disputed' or 'Under review' means the fact is "
        "not agreed.")}]
    if not facts:
        blocks.append({"t": "note", "tone": "info", "text": "No facts have been recorded in the chronology."})
        return blocks
    counts = {s: sum(1 for f in facts if f["status"] == s) for s in STATUSES}
    blocks.append({"t": "p", "text": f"{len(facts)} fact(s): " + ", ".join(
        f"{counts[s]} {STATUS_LABEL[s].lower()}" for s in STATUSES) + "."})
    blocks.append({"t": "table", "columns": [
        {"label": "Date", "w": 15}, {"label": "Fact", "w": 33}, {"label": "People", "w": 13},
        {"label": "Status", "w": 10}, {"label": "Source", "w": 29, "mono": False}],
        "rows": [[r[0], r[1], r[2], f"{r[3]} · {r[4]}", r[5]] for r in table_rows(facts)],
        "empty": "No facts."})
    return blocks


# ============================================================================ endpoints
def _one(con, fid: int) -> dict:
    rows = _fact_rows(con, [fid])
    if not rows:
        _bad(f"Fact not found: {fid}", 404)
    _link_details(con, rows)
    return _public(rows[0])


@router.get("/cases/{c}/chronology/facts")
def list_facts(c: str, request: Request, person: str | None = None, issue: str | None = None,
               status: str | None = None, significance: str | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        allf = _fact_rows(con)
        facts = query_facts(con, {"person": person, "issue": issue, "status": status, "significance": significance})
    people: dict[str, int] = {}
    issues: dict[str, int] = {}
    for f in allf:
        for p in f["people"]:
            people[p["name"]] = people.get(p["name"], 0) + 1
        for i in f["issues"]:
            issues[i] = issues.get(i, 0) + 1
    return {"total": len(facts), "all": len(allf), "items": [_public(f) for f in facts],
            "people": [{"name": k, "count": v} for k, v in sorted(people.items(), key=lambda x: (-x[1], x[0].lower()))],
            "issues": [{"name": k, "count": v} for k, v in sorted(issues.items(), key=lambda x: (-x[1], x[0].lower()))],
            "counts": {s: sum(1 for f in allf if f["status"] == s) for s in STATUSES}}


@router.post("/cases/{c}/chronology/facts")
def create(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    path = st.case_path(c)
    with st.rw(path=path) as case:
        fid = create_fact(case, body, actor_of(request))
        case.db.commit()
        return _one(case.db, fid)


@router.put("/cases/{c}/chronology/facts/{fid}")
def update(c: str, fid: int, request: Request, body: dict = Body(...)):
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        con = case.db
        cur = con.execute("SELECT * FROM chrono_facts WHERE id=?", (fid,)).fetchone()
        if cur is None:
            _bad(f"Fact not found: {fid}", 404)
        v = _validate(con, body, dict(cur))
        sets = [k for k in _COLS if k in v]
        if sets:
            vals = [json.dumps(v[k], ensure_ascii=False) if k == "issues" else v[k] for k in sets]
            con.execute(f"UPDATE chrono_facts SET {', '.join(f'{k}=?' for k in sets)}, updated_at=?, updated_by=? "
                        f"WHERE id=?", (*vals, time.time(), actor, fid))
        else:
            con.execute("UPDATE chrono_facts SET updated_at=?, updated_by=? WHERE id=?", (time.time(), actor, fid))
        _write(con, fid, v)
        before = {k: cur[k] for k in _COLS}
        before["ts"] = iso(before["ts"])
        case.audit("chronology.update", actor=actor, target=str(fid),
                   detail={"before": before, "after": _audit_detail(v)})
        con.commit()
        return _one(con, fid)


@router.delete("/cases/{c}/chronology/facts/{fid}")
def delete(c: str, fid: int, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        con = case.db
        rows = _fact_rows(con, [fid])
        if not rows:
            _bad(f"Fact not found: {fid}", 404)
        f = rows[0]
        con.execute("DELETE FROM chrono_fact_people WHERE fact_id=?", (fid,))
        con.execute("DELETE FROM chrono_fact_links WHERE fact_id=?", (fid,))
        con.execute("DELETE FROM chrono_facts WHERE id=?", (fid,))
        case.audit("chronology.delete", actor=actor_of(request), target=str(fid), detail={
            "description": f["description"], "date_local": f["date_local"], "zone": f["zone"],
            "status": f["status"], "finding_ids": f["finding_ids"], "item_ids": f["item_ids"]})
    return {"deleted": fid}


@router.get("/cases/{c}/chronology/proposals")
def proposals(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return {"items": propose(case.db)}


@router.post("/cases/{c}/chronology/from-findings")
def from_findings(c: str, request: Request, body: dict = Body(...)):
    ids = _ints((body or {}).get("finding_ids"), "finding_ids")
    if not ids:
        _bad("finding_ids is required")
    st = state_of(request)
    with st.rw(c) as case:
        made = facts_from_findings(case, ids, actor_of(request))
        case.db.commit()
        rows = _fact_rows(case.db, made)
        _link_details(case.db, rows)
        return {"items": [_public(f) for f in rows]}


@router.get("/cases/{c}/chronology/people")
def people(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return {"items": people_suggestions(case.db)}


@router.post("/cases/{c}/chronology/export")
def export_endpoint(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        try:
            return export(case, str(body.get("format") or "docx").lower(), body.get("filters") or {},
                          body.get("title"), actor_of(request), body.get("timezone"))
        except ValueError as e:
            _bad(str(e))
