"""Automation rules (docs/FEATURES_B1.md §4): run after ingest finalise (trigger 'after_ingest') and on demand.

condition: {type: 'search', request: SearchRequest} | {type: 'hash', category} | {type: 'keyword_list', list_id}
           | {type: 'entity_type', entity_type}
action:    {type: 'tag', tag_id} | {type: 'finding_folder', folder_name, significance?}
           | {type: 'alert', level, message}

Every condition is evaluated by the search engine (analyser.api.search.matching_ids), so a rule matches exactly the
items the equivalent search shows. Actions are idempotent: tagging ignores items already tagged; 'finding_folder'
creates one item finding per matched item (max 500 per run, in item-id order) and skips items already bookmarked in
that folder; 'alert' writes nothing but the run record, surfaced as an overview insight. Each run is recorded in
automation_runs and audited ('automation.run'; created findings 'finding.create', tags 'tag.add', with actor
'automation:<rule name>'). Item data is never modified.

Extensions (beyond the contract): action 'tag' also accepts tag_name (resolved / created on first run, then bound
to tag_id); condition 'entity_type' accepts a list; condition 'hash' accepts category 'any'.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time

from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api import jobs as case_jobs
from analyser.api.search import QueryError, build_where, matching_ids, parse_query
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, jloads, qmarks
from analyser.core.case import TOOL_VERSION, Case

router = APIRouter()

SEEDED_KEY = "automation_seeded"
HASH_CATEGORIES = ("known_bad", "known_good", "alert", "custom")
SIGNIFICANCE = ("key", "supporting", "review")
LEVELS = ("info", "warn", "alert")
MAX_FINDINGS_PER_RUN = 500
NAME_MAX = 200
MESSAGE_MAX = 500
TAG_COLORS = ["#ef4444", "#f59e0b", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316", "#64748b"]

DEFAULT_RULES = [
    {"name": "Known-bad hash hits → finding folder 'Known-bad hash matches' (key)", "enabled": True,
     "condition": {"type": "hash", "category": "known_bad"},
     "action": {"type": "finding_folder", "folder_name": "Known-bad hash matches", "significance": "key"}},
    {"name": "Card numbers → tag 'Financial'", "enabled": False,
     "condition": {"type": "entity_type", "entity_type": "card"},
     "action": {"type": "tag", "tag_id": None, "tag_name": "Financial"}},
    {"name": "Crypto wallets → tag 'Crypto'", "enabled": False,
     "condition": {"type": "search", "request": {"filters": {"entity_type": ["btc", "eth"]}}},
     "action": {"type": "tag", "tag_id": None, "tag_name": "Crypto"}},
]


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _audit(con, action: str, actor: str | None, target: str | None, detail: dict | None):
    con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                (time.time(), actor, action, target, json.dumps(detail, default=str) if detail else None))


def rule_actor(name: str) -> str:
    return f"automation:{name}"[:120]


# ------------------------------------------------------------------------------------------ conditions / actions
def condition_request(cond: dict) -> dict:
    """SearchRequest equivalent of a condition (also used for insight actions)."""
    t = cond.get("type")
    if t == "search":
        req = cond.get("request") or {}
        return {"q": req.get("q") or "", "filters": dict(req.get("filters") or {}),
                "include_dirs": bool(req.get("include_dirs"))}
    if t == "hash":
        cat = cond.get("category")
        if cat == "any":
            return {"q": "", "filters": {"hash_category": list(HASH_CATEGORIES)}}
        return {"q": "", "filters": {"hash_category": [cat]}}
    if t == "keyword_list":
        return {"q": "", "filters": {"keyword_list": [int(cond.get("list_id"))]}}
    if t == "entity_type":
        et = cond.get("entity_type")
        return {"q": "", "filters": {"entity_type": list(et) if isinstance(et, list) else [et]}}
    raise ValueError(f"Unknown condition type: {t!r}")


def validate_condition(con, cond) -> dict:
    if not isinstance(cond, dict):
        _bad("condition must be an object")
    t = cond.get("type")
    if t == "search":
        req = cond.get("request")
        if not isinstance(req, dict):
            _bad("condition.request must be a SearchRequest object")
        q = req.get("q") or ""
        if not isinstance(q, str):
            _bad("condition.request.q must be a string")
        filters = req.get("filters") or {}
        if not isinstance(filters, dict):
            _bad("condition.request.filters must be an object")
        try:
            build_where(con, filters, parse_query(q), bool(req.get("include_dirs")))
        except QueryError as e:
            _bad(f"Invalid search in condition: {e}")
        out = {"type": "search", "request": {"q": q, "filters": filters}}
        if req.get("include_dirs"):
            out["request"]["include_dirs"] = True
        return out
    if t == "hash":
        cat = cond.get("category")
        if cat not in HASH_CATEGORIES + ("any",):
            _bad(f"condition.category must be one of {', '.join(HASH_CATEGORIES)} or any")
        return {"type": "hash", "category": cat}
    if t == "keyword_list":
        try:
            lid = int(cond.get("list_id"))
        except (TypeError, ValueError):
            _bad("condition.list_id must be a keyword list id")
        if not con.execute("SELECT 1 FROM keyword_lists WHERE id=?", (lid,)).fetchone():
            _bad(f"Keyword list not found: {lid}")
        return {"type": "keyword_list", "list_id": lid}
    if t == "entity_type":
        et = cond.get("entity_type")
        vals = et if isinstance(et, list) else [et]
        if not vals or not all(isinstance(v, str) and v.strip() for v in vals):
            _bad("condition.entity_type must be an entity type (e.g. card, iban, btc, eth, email, phone)")
        vals = [v.strip() for v in vals]
        return {"type": "entity_type", "entity_type": vals if isinstance(et, list) else vals[0]}
    _bad("condition.type must be one of search, hash, keyword_list, entity_type")


def validate_action(con, act) -> dict:
    if not isinstance(act, dict):
        _bad("action must be an object")
    t = act.get("type")
    if t == "tag":
        tid, tname = act.get("tag_id"), act.get("tag_name")
        if tid is not None:
            try:
                tid = int(tid)
            except (TypeError, ValueError):
                _bad("action.tag_id must be a tag id")
            r = con.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
            if r is None:
                _bad(f"Tag not found: {tid}")
            return {"type": "tag", "tag_id": tid, "tag_name": r[0]}
        if isinstance(tname, str) and tname.strip():
            return {"type": "tag", "tag_id": None, "tag_name": tname.strip()[:NAME_MAX]}
        _bad("action.tag_id is required")
    if t == "finding_folder":
        name = act.get("folder_name")
        if not isinstance(name, str) or not name.strip():
            _bad("action.folder_name is required")
        sig = act.get("significance") or "review"
        if sig not in SIGNIFICANCE:
            _bad(f"action.significance must be one of {', '.join(SIGNIFICANCE)}")
        return {"type": "finding_folder", "folder_name": name.strip()[:NAME_MAX], "significance": sig}
    if t == "alert":
        level = act.get("level") or "warn"
        if level not in LEVELS:
            _bad(f"action.level must be one of {', '.join(LEVELS)}")
        msg = act.get("message")
        if not isinstance(msg, str) or not msg.strip():
            _bad("action.message is required")
        return {"type": "alert", "level": level, "message": msg.strip()[:MESSAGE_MAX]}
    _bad("action.type must be one of tag, finding_folder, alert")


def describe_rule(cond: dict, act: dict) -> str:
    t = cond.get("type")
    if t == "hash":
        c = "items matching any hash set" if cond.get("category") == "any" else \
            f"items matching {str(cond.get('category')).replace('_', '-')} hash sets"
    elif t == "keyword_list":
        c = f"items hit by keyword list #{cond.get('list_id')}"
    elif t == "entity_type":
        et = cond.get("entity_type")
        c = f"items containing {', '.join(et) if isinstance(et, list) else et} entities"
    else:
        req = cond.get("request") or {}
        c = f"items matching search {json.dumps({k: v for k, v in req.items() if v}, ensure_ascii=False)}"
    a = act.get("type")
    if a == "tag":
        what = f"tag '{act.get('tag_name')}'" if act.get("tag_name") else f"tag #{act.get('tag_id')}"
        return f"{c} → {what}"
    if a == "finding_folder":
        return f"{c} → finding folder '{act.get('folder_name')}' ({act.get('significance') or 'review'})"
    return f"{c} → {act.get('level')} alert: {act.get('message')}"


def rule_out(r) -> dict:
    cond, act = jloads(r["condition"], {}) or {}, jloads(r["action"], {}) or {}
    return {"id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]), "condition": cond, "action": act,
            "created_at": iso(r["created_at"]), "last_run": iso(r["last_run"]), "last_count": r["last_count"],
            "summary": describe_rule(cond, act)}


# ------------------------------------------------------------------------------------------ seeding
def is_seeded(con) -> bool:
    return con.execute("SELECT 1 FROM case_info WHERE key=?", (SEEDED_KEY,)).fetchone() is not None


def ensure_seeded(con, actor: str | None = None) -> bool:
    """Insert the default rules once per case (idempotent: case_info 'automation_seeded'). True if seeded now."""
    now = time.time()
    if con.execute("INSERT OR IGNORE INTO case_info(key, value) VALUES (?, ?)", (SEEDED_KEY, str(now))).rowcount != 1:
        return False
    ids = []
    for d in DEFAULT_RULES:
        ids.append(con.execute("INSERT INTO automation_rules(name, enabled, condition, action, created_at) "
                               "VALUES (?,?,?,?,?)", (d["name"], int(d["enabled"]), json.dumps(d["condition"]),
                                                      json.dumps(d["action"]), now)).lastrowid)
    _audit(con, "automation.seed", actor, None, {"rules": [{"id": i, "name": d["name"], "enabled": d["enabled"]}
                                                           for i, d in zip(ids, DEFAULT_RULES)]})
    return True


# ------------------------------------------------------------------------------------------ findings
def _findings_mod():
    try:
        from . import findings as fmod
        return fmod
    except ImportError:
        return None


def _alloc_ids(con, table: str, n: int = 1) -> list | None:
    """Ids from the findings feature's allocator (ids are never reused, even after deletions); None = let SQLite
    assign them (findings feature not installed)."""
    fn = getattr(_findings_mod(), "alloc_ids", None)
    if fn is None:
        return None
    first = fn(con, table, n)
    return list(range(first, first + n))


def _item_provenance(con, it, now: float) -> dict:
    fn = getattr(_findings_mod(), "provenance", None)
    if fn is not None:
        return fn(con, it, now)
    ev = con.execute("SELECT id, label, source_root, manifest_sha256 FROM evidence WHERE id=?",
                     (it["evidence_id"],)).fetchone()
    cust = con.execute("SELECT name FROM custodians WHERE id=?", (it["custodian_id"],)).fetchone() \
        if it["custodian_id"] is not None else None
    times = {"mtime": iso(it["mtime"]), "ctime": iso(it["ctime"]), "atime": iso(it["atime"]),
             "doc_time": iso(it["doc_time"])}
    em = con.execute("SELECT sent_at FROM emails WHERE item_id=?", (it["id"],)).fetchone()
    if em is not None:
        times["sent_at"] = iso(em[0])
    return {"item_id": it["id"], "vpath": it["vpath"], "name": it["name"], "size": it["size"], "md5": it["md5"],
            "sha1": it["sha1"], "sha256": it["sha256"], "mime": it["mime"], "category": it["category"],
            "evidence": {"id": ev[0], "label": ev[1], "source_root": ev[2], "manifest_sha256": ev[3]} if ev else None,
            "custodian": cust[0] if cust else None, "times": times, "captured_at": iso(now),
            "tool_version": TOOL_VERSION}


def create_item_finding(con, item_id: int, folder_id: int | None, title: str, comment: str | None,
                        significance: str, actor: str | None, automation: dict | None = None) -> int:
    """Create an item finding (same stored shape and audit as POST /findings), with auto links. Uses
    analyser.features.findings.create_item_finding when that module provides it. Returns the finding id."""
    ext = getattr(_findings_mod(), "create_item_finding", None)
    if ext is not None:
        return ext(con, item_id, folder_id, title, comment, significance, actor)
    now = time.time()
    it = con.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if it is None:
        raise ValueError(f"Item not found: {item_id}")
    prov = _item_provenance(con, it, now)
    if automation:
        prov["automation"] = automation
    target = {"target_kind": "item", "item_id": item_id, "artifact_id": None, "entity_id": None, "excerpt": None}
    links, link_error, summary = [], None, {}
    try:
        from .linking import compute_auto_links, describe
        links = compute_auto_links(con, target)
        summary = describe(links)
    except Exception as e:  # noqa: BLE001 - linked data is an aid; the finding itself must still be created
        link_error = f"{type(e).__name__}: {e}"[:500]
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM findings WHERE folder_id IS ?",
                      (folder_id,)).fetchone()[0]
    fid = (_alloc_ids(con, "findings") or [None])[0]
    fid = con.execute(
        "INSERT INTO findings(id, folder_id, position, title, comment, significance, target_kind, item_id, "
        "artifact_id, entity_id, excerpt, provenance, created_at, created_by) "
        "VALUES (?,?,?,?,?,?,'item',?,NULL,NULL,NULL,?,?,?)",
        (fid, folder_id, pos, title, comment, significance, item_id, json.dumps(prov, ensure_ascii=False), now,
         actor)).lastrowid
    if links:
        lids = _alloc_ids(con, "finding_links", len(links)) or [None] * len(links)
        con.executemany(
            "INSERT INTO finding_links(id, finding_id, kind, item_id, artifact_id, entity_id, label, source, "
            "included, created_at) VALUES (?,?,?,?,?,?,?,'auto',1,?)",
            [(lid, fid, x["kind"], x.get("item_id"), x.get("artifact_id"), x.get("entity_id"), x.get("label"), now)
             for lid, x in zip(lids, links)])
    detail = {"id": fid, "folder_id": folder_id, "position": pos, "title": title, "significance": significance,
              "target_kind": "item", "item_id": item_id, "artifact_id": None, "entity_id": None,
              "item_sha256": it["sha256"],
              "comment_sha256": hashlib.sha256(comment.encode("utf-8")).hexdigest() if comment else None,
              "auto_links": summary}
    if link_error:
        detail["auto_links_error"] = link_error
    if automation:
        detail["automation"] = automation
    _audit(con, "finding.create", actor, f"finding:{fid}", detail)
    return fid


def _folder(con, name: str, actor: str, rule: dict) -> tuple[int, bool]:
    r = con.execute("SELECT id FROM finding_folders WHERE parent_id IS NULL AND lower(name) = lower(?) "
                    "ORDER BY id LIMIT 1", (name,)).fetchone()
    if r:
        return r[0], False
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM finding_folders WHERE parent_id IS NULL"
                      ).fetchone()[0]
    fid = (_alloc_ids(con, "finding_folders") or [None])[0]
    fid = con.execute("INSERT INTO finding_folders(id, parent_id, name, description, position, created_at, "
                      "created_by) VALUES (?, NULL, ?, ?, ?, ?, ?)",
                      (fid, name, f"Created by automation rule '{rule['name']}'", pos, time.time(),
                       actor)).lastrowid
    _audit(con, "finding.folder.create", actor, f"folder:{fid}",
           {"id": fid, "name": name, "parent_id": None, "position": pos, "rule_id": rule["id"]})
    return fid, True


# ------------------------------------------------------------------------------------------ running
def _apply_tag(con, rule: dict, act: dict, ids: list[int], actor: str, now: float) -> dict:
    tid, tname, created = act.get("tag_id"), act.get("tag_name"), False
    r = con.execute("SELECT id, name FROM tags WHERE id=?", (tid,)).fetchone() if tid is not None else None
    if r is None and tname:
        r = con.execute("SELECT id, name FROM tags WHERE lower(name)=lower(?)", (tname,)).fetchone()
        if r is None:
            n = con.execute("SELECT COUNT(*) FROM tags").fetchone()[0]
            new_id = con.execute("INSERT INTO tags(name, color) VALUES (?, ?)",
                                 (tname, TAG_COLORS[n % len(TAG_COLORS)])).lastrowid
            _audit(con, "tag.create", actor, tname, {"tag_id": new_id, "rule_id": rule["id"]})
            r, created = (new_id, tname), True
    if r is None:
        raise ValueError(f"Tag not found: {tid}")
    if r[0] != tid or r[1] != tname:        # bind the rule to the resolved tag
        act = dict(act, tag_id=r[0], tag_name=r[1])
        con.execute("UPDATE automation_rules SET action=? WHERE id=?", (json.dumps(act), rule["id"]))
    before = con.total_changes
    note = f"Automation rule '{rule['name']}'"
    for part in chunks(ids, 500):
        con.executemany("INSERT OR IGNORE INTO item_tags(item_id, tag_id, note, by_user, at) VALUES (?,?,?,?,?)",
                        [(i, r[0], note, actor, now) for i in part])
    tagged = con.total_changes - before
    if tagged:
        _audit(con, "tag.add", actor, r[1], {"tag_id": r[0], "count": tagged, "items": ids[:1000],
                                             "rule_id": rule["id"]})
    return {"tag_id": r[0], "tag": r[1], "tag_created": created, "tagged": tagged, "already_tagged": len(ids) - tagged}


def _apply_folder(con, rule: dict, act: dict, ids: list[int], actor: str, trigger: str, run_at: float) -> dict:
    fid, folder_created = _folder(con, act["folder_name"], actor, rule)
    have = {r[0] for r in con.execute("SELECT item_id FROM findings WHERE folder_id=? AND item_id IS NOT NULL",
                                      (fid,))}
    todo = [i for i in ids if i not in have]
    comment = f"Created by automation rule '{rule['name']}'"
    sig = act.get("significance") or "review"
    names = {}
    for part in chunks(todo[:MAX_FINDINGS_PER_RUN]):
        names.update({r[0]: r[1] for r in con.execute(
            f"SELECT id, name FROM items WHERE id IN ({qmarks(len(part))})", part)})
    meta = {"rule_id": rule["id"], "rule_name": rule["name"], "trigger": trigger, "run_at": iso(run_at),
            "condition": rule["condition"]}
    created = []
    for iid in todo[:MAX_FINDINGS_PER_RUN]:
        if iid not in names:
            continue
        created.append(create_item_finding(con, iid, fid, (names[iid] or f"Item {iid}")[:500], comment, sig, actor,
                                           automation=meta))
    return {"folder_id": fid, "folder": act["folder_name"], "folder_created": folder_created,
            "created": len(created), "finding_ids": created, "skipped_existing": len(ids) - len(todo),
            "not_created_limit": max(0, len(todo) - MAX_FINDINGS_PER_RUN)}


def run_rule(con, rule: dict, trigger: str, triggered_by: str | None = None) -> dict:
    """Evaluate one rule and apply its action (caller commits). Records the run and audits it."""
    now = time.time()
    actor = rule_actor(rule["name"])
    cond, act = rule["condition"], rule["action"]
    result: dict = {}
    error = None
    ids: list[int] = []
    if not con.in_transaction:      # take the write lock first: a read-then-write upgrade can fail in WAL mode
        con.execute("BEGIN IMMEDIATE")
    con.execute("SAVEPOINT automation_rule")       # the action is all-or-nothing; the run is recorded either way
    try:
        ids = matching_ids(con, condition_request(cond))
        t = act.get("type")
        if t == "tag":
            result = _apply_tag(con, rule, act, ids, actor, now)
        elif t == "finding_folder":
            result = _apply_folder(con, rule, act, ids, actor, trigger, now)
        elif t == "alert":
            result = {"level": act.get("level"), "message": act.get("message")}
        else:
            raise ValueError(f"Unknown action type: {t!r}")
        con.execute("RELEASE automation_rule")
    except Exception as e:  # noqa: BLE001 - one broken rule must not stop the others
        con.execute("ROLLBACK TO automation_rule")
        con.execute("RELEASE automation_rule")
        error = str(getattr(e, "detail", None) or e) if isinstance(e, (QueryError, ValueError, HTTPException)) \
            else f"{type(e).__name__}: {e}"
        result = {"error": error[:2000]}
    detail = {"action": act.get("type"), "result": result, "condition": cond, "triggered_by": triggered_by,
              "sample_item_ids": ids[:50]}
    run_id = con.execute("INSERT INTO automation_runs(rule_id, at, trigger, matched, detail) VALUES (?,?,?,?,?)",
                         (rule["id"], now, trigger, len(ids), json.dumps(detail, default=str))).lastrowid
    con.execute("UPDATE automation_rules SET last_run=?, last_count=? WHERE id=?", (now, len(ids), rule["id"]))
    _audit(con, "automation.run", actor, f"rule:{rule['id']}",
           {"rule_id": rule["id"], "name": rule["name"], "run_id": run_id, "trigger": trigger,
            "triggered_by": triggered_by, "condition": cond, "action": act, "matched": len(ids),
            "result": result})
    return {"rule_id": rule["id"], "name": rule["name"], "run_id": run_id, "matched": len(ids),
            "action": act.get("type"), "result": result, **({"error": error} if error else {})}


def load_rules(con, rule_ids: list[int] | None = None, only_enabled: bool = True) -> list[dict]:
    if rule_ids:
        rows = con.execute(f"SELECT * FROM automation_rules WHERE id IN ({qmarks(len(rule_ids))}) ORDER BY id",
                           rule_ids).fetchall()
    else:
        rows = con.execute("SELECT * FROM automation_rules" + (" WHERE enabled=1" if only_enabled else "") +
                           " ORDER BY id").fetchall()
    return [{"id": r["id"], "name": r["name"], "enabled": bool(r["enabled"]),
             "condition": jloads(r["condition"], {}) or {}, "action": jloads(r["action"], {}) or {}} for r in rows]


def run_rules(con, rule_ids: list[int] | None = None, trigger: str = "manual", triggered_by: str | None = None,
              cancelled=None, progress=None) -> list[dict]:
    """Run the given rules (any state) or all enabled rules, committing after each rule."""
    rules = load_rules(con, rule_ids)
    out = []
    for k, rule in enumerate(rules):
        if cancelled and cancelled():
            raise case_jobs.Cancelled()
        out.append(run_rule(con, rule, trigger, triggered_by))
        con.commit()
        if progress:
            progress(k + 1, len(rules))
    return out


def run_job(case_path: str, job_id: int, rule_ids: list[int] | None, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "rules")
        ensure_seeded(case.db, actor)
        case.db.commit()
        res = run_rules(case.db, rule_ids, "manual", actor, cancelled=lambda: case_jobs._cancelled(case, job_id),
                        progress=lambda d, t: case.job_update(job_id, done=d, total=t))
        matched = sum(r["matched"] for r in res)
        errs = [r for r in res if r.get("error")]
        msg = f"{len(res)} rule(s) run, {matched} match(es)" + (f", {len(errs)} failed" if errs else "")
        case.job_update(job_id, status="done", phase="done", result={"trigger": "manual", "rules": res},
                        finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except sqlite3.Error:
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


def on_ingest_finalise(case, actor):
    """Seed default rules on first use, then run enabled rules (trigger 'after_ingest'). Runs after hash matching."""
    con = case.db
    ensure_seeded(con, actor)
    con.commit()
    res = run_rules(con, None, "after_ingest", actor)
    if not res:
        return None
    return {"rules": len(res), "matched": sum(r["matched"] for r in res),
            "errors": sum(1 for r in res if r.get("error"))}


# ------------------------------------------------------------------------------------------ routes
def _seed_if_needed(st, c: str, actor):
    with st.ro(c) as case:
        if is_seeded(case.db):
            return
    with st.rw(c) as case:
        ensure_seeded(case.db, actor)


def _rule_row(con, rid: int):
    r = con.execute("SELECT * FROM automation_rules WHERE id=?", (rid,)).fetchone()
    if r is None:
        _bad(f"Rule not found: {rid}", 404)
    return r


@router.get("/cases/{c}/automation/rules")
def list_rules(c: str, request: Request):
    st = state_of(request)
    _seed_if_needed(st, c, actor_of(request))
    with st.ro(c) as case:
        return [rule_out(r) for r in case.db.execute("SELECT * FROM automation_rules ORDER BY id")]


@router.post("/cases/{c}/automation/rules")
def create_rule(c: str, request: Request, body: dict = Body(...)):
    if not isinstance(body, dict):
        _bad("Body must be a JSON object")
    name = str(body.get("name") or "").strip()
    if not name:
        _bad("name is required")
    st, actor = state_of(request), actor_of(request)
    _seed_if_needed(st, c, actor)
    with st.rw(c) as case:
        con = case.db
        cond = validate_condition(con, body.get("condition"))
        act = validate_action(con, body.get("action"))
        enabled = bool(body.get("enabled", True))
        rid = con.execute("INSERT INTO automation_rules(name, enabled, condition, action, created_at) "
                          "VALUES (?,?,?,?,?)", (name[:NAME_MAX], int(enabled), json.dumps(cond), json.dumps(act),
                                                 time.time())).lastrowid
        _audit(con, "automation.rule.create", actor, f"rule:{rid}",
               {"id": rid, "name": name[:NAME_MAX], "enabled": enabled, "condition": cond, "action": act})
        return rule_out(_rule_row(con, rid))


@router.put("/cases/{c}/automation/rules/{rid}")
def update_rule(c: str, rid: int, request: Request, body: dict = Body(...)):
    if not isinstance(body, dict):
        _bad("Body must be a JSON object")
    st, actor = state_of(request), actor_of(request)
    with st.rw(c) as case:
        con = case.db
        old = rule_out(_rule_row(con, rid))
        new = {"name": old["name"], "enabled": old["enabled"], "condition": old["condition"], "action": old["action"]}
        if "name" in body:
            name = str(body.get("name") or "").strip()
            if not name:
                _bad("name must not be empty")
            new["name"] = name[:NAME_MAX]
        if "enabled" in body:
            new["enabled"] = bool(body["enabled"])
        if "condition" in body:
            new["condition"] = validate_condition(con, body["condition"])
        if "action" in body:
            new["action"] = validate_action(con, body["action"])
        con.execute("UPDATE automation_rules SET name=?, enabled=?, condition=?, action=? WHERE id=?",
                    (new["name"], int(new["enabled"]), json.dumps(new["condition"]), json.dumps(new["action"]), rid))
        changed = {k: {"before": old[k], "after": new[k]} for k in new if old[k] != new[k]}
        if changed:
            _audit(con, "automation.rule.update", actor, f"rule:{rid}", {"id": rid, "changes": changed})
        return rule_out(_rule_row(con, rid))


@router.delete("/cases/{c}/automation/rules/{rid}")
def delete_rule(c: str, rid: int, request: Request):
    with state_of(request).rw(c) as case:
        con = case.db
        old = rule_out(_rule_row(con, rid))
        runs = con.execute("SELECT COUNT(*) FROM automation_runs WHERE rule_id=?", (rid,)).fetchone()[0]
        con.execute("DELETE FROM automation_runs WHERE rule_id=?", (rid,))
        con.execute("DELETE FROM automation_rules WHERE id=?", (rid,))
        _audit(con, "automation.rule.delete", actor_of(request), f"rule:{rid}",
               {"id": rid, "name": old["name"], "condition": old["condition"], "action": old["action"],
                "runs_deleted": runs})
        return {"ok": True}


@router.post("/cases/{c}/automation/run")
def run_now(c: str, request: Request, body: dict = Body(default={})):
    body = body or {}
    ids = body.get("rule_ids")
    if ids is not None:
        if not isinstance(ids, list):
            _bad("rule_ids must be a list of rule ids")
        try:
            ids = [int(x) for x in ids]
        except (TypeError, ValueError):
            _bad("rule_ids must be a list of rule ids")
    st, actor = state_of(request), actor_of(request)
    _seed_if_needed(st, c, actor)
    with st.rw(c) as case:
        if ids:
            found = {r[0] for r in case.db.execute(
                f"SELECT id FROM automation_rules WHERE id IN ({qmarks(len(ids))})", ids)}
            missing = [i for i in ids if i not in found]
            if missing:
                _bad(f"Rule not found: {', '.join(map(str, missing))}", 404)
        job_id = case.job_create("automation", {"rule_ids": ids, "actor": actor})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, ids or None, actor)
    return {"job_id": job_id}


@router.get("/cases/{c}/automation/runs")
def list_runs(c: str, request: Request, limit: int = 50, rule_id: int | None = None):
    limit = min(1000, max(1, limit))
    w, p = ("WHERE ar.rule_id = ?", [rule_id]) if rule_id is not None else ("", [])
    with state_of(request).ro(c) as case:
        return [{"id": r[0], "rule_id": r[1], "rule_name": r[2], "at": iso(r[3]), "trigger": r[4], "matched": r[5],
                 "detail": jloads(r[6], None)} for r in case.db.execute(
            f"SELECT ar.id, ar.rule_id, r.name, ar.at, ar.trigger, ar.matched, ar.detail FROM automation_runs ar "
            f"LEFT JOIN automation_rules r ON r.id = ar.rule_id {w} ORDER BY ar.id DESC LIMIT ?", (*p, limit))]
