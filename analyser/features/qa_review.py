"""Peer review / quality assurance: a second examiner reviews the findings and the report.

  GET  /api/qa/checklist                               checklist template (per computer, configurable)
  PUT  /api/qa/checklist                               {items: [{key?, text}]}
  GET  /api/cases/{c}/qa                               -> {reviews: [...], open_review}
  POST /api/cases/{c}/qa/reviews                       {title?, report_id?, reviewer?, designation?, finding_ids?}
  GET  /api/cases/{c}/qa/reviews/{id}                  full review: checklist + findings with verdict history
  POST /api/cases/{c}/qa/reviews/{id}/checklist        {key, answer: yes|no|na, comment?}
  POST /api/cases/{c}/qa/reviews/{id}/findings/{fid}   {verdict: verified|disputed|query|response, comment?}
  POST /api/cases/{c}/qa/reviews/{id}/signoff          {reviewer, designation, conclusion, comment?,
                                                        sign?: {signer, pin, timestamp?}}
  GET  /api/cases/{c}/qa/reviews/{id}/verify           statement hash + DSC signature re-checked
  GET  /api/cases/{c}/qa/finding-status                -> {items: {finding_id: {verdict, review_id, ...}}}

Rules: answers and verdicts are append-only (database triggers refuse UPDATE/DELETE; the latest row counts and the
history is kept); each write is audited (qa.*, hash-chained). Each verdict stores the SHA-256 of the finding's content
at that moment, so a finding changed after it was verified shows as "changed since review". Sign-off freezes the
review (trigger), stores the canonical JSON statement and its SHA-256, and optionally a detached CMS signature made
with the reviewer's DSC token (copy written to exports/ for independent verification). The statutory declaration is
user-supplied text (signing_texts); a placeholder is printed until it is entered.

``report_section(con, settings)`` supplies the report annex "Peer review (quality assurance)".
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso
from analyser.core import audit_chain
from analyser.core.case import TOOL_NAME, TOOL_VERSION

router = APIRouter()

ANSWERS = ("yes", "no", "na")
ANSWER_LABEL = {"yes": "Yes", "no": "No", "na": "N/A"}
VERDICTS = ("verified", "disputed", "query", "response")
VERDICT_LABEL = {"verified": "Verified", "disputed": "Disputed", "query": "Query raised", "response": "Examiner response",
                 None: "Not reviewed"}
CONCLUSIONS = ("approved", "approved_with_comments", "not_approved")
CONCLUSION_LABEL = {"approved": "Approved", "approved_with_comments": "Approved with comments",
                    "not_approved": "Not approved"}
MAX_COMMENT = 8000
MAX_ITEMS = 60
DEFAULT_CHECKLIST = [
    {"key": "evidence_hashes", "text": "Evidence source hashes were verified against the acquisition records."},
    {"key": "custody", "text": "Chain of custody and evidence handling are documented for every source."},
    {"key": "tooling", "text": "Tools, versions and processing settings used are recorded in the report."},
    {"key": "integrity", "text": "The case integrity check (audit chain, stored natives) passed or failures are explained."},
    {"key": "reproducible", "text": "Each finding can be located and reproduced from the case data (path, hash, record)."},
    {"key": "time", "text": "Times are stated with their time zone and the basis of each timestamp is explained."},
    {"key": "supported", "text": "Conclusions are supported by the findings and do not go beyond them."},
    {"key": "aids", "text": "Investigative aids (AI, OCR, heuristics, scores) are labelled as such and verified manually."},
    {"key": "limitations", "text": "Limitations, exceptions and items not examined are disclosed."},
    {"key": "report", "text": "The report is complete, legible and consistent with the case data."},
]


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _clean(v, n: int = MAX_COMMENT) -> str | None:
    if v is None:
        return None
    s = str(v).replace("\r\n", "\n").strip()
    return s[:n] or None


def _one_line(v, n: int = 160) -> str | None:
    return " ".join(str(v or "").split())[:n] or None


# ============================================================================ checklist template
def _template_path() -> str:
    from analyser.runtime import data_dir
    return os.path.join(data_dir(), "qa_checklist.json")


def load_template() -> list[dict]:
    try:
        with open(_template_path(), encoding="utf-8") as f:
            raw = json.load(f)
        items = [x for x in raw.get("items", []) if isinstance(x, dict) and x.get("key") and x.get("text")]
        if items:
            return items
    except (OSError, ValueError, AttributeError):
        pass
    return [dict(x) for x in DEFAULT_CHECKLIST]


def save_template(items) -> list[dict]:
    if not isinstance(items, list) or not items:
        _bad("items must be a non-empty list")
    if len(items) > MAX_ITEMS:
        _bad(f"At most {MAX_ITEMS} checklist items")
    out, keys = [], set()
    for i, x in enumerate(items):
        if isinstance(x, str):
            x = {"text": x}
        if not isinstance(x, dict):
            _bad("Each item must be {key?, text}")
        text = _one_line(x.get("text"), 500)
        if not text:
            continue
        key = re.sub(r"[^a-z0-9_]+", "_", str(x.get("key") or "").lower()).strip("_")[:40] or f"item_{i + 1}"
        while key in keys:
            key += "_"
        keys.add(key)
        out.append({"key": key, "text": text})
    if not out:
        _bad("The checklist needs at least one item")
    p = _template_path()
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"items": out}, f, indent=2, ensure_ascii=False)
    os.replace(p + ".tmp", p)
    return out


@router.get("/qa/checklist")
def get_checklist():
    return {"items": load_template(), "default": DEFAULT_CHECKLIST}


@router.put("/qa/checklist")
def put_checklist(body: dict = Body(...)):
    if (body or {}).get("reset"):
        try:
            os.remove(_template_path())
        except OSError:
            pass
        return {"items": load_template()}
    return {"items": save_template((body or {}).get("items"))}


# ============================================================================ helpers
def finding_hash(row) -> str:
    """SHA-256 of a finding's reviewable content (title, narrative, significance, target, excerpt, provenance)."""
    d = {k: row[k] for k in ("title", "comment", "significance", "target_kind", "item_id", "artifact_id", "entity_id",
                             "excerpt", "provenance")}
    return hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def _findings(con, ids: list[int] | None = None) -> dict[int, dict]:
    sql = ("SELECT f.id, f.title, f.comment, f.significance, f.target_kind, f.item_id, f.artifact_id, f.entity_id, "
           "f.excerpt, f.provenance, f.created_by, f.folder_id, i.vpath, i.sha256 FROM findings f "
           "LEFT JOIN items i ON i.id = f.item_id")
    rows = con.execute(sql + " ORDER BY f.folder_id, f.position, f.id").fetchall()
    cols = ["id", "title", "comment", "significance", "target_kind", "item_id", "artifact_id", "entity_id", "excerpt",
            "provenance", "created_by", "folder_id", "vpath", "sha256"]
    out = {}
    want = set(ids) if ids is not None else None
    for r in rows:
        d = dict(zip(cols, r))
        if want is not None and d["id"] not in want:
            continue
        d["content_sha256"] = finding_hash(d)
        out[d["id"]] = d
    return out


def _review_row(con, rid: int) -> dict:
    cur = con.execute("SELECT * FROM qa_reviews WHERE id=?", (rid,))
    cols = [c[0] for c in cur.description]
    r = cur.fetchone()
    if not r:
        _bad(f"QA review not found: {rid}", 404)
    d = dict(zip(cols, r))
    for k in ("report_files", "scope", "checklist", "signer"):
        try:
            d[k] = json.loads(d[k]) if d[k] else ([] if k != "signer" else None)
        except ValueError:
            d[k] = None
    return d


def _answers(con, rid: int) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for _id, key, ans, com, at, by in con.execute(
            "SELECT id, key, answer, comment, at, by FROM qa_checklist_answers WHERE review_id=? ORDER BY id", (rid,)):
        out.setdefault(key, []).append({"id": _id, "answer": ans, "comment": com, "at": iso(at), "by": by})
    return out


def _verdicts(con, rid: int | None = None) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    q = "SELECT id, review_id, finding_id, verdict, comment, finding_sha256, at, by FROM qa_finding_verdicts"
    args: tuple = ()
    if rid is not None:
        q += " WHERE review_id=?"
        args = (rid,)
    for _id, r, fid, v, com, sha, at, by in con.execute(q + " ORDER BY id", args):
        out.setdefault(fid, []).append({"id": _id, "review_id": r, "verdict": v, "comment": com,
                                        "finding_sha256": sha, "at": iso(at), "by": by})
    return out


def current_verdict(history: list[dict]) -> dict | None:
    """Latest status-changing verdict (examiner 'response' rows don't change the status)."""
    for h in reversed(history or []):
        if h["verdict"] != "response":
            return h
    return None


def review_detail(con, rid: int) -> dict:
    r = _review_row(con, rid)
    ans = _answers(con, rid)
    checklist = []
    for it in r["checklist"] or []:
        hist = ans.get(it["key"], [])
        checklist.append({**it, "answer": hist[-1]["answer"] if hist else None,
                          "comment": hist[-1]["comment"] if hist else None, "history": hist})
    fs = _findings(con, r["scope"] or [])
    vh = _verdicts(con, rid)
    findings = []
    for fid in r["scope"] or []:
        f = fs.get(fid)
        hist = vh.get(fid, [])
        cur = current_verdict(hist)
        findings.append({"id": fid, "title": f["title"] if f else None, "missing": f is None,
                         "significance": f["significance"] if f else None, "vpath": f["vpath"] if f else None,
                         "sha256": f["sha256"] if f else None, "created_by": f["created_by"] if f else None,
                         "content_sha256": f["content_sha256"] if f else None,
                         "verdict": cur["verdict"] if cur else None,
                         "changed_since_review": bool(cur and f and cur["finding_sha256"] != f["content_sha256"]),
                         "history": hist})
    counts = {v: sum(1 for f in findings if f["verdict"] == v) for v in ("verified", "disputed", "query")}
    counts["not_reviewed"] = sum(1 for f in findings if not f["verdict"])
    counts["changed"] = sum(1 for f in findings if f["changed_since_review"])
    answered = sum(1 for c in checklist if c["answer"])
    r.pop("signature", None)
    r["has_signature"] = bool(con.execute("SELECT signature IS NOT NULL FROM qa_reviews WHERE id=?", (rid,))
                              .fetchone()[0])
    for k in ("opened_at", "signed_off_at"):
        r[k] = iso(r[k])
    examiners = sorted({f["created_by"] for f in fs.values() if f.get("created_by")})
    r["self_review"] = bool(r.get("reviewer") and r["reviewer"] in examiners)
    return {**r, "checklist": checklist, "findings": findings, "counts": counts,
            "checklist_answered": answered, "checklist_total": len(checklist), "finding_examiners": examiners,
            "conclusion_label": CONCLUSION_LABEL.get(r.get("conclusion"))}


def _open_review(con, rid: int) -> dict:
    r = _review_row(con, rid)
    if r["status"] != "open":
        _bad("This QA review has been signed off and is frozen. Open a new review to record further checks.", 409)
    return r


# ============================================================================ actions
def open_review(case, body: dict, actor: str | None) -> int:
    con = case.db
    title = _one_line(body.get("title"), 200) or "Peer review"
    report_id = body.get("report_id")
    files = None
    if report_id not in (None, ""):
        try:
            report_id = int(report_id)
        except (TypeError, ValueError):
            _bad("report_id must be an integer")
        row = con.execute("SELECT files FROM reports WHERE id=?", (report_id,)).fetchone()
        if not row:
            _bad(f"Report not found: {report_id}", 404)
        try:
            files = [{"format": f.get("format"), "file": f.get("file"), "sha256": f.get("sha256")}
                     for f in json.loads(row[0] or "[]")]
        except ValueError:
            files = []
    else:
        report_id = None
    all_ids = [r[0] for r in con.execute("SELECT id FROM findings ORDER BY folder_id, position, id")]
    ids = body.get("finding_ids")
    if ids is not None:
        if not isinstance(ids, list) or not all(isinstance(x, int) for x in ids):
            _bad("finding_ids must be a list of integers")
        have = set(all_ids)
        bad = [x for x in ids if x not in have]
        if bad:
            _bad(f"Finding not found: {', '.join(map(str, bad[:10]))}", 404)
        scope = [x for x in all_ids if x in set(ids)]
    else:
        scope = all_ids
    checklist = load_template()
    now = time.time()
    cur = con.execute(
        "INSERT INTO qa_reviews(title, report_id, report_files, scope, checklist, reviewer, designation, opened_at, "
        "opened_by) VALUES (?,?,?,?,?,?,?,?,?)",
        (title, report_id, json.dumps(files) if files is not None else None, json.dumps(scope),
         json.dumps(checklist, ensure_ascii=False), _one_line(body.get("reviewer"), 120) or actor,
         _one_line(body.get("designation"), 160), now, actor))
    rid = cur.lastrowid
    case.audit("qa.open", actor=actor, target=str(rid), detail={
        "review_id": rid, "title": title, "report_id": report_id, "report_files": files, "findings": len(scope),
        "checklist": [c["key"] for c in checklist]})
    return rid


def answer(case, rid: int, body: dict, actor: str | None) -> None:
    r = _open_review(case.db, rid)
    key = str(body.get("key") or "")
    if key not in {c["key"] for c in r["checklist"]}:
        _bad(f"Unknown checklist item: {key}")
    ans = str(body.get("answer") or "").lower()
    if ans not in ANSWERS:
        _bad("answer must be yes, no or na")
    com = _clean(body.get("comment"))
    if ans == "no" and not com:
        _bad("Explain a 'No' answer in the comment")
    case.db.execute("INSERT INTO qa_checklist_answers(review_id, key, answer, comment, at, by) VALUES (?,?,?,?,?,?)",
                    (rid, key, ans, com, time.time(), actor))
    case.audit("qa.checklist", actor=actor, target=str(rid), detail={"review_id": rid, "key": key, "answer": ans,
                                                                       "comment": com})


def verdict(case, rid: int, fid: int, body: dict, actor: str | None) -> None:
    r = _open_review(case.db, rid)
    if fid not in (r["scope"] or []):
        _bad(f"Finding {fid} is not in the scope of this review", 404)
    v = str(body.get("verdict") or "").lower()
    if v not in VERDICTS:
        _bad("verdict must be verified, disputed, query or response")
    com = _clean(body.get("comment"))
    if v in ("disputed", "query", "response") and not com:
        _bad("A comment is required for a dispute, a query or a response")
    fs = _findings(case.db, [fid])
    if fid not in fs:
        _bad(f"Finding not found: {fid}", 404)
    sha = fs[fid]["content_sha256"]
    case.db.execute("INSERT INTO qa_finding_verdicts(review_id, finding_id, verdict, comment, finding_sha256, at, by) "
                    "VALUES (?,?,?,?,?,?,?)", (rid, fid, v, com, sha, time.time(), actor))
    case.audit("qa.finding", actor=actor, target=f"finding:{fid}", detail={
        "review_id": rid, "finding_id": fid, "verdict": v, "comment": com, "finding_sha256": sha})


def build_statement(con, rid: int, *, reviewer, designation, conclusion, comment, signed_off_at: float) -> dict:
    from .signing_texts import get_text
    d = review_detail(con, rid)
    decl, ph = get_text("qa_signoff_declaration")
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info WHERE key IN ('name','case_number')")}
    return {
        "statement": "case-analyser/qa-signoff/v1", "tool": TOOL_NAME, "tool_version": TOOL_VERSION,
        "case": {"name": info.get("name"), "case_number": info.get("case_number")},
        "review_id": rid, "title": d["title"], "report_id": d["report_id"], "report_files": d["report_files"],
        "reviewer": reviewer, "designation": designation, "conclusion": conclusion, "comment": comment,
        "signed_off_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(signed_off_at)),
        "checklist": [{"key": c["key"], "text": c["text"], "answer": c["answer"], "comment": c["comment"]}
                      for c in d["checklist"]],
        "findings": [{"id": f["id"], "title": f["title"], "verdict": f["verdict"], "content_sha256": f["content_sha256"],
                      "changed_since_review": f["changed_since_review"]} for f in d["findings"]],
        "counts": d["counts"], "audit_chain": audit_chain.anchor(con),
        "declaration": decl, "declaration_is_placeholder": ph,
    }


def canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def signoff(case, rid: int, body: dict, actor: str | None, tsa_url: str | None = None) -> dict:
    con = case.db
    r = _open_review(con, rid)
    reviewer = _one_line(body.get("reviewer"), 120) or r.get("reviewer") or actor
    designation = _one_line(body.get("designation"), 160) or r.get("designation")
    if not reviewer:
        _bad("Enter the reviewer's name")
    if not designation:
        _bad("Enter the reviewer's designation")
    conclusion = str(body.get("conclusion") or "").lower()
    if conclusion not in CONCLUSIONS:
        _bad("conclusion must be approved, approved_with_comments or not_approved")
    comment = _clean(body.get("comment"))
    d = review_detail(con, rid)
    missing = [c["key"] for c in d["checklist"] if not c["answer"]]
    if missing:
        _bad(f"Answer every checklist item before signing off ({len(missing)} open)")
    if conclusion == "approved" and (d["counts"]["disputed"] or d["counts"]["query"]):
        _bad("Findings are disputed or queried: choose 'Approved with comments' or 'Not approved'")
    if conclusion != "approved" and not comment:
        _bad("Add a comment explaining the conclusion")
    now = time.time()
    stmt = build_statement(con, rid, reviewer=reviewer, designation=designation, conclusion=conclusion,
                           comment=comment, signed_off_at=now)
    data = canonical(stmt)
    sha = hashlib.sha256(data).hexdigest()
    sig = signer_info = sig_file = None
    sign = body.get("sign")
    spec = None
    if sign:
        from . import signing as S
        from . import signing_core as SC
        spec = S.resolve_spec(sign.get("signer"))
        try:
            sig, signer_info = SC.sign_bytes_with(spec, sign.get("pin"), data, tsa_url=tsa_url)
        except SC.SigningError as e:
            _bad(str(e), 422)
    if sig is not None:
        out_dir = os.path.join(case.path, "exports")
        os.makedirs(out_dir, exist_ok=True)
        base = f"qa-review-{rid}-signoff.json"
        for name, blob in ((base, data), (base + ".p7s", sig)):
            p = os.path.join(out_dir, name)
            with open(p + ".tmp", "wb") as f:
                f.write(blob)
            os.replace(p + ".tmp", p)
        sig_file = base + ".p7s"
    con.execute("UPDATE qa_reviews SET status='signed_off', reviewer=?, designation=?, conclusion=?, signoff_comment=?, "
                "signed_off_at=?, statement=?, statement_sha256=?, signature=?, signature_file=?, signer=? WHERE id=?",
                (reviewer, designation, conclusion, comment, now, data.decode("utf-8"), sha, sig, sig_file,
                 json.dumps(signer_info) if signer_info else None, rid))
    if sig is not None:
        from . import signing as S
        S.record(case, kind="cms", level="CAdES-B-T" if tsa_url else "CAdES-B-B", purpose="qa_signoff",
                 source_file=f"qa-review-{rid}-signoff.json", source_sha256=sha, output_file=sig_file,
                 output_sha256=hashlib.sha256(sig).hexdigest(), cert=signer_info, spec=spec, tsa_url=tsa_url,
                 reason="QA review sign-off", location=None, actor=actor)
    case.audit("qa.signoff", actor=actor, target=str(rid), detail={
        "review_id": rid, "reviewer": reviewer, "designation": designation, "conclusion": conclusion,
        "statement_sha256": sha, "counts": d["counts"], "dsc_signed": sig is not None,
        "signer_subject": (signer_info or {}).get("subject"), "cert_sha256": (signer_info or {}).get("sha256"),
        "declaration_is_placeholder": stmt["declaration_is_placeholder"]})
    return {"review_id": rid, "statement_sha256": sha, "dsc_signed": sig is not None, "signature_file": sig_file,
            "signer": signer_info}


def verify_review(con, rid: int) -> dict:
    r = _review_row(con, rid)
    if r["status"] != "signed_off":
        return {"review_id": rid, "status": "open", "summary": "Not signed off yet."}
    data = (r["statement"] or "").encode("utf-8")
    ok_hash = hashlib.sha256(data).hexdigest() == r["statement_sha256"]
    out = {"review_id": rid, "status": "signed_off", "statement_sha256": r["statement_sha256"], "hash_ok": ok_hash}
    sig = con.execute("SELECT signature FROM qa_reviews WHERE id=?", (rid,)).fetchone()[0]
    if sig:
        from . import signing as S
        from . import signing_core as SC
        try:
            out["signature"] = SC.verify_detached(data, bytes(sig), S.trust_store())
        except SC.SigningError as e:
            out["signature"] = {"overall": "error", "error": str(e)}
    out["overall"] = ("invalid" if not ok_hash else
                      (out["signature"]["overall"] if sig else "hash_only"))
    return out


def finding_status(con) -> dict[int, dict]:
    """Current QA status of each finding: latest verdict in the most recent review that has one."""
    fs = _findings(con)
    reviews = {r[0]: {"status": r[1], "reviewer": r[2]} for r in
               con.execute("SELECT id, status, reviewer FROM qa_reviews")}
    out: dict[int, dict] = {}
    for fid, hist in _verdicts(con).items():
        by_review: dict[int, list] = {}
        for h in hist:
            by_review.setdefault(h["review_id"], []).append(h)
        for rid in sorted(by_review, reverse=True):
            cur = current_verdict(by_review[rid])
            if cur:
                f = fs.get(fid)
                out[fid] = {"verdict": cur["verdict"], "label": VERDICT_LABEL[cur["verdict"]], "review_id": rid,
                            "review_status": reviews.get(rid, {}).get("status"), "by": cur["by"], "at": cur["at"],
                            "comment": cur["comment"],
                            "changed_since_review": bool(f and f["content_sha256"] != cur["finding_sha256"])}
                break
    return out


# ============================================================================ report annex
def has_reviews(con) -> bool:
    try:
        return con.execute("SELECT 1 FROM qa_reviews LIMIT 1").fetchone() is not None
    except Exception:  # noqa: BLE001
        return False


def report_section(con, settings: dict) -> list[dict]:
    """Report-model blocks for the annex 'Peer review (quality assurance)': every review, newest first."""
    rows = [r[0] for r in con.execute("SELECT id FROM qa_reviews ORDER BY id DESC")]
    blocks: list[dict] = [{"t": "p", "text": (
        "Peer review by a second examiner. Checklist answers and per-finding verdicts are recorded append-only and "
        "hash-chained in the case audit log; a signed-off review is frozen and identified by the SHA-256 of its "
        "sign-off statement.")}]
    if not rows:
        blocks.append({"t": "note", "tone": "info", "text": "No peer review has been recorded for this case."})
        return blocks
    for rid in rows:
        d = review_detail(con, rid)
        status = ("Signed off " + (d["signed_off_at"] or "")) if d["status"] == "signed_off" else "Open (not signed off)"
        blocks.append({"t": "subhead", "text": f"QA review {rid}: {d['title']}"})
        kv = [["Status", status], ["Reviewer", d.get("reviewer") or "\u2014"],
              ["Designation", d.get("designation") or "\u2014"],
              ["Conclusion", d.get("conclusion_label") or "\u2014"],
              ["Opened", f"{d['opened_at']} by " + (d.get("opened_by") or "\u2014")]]
        if d.get("report_id"):
            kv.append(["Report reviewed", f"Report {d['report_id']}: " + "; ".join(
                f"{f.get('file')} (SHA-256 {f.get('sha256')})" for f in d.get("report_files") or [])])
        if d["status"] == "signed_off":
            kv.append(["Sign-off statement SHA-256", d.get("statement_sha256") or ""])
            signer = d.get("signer") or {}
            kv.append(["Digital signature", (f"Detached CMS by {signer.get('subject')} (certificate SHA-256 "
                                             f"{signer.get('sha256')}); file exports/{d.get('signature_file')}")
                       if d.get("has_signature") else "Not digitally signed"])
        if d.get("self_review"):
            kv.append(["Note", "The reviewer also created findings in scope (not an independent review of those)."])
        blocks.append({"t": "kv", "rows": [{"k": k, "v": v, **({"mono": True} if "SHA-256" in k else {})}
                                           for k, v in kv]})
        if d.get("signoff_comment"):
            blocks.append({"t": "p", "text": "Reviewer's comment: " + d["signoff_comment"]})
        blocks.append({"t": "table", "columns": [{"label": "Checklist item", "w": 62}, {"label": "Answer", "w": 10},
                                                 {"label": "Comment", "w": 28}],
                       "rows": [[c["text"], ANSWER_LABEL.get(c["answer"], "Open"), c.get("comment") or ""]
                                for c in d["checklist"]], "empty": "No checklist."})
        c = d["counts"]
        blocks.append({"t": "p", "text": (
            f"{len(d['findings'])} finding(s) in scope: {c['verified']} verified, {c['disputed']} disputed, "
            f"{c['query']} with an open query, {c['not_reviewed']} not reviewed"
            + (f"; {c['changed']} changed after the verdict was given" if c["changed"] else "") + ".")})
        frows = []
        for f in d["findings"]:
            last = current_verdict(f["history"])
            notes = "; ".join(f"{h['by'] or '?'} ({VERDICT_LABEL[h['verdict']]}): {h['comment']}"
                              for h in f["history"] if h.get("comment"))
            frows.append([f"F{f['id']}", f["title"] or "(finding removed)",
                          VERDICT_LABEL[f["verdict"]] + (" \u2014 changed since review" if f["changed_since_review"]
                                                         else ""),
                          (last or {}).get("by") or "", notes])
        blocks.append({"t": "table", "columns": [{"label": "Finding", "w": 9}, {"label": "Title", "w": 33},
                                                 {"label": "QA status", "w": 16}, {"label": "By", "w": 12},
                                                 {"label": "Comments", "w": 30}],
                       "rows": frows, "empty": "No findings in scope."})
        if d["status"] == "signed_off":
            try:
                decl = json.loads(con.execute("SELECT statement FROM qa_reviews WHERE id=?", (rid,)).fetchone()[0]
                                  ).get("declaration")
            except (ValueError, TypeError, AttributeError):
                decl = None
            if decl:
                blocks.append({"t": "p", "text": "Declaration: " + decl})
    return blocks


# ============================================================================ endpoints
def _summary(con) -> list[dict]:
    out = []
    for rid, in con.execute("SELECT id FROM qa_reviews ORDER BY id DESC").fetchall():
        d = review_detail(con, rid)
        out.append({k: d[k] for k in ("id", "title", "status", "reviewer", "designation", "conclusion",
                                      "conclusion_label", "opened_at", "opened_by", "signed_off_at", "report_id",
                                      "counts", "checklist_answered", "checklist_total", "has_signature",
                                      "statement_sha256", "self_review")} | {"findings": len(d["findings"])})
    return out


@router.get("/cases/{c}/qa")
def list_reviews(c: str, request: Request):
    with state_of(request).ro(c) as case:
        reviews = _summary(case.db)
    return {"reviews": reviews, "open_review": next((r["id"] for r in reviews if r["status"] == "open"), None)}


@router.post("/cases/{c}/qa/reviews")
def create_review(c: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    with st.rw(c) as case:
        rid = open_review(case, body or {}, actor_of(request))
        case.db.commit()
        return review_detail(case.db, rid)


@router.get("/cases/{c}/qa/reviews/{rid}")
def get_review(c: str, rid: int, request: Request):
    with state_of(request).ro(c) as case:
        return review_detail(case.db, rid)


@router.post("/cases/{c}/qa/reviews/{rid}/checklist")
def post_answer(c: str, rid: int, request: Request, body: dict = Body(...)):
    st = state_of(request)
    with st.rw(c) as case:
        answer(case, rid, body or {}, actor_of(request))
        case.db.commit()
        return review_detail(case.db, rid)


@router.post("/cases/{c}/qa/reviews/{rid}/findings/{fid}")
def post_verdict(c: str, rid: int, fid: int, request: Request, body: dict = Body(...)):
    st = state_of(request)
    with st.rw(c) as case:
        verdict(case, rid, fid, body or {}, actor_of(request))
        case.db.commit()
        return review_detail(case.db, rid)


@router.post("/cases/{c}/qa/reviews/{rid}/signoff")
def post_signoff(c: str, rid: int, request: Request, body: dict = Body(...)):
    body = body or {}
    tsa = None
    if body.get("sign"):
        from .signing import tsa_for
        tsa = tsa_for(body["sign"])
    st = state_of(request)
    st.audit_flush(5)
    with st.rw(c) as case:
        res = signoff(case, rid, body, actor_of(request), tsa_url=tsa)
        case.db.commit()
        res["review"] = review_detail(case.db, rid)
        return res


@router.get("/cases/{c}/qa/reviews/{rid}/verify")
def get_verify(c: str, rid: int, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        res = verify_review(case.db, rid)
        path = case.path
    st.audit(path, "qa.verify", actor_of(request), str(rid), {"overall": res.get("overall")})
    return res


@router.get("/cases/{c}/qa/finding-status")
def get_finding_status(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return {"items": {str(k): v for k, v in finding_status(case.db).items()}}
