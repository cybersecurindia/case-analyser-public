"""Case templates by crime type: apply a ready-made investigative set-up to a case.

A template (analyser/features/templates_store.py; bundled files in analyser/data/templates/) bundles, for one crime
type: keyword packs (English, Hindi, romanised Hindi, some regional terms), regex patterns for identifiers the entity
extractors do not already produce, a processing-options preset, automation rules ("priority review"), artifact
categories and entity types to emphasise, report sections (finding folders = report outline) and a checklist of
investigative questions. Templates are versioned JSON data files; the examiner can import, copy, edit and export
them (workstation library <data_dir>/templates/).

Applying a template to a case (at case creation in Case Processor, or later from Templates in Case Examiner):

* each keyword pack and each pattern becomes a keyword list named '<template>: <pack>' (an existing list with that
  name is reused, never changed); literal Indic-script terms become regular expressions with script-aware word
  boundaries (see templates_store.list_term);
* each rule becomes an automation rule '[<template>] <rule>' whose keyword-pack condition points at those lists
  (existing rule with the same name is reused);
* each report section becomes a top-level finding folder (existing folder with the same name is reused);
* the checklist is copied into the case (tpl_checklist) for the examiner to answer;
* the processing preset is NOT applied to evidence already processed: it is returned as a recommendation (the
  Processor's new-case wizard merges it into the options the examiner then reviews).

Every application is recorded in tpl_applications with the exact template JSON, its SHA-256 and a change log
(created vs reused objects), and audited ('template.apply'). An application can be removed: keyword lists and rules
it created are deleted, folders it created are deleted only while empty, checklist answers are preserved in the
removal record ('template.remove'). Item data is never modified. Keyword hits and rule matches are leads for review,
not evidence.

  GET    /api/templates                               library summaries
  GET    /api/templates/audit                         library change log
  POST   /api/templates/validate                      {template} -> {ok, template | error}
  POST   /api/templates                               {template} import / save (user library)
  GET    /api/templates/{id}                          full template + source + sha256
  POST   /api/templates/{id}/copy                     {id, name} -> new user template
  DELETE /api/templates/{id}                          delete the user copy (bundled one is restored)
  GET    /api/templates/{id}/export                   JSON download
  GET    /api/cases/{c}/templates                     applications + checklist
  POST   /api/cases/{c}/templates/preview             {template_id, include?} -> plan (nothing written)
  POST   /api/cases/{c}/templates/apply               {template_id, include?, run_now?} -> application
  POST   /api/cases/{c}/templates/applications/{a}/remove
  PUT    /api/cases/{c}/templates/checklist/{id}      {status?, answer?}
  GET    /api/cases/{c}/templates/checklist.csv
  GET    /api/cases/{c}/templates/{id}/test           per-term hit counts on this case (nothing written)
"""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks

from . import templates_eval as E
from . import templates_store as S

router = APIRouter()

PARTS = ("keyword_lists", "rules", "report_sections", "checklist")
CHECK_STATUS = ("open", "answered", "not_applicable")
ANSWER_MAX = 5000
TEST_BUDGET_S = 30.0
TEST_MAX_ITEMS = 50_000
TEST_TEXT_CAP = 1_000_000
DISCLAIMER = ("Keyword hits, pattern matches and rule tags are investigative leads produced by starter lists; they "
              "must be reviewed by the examiner and are not evidence on their own.")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _reader_guard():
    from analyser import edition
    if edition.is_reader():
        _bad(edition.READER_MESSAGE, 403)


def _get_template(tid: str) -> dict:
    try:
        return S.get(tid)
    except KeyError:
        _bad(f"Template not found: {tid}", 404)
    except S.TemplateError as e:          # a bundled file failed validation: a packaging problem
        _bad(f"Template library error: {e}", 500)


def _summary(e: dict) -> dict:
    t = e.get("template")
    if t is None:
        return {"id": e.get("id"), "error": e.get("error"), "source": "user"}
    return {"id": t["id"], "name": t["name"], "version": t["version"], "status": t["status"], "summary": t["summary"],
            "law": t["law"], "sensitive": t["sensitive"], "source": e["source"],
            "overrides_bundled": e["overrides_bundled"], "bundled_version": e.get("bundled_version"),
            "sha256": e["sha256"], "user_error": e.get("user_error"),
            "counts": {"packs": len(t["packs"]), "terms": sum(len(p["terms"]) for p in t["packs"]),
                       "patterns": len(t["patterns"]), "rules": len(t["rules"]),
                       "report_sections": len(t["report_sections"]), "checklist": len(t["checklist"])},
            "processing": t["processing"]}


def _include(body: dict) -> dict:
    inc = body.get("include")
    if inc is None:
        return {p: True for p in PARTS}
    if not isinstance(inc, dict):
        _bad("include must be an object like {keyword_lists: true, rules: true, ...}")
    unknown = [k for k in inc if k not in PARTS]
    if unknown:
        _bad(f"Unknown include key(s): {', '.join(unknown)}")
    return {p: inc.get(p, True) is not False for p in PARTS}


# ================================================================================================ plan / apply
def list_name(t: dict, label: str) -> str:
    return f"{t['name']}: {label}"[:200]


def rule_name(t: dict, name: str) -> str:
    return f"[{t['name']}] {name}"[:200]


def _list_specs(t: dict) -> list[dict]:
    out = []
    for p in t["packs"]:
        out.append({"ref": p["id"], "name": list_name(t, p["name"]), "strength": p["strength"],
                    "rows": [S.list_term(x) for x in p["terms"]]})
    for p in t["patterns"]:
        out.append({"ref": f"patterns:{p['id']}", "name": list_name(t, f"pattern {p['name']}"), "strength": p["strength"],
                    "rows": [S.pattern_term(p)]})
    return out


def needed_refs(t: dict, inc: dict) -> set:
    """Keyword-list refs to create: every pack / pattern, or (rules only) those the rules use."""
    refs = {s["ref"] for s in _list_specs(t)}
    if inc["keyword_lists"]:
        return refs
    need = set()
    if inc["rules"]:
        for rd in t["rules"]:
            if rd["condition"]["type"] == "keyword_pack":
                for ref in rd["condition"]["packs"]:
                    need |= {k for k in refs if k.startswith("patterns:")} if ref == "patterns" else {ref}
    return need


def plan(con, t: dict, inc: dict) -> dict:
    """What applying would do: per object 'create' or 'reuse' (nothing is written)."""
    lists = []
    need = needed_refs(t, inc)
    for spec in _list_specs(t):
        if spec["ref"] not in need:
            continue
        r = con.execute("SELECT id FROM keyword_lists WHERE name=? ORDER BY id LIMIT 1", (spec["name"],)).fetchone()
        lists.append({"ref": spec["ref"], "name": spec["name"], "strength": spec["strength"],
                      "terms": len(spec["rows"]), "action": "reuse" if r else "create", "id": r[0] if r else None})
    rules = []
    if inc["rules"]:
        for rd in t["rules"]:
            n = rule_name(t, rd["name"])
            r = con.execute("SELECT id FROM automation_rules WHERE name=? ORDER BY id LIMIT 1", (n,)).fetchone()
            rules.append({"name": n, "enabled": rd["enabled"], "action": "reuse" if r else "create",
                          "id": r[0] if r else None, "condition": rd["condition"], "then": rd["action"]})
    folders = []
    if inc["report_sections"]:
        for s in t["report_sections"]:
            r = con.execute("SELECT id FROM finding_folders WHERE parent_id IS NULL AND lower(name)=lower(?) "
                            "ORDER BY id LIMIT 1", (s["name"],)).fetchone()
            folders.append({"name": s["name"], "action": "reuse" if r else "create", "id": r[0] if r else None})
    have = set()
    if inc["checklist"]:
        have = {r[0] for r in con.execute(
            "SELECT c.qid FROM tpl_checklist c JOIN tpl_applications a ON a.id=c.application_id "
            "WHERE a.template_id=? AND a.removed_at IS NULL", (t["id"],))}
    check = {"add": len([c for c in t["checklist"] if c["id"] not in have]) if inc["checklist"] else 0,
             "already_present": len(have)}
    prior = [{"id": r[0], "version": r[1], "applied_at": iso(r[2]), "sha256": r[3]} for r in con.execute(
        "SELECT id, version, applied_at, sha256 FROM tpl_applications WHERE template_id=? AND removed_at IS NULL "
        "ORDER BY id", (t["id"],))]
    items = con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0").fetchone()[0]
    return {"template": {"id": t["id"], "name": t["name"], "version": t["version"]}, "include": inc,
            "keyword_lists": lists, "rules": rules, "folders": folders, "checklist": check,
            "processing": t["processing"], "processing_notes": t["processing_notes"], "prior_applications": prior,
            "case_items": items, "hash_sets": t["hash_sets"], "disclaimer": DISCLAIMER}


def _resolve_condition(cond: dict, list_ids: dict[str, int]) -> dict:
    if cond["type"] != "keyword_pack":
        if cond["type"] == "entity_type":
            et = cond["entity_type"]
            return {"type": "entity_type", "entity_type": et if len(et) > 1 else et[0]}
        return cond
    refs = []
    for ref in cond["packs"]:
        if ref == "patterns":
            refs += [k for k in list_ids if k.startswith("patterns:")]
        else:
            refs.append(ref)
    ids = sorted({list_ids[r] for r in refs if r in list_ids})
    if not ids:
        raise ValueError("none of the rule's keyword packs exist in the case")
    if len(ids) == 1:
        return {"type": "keyword_list", "list_id": ids[0]}
    return {"type": "search", "request": {"q": "", "filters": {"keyword_list": ids}}}


def apply_template(con, entry: dict, inc: dict, actor: str | None) -> dict:
    """Write the template into the case (caller commits). Returns the application record."""
    from . import automation as AU
    t = entry["template"]
    now = time.time()
    p = plan(con, t, inc)
    changes: dict = {"keyword_lists": [], "rules": [], "folders": [], "checklist": {}, "skipped": []}

    # keyword lists (always created when rules need them)
    list_ids: dict[str, int] = {}
    specs = {s["ref"]: s for s in _list_specs(t)}
    for pl in p["keyword_lists"]:
        spec = specs[pl["ref"]]
        if pl["id"] is not None:
            list_ids[pl["ref"]] = pl["id"]
            changes["keyword_lists"].append({"id": pl["id"], "name": spec["name"], "ref": pl["ref"], "created": False,
                                             "terms": len(spec["rows"])})
            continue
        lid = con.execute("INSERT INTO keyword_lists(name, created_at) VALUES (?, ?)", (spec["name"], now)).lastrowid
        con.executemany("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (?,?,?,?)",
                        [(lid, r["term"], int(r["is_regex"]), int(r["case_sensitive"])) for r in spec["rows"]])
        list_ids[pl["ref"]] = lid
        changes["keyword_lists"].append({"id": lid, "name": spec["name"], "ref": pl["ref"], "created": True,
                                         "terms": len(spec["rows"]), "strength": spec["strength"]})
        con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                    (now, actor, "keywords.create", spec["name"],
                     json.dumps({"terms": len(spec["rows"]), "list_id": lid, "template": t["id"],
                                 "template_version": t["version"]})))

    # automation rules
    if inc["rules"]:
        for rd, pr in zip(t["rules"], p["rules"]):
            if pr["id"] is not None:
                changes["rules"].append({"id": pr["id"], "name": pr["name"], "created": False})
                continue
            try:
                cond = AU.validate_condition(con, _resolve_condition(rd["condition"], list_ids))
                act = AU.validate_action(con, dict(rd["action"], tag_id=None) if rd["action"]["type"] == "tag"
                                         else rd["action"])
            except (ValueError, HTTPException) as e:
                changes["skipped"].append({"rule": pr["name"], "reason": str(getattr(e, "detail", e))})
                continue
            rid = con.execute("INSERT INTO automation_rules(name, enabled, condition, action, created_at) "
                              "VALUES (?,?,?,?,?)", (pr["name"], int(rd["enabled"]), json.dumps(cond),
                                                     json.dumps(act), now)).lastrowid
            changes["rules"].append({"id": rid, "name": pr["name"], "created": True, "enabled": rd["enabled"],
                                     "summary": AU.describe_rule(cond, act)})
            AU._audit(con, "automation.rule.create", actor, f"rule:{rid}",
                      {"id": rid, "name": pr["name"], "enabled": rd["enabled"], "condition": cond, "action": act,
                       "template": t["id"], "template_version": t["version"]})

    # report sections -> finding folders
    if inc["report_sections"]:
        pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM finding_folders WHERE parent_id IS NULL"
                          ).fetchone()[0]
        for s, pf in zip(t["report_sections"], p["folders"]):
            if pf["id"] is not None:
                changes["folders"].append({"id": pf["id"], "name": s["name"], "created": False})
                continue
            fid = (AU._alloc_ids(con, "finding_folders") or [None])[0]
            desc = f"Case template '{t['name']}' v{t['version']}" + (f": {s['description']}" if s["description"] else "")
            fid = con.execute("INSERT INTO finding_folders(id, parent_id, name, description, position, created_at, "
                              "created_by) VALUES (?, NULL, ?, ?, ?, ?, ?)",
                              (fid, s["name"], desc[:1000], pos, now, actor)).lastrowid
            AU._audit(con, "finding.folder.create", actor, f"folder:{fid}",
                      {"id": fid, "name": s["name"], "parent_id": None, "position": pos, "template": t["id"]})
            changes["folders"].append({"id": fid, "name": s["name"], "created": True})
            pos += 1

    aid = con.execute(
        "INSERT INTO tpl_applications(template_id, template_name, version, sha256, source, template_json, options, "
        "changes, applied_at, applied_by) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (t["id"], t["name"], t["version"], entry["sha256"], entry["source"], S.canonical(t),
         json.dumps({"include": inc}), "{}", now, actor)).lastrowid

    # checklist
    added = 0
    if inc["checklist"]:
        have = {r[0] for r in con.execute(
            "SELECT c.qid FROM tpl_checklist c JOIN tpl_applications a ON a.id=c.application_id "
            "WHERE a.template_id=? AND a.removed_at IS NULL AND a.id<>?", (t["id"], aid))}
        for k, c in enumerate(t["checklist"]):
            if c["id"] in have:
                continue
            con.execute("INSERT INTO tpl_checklist(application_id, template_id, qid, position, question, hint) "
                        "VALUES (?,?,?,?,?,?)", (aid, t["id"], c["id"], k, c["question"], c["hint"] or None))
            added += 1
    changes["checklist"] = {"added": added, "already_present": p["checklist"]["already_present"]}
    changes["processing_recommended"] = t["processing"]
    con.execute("UPDATE tpl_applications SET changes=? WHERE id=?", (json.dumps(changes, ensure_ascii=False), aid))
    detail = {"application_id": aid, "template": t["id"], "name": t["name"], "version": t["version"],
              "sha256": entry["sha256"], "source": entry["source"], "include": inc,
              "created": {"keyword_lists": [x["id"] for x in changes["keyword_lists"] if x["created"]],
                          "rules": [x["id"] for x in changes["rules"] if x["created"]],
                          "folders": [x["id"] for x in changes["folders"] if x["created"]],
                          "checklist": added},
              "reused": {"keyword_lists": [x["id"] for x in changes["keyword_lists"] if not x["created"]],
                         "rules": [x["id"] for x in changes["rules"] if not x["created"]],
                         "folders": [x["id"] for x in changes["folders"] if not x["created"]]},
              "skipped": changes["skipped"]}
    AU._audit(con, "template.apply", actor, f"template:{t['id']}", detail)
    from analyser.core import audit_chain
    audit_chain.safe_seal(con)
    return _application(con, aid)


def _application(con, aid: int) -> dict:
    r = con.execute("SELECT * FROM tpl_applications WHERE id=?", (aid,)).fetchone()
    if r is None:
        _bad(f"Template application not found: {aid}", 404)
    t = jloads(r["template_json"], {}) or {}
    return {"id": r["id"], "template_id": r["template_id"], "template_name": r["template_name"],
            "version": r["version"], "sha256": r["sha256"], "source": r["source"],
            "options": jloads(r["options"], {}), "changes": jloads(r["changes"], {}),
            "applied_at": iso(r["applied_at"]), "applied_by": r["applied_by"],
            "removed_at": iso(r["removed_at"]), "removed_by": r["removed_by"], "removal": jloads(r["removal"], None),
            "sensitive": bool(t.get("sensitive")), "handling_note": t.get("handling_note"),
            "review_note": t.get("review_note"), "entity_types": t.get("entity_types", []),
            "artifact_categories": t.get("artifact_categories", []), "processing_notes": t.get("processing_notes", []),
            "hash_sets": t.get("hash_sets"), "law": t.get("law", [])}


def _checklist(con) -> list[dict]:
    return [{"id": r["id"], "application_id": r["application_id"], "template_id": r["template_id"], "qid": r["qid"],
             "question": r["question"], "hint": r["hint"], "status": r["status"], "answer": r["answer"],
             "updated_at": iso(r["updated_at"]), "updated_by": r["updated_by"]}
            for r in con.execute("SELECT c.* FROM tpl_checklist c JOIN tpl_applications a ON a.id=c.application_id "
                                 "WHERE a.removed_at IS NULL ORDER BY c.application_id, c.position, c.id")]


def remove_application(con, aid: int, actor: str | None) -> dict:
    r = con.execute("SELECT * FROM tpl_applications WHERE id=?", (aid,)).fetchone()
    if r is None:
        _bad(f"Template application not found: {aid}", 404)
    if r["removed_at"] is not None:
        _bad("This template application was already removed", 409)
    ch = jloads(r["changes"], {}) or {}
    # objects also recorded by another live application stay
    others: dict[str, set] = {"keyword_lists": set(), "rules": set(), "folders": set()}
    for o in con.execute("SELECT changes FROM tpl_applications WHERE id<>? AND removed_at IS NULL", (aid,)):
        oc = jloads(o[0], {}) or {}
        for k in others:
            others[k] |= {x["id"] for x in oc.get(k, [])}
    removal = {"keyword_lists": [], "rules": [], "folders": [], "kept": [], "checklist": []}
    for x in ch.get("rules", []):
        if not x.get("created"):
            continue
        if x["id"] in others["rules"]:
            removal["kept"].append({"rule": x["id"], "reason": "used by another template application"})
            continue
        if con.execute("DELETE FROM automation_rules WHERE id=?", (x["id"],)).rowcount:
            removal["rules"].append(x["id"])
    for x in ch.get("keyword_lists", []):
        if not x.get("created"):
            continue
        lid = x["id"]
        if lid in others["keyword_lists"]:
            removal["kept"].append({"keyword_list": lid, "reason": "used by another template application"})
            continue
        users = [rr[0] for rr in con.execute("SELECT id FROM automation_rules") if
                 _rule_uses_list(con, rr[0], lid)]
        if users:
            removal["kept"].append({"keyword_list": lid, "reason": f"used by automation rule(s) {users}"})
            continue
        if not con.execute("SELECT 1 FROM keyword_lists WHERE id=?", (lid,)).fetchone():
            continue
        con.execute("UPDATE jobs SET status='cancelled', finished_at=? WHERE kind='keywords' AND "
                    "status IN ('queued','running') AND json_extract(params,'$.list_id')=?", (time.time(), lid))
        kids = [k[0] for k in con.execute("SELECT id FROM keywords WHERE list_id=?", (lid,))]
        for part in chunks(kids):
            con.execute(f"DELETE FROM keyword_hits WHERE keyword_id IN ({qmarks(len(part))})", part)
        con.execute("DELETE FROM keywords WHERE list_id=?", (lid,))
        con.execute("DELETE FROM keyword_lists WHERE id=?", (lid,))
        removal["keyword_lists"].append(lid)
    for x in ch.get("folders", []):
        if not x.get("created"):
            continue
        fid = x["id"]
        if fid in others["folders"]:
            removal["kept"].append({"folder": fid, "reason": "used by another template application"})
            continue
        n_f = con.execute("SELECT COUNT(*) FROM findings WHERE folder_id=?", (fid,)).fetchone()[0]
        n_sub = con.execute("SELECT COUNT(*) FROM finding_folders WHERE parent_id=?", (fid,)).fetchone()[0]
        if n_f or n_sub:
            removal["kept"].append({"folder": fid, "reason": f"contains {n_f} finding(s), {n_sub} sub-folder(s)"})
            continue
        if con.execute("DELETE FROM finding_folders WHERE id=?", (fid,)).rowcount:
            removal["folders"].append(fid)
    removal["checklist"] = [{"qid": c["qid"], "question": c["question"], "status": c["status"], "answer": c["answer"],
                             "updated_by": c["updated_by"], "updated_at": iso(c["updated_at"])}
                            for c in con.execute("SELECT * FROM tpl_checklist WHERE application_id=? ORDER BY position",
                                                 (aid,)) if c["status"] != "open" or c["answer"]]
    con.execute("DELETE FROM tpl_checklist WHERE application_id=?", (aid,))
    now = time.time()
    con.execute("UPDATE tpl_applications SET removed_at=?, removed_by=?, removal=? WHERE id=?",
                (now, actor, json.dumps(removal, ensure_ascii=False), aid))
    from . import automation as AU
    AU._audit(con, "template.remove", actor, f"template:{r['template_id']}",
              {"application_id": aid, "template": r["template_id"], "version": r["version"], "sha256": r["sha256"],
               **removal})
    from analyser.core import audit_chain
    audit_chain.safe_seal(con)
    return _application(con, aid)


def _rule_uses_list(con, rid: int, lid: int) -> bool:
    r = con.execute("SELECT condition FROM automation_rules WHERE id=?", (rid,)).fetchone()
    c = jloads(r[0], {}) or {}
    if c.get("type") == "keyword_list":
        return int(c.get("list_id") or 0) == lid
    if c.get("type") == "search":
        kl = ((c.get("request") or {}).get("filters") or {}).get("keyword_list") or []
        return lid in [int(x) for x in (kl if isinstance(kl, list) else [kl]) if str(x).isdigit()]
    return False


def run_after_apply(case_path: str, steps: list[tuple[int, str, object]], actor: str | None, live: set | None = None):
    """Scan the new keyword lists over the case, then run the new rules: one pre-created job per step, in order.
    `live` (AppState.live_jobs) marks each step's job as running in this process while it runs."""
    from . import automation as AU
    for job_id, kind, arg in steps:
        key = (case_path, job_id)
        if live is not None:
            live.add(key)
        try:
            if kind == "keywords":
                case_jobs.run_keywords(case_path, job_id, arg)
            else:
                AU.run_job(case_path, job_id, arg, actor)
        finally:
            if live is not None:
                live.discard(key)


# ================================================================================================ routes: library
@router.get("/templates")
def get_library():
    try:
        items = [_summary(e) for e in S.library()]
    except S.TemplateError as e:
        _bad(f"Template library error: {e}", 500)
    return {"items": items, "disclaimer": DISCLAIMER}


@router.get("/templates/audit")
def get_library_audit(limit: int = 500):
    return {"items": S.library_audit(max(1, min(int(limit), 5000)))}


@router.post("/templates/validate")
def post_validate(body: dict = Body(...)):
    try:
        t = S.validate((body or {}).get("template"))
    except S.TemplateError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "template": t, "sha256": S.sha256_of(t)}


@router.post("/templates")
def post_template(request: Request, body: dict = Body(...)):
    _reader_guard()
    t = (body or {}).get("template")
    if isinstance(t, str):
        try:
            t = json.loads(t)
        except ValueError as e:
            _bad(f"Not valid JSON: {e}")
    try:
        t = S.validate(t)
    except S.TemplateError as e:
        _bad(str(e))
    existing = None
    try:
        existing = S.get(t["id"])
    except KeyError:
        pass
    if existing and existing["source"] == "user" and not body.get("replace"):
        _bad(f"A template with id '{t['id']}' already exists in your library. Save with replace, or change the id.", 409)
    saved = S.save_user(t, actor_of(request), "template.import" if body.get("import") else "template.save")
    return _summary(S.get(saved["id"]))


@router.get("/templates/{tid}")
def get_one(tid: str):
    e = _get_template(tid)
    return {**e, "disclaimer": DISCLAIMER}


@router.post("/templates/{tid}/copy")
def copy_template(tid: str, request: Request, body: dict = Body(...)):
    _reader_guard()
    src = _get_template(tid)["template"]
    new_id = str((body or {}).get("id") or "").strip()
    if not S.ID_RE.match(new_id):
        _bad("id must be 2-63 lower-case letters, digits or '-'")
    try:
        S.get(new_id)
        _bad(f"A template with id '{new_id}' already exists", 409)
    except KeyError:
        pass
    t = dict(src, id=new_id, name=str(body.get("name") or f"{src['name']} (copy)").strip()[:120])
    S.save_user(t, actor_of(request), "template.copy")
    return _summary(S.get(new_id))


@router.delete("/templates/{tid}")
def delete_template(tid: str, request: Request):
    _reader_guard()
    if not S.delete_user(tid, actor_of(request)):
        _bad("Only templates in your own library can be deleted (bundled templates are part of the application)", 404)
    try:
        return {"deleted": tid, "restored": _summary(S.get(tid))}
    except KeyError:
        return {"deleted": tid, "restored": None}


@router.get("/templates/{tid}/export")
def export_template(tid: str):
    e = _get_template(tid)
    data = json.dumps(e["template"], ensure_ascii=False, indent=1) + "\n"
    fn = f"case-template-{e['template']['id']}-{e['template']['version']}.json"
    return Response(data.encode("utf-8"), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="{fn}"', "X-Template-SHA256": e["sha256"]})


# ================================================================================================ routes: case
@router.get("/cases/{c}/templates")
def case_templates(c: str, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        apps = [_application(con, r[0]) for r in con.execute("SELECT id FROM tpl_applications ORDER BY id")]
        return {"applications": apps, "checklist": _checklist(con), "disclaimer": DISCLAIMER}


@router.post("/cases/{c}/templates/preview")
def preview(c: str, request: Request, body: dict = Body(...)):
    e = _get_template(str((body or {}).get("template_id") or ""))
    inc = _include(body or {})
    with state_of(request).ro(c) as case:
        return plan(case.db, e["template"], inc)


@router.post("/cases/{c}/templates/apply")
def apply(c: str, request: Request, body: dict = Body(...)):
    _reader_guard()
    body = body or {}
    e = _get_template(str(body.get("template_id") or ""))
    inc = _include(body)
    if not any(inc.values()):
        _bad("Nothing selected to apply")
    st, actor = state_of(request), actor_of(request)
    steps: list[tuple[int, str, object]] = []
    with st.rw(c) as case:
        con = case.db
        if not con.in_transaction:
            con.execute("BEGIN IMMEDIATE")
        out = apply_template(con, e, inc, actor)
        path = case.path
        has_items = con.execute("SELECT 1 FROM fts_items LIMIT 1").fetchone() is not None
        ch = out["changes"]
        new_lists = [x["id"] for x in ch["keyword_lists"] if x["created"]]
        new_rules = [x["id"] for x in ch["rules"] if x["created"] and x.get("enabled")]
        if body.get("run_now", True) and has_items and (new_lists or new_rules):
            # jobs are created now (queued) so the status views show them before the thread picks them up
            steps = [(case.job_create("keywords", {"list_id": lid, "trigger": "template"}), "keywords", lid)
                     for lid in new_lists]
            if new_rules:
                steps.append((case.job_create("automation", {"rule_ids": new_rules, "actor": actor,
                                                             "trigger": "template"}), "automation", new_rules))
        con.commit()
    out["run_started"] = bool(steps)
    out["jobs"] = [s[0] for s in steps]
    if steps:
        st.start_job_thread(path, steps[0][0], run_after_apply, path, steps, actor, st.live_jobs)
    return out


@router.post("/cases/{c}/templates/applications/{aid}/remove")
def remove(c: str, aid: int, request: Request):
    _reader_guard()
    with state_of(request).rw(c) as case:
        if not case.db.in_transaction:
            case.db.execute("BEGIN IMMEDIATE")
        return remove_application(case.db, aid, actor_of(request))


@router.put("/cases/{c}/templates/checklist/{cid_}")
def put_checklist(c: str, cid_: int, request: Request, body: dict = Body(...)):
    body = body or {}
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        r = con.execute("SELECT c.* FROM tpl_checklist c JOIN tpl_applications a ON a.id=c.application_id "
                        "WHERE c.id=? AND a.removed_at IS NULL", (cid_,)).fetchone()
        if r is None:
            _bad(f"Checklist entry not found: {cid_}", 404)
        status = body.get("status", r["status"])
        if status not in CHECK_STATUS:
            _bad(f"status must be one of {', '.join(CHECK_STATUS)}")
        answer = body.get("answer", r["answer"])
        if answer is not None:
            if not isinstance(answer, str):
                _bad("answer must be text")
            answer = answer.strip()[:ANSWER_MAX] or None
        con.execute("UPDATE tpl_checklist SET status=?, answer=?, updated_at=?, updated_by=? WHERE id=?",
                    (status, answer, time.time(), actor, cid_))
        case.audit("template.checklist.update", actor=actor, target=f"checklist:{cid_}",
                   detail={"id": cid_, "template": r["template_id"], "qid": r["qid"], "status": status,
                           "previous_status": r["status"], "answer": answer, "previous_answer": r["answer"]})
        return next(x for x in _checklist(con) if x["id"] == cid_)


@router.get("/cases/{c}/templates/checklist.csv")
def checklist_csv(c: str, request: Request):
    with state_of(request).ro(c) as case:
        rows = _checklist(case.db)
        apps = {a[0]: (a[1], a[2]) for a in case.db.execute("SELECT id, template_name, version FROM tpl_applications")}
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["template", "version", "question_id", "question", "status", "examiner_note", "updated_by", "updated_at_utc"])
    for r in rows:
        name, ver = apps.get(r["application_id"], ("", ""))
        w.writerow([name, ver, r["qid"], r["question"], r["status"], r["answer"] or "", r["updated_by"] or "",
                    r["updated_at"] or ""])
    state_of(request).audit(case.path, "template.checklist.export", actor_of(request), None, {"rows": len(rows)})
    return Response(("\ufeff" + buf.getvalue()).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="investigation-checklist.csv"'})


@router.get("/cases/{c}/templates/{tid}/test")
def test_on_case(c: str, tid: str, request: Request, max_items: int = TEST_MAX_ITEMS):
    """Per-term hit counts of the template's packs over this case's indexed text (nothing is stored)."""
    e = _get_template(tid)
    max_items = max(1, min(int(max_items), TEST_MAX_ITEMS))
    with state_of(request).ro(c) as case:
        con = case.db
        total = con.execute("SELECT COUNT(*) FROM fts_items").fetchone()[0]

        def texts():
            last = -1
            n = 0
            while n < max_items:
                rows = con.execute("SELECT rowid, name, substr(content, 1, ?) FROM fts_items WHERE rowid > ? "
                                   "ORDER BY rowid LIMIT 500", (TEST_TEXT_CAP, last)).fetchall()
                if not rows:
                    return
                for rowid, name, text in rows:
                    n += 1
                    yield rowid, (name or "") + "\n" + (text or "")
                    if n >= max_items:
                        return
                last = rows[-1][0]
        try:
            res = E.hit_rates(e["template"], texts(), budget_s=TEST_BUDGET_S)
        except sqlite3.Error as ex:
            _bad(f"Could not read the case index: {ex}", 503)
    res["case_items"] = total
    res["limited"] = res["docs"] < total
    res["note"] = ("Counts are items whose indexed text (first 1 MB) contains the term, computed now without saving. "
                   "Terms with many hits in a case unrelated to the offence are probably noisy.")
    return res
