"""Case diary: time-stamped, append-only examination notes - the contemporaneous examination record.

  GET  /api/cases/{c}/diary                ?kind=&q=&item_id=&finding_id= -> {items, total, head, kinds}
  POST /api/cases/{c}/diary                {kind, text, activity_at?, item_ids?, finding_ids?, evidence_ids?, corrects?}
  GET  /api/cases/{c}/diary/verify         re-computes the entry hash chain and cross-checks the audit log
  POST /api/cases/{c}/diary/export         {format: docx|pdf, timezone?} -> {file, sha256, bytes, entries}

Rules (forensic): entries are never edited or deleted (database triggers refuse it); a mistake is fixed by a new
'correction' entry that references the corrected entry, and both stay in the record. The time of recording is the
server clock (UTC) and cannot be supplied by the client; an optional 'activity time' states when the recorded work
happened if it is entered later (shown separately, the entry is then marked as a late entry). Each entry is
hash-chained:

    entry_hash = sha256( canonical_json({v, id, recorded_at, author, kind, activity_at, text, refs, corrects,
                                         tool_version}) || prev_hash )        genesis prev_hash = sha256("case-analyser/diary/v1")

and audited as 'diary.entry' (target = entry id, detail carries entry_hash), so the diary is also covered by the
case audit hash chain. Attachments are references only: item / finding / evidence ids with a snapshot of the
virtual path and SHA-256 at entry time.

``report_section(con, settings)`` supplies the optional report annex "Examination record (case diary)".
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso
from analyser.core.case import TOOL_NAME, TOOL_VERSION

router = APIRouter()

KINDS = ("note", "step", "observation", "decision", "communication", "handling", "correction")
KIND_LABEL = {"note": "Note", "step": "Examination step", "observation": "Observation", "decision": "Decision",
              "communication": "Communication", "handling": "Evidence handling", "correction": "Correction"}
MAX_TEXT = 20000
MAX_REFS = 200
LATE_SECS = 3600
GENESIS = hashlib.sha256(b"case-analyser/diary/v1").hexdigest()
LABEL = ("Contemporaneous examination record. Entries are append-only and time-stamped by the system clock when "
         "recorded; corrections are separate entries and the corrected entry is kept unchanged. Each entry is "
         "hash-chained to the previous one and recorded in the case audit log.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def entry_hash(e: dict, prev_hash: str) -> str:
    body = {"v": 1, "id": e["id"], "recorded_at": repr(float(e["recorded_at"])), "author": e["author"],
            "kind": e["kind"], "activity_at": None if e["activity_at"] is None else repr(float(e["activity_at"])),
            "text": e["text"], "refs": e["refs"], "corrects": e["corrects"], "tool_version": e["tool_version"]}
    return hashlib.sha256(canonical(body) + prev_hash.encode("ascii")).hexdigest()


_COLS = ["id", "recorded_at", "author", "kind", "activity_at", "text", "refs", "corrects", "tool_version", "prev_hash",
         "entry_hash"]


def _rows(con) -> list[dict]:
    out = []
    for r in con.execute(f"SELECT {', '.join(_COLS)} FROM diary_entries ORDER BY id"):
        d = dict(zip(_COLS, r))
        try:
            d["refs"] = json.loads(d["refs"] or "{}")
        except ValueError:
            d["refs"] = {"_unreadable": d["refs"]}
        out.append(d)
    return out


def _ints(v, name: str) -> list[int]:
    if v in (None, ""):
        return []
    if not isinstance(v, list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in v):
        _bad(f"{name} must be a list of integers")
    if len(v) > MAX_REFS:
        _bad(f"At most {MAX_REFS} {name}")
    return sorted(set(v))


def _parse_time(v) -> float | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        _bad("activity_at must be an ISO date-time with zone (e.g. 2024-03-13T09:30:00+05:30)")
    if dt.tzinfo is None:
        _bad("activity_at must include its time zone offset")
    return dt.timestamp()


def _refs(con, item_ids, finding_ids, evidence_ids) -> dict:
    refs: dict = {}
    if item_ids:
        rows = {r[0]: r for r in con.execute(
            f"SELECT id, vpath, sha256 FROM items WHERE id IN ({','.join('?' * len(item_ids))})", item_ids)}
        miss = [i for i in item_ids if i not in rows]
        if miss:
            _bad(f"Item not found: {', '.join(map(str, miss[:10]))}", 404)
        refs["items"] = [{"id": i, "vpath": rows[i][1], "sha256": rows[i][2]} for i in item_ids]
    if finding_ids:
        rows = {r[0]: r for r in con.execute(
            f"SELECT id, title FROM findings WHERE id IN ({','.join('?' * len(finding_ids))})", finding_ids)}
        miss = [i for i in finding_ids if i not in rows]
        if miss:
            _bad(f"Finding not found: {', '.join(map(str, miss[:10]))}", 404)
        refs["findings"] = [{"id": i, "title": rows[i][1]} for i in finding_ids]
    if evidence_ids:
        rows = {r[0]: r for r in con.execute(
            f"SELECT id, label FROM evidence WHERE id IN ({','.join('?' * len(evidence_ids))})", evidence_ids)}
        miss = [i for i in evidence_ids if i not in rows]
        if miss:
            _bad(f"Evidence source not found: {', '.join(map(str, miss[:10]))}", 404)
        refs["evidence"] = [{"id": i, "label": rows[i][1]} for i in evidence_ids]
    return refs


def add_entry(case, body: dict, actor: str | None) -> int:
    con = case.db
    kind = str(body.get("kind") or "note").lower()
    if kind not in KINDS:
        _bad(f"kind must be one of: {', '.join(KINDS)}")
    text = str(body.get("text") or "").replace("\r\n", "\n").strip()
    if not text:
        _bad("The entry text is empty")
    if len(text) > MAX_TEXT:
        _bad(f"Entry too long (max {MAX_TEXT} characters)")
    corrects = body.get("corrects")
    if corrects not in (None, ""):
        if not isinstance(corrects, int) or isinstance(corrects, bool):
            _bad("corrects must be an entry id")
        if not con.execute("SELECT 1 FROM diary_entries WHERE id=?", (corrects,)).fetchone():
            _bad(f"Diary entry not found: {corrects}", 404)
        kind = "correction"
    else:
        corrects = None
        if kind == "correction":
            _bad("A correction must say which entry it corrects (corrects)")
    activity_at = _parse_time(body.get("activity_at"))
    refs = _refs(con, _ints(body.get("item_ids"), "item_ids"), _ints(body.get("finding_ids"), "finding_ids"),
                 _ints(body.get("evidence_ids"), "evidence_ids"))
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")          # single writer: id + prev_hash are stable until commit
    last = con.execute("SELECT entry_hash FROM diary_entries ORDER BY id DESC LIMIT 1").fetchone()
    prev = last[0] if last else GENESIS
    seq = con.execute("SELECT seq FROM sqlite_sequence WHERE name='diary_entries'").fetchone()
    new_id = (seq[0] if seq else 0) + 1
    e = {"id": new_id, "recorded_at": time.time(), "author": actor, "kind": kind, "activity_at": activity_at,
         "text": text, "refs": refs, "corrects": corrects, "tool_version": TOOL_VERSION}
    h = entry_hash(e, prev)
    con.execute("INSERT INTO diary_entries(id, recorded_at, author, kind, activity_at, text, refs, corrects, "
                "tool_version, prev_hash, entry_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (new_id, e["recorded_at"], actor, kind, activity_at, text, json.dumps(refs, ensure_ascii=False),
                 corrects, TOOL_VERSION, prev, h))
    case.audit("diary.entry", actor=actor, target=str(new_id), detail={
        "entry_id": new_id, "entry_hash": h, "prev_hash": prev, "kind": kind, "corrects": corrects,
        "text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "refs": {k: [x["id"] for x in v] for k, v in refs.items()}})
    return new_id


def verify(con) -> dict:
    rows = _rows(con)
    prev = GENESIS
    breaks = []
    audited: dict[int, str] = {}
    for target, detail in con.execute("SELECT target, detail FROM audit WHERE action='diary.entry'"):
        try:
            audited[int(target)] = json.loads(detail or "{}").get("entry_hash")
        except (ValueError, TypeError):
            continue
    for e in rows:
        if e["prev_hash"] != prev:
            breaks.append({"entry_id": e["id"], "reason": "previous-hash link broken (an entry was removed or reordered)"})
        if entry_hash(e, e["prev_hash"]) != e["entry_hash"]:
            breaks.append({"entry_id": e["id"], "reason": "entry content does not match its hash (changed)"})
        a = audited.get(e["id"])
        if a is None:
            breaks.append({"entry_id": e["id"], "reason": "no matching 'diary.entry' audit record"})
        elif a != e["entry_hash"]:
            breaks.append({"entry_id": e["id"], "reason": "hash differs from the one in the audit log"})
        prev = e["entry_hash"]
    missing = sorted(set(audited) - {e["id"] for e in rows})
    for m in missing:
        breaks.append({"entry_id": m, "reason": "audited entry is missing from the diary"})
    return {"status": "ok" if not breaks else "broken", "entries": len(rows), "head_hash": prev if rows else None,
            "head_id": rows[-1]["id"] if rows else None, "breaks": breaks[:50], "algorithm":
            "SHA-256 chain: entry_hash = sha256(canonical_json(entry) || prev_hash); cross-checked with audit log"}


def _public(e: dict, corrected_by: dict[int, list[int]]) -> dict:
    late = e["activity_at"] is not None and e["recorded_at"] - e["activity_at"] > LATE_SECS
    return {"id": e["id"], "recorded_at": iso(e["recorded_at"]), "author": e["author"], "kind": e["kind"],
            "kind_label": KIND_LABEL.get(e["kind"], e["kind"]), "activity_at": iso(e["activity_at"]),
            "late_entry": late, "text": e["text"], "refs": e["refs"], "corrects": e["corrects"],
            "corrected_by": corrected_by.get(e["id"], []), "entry_hash": e["entry_hash"], "prev_hash": e["prev_hash"]}


def entries(con, filters: dict | None = None) -> list[dict]:
    f = filters or {}
    rows = _rows(con)
    cb: dict[int, list[int]] = {}
    for e in rows:
        if e["corrects"]:
            cb.setdefault(e["corrects"], []).append(e["id"])
    out = []
    q = (f.get("q") or "").strip().lower()
    for e in rows:
        if f.get("kind") and e["kind"] != f["kind"]:
            continue
        if q and q not in e["text"].lower() and q not in (e["author"] or "").lower():
            continue
        if f.get("item_id") and int(f["item_id"]) not in [x["id"] for x in e["refs"].get("items", [])]:
            continue
        if f.get("finding_id") and int(f["finding_id"]) not in [x["id"] for x in e["refs"].get("findings", [])]:
            continue
        out.append(_public(e, cb))
    return out


# ============================================================================ export
def _tz(con, name: str | None):
    from .report_render.common import resolve_tz
    if not name:
        r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
        name = r[0] if r and r[0] else "UTC"
    tz, label = resolve_tz(name)
    if tz is None:
        _bad(f"Unknown time zone: {name}")
    return tz, label


def _fmt(ts_iso: str | None, tz, label) -> str:
    if not ts_iso:
        return ""
    dt = datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
    utc = dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    if label == "UTC":
        return utc
    return f"{dt.astimezone(tz).strftime('%Y-%m-%d %H:%M:%S')} ({label})\n{utc}"


def _ref_text(refs: dict) -> str:
    parts = []
    for it in refs.get("items", []):
        parts.append(f"Item {it['id']}: {it.get('vpath') or ''} (SHA-256 {it.get('sha256') or 'n/a'})")
    for f in refs.get("findings", []):
        parts.append(f"Finding F{f['id']}: {f.get('title') or ''}")
    for ev in refs.get("evidence", []):
        parts.append(f"Evidence {ev['id']}: {ev.get('label') or ''}")
    return "\n".join(parts)


def _entry_text(e: dict) -> str:
    t = e["text"]
    if e["corrects"]:
        t = f"[Correction of entry {e['corrects']}] " + t
    if e["corrected_by"]:
        t += f"\n[Corrected by entry {', '.join(map(str, e['corrected_by']))}]"
    return t


TABLE_HEAD = ["No.", "Recorded", "Examiner", "Type", "Entry", "References"]


def table_rows(es: list[dict], tz, label) -> list[list[str]]:
    out = []
    for e in es:
        rec = _fmt(e["recorded_at"], tz, label)
        if e["activity_at"]:
            rec += "\nActivity: " + _fmt(e["activity_at"], tz, label).split("\n")[0] + (" (late entry)"
                                                                                       if e["late_entry"] else "")
        out.append([str(e["id"]), rec, e["author"] or "\u2014", e["kind_label"], _entry_text(e), _ref_text(e["refs"])])
    return out


def _header_lines(con, es, v, gen, label) -> list[str]:
    ci = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    dash, dot = "\u2014", "  \u00b7  "
    first = f"Case: {ci.get('name') or dash}"
    if ci.get("case_number"):
        first += f"{dot}Case number: {ci['case_number']}"
    return [first,
            f"Generated {datetime.fromtimestamp(gen, timezone.utc):%Y-%m-%d %H:%M:%S UTC} by {TOOL_NAME} "
            f"{TOOL_VERSION}{dot}Entries: {len(es)}{dot}Times shown in {label} (and UTC)",
            f"Diary hash chain: {v['status'].upper()}{dot}head entry {v['head_id'] or dash}{dot}"
            f"head hash {v['head_hash'] or dash}"]


def render_docx(con, es, v, gen, tz, label, decl) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.shared import Mm, Pt, RGBColor

    from .report_render import docx_render as DR
    doc = Document()
    sec = doc.sections[0]
    sec.orientation = WD_ORIENT.LANDSCAPE
    sec.page_width, sec.page_height = Mm(297), Mm(210)
    for side in ("left_margin", "right_margin", "top_margin", "bottom_margin"):
        setattr(sec, side, Mm(15))
    DR._style_font(doc.styles["Normal"], size=9)
    h = doc.add_heading("Examination record (case diary)", level=1)
    for run in h.runs:
        run.font.color.rgb = RGBColor.from_string("1B3A5C")
    for ln in _header_lines(con, es, v, gen, label):
        doc.add_paragraph(ln)
    note = doc.add_paragraph(LABEL)
    for run in note.runs:
        run.italic = True
        run.font.size = Pt(8)
    t = doc.add_table(rows=1, cols=len(TABLE_HEAD))
    DR._table_props(t, {k: (4, "#C8D0DB") for k in ("top", "left", "bottom", "right", "insideH", "insideV")})
    for cell, txt in zip(t.rows[0].cells, TABLE_HEAD):
        cell.text = ""
        cell.paragraphs[0].add_run(txt).bold = True
        DR._cell_shade(cell, "#EAF0F6")
    DR._repeat_header(t.rows[0])
    for e, row in zip(es, table_rows(es, tz, label)):
        cells = t.add_row().cells
        for i, (cell, txt) in enumerate(zip(cells, row)):
            cell.text = ""
            p = cell.paragraphs[0]
            lines = str(txt).split("\n")
            for j, ln in enumerate(lines):
                run = p.add_run(ln)
                if i in (1, 5):
                    run.font.size = Pt(7.5)
                if j < len(lines) - 1:
                    run.add_break()
        if e["kind"] == "correction":
            DR._cell_shade(cells[0], "#FFF4E0")
    if not es:
        t.add_row().cells[0].text = "No entries."
    DR._widths(t, [12, 40, 30, 26, 110, 49])
    doc.add_paragraph("")
    doc.add_heading("Declaration", level=2)
    doc.add_paragraph(decl)
    sig = doc.add_paragraph("\n\nSignature: ______________________    Name: ______________________    "
                            "Designation: ______________________    Date: ______________")
    del sig
    doc.core_properties.title = "Examination record (case diary)"
    doc.core_properties.author = TOOL_NAME
    doc.core_properties.created = datetime.fromtimestamp(gen, timezone.utc).replace(tzinfo=None)
    doc.core_properties.modified = datetime.fromtimestamp(gen, timezone.utc).replace(tzinfo=None)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_pdf(con, es, v, gen, tz, label, decl) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import LongTable, Paragraph, SimpleDocTemplate, Spacer, TableStyle

    from .report_render import pdf_render as PR
    PR.register_fonts()
    body = ParagraphStyle("b", fontName=PR.SANS, fontSize=8, leading=10)
    small = ParagraphStyle("s", parent=body, fontSize=7, leading=8.6)
    head = ParagraphStyle("h", parent=body, fontName=PR.SANS_B, textColor=colors.HexColor("#1B3A5C"))
    h1 = ParagraphStyle("h1", fontName=PR.SANS_B, fontSize=15, leading=19, textColor=colors.HexColor("#1B3A5C"))
    h2 = ParagraphStyle("h2", parent=h1, fontSize=11, leading=14)

    def P(text, style=body):
        return Paragraph(PR.markup(text, style.fontName)[0], style)
    title = "Examination record (case diary)"
    buf = io.BytesIO()
    with PR._LOCK:
        doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm,
                                topMargin=12 * mm, bottomMargin=14 * mm, title=title, author=TOOL_NAME, invariant=1)
        story = [P(title, h1), Spacer(1, 2 * mm)] + [P(ln, small) for ln in _header_lines(con, es, v, gen, label)]
        story += [P(LABEL, small), Spacer(1, 3 * mm)]
        data = [[P(x, head) for x in TABLE_HEAD]]
        styles = [("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C8D0DB")),
                  ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EAF0F6")), ("VALIGN", (0, 0), (-1, -1), "TOP")]
        for i, (e, row) in enumerate(zip(es, table_rows(es, tz, label)), 1):
            data.append([P(row[0]), P(row[1], small), P(row[2]), P(row[3]), P(row[4]), P(row[5], small)])
            if e["kind"] == "correction":
                styles.append(("BACKGROUND", (0, i), (0, i), colors.HexColor("#FFF4E0")))
        if not es:
            data.append([P("No entries.")] + [P("")] * 5)
        tbl = LongTable(data, colWidths=[w * mm for w in (12, 40, 30, 26, 110, 55)], repeatRows=1)
        tbl.setStyle(TableStyle(styles))
        story += [tbl, Spacer(1, 6 * mm), P("Declaration", h2), P(decl), Spacer(1, 12 * mm),
                  P("Signature: ______________________    Name: ______________________    "
                    "Designation: ______________________    Date: ______________")]

        def footer(canvas, d):
            canvas.saveState()
            canvas.setFont(PR.SANS, 7)
            canvas.drawString(12 * mm, 7 * mm, f"{title} \u2014 diary head hash {v['head_hash'] or ''}")
            canvas.drawRightString(landscape(A4)[0] - 12 * mm, 7 * mm, f"Page {d.page}")
            canvas.restoreState()
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def export(case, fmt: str, tz_name: str | None, actor: str | None, generated_at: float | None = None) -> dict:
    from .signing_texts import get_text
    con = case.db
    if fmt not in ("docx", "pdf"):
        _bad("format must be docx or pdf")
    tz, label = _tz(con, tz_name)
    gen = time.time() if generated_at is None else float(generated_at)
    es = entries(con)
    v = verify(con)
    decl, ph = get_text("diary_declaration")
    data = (render_docx if fmt == "docx" else render_pdf)(con, es, v, gen, tz, label, decl)
    out_dir = os.path.join(case.path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    name = f"diary-{datetime.fromtimestamp(gen, timezone.utc):%Y%m%d-%H%M%S}.{fmt}"
    p = os.path.join(out_dir, name)
    with open(p + ".tmp", "wb") as f:
        f.write(data)
    os.replace(p + ".tmp", p)
    sha = hashlib.sha256(data).hexdigest()
    case.audit("diary.export", actor=actor, target=name, detail={
        "format": fmt, "file": name, "sha256": sha, "bytes": len(data), "entries": len(es),
        "chain_status": v["status"], "head_id": v["head_id"], "head_hash": v["head_hash"], "timezone": label,
        "declaration_is_placeholder": ph, "tool_version": TOOL_VERSION})
    return {"file": name, "sha256": sha, "bytes": len(data), "format": fmt, "entries": len(es),
            "chain_status": v["status"], "declaration_is_placeholder": ph}


# ============================================================================ report annex
def report_section(con, settings: dict) -> list[dict]:
    from .report_render.common import resolve_tz
    tzname = (settings or {}).get("timezone")
    if not tzname:
        r = con.execute("SELECT value FROM case_info WHERE key='timezone'").fetchone()
        tzname = r[0] if r and r[0] else "UTC"
    tz, label = resolve_tz(tzname)
    if tz is None:
        tz, label = timezone.utc, "UTC"
    es = entries(con)
    v = verify(con)
    blocks: list[dict] = [{"t": "p", "text": LABEL}, {"t": "kv", "rows": [
        {"k": "Entries", "v": str(len(es))}, {"k": "Hash chain", "v": v["status"].upper()},
        {"k": "Head hash", "v": v["head_hash"] or "\u2014", "mono": True}]}]
    if not es:
        blocks.append({"t": "note", "tone": "info", "text": "No diary entries have been recorded."})
        return blocks
    blocks.append({"t": "table", "columns": [{"label": "No.", "w": 6}, {"label": "Recorded", "w": 18},
                                             {"label": "Examiner", "w": 12}, {"label": "Type", "w": 11},
                                             {"label": "Entry", "w": 35}, {"label": "References", "w": 18}],
                   "rows": table_rows(es, tz, label), "empty": "No entries."})
    return blocks


def has_entries(con) -> bool:
    try:
        return con.execute("SELECT 1 FROM diary_entries LIMIT 1").fetchone() is not None
    except Exception:  # noqa: BLE001
        return False


# ============================================================================ endpoints
@router.get("/cases/{c}/diary")
def list_entries(c: str, request: Request, kind: str | None = None, q: str | None = None,
                 item_id: int | None = None, finding_id: int | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        items = entries(con, {"kind": kind, "q": q, "item_id": item_id, "finding_id": finding_id})
        total = con.execute("SELECT COUNT(*) FROM diary_entries").fetchone()[0]
        head = con.execute("SELECT id, entry_hash FROM diary_entries ORDER BY id DESC LIMIT 1").fetchone()
    return {"items": items, "total": total, "head": {"id": head[0], "hash": head[1]} if head else None,
            "kinds": [{"value": k, "label": KIND_LABEL[k]} for k in KINDS]}


@router.post("/cases/{c}/diary")
def create_entry(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    with st.rw(c) as case:
        eid = add_entry(case, body or {}, actor_of(request))
        case.db.commit()
        return next(e for e in entries(case.db) if e["id"] == eid)


@router.get("/cases/{c}/diary/verify")
def verify_endpoint(c: str, request: Request):
    st = state_of(request)
    st.audit_flush(5)
    with st.ro(c) as case:
        res = verify(case.db)
        path = case.path
    st.audit(path, "diary.verify", actor_of(request), None, {"status": res["status"], "entries": res["entries"],
                                                            "head_hash": res["head_hash"]})
    return res


@router.post("/cases/{c}/diary/export")
def export_endpoint(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    st = state_of(request)
    with st.rw(c) as case:
        return export(case, str(body.get("format") or "docx").lower(), body.get("timezone"), actor_of(request))
