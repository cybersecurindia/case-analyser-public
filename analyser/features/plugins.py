"""Examiner plugins (analyser/plugins): install, enable per case, run (ingest / job / report / action), run log.

Plugins are examiner-supplied CODE. Installing, enabling and running them is processing: refused in the free Case
Examiner (reader edition) - including report plugins, conservatively (docs/plugins/README.md "Editions") - and,
like every other change, refused for read-only (portable) cases. Listing installed plugins and reading the run log
stay available everywhere.

  GET    /api/plugins                                  installed global plugins, API version, limits
  GET    /api/plugins/audit                            global install / uninstall log
  POST   /api/plugins/inspect                          {path} preview a package (manifest, permissions, SHA-256)
  POST   /api/plugins/inspect-upload                   multipart file -> same preview (nothing installed)
  POST   /api/plugins/install                          {path, expect_sha256?} install / upgrade globally
  POST   /api/plugins/upload                           multipart: file, expect_sha256? -> install globally
  DELETE /api/plugins/{id}                             uninstall a global plugin
  GET    /api/cases/{c}/plugins                        all plugins with this case's status, runs, active job
  POST   /api/cases/{c}/plugins/install                {path, expect_sha256?} install into the case folder
  POST   /api/cases/{c}/plugins/upload                 multipart: file -> install into the case folder
  DELETE /api/cases/{c}/plugins/case/{id}              uninstall a case plugin
  POST   /api/cases/{c}/plugins/{scope}/{id}/enable    {enabled, ack_sha256, ack_permissions, ack_code, settings?}
  POST   /api/cases/{c}/plugins/{scope}/{id}/settings  {settings}
  POST   /api/cases/{c}/plugins/{scope}/{id}/clear     remove the records / tags this plugin wrote
  POST   /api/cases/{c}/plugins/run                    {keys: [...]} parser / enricher plugins -> {job_id}
  POST   /api/cases/{c}/plugins/{scope}/{id}/report    {format: html|pdf|docx|json} -> section (+ file in exports/)
  POST   /api/cases/{c}/plugins/{scope}/{id}/action    {item_ids} -> {message, section, counts}
  GET    /api/cases/{c}/plugins/actions                enabled action plugins (item context menu)
  GET    /api/cases/{c}/plugins/runs?key=&limit=       run log (with ctx.log lines and error samples)

Ingest: ``on_ingest_finalise`` runs enabled parser plugins over items they have not seen yet, then enabled
enrichers (both only when plugin.json ``run_on_ingest`` is true). A plugin failure never fails the ingest.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import int_list, iso
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case
from analyser.plugins import api as P
from analyser.plugins import manifest as M
from analyser.plugins import runner as R
from analyser.plugins import store as S

router = APIRouter()

MAX_UPLOAD = 60 * 1024 * 1024
FORMATS = ("html", "pdf", "docx", "json")
WARNING = ("Plugins are program code written by third parties. They run with the permissions shown, in a separate "
           "process with time and memory limits and without network access, but Python code cannot be fully "
           "sandboxed: install and enable only plugins from people you trust, and validate what a plugin reports "
           "before relying on it.")
ACK_TEXT = "I understand this plugin is code, I trust its author and I accept the permissions shown."
PERMISSION_TEXT = {
    "read_items": "Read item details (names, paths, hashes, times) and the content of items",
    "read_artifacts": "Read parsed records and communications",
    "write_artifacts": "Add records (artifacts, communications, extracted text) to the case",
    "write_tags": "Add tags to items",
}


# ============================================================================ helpers
def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _public(rec: dict) -> dict:
    man = rec.get("manifest") or {}
    out = {k: rec.get(k) for k in ("key", "scope", "id", "name", "version", "kind", "author", "description",
                                   "sha256", "valid", "error", "tampered", "warnings")}
    out["permissions"] = man.get("permissions") or []
    out["permission_text"] = [PERMISSION_TEXT[p] for p in out["permissions"] if p in PERMISSION_TEXT]
    out["api_version"] = man.get("api_version")
    out["match"] = man.get("match")
    out["settings"] = man.get("settings") or {}
    out["limits"] = man.get("limits")
    out["run_on_ingest"] = man.get("run_on_ingest")
    out["label"] = man.get("label")
    inst = rec.get("install") or {}
    out["installed_at"], out["installed_by"] = inst.get("installed_at"), inst.get("installed_by")
    out["source_name"] = inst.get("source_name")
    out["files"] = [{"path": f["path"], "size": f["size"], "sha256": f["sha256"]} for f in inst.get("files") or []]
    return out


def _with_state(rec: dict, st: dict | None, stats: dict) -> dict:
    out = _public(rec)
    s = R.status_of(rec, st)
    out.update(case_enabled=s["enabled"], stale=s["stale"], runnable=s["runnable"], reason=s["reason"],
               case_settings=(st or {}).get("settings") or {}, enabled_by=(st or {}).get("by"),
               enabled_at=iso((st or {}).get("at")), enabled_sha256=(st or {}).get("package_sha256"),
               params=R.params_of(rec, st), **stats.get(rec["key"], {"artifacts": 0, "tags": 0}))
    return out


def _stats(con) -> dict:
    out: dict = {}
    for k, n in con.execute("SELECT plugin_key, COUNT(*) FROM plugin_out GROUP BY plugin_key"):
        out.setdefault(k, {"artifacts": 0, "tags": 0})["artifacts"] = n
    for k, n in con.execute("SELECT plugin_key, COUNT(*) FROM plugin_tags GROUP BY plugin_key"):
        out.setdefault(k, {"artifacts": 0, "tags": 0})["tags"] = n
    for r in con.execute("SELECT plugin_key, status, trigger, finished_at, version, package_sha256 FROM plugin_runs "
                         "WHERE id IN (SELECT MAX(id) FROM plugin_runs GROUP BY plugin_key)"):
        out.setdefault(r[0], {"artifacts": 0, "tags": 0})["last_run"] = {
            "status": r[1], "trigger": r[2], "at": iso(r[3]), "version": r[4], "sha256": r[5]}
    return out


def _run_row(r, full: bool = False) -> dict:
    out = {"id": r[0], "key": r[1], "plugin_id": r[2], "version": r[3], "sha256": r[4], "kind": r[5], "trigger": r[6],
           "actor": r[7], "job_id": r[8], "started_at": iso(r[9]), "finished_at": iso(r[10]), "status": r[11],
           "items_scanned": r[12], "items_matched": r[13], "artifacts": r[14], "tags": r[15], "errors": r[16],
           "timeouts": r[17], "crashes": r[18]}
    if full:
        try:
            res = json.loads(r[19] or "{}")
        except ValueError:
            res = {}
        out["errors_sample"] = res.get("errors_sample") or []
        out["params"] = res.get("params")
        out["limits"] = res.get("limits")
        out["summary"] = res.get("summary")
        out["message"] = res.get("message")
        out["log"] = json.loads(r[20] or "[]")
    return out


RUN_COLS = ("id, plugin_key, plugin_id, version, package_sha256, kind, trigger, actor, job_id, started_at, finished_at, "
            "status, items_scanned, items_matched, artifacts, tags, errors, timeouts, crashes, result, log")


def _busy(con):
    r = con.execute("SELECT id, kind FROM jobs WHERE status IN ('queued','running') AND kind IN ('ingest','plugins') "
                    "ORDER BY id LIMIT 1").fetchone()
    if r:
        _bad(f"A {r[1]} job (#{r[0]}) is still active on this case; try again when it has finished", 409)


def _install(src: str, scope: str, case_path: str | None, actor, source_name=None, expect=None) -> dict:
    try:
        rec = S.install(src, scope, case_path, actor, source_name=source_name, expect_sha256=expect)
    except M.PackageError as e:
        raise HTTPException(422, {"message": "The plugin package was not installed", "errors": str(e).split("; ")})
    except OSError as e:
        raise HTTPException(500, f"Install failed: {e}")
    out = _public(rec)
    out["replaced"] = rec.get("replaced")
    return out


async def _save_upload(file: UploadFile, tmp: str) -> str:
    name = os.path.basename(file.filename or "plugin.zip") or "plugin.zip"
    if not name.lower().endswith(".zip"):
        _bad("Upload a plugin package as a .zip file (or install a folder by path)")
    p = os.path.join(tmp, "package.zip")
    n = 0
    with open(p, "wb") as f:
        while True:
            b = await file.read(1024 * 1024)
            if not b:
                break
            n += len(b)
            if n > MAX_UPLOAD:
                _bad(f"The package is larger than {MAX_UPLOAD // (1024 * 1024)} MB")
            f.write(b)
    return p


def _audit_case(st, path: str, action: str, actor, rec: dict, **extra):
    st.audit(path, action, actor, rec.get("key"), {"id": rec.get("id"), "version": rec.get("version"),
                                                   "sha256": rec.get("sha256"), "kind": rec.get("kind"), **extra})


# ============================================================================ global routes
@router.get("/plugins")
def list_global():
    return {"api_version": P.API_VERSION, "kinds": list(P.KINDS), "permissions": PERMISSION_TEXT,
            "warning": WARNING, "ack_text": ACK_TEXT, "dir": S.global_dir(),
            "plugins": [_public(r) for r in S.list_scope("global")]}


@router.get("/plugins/audit")
def global_audit(limit: int = 500):
    return S.read_global_audit(min(5000, max(1, limit)))


@router.post("/plugins/inspect")
def inspect(body: dict = Body(...)):
    src = str((body or {}).get("path") or "")
    if not src:
        _bad("path is required (a plugin folder or .zip)")
    try:
        r = S.inspect(src)
    except M.PackageError as e:
        raise HTTPException(422, {"message": "Not a valid plugin package", "errors": str(e).split("; ")})
    r["permission_text"] = [PERMISSION_TEXT[p] for p in (r["manifest"].get("permissions") or [])]
    return r


@router.post("/plugins/inspect-upload")
async def inspect_upload(file: UploadFile = File(...)):
    tmp = tempfile.mkdtemp(prefix="ca_plg_up_")
    try:
        p = await _save_upload(file, tmp)
        try:
            r = S.inspect(p)
        except M.PackageError as e:
            raise HTTPException(422, {"message": "Not a valid plugin package", "errors": str(e).split("; ")})
        r["permission_text"] = [PERMISSION_TEXT[x] for x in (r["manifest"].get("permissions") or [])]
        return r
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/plugins/install")
def install_global(request: Request, body: dict = Body(...)):
    src = str((body or {}).get("path") or "")
    if not src:
        _bad("path is required (a plugin folder or .zip)")
    return _install(src, "global", None, actor_of(request), expect=(body or {}).get("expect_sha256"))


@router.post("/plugins/upload")
async def upload_global(request: Request, file: UploadFile = File(...), expect_sha256: str = Form("")):
    tmp = tempfile.mkdtemp(prefix="ca_plg_up_")
    try:
        p = await _save_upload(file, tmp)
        return _install(p, "global", None, actor_of(request), source_name=os.path.basename(file.filename or ""),
                        expect=expect_sha256 or None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.delete("/plugins/{pid}")
def uninstall_global(pid: str, request: Request):
    try:
        rec = S.uninstall(f"global:{pid}", None, actor_of(request))
    except KeyError:
        _bad(f"Plugin not installed: {pid}", 404)
    return {"uninstalled": rec["key"], "version": rec.get("version"), "sha256": rec.get("sha256")}


# ============================================================================ case routes
@router.get("/cases/{c}/plugins")
def list_case(c: str, request: Request):
    st = state_of(request)
    with st.ro(c) as case:
        con = case.db
        states = R.states(con)
        stats = _stats(con)
        recs = S.list_all(case.path)
        runs = [_run_row(r) for r in con.execute(f"SELECT {RUN_COLS} FROM plugin_runs ORDER BY id DESC LIMIT 50")]
        job = con.execute("SELECT id, status, done, total, message FROM jobs WHERE kind='plugins' ORDER BY id DESC "
                          "LIMIT 1").fetchone()
        path = case.path
    return {"api_version": P.API_VERSION, "warning": WARNING, "ack_text": ACK_TEXT, "permissions": PERMISSION_TEXT,
            "global_dir": S.global_dir(), "case_dir": S.case_dir(path),
            "plugins": [_with_state(r, states.get(r["key"]), stats) for r in recs], "runs": runs,
            "job": dict(zip(("id", "status", "done", "total", "message"), job)) if job else None}


@router.get("/cases/{c}/plugins/runs")
def runs(c: str, request: Request, key: str | None = None, limit: int = 50):
    with state_of(request).ro(c) as case:
        sql = f"SELECT {RUN_COLS} FROM plugin_runs"
        args: list = []
        if key:
            sql += " WHERE plugin_key=?"
            args.append(key)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(min(500, max(1, limit)))
        return [_run_row(r, True) for r in case.db.execute(sql, args)]


@router.get("/cases/{c}/plugins/actions")
def actions(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return [{"key": rec["key"], "label": rec["manifest"].get("label") or rec["name"], "name": rec["name"],
                 "version": rec["version"], "permissions": rec["manifest"]["permissions"]}
                for rec, _p in R.enabled_plugins(case, ("action",))]


@router.post("/cases/{c}/plugins/install")
def install_case(c: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    src = str((body or {}).get("path") or "")
    if not src:
        _bad("path is required (a plugin folder or .zip)")
    actor = actor_of(request)
    with st.rw(c) as case:
        path = case.path
    out = _install(src, "case", path, actor, expect=(body or {}).get("expect_sha256"))
    _audit_case(st, path, "plugins.install", actor, out, scope="case", permissions=out["permissions"],
                replaced=out.get("replaced"))
    return out


@router.post("/cases/{c}/plugins/upload")
async def upload_case(c: str, request: Request, file: UploadFile = File(...), expect_sha256: str = Form("")):
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        path = case.path
    tmp = tempfile.mkdtemp(prefix="ca_plg_up_")
    try:
        p = await _save_upload(file, tmp)
        out = _install(p, "case", path, actor, source_name=os.path.basename(file.filename or ""),
                       expect=expect_sha256 or None)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _audit_case(st, path, "plugins.install", actor, out, scope="case", permissions=out["permissions"],
                replaced=out.get("replaced"))
    return out


@router.delete("/cases/{c}/plugins/case/{pid}")
def uninstall_case(c: str, pid: str, request: Request):
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        _busy(case.db)
        try:
            rec = S.uninstall(f"case:{pid}", case.path, actor)
        except KeyError:
            _bad(f"Plugin not installed in this case: {pid}", 404)
        case.db.execute("UPDATE plugin_case_state SET enabled=0 WHERE plugin_key=?", (rec["key"],))
        case.audit("plugins.uninstall", actor, rec["key"], {"id": rec["id"], "version": rec.get("version"),
                                                            "sha256": rec.get("sha256"), "scope": "case"})
    return {"uninstalled": rec["key"]}


def _clean_settings(rec: dict, settings) -> dict:
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        _bad("settings must be an object")
    defaults = rec["manifest"].get("settings") or {}
    out = {}
    for k, v in settings.items():
        if k not in defaults:
            _bad(f"unknown setting {k!r} (this plugin has: {', '.join(defaults) or 'none'})")
        if v is not None and not isinstance(v, (str, int, float, bool)):
            _bad(f"setting {k!r} must be text, a number or true/false")
        if isinstance(v, str) and len(v) > 2000:
            _bad(f"setting {k!r} is too long")
        out[k] = v
    return dict(sorted(out.items()))


def _get_rec(case_path: str, scope: str, pid: str) -> dict:
    if scope not in S.SCOPES:
        _bad(f"Unknown scope {scope!r} (global | case)", 404)
    rec = S.get(f"{scope}:{pid}", case_path)
    if rec is None:
        _bad(f"Plugin not installed: {scope}:{pid}", 404)
    return rec


@router.post("/cases/{c}/plugins/{scope}/{pid}/enable")
def enable(c: str, scope: str, pid: str, request: Request, body: dict = Body(default={})):
    st = state_of(request)
    actor = actor_of(request)
    body = body or {}
    on = bool(body.get("enabled", True))
    with st.rw(c) as case:
        rec = _get_rec(case.path, scope, pid)
        cur = R.states(case.db).get(rec["key"]) or {}
        settings = _clean_settings(rec, body["settings"]) if "settings" in body else (cur.get("settings") or {})
        if on:
            if not rec.get("valid"):
                _bad(f"This plugin cannot be enabled: {rec.get('error')}", 422)
            perms = rec["manifest"]["permissions"]
            if (body.get("ack_sha256") or "").lower() != rec.get("sha256"):
                _bad("Confirm the package SHA-256 shown (ack_sha256) - it differs from the installed package", 403)
            if sorted(body.get("ack_permissions") or []) != sorted(perms):
                _bad("Confirm exactly the permissions this plugin declares (ack_permissions)", 403)
            if body.get("ack_code") is not True:
                _bad("Confirm that you understand plugins are code and trust this one (ack_code)", 403)
        case.db.execute(
            "INSERT OR REPLACE INTO plugin_case_state(plugin_key, enabled, package_sha256, version, permissions, "
            "settings, by_user, at) VALUES (?,?,?,?,?,?,?,?)",
            (rec["key"], 1 if on else 0, rec.get("sha256") if on else cur.get("package_sha256"),
             rec.get("version"), json.dumps(rec["manifest"]["permissions"] if on else cur.get("permissions") or []),
             json.dumps(settings), actor, time.time()))
        case.audit("plugins.enable" if on else "plugins.disable", actor, rec["key"],
                   {"id": rec["id"], "version": rec.get("version"), "sha256": rec.get("sha256"),
                    "kind": rec.get("kind"), "permissions": rec["manifest"]["permissions"], "settings": settings,
                    **({"acknowledged": ACK_TEXT} if on else {})})
        states = R.states(case.db)
        return _with_state(rec, states.get(rec["key"]), _stats(case.db))


@router.post("/cases/{c}/plugins/{scope}/{pid}/settings")
def settings(c: str, scope: str, pid: str, request: Request, body: dict = Body(...)):
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        rec = _get_rec(case.path, scope, pid)
        s = _clean_settings(rec, (body or {}).get("settings"))
        cur = R.states(case.db).get(rec["key"])
        if cur is None:
            case.db.execute("INSERT INTO plugin_case_state(plugin_key, enabled, settings, by_user, at) "
                            "VALUES (?,0,?,?,?)", (rec["key"], json.dumps(s), actor, time.time()))
        else:
            case.db.execute("UPDATE plugin_case_state SET settings=?, by_user=?, at=? WHERE plugin_key=?",
                            (json.dumps(s), actor, time.time(), rec["key"]))
        case.audit("plugins.settings", actor, rec["key"], {"id": rec["id"], "version": rec.get("version"),
                                                           "sha256": rec.get("sha256"), "settings": s})
        return _with_state(rec, R.states(case.db).get(rec["key"]), _stats(case.db))


@router.post("/cases/{c}/plugins/{scope}/{pid}/clear")
def clear(c: str, scope: str, pid: str, request: Request):
    st = state_of(request)
    actor = actor_of(request)
    if scope not in S.SCOPES:
        _bad(f"Unknown scope {scope!r}", 404)
    key = f"{scope}:{pid}"
    with st.rw(c) as case:
        _busy(case.db)
        r = R.clear_results(case, key)
        case.db.execute("DELETE FROM plugin_scans WHERE plugin_key=?", (key,))
        case.audit("plugins.clear", actor, key, {"id": pid, **r})
    return r


# ---------------------------------------------------------------------------- jobs
def run_job(case_path: str, job_id: int, keys: list[str], actor):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "plugins")
        results = []
        for i, k in enumerate(keys):
            if case_jobs._cancelled(case, job_id):
                raise case_jobs.Cancelled()

            def progress(done, total, message, _k=k):
                f = {"done": done or 0, "total": total or 0}
                if message:
                    f["message"] = f"[{i + 1}/{len(keys)}] {message}"
                case.job_update(job_id, **f)
            try:
                rec, params = R.resolve(case, k)
            except R.PluginRefused as e:
                results.append({"key": k, "status": "refused", "error": str(e)})
                continue
            if rec["kind"] == "parser":
                results.append(R.run_parser(case, rec, params, actor, "manual", job_id, progress,
                                            cancelled=lambda: case_jobs._cancelled(case, job_id)))
            elif rec["kind"] == "enricher":
                results.append(R.run_enricher(case, rec, params, actor, "manual", job_id, progress))
            else:
                results.append({"key": k, "status": "refused", "error": f"{rec['kind']} plugins are not run as jobs"})
        ok = [r for r in results if r.get("status") in ("ok", "partial")]
        arts = sum((r.get("counts") or {}).get("artifacts", 0) for r in ok)
        tags = sum((r.get("counts") or {}).get("tags", 0) for r in ok)
        msg = f"{len(ok)} of {len(results)} plugin(s) ran: {arts} record(s), {tags} tag(s)"
        bad = [r for r in results if r.get("status") not in ("ok",)]
        if bad:
            msg += f"; {len(bad)} with problems - see the plugin run log"
        case.job_update(job_id, status="done", phase="done", finished_at=time.time(), message=msg,
                        result={"plugins": [{k: r.get(k) for k in ("key", "status", "counts", "run_id", "error")}
                                            for r in results]})
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


@router.post("/cases/{c}/plugins/run")
def run(c: str, request: Request, body: dict = Body(...)):
    keys = (body or {}).get("keys")
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
        _bad("keys must be a non-empty list such as ['global:example-name-tagger']")
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        for k in keys:
            try:
                rec, _p = R.resolve(case, k)
            except R.PluginRefused as e:
                _bad(str(e), 409)
            if rec["kind"] not in ("parser", "enricher"):
                _bad(f"{k} is a {rec['kind']} plugin: run it from the Reports page / item menu", 400)
        _busy(case.db)
        job_id = case.job_create("plugins", {"keys": keys, "actor": actor})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, keys, actor)
    return {"job_id": job_id}


# ---------------------------------------------------------------------------- reports
def report_model(case, rec: dict, run: dict, sec: dict, generated_at: float, actor) -> dict:
    """Standalone document: the plugin's section + an annex with the plugin's provenance."""
    from .report_render import common as C
    from .report_render.model import DEFAULT_MARKING, _Builder, normalise_settings
    tz = (R.case_info(case.db).get("timezone") or "UTC")
    try:
        settings_ = normalise_settings({"timezone": tz, "title": sec["title"]})
    except Exception:  # noqa: BLE001
        settings_ = normalise_settings({"title": sec["title"]})
    b = _Builder(case, settings_, 0, generated_at, actor)
    info = b.info
    man = rec["manifest"]
    gen = float(generated_at)
    digest = hashlib.sha256(json.dumps(sec, sort_keys=True).encode()).hexdigest()
    code = "PLG-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    meta = {"report_id": 0, "report_code": code, "title": sec["title"], "case_name": info.get("name") or "Case",
            "case_number": info.get("case_number") or None, "agency": info.get("agency") or None,
            "offence": info.get("offence") or None, "examiner": info.get("examiner") or actor or None,
            "generated_at": gen, "generated_utc": C.fmt_utc(gen), "generated_local": None if b.tz_label == "UTC"
            else C.fmt_in_zone(gen, b.tz, b.tz_label), "generated_human": b.human(gen), "timezone_label": b.tz_label,
            "tool": TOOL_NAME, "tool_version": TOOL_VERSION, "tool_line": f"{TOOL_NAME} {TOOL_VERSION}",
            "marking": DEFAULT_MARKING, "settings_sha256": digest, "layout": "detailed", "lang": "en"}
    fields = [{"k": k, "v": str(v)} for k, v in (
        ("Case number", meta["case_number"]), ("Examiner", meta["examiner"]), ("Date of document", meta["generated_human"]),
        ("Reference", code), ("Produced by plugin", f"{man['name']} {man['version']}")) if v]
    cover = {"kicker": "Plugin report section", "title": sec["title"], "subtitle": meta["case_name"], "fields": fields,
             "statement": (f"Produced with {meta['tool_line']} by the examiner-installed plugin \u201c{man['name']}\u201d "
                           f"version {man['version']} (package SHA-256 {rec.get('sha256')}) on {meta['generated_utc']}. "
                           "The plugin's code is not part of the product; its output must be validated by the examiner.")}
    blocks = [{"t": "note", "tone": "info", "text": (
        f"This section was generated by the plugin \u201c{man['name']}\u201d {man['version']} by {man['author']}, "
        "examiner-installed code (see Annex A). It is presented as produced by the plugin.")}]
    if sec.get("summary"):
        blocks.append({"t": "p", "style": "lead", "text": sec["summary"]})
    for i, bl in enumerate(sec["blocks"]):
        bl = dict(bl)
        if bl["t"] == "heading":
            bl.update(level=3, anchor=f"plg-h{i}")
        blocks.append(bl)
    annex = [{"t": "kv", "rows": [{"k": k, "v": str(v)} for k, v in (
        ("Plugin", f"{man['name']} ({man['id']})"), ("Version", man["version"]), ("Author", man["author"]),
        ("Package SHA-256", rec.get("sha256")), ("Plugin API", man["api_version"]),
        ("Permissions", ", ".join(man["permissions"]) or "none"),
        ("Settings", json.dumps(run.get("params") or {}, sort_keys=True)), ("Run", f"#{run.get('run_id')}"),
        ("Section SHA-256", digest))]}]
    sections = [
        {"anchor": "sec-plg-1", "number": "1", "title": sec["title"], "heading": f"1. {sec['title']}", "level": 1,
         "appendix": False, "front": False, "blocks": blocks},
        {"anchor": "sec-plg-annex", "number": "A", "title": "Plugin provenance", "heading": "Annex A \u2014 Plugin "
         "provenance", "level": 1, "appendix": True, "front": False, "blocks": annex}]
    toc = [{"level": 1, "anchor": x["anchor"], "text": x["heading"]} for x in sections]
    return {"version": 2, "layout": "detailed", "meta": meta, "cover": cover, "toc": False, "toc_entries": toc,
            "sections": sections}


@router.post("/cases/{c}/plugins/{scope}/{pid}/report")
def report(c: str, scope: str, pid: str, request: Request, body: dict = Body(default={})):
    fmt = str((body or {}).get("format") or "json").lower()
    if fmt not in FORMATS:
        _bad(f"format must be one of: {', '.join(FORMATS)}")
    st = state_of(request)
    actor = actor_of(request)
    gen = time.time()
    with st.rw(c) as case:
        rec = _get_rec(case.path, scope, pid)
        if rec.get("kind") != "report":
            _bad(f"{rec['key']} is not a report plugin")
        try:
            rec, params = R.resolve(case, rec["key"])
            res, sec = R.run_report(case, rec, params, actor)
        except R.PluginRefused as e:
            _bad(str(e), 409 if "not enabled" in str(e) or "changed since" in str(e) else 422)
        path = case.path
        out = {"run": res, "section": sec}
        if fmt == "json":
            return out
        from .report_render import render
        data = render(report_model(case, rec, res, sec, gen, actor), fmt)
    out_dir = os.path.join(path, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = datetime.fromtimestamp(gen, timezone.utc).strftime("%Y%m%d-%H%M%S")
    name = f"plugin-{rec['id']}-{stamp}.{fmt}"
    n = 2
    while os.path.exists(os.path.join(out_dir, name)):
        name = f"plugin-{rec['id']}-{stamp}-{n}.{fmt}"
        n += 1
    f = os.path.join(out_dir, name)
    with open(f + ".tmp", "wb") as fh:
        fh.write(data)
    os.replace(f + ".tmp", f)
    sha = hashlib.sha256(data).hexdigest()
    st.audit(path, "plugins.report_export", actor, name, {
        "plugin": rec["key"], "id": rec["id"], "version": rec["version"], "plugin_sha256": rec.get("sha256"),
        "run_id": res["run_id"], "format": fmt, "file": name, "sha256": sha, "bytes": len(data),
        "tool_version": TOOL_VERSION})
    out["file"] = {"name": name, "sha256": sha, "bytes": len(data), "format": fmt,
                   "url": f"/api/cases/{c}/exports/{name}"}
    return out


# ---------------------------------------------------------------------------- actions
@router.post("/cases/{c}/plugins/{scope}/{pid}/action")
def action(c: str, scope: str, pid: str, request: Request, body: dict = Body(...)):
    ids = int_list((body or {}).get("item_ids"))
    if not ids:
        _bad("item_ids is required (the selected items)")
    if len(ids) > 10000:
        _bad("Select at most 10,000 items for a plugin action")
    st = state_of(request)
    actor = actor_of(request)
    with st.rw(c) as case:
        rec = _get_rec(case.path, scope, pid)
        if rec.get("kind") != "action":
            _bad(f"{rec['key']} is not an action plugin")
        try:
            rec, params = R.resolve(case, rec["key"])
        except R.PluginRefused as e:
            _bad(str(e), 409)
        _busy(case.db)
        res = R.run_action(case, rec, params, actor, ids)
    return {k: res.get(k) for k in ("key", "status", "run_id", "counts", "errors_sample", "message", "section",
                                    "seconds")}


# ============================================================================ ingest
def on_ingest_finalise(case, actor):
    try:
        if not S.list_all(case.path, verify=False):
            return None
        case.db.commit()
        return R.run_ingest(case, actor)
    except Exception as e:  # noqa: BLE001 - plugins never break an ingest
        return {"error": f"{type(e).__name__}: {e}"[:500]}
