"""Case-level plugin execution: which plugins are enabled for a case, running them, writing their results.

Results are written ONLY after validation and only for a successful call (a failing, timed-out or crashed call
writes nothing for that item / run). Every produced record carries its provenance in ``data._plugin``
({key, id, version, sha256, run_id}) and in its locator ``plugin:<id>@<version>:<locator>``; table plugin_out links
artifact -> plugin. Re-running a plugin updates records with the same (item, locator) in place (bookmarks stay
valid); records not produced again are removed, or - when bookmarked - kept and marked superseded.

Every run is recorded in plugin_runs and in the case audit trail (action ``plugins.run``) with the plugin id,
version and package SHA-256.
"""
from __future__ import annotations

import collections
import json
import re
import time

from analyser.api.util import qmarks

from . import api, host
from . import manifest as M
from . import store

MAX_CONSECUTIVE_FAILURES = 25
ERROR_SAMPLE = 20
TAG_COLOR = "#7c5cff"


class PluginRefused(Exception):
    """The plugin cannot run in this case (not enabled, changed since enabled, invalid, wrong kind ...)."""


# ======================================================================================= enablement
def states(db) -> dict[str, dict]:
    out = {}
    for r in db.execute("SELECT plugin_key, enabled, package_sha256, version, permissions, settings, by_user, at "
                        "FROM plugin_case_state"):
        out[r[0]] = {"enabled": bool(r[1]), "package_sha256": r[2], "version": r[3],
                     "permissions": json.loads(r[4] or "[]"), "settings": json.loads(r[5] or "{}"),
                     "by": r[6], "at": r[7]}
    return out


def params_of(rec: dict, st: dict | None) -> dict:
    p = dict((rec.get("manifest") or {}).get("settings") or {})
    for k, v in ((st or {}).get("settings") or {}).items():
        if k in p:
            p[k] = v
    return p


def status_of(rec: dict, st: dict | None) -> dict:
    """{enabled, runnable, stale, reason} of a plugin for one case."""
    enabled = bool(st and st.get("enabled"))
    stale = bool(enabled and st.get("package_sha256") != rec.get("sha256"))
    reason = None
    if not rec.get("valid"):
        reason = rec.get("error") or "invalid package"
    elif not enabled:
        reason = "not enabled for this case"
    elif stale:
        reason = ("the package changed since it was enabled (new version / reinstalled) - review its permissions and "
                  "enable it again")
    return {"enabled": enabled, "stale": stale, "runnable": reason is None, "reason": reason}


def resolve(case, key: str) -> tuple[dict, dict]:
    """(record, params) of a plugin that may run in this case; raises PluginRefused."""
    rec = store.get(key, case.path)
    if rec is None:
        raise PluginRefused(f"plugin not installed: {key}")
    st = states(case.db).get(key)
    s = status_of(rec, st)
    if not s["runnable"]:
        raise PluginRefused(f"{key}: {s['reason']}")
    return rec, params_of(rec, st)


def enabled_plugins(case, kinds: tuple[str, ...], ingest_only: bool = False) -> list[tuple[dict, dict]]:
    st = states(case.db)
    out = []
    for rec in store.list_all(case.path):
        if rec.get("kind") not in kinds:
            continue
        s = st.get(rec["key"])
        if not status_of(rec, s)["runnable"]:
            continue
        if ingest_only and not rec["manifest"].get("run_on_ingest"):
            continue
        out.append((rec, params_of(rec, s)))
    out.sort(key=lambda x: (x[0]["scope"], x[0]["id"]))
    return out


def case_info(db) -> dict:
    info = {r[0]: r[1] for r in db.execute("SELECT key, value FROM case_info WHERE key IN "
                                           "('name','case_number','timezone')")}
    return {"name": info.get("name"), "case_number": info.get("case_number"), "timezone": info.get("timezone")}


# ======================================================================================= writing
def _flatten(data) -> str:
    from analyser.ingest.job import flatten
    return flatten(data)


def _stable(loc: str) -> str:
    return re.sub(r"^(plugin:[^@]+)@[^:]*:", r"\1:", loc or "")


class Writer:
    """Writes one plugin's artifacts / comms / tags. ``mode``: 'replace' (manual run / enricher: previous results
    of this plugin not produced again are removed at finish()), 'item' (ingest parser: only the items processed are
    replaced), 'add' (actions: nothing is removed)."""

    def __init__(self, db, rec: dict, run_id: int, mode: str):
        self.db, self.rec, self.run_id, self.mode = db, rec, run_id, mode
        self.key = rec["key"]
        man = rec["manifest"]
        self.prov = {"key": self.key, "id": man["id"], "name": man["name"], "version": man["version"],
                     "sha256": rec.get("sha256"), "run_id": run_id}
        self.loc_prefix = f"plugin:{man['id']}@{man['version']}:"
        self.existing: dict[tuple[int, str], int] = {}
        self.kept: set[int] = set()
        self.stats = collections.Counter()
        self.tags_kept: set[tuple[int, int]] = set()
        if mode == "replace":
            for aid, iid, loc in db.execute("SELECT o.artifact_id, o.item_id, a.locator FROM plugin_out o JOIN "
                                            "artifacts a ON a.id=o.artifact_id WHERE o.plugin_key=?", (self.key,)):
                self.existing[(iid, _stable(loc))] = aid

    def _load_item(self, item_id: int):
        for aid, loc in self.db.execute("SELECT o.artifact_id, a.locator FROM plugin_out o JOIN artifacts a ON "
                                        "a.id=o.artifact_id WHERE o.plugin_key=? AND o.item_id=?", (self.key, item_id)):
            self.existing[(item_id, _stable(loc))] = aid

    def keep_item(self, item_id: int) -> None:
        """Failed / unavailable item: keep its earlier records of this plugin (not removed at finish())."""
        if self.mode == "replace":
            self.kept.update(aid for (iid, _l), aid in self.existing.items() if iid == item_id)

    def write_item(self, item_id: int, res: dict) -> int:
        """Write a validated {artifacts, comms, texts} for one item; returns the number of records."""
        if self.mode == "item":
            self._load_item(item_id)
        db = self.db
        arts = list(res["artifacts"])
        for n, t in enumerate(res["texts"], 1):
            arts.append({"type": "plugin.text", "category": "Text", "ts": None,
                         "title": t.get("title") or f"Text extracted by {self.prov['name']}",
                         "data": {"text": t["text"]}, "locator": t.get("locator") or f"text={n}"})
        seen: collections.Counter = collections.Counter()
        ids = []
        for n, a in enumerate(arts, 1):
            base = a.get("locator") or f"record={n}"
            seen[base] += 1
            loc = base if seen[base] == 1 else f"{base}#{seen[base]}"
            locator = self.loc_prefix + loc
            data = dict(a["data"])
            data["_plugin"] = self.prov
            raw = json.dumps(data, ensure_ascii=False, default=str)
            k = (item_id, _stable(locator))
            aid = self.existing.get(k)
            if aid is not None and aid not in self.kept:
                db.execute("UPDATE artifacts SET type=?, category=?, ts=?, title=?, data=?, locator=? WHERE id=?",
                           (a["type"], a["category"], a["ts"], a["title"], raw, locator, aid))
                db.execute("DELETE FROM fts_artifacts WHERE rowid=?", (aid,))
                db.execute("DELETE FROM comms WHERE artifact_id=?", (aid,))
                self.stats["updated"] += 1
            else:
                aid = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                                 "VALUES (?,?,?,?,?,?,?)", (item_id, a["type"], a["category"], a["ts"], a["title"],
                                                            raw, locator)).lastrowid
                self.stats["inserted"] += 1
            self.kept.add(aid)
            ids.append(aid)
            db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                       (aid, a["title"] or "", _flatten(data)))
            db.execute("INSERT OR REPLACE INTO plugin_out(artifact_id, plugin_key, plugin_id, version, package_sha256, "
                       "item_id, run_id) VALUES (?,?,?,?,?,?,?)", (aid, self.key, self.prov["id"], self.prov["version"],
                                                                   self.prov["sha256"], item_id, self.run_id))
        rows = [(item_id, ids[c["artifact_index"]], c["channel"], c["sender"], c["recipient"], c["ts"])
                for c in res["comms"] if c["artifact_index"] < len(ids)]
        if rows:
            db.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)",
                           rows)
        self.stats["comms"] += len(rows)
        if self.mode == "item":
            self._remove([aid for (iid, _l), aid in self.existing.items() if iid == item_id and aid not in self.kept])
        return len(arts)

    def write_tags(self, tags: list[tuple[int, str, str | None]]) -> int:
        db = self.db
        marker = f"plugin:{self.prov['id']}@{self.prov['version']}"
        now = time.time()
        added = 0
        for iid, name, note in tags:
            r = db.execute("SELECT id FROM tags WHERE name=?", (name,)).fetchone()
            tid = r[0] if r else db.execute("INSERT INTO tags(name, color) VALUES (?, ?)", (name, TAG_COLOR)).lastrowid
            cur = db.execute("INSERT OR IGNORE INTO item_tags(item_id, tag_id, note, by_user, at) VALUES (?,?,?,?,?)",
                             (iid, tid, note or f"Added by plugin {self.prov['name']} {self.prov['version']}", marker,
                              now))
            if cur.rowcount:
                added += 1
                db.execute("INSERT OR REPLACE INTO plugin_tags(plugin_key, item_id, tag_id, run_id) VALUES (?,?,?,?)",
                           (self.key, iid, tid, self.run_id))
            self.tags_kept.add((iid, tid))
        self.stats["tags"] += added
        return added

    def _remove(self, stale: list[int]) -> None:
        db = self.db
        for i in range(0, len(stale), 500):
            part = stale[i:i + 500]
            ref = {r[0] for r in db.execute(
                f"SELECT artifact_id FROM findings WHERE artifact_id IN ({qmarks(len(part))}) UNION "
                f"SELECT artifact_id FROM finding_links WHERE artifact_id IN ({qmarks(len(part))})", part + part)}
            for aid in ref:
                r = db.execute("SELECT data, title FROM artifacts WHERE id=?", (aid,)).fetchone()
                if r:
                    d = json.loads(r[0] or "{}")
                    d.setdefault("_plugin", {})["superseded"] = True
                    t = r[1] or ""
                    db.execute("UPDATE artifacts SET data=?, title=? WHERE id=?",
                               (json.dumps(d, ensure_ascii=False), t if t.startswith("[superseded]") else
                                f"[superseded] {t}"[:300], aid))
                    db.execute("DELETE FROM plugin_out WHERE artifact_id=?", (aid,))
                    self.stats["superseded_bookmarked"] += 1
            gone = [a for a in part if a not in ref]
            if gone:
                q = qmarks(len(gone))
                db.execute(f"DELETE FROM fts_artifacts WHERE rowid IN ({q})", gone)
                db.execute(f"DELETE FROM comms WHERE artifact_id IN ({q})", gone)
                db.execute(f"DELETE FROM plugin_out WHERE artifact_id IN ({q})", gone)
                db.execute(f"DELETE FROM artifacts WHERE id IN ({q})", gone)
                self.stats["removed"] += len(gone)

    def finish(self, replace_tags: bool = False) -> dict:
        if self.mode == "replace":
            self._remove([aid for aid in self.existing.values() if aid not in self.kept])
        if replace_tags:
            marker = f"plugin:{self.prov['id']}@%"
            for iid, tid in self.db.execute("SELECT item_id, tag_id FROM plugin_tags WHERE plugin_key=?",
                                            (self.key,)).fetchall():
                if (iid, tid) in self.tags_kept:
                    continue
                cur = self.db.execute("DELETE FROM item_tags WHERE item_id=? AND tag_id=? AND by_user LIKE ?",
                                      (iid, tid, marker))
                self.stats["tags_removed"] += cur.rowcount
                self.db.execute("DELETE FROM plugin_tags WHERE plugin_key=? AND item_id=? AND tag_id=?",
                                (self.key, iid, tid))
        return dict(self.stats)


def clear_results(case, key: str) -> dict:
    rec = {"key": key, "sha256": None, "manifest": {"id": key.partition(":")[2], "name": key, "version": ""}}
    w = Writer(case.db, rec, 0, "replace")
    return w.finish(replace_tags=True)


# ======================================================================================= runs
class Run:
    """Bookkeeping of one plugin run: plugin_runs row, counters, error sample, audit at the end."""

    def __init__(self, case, rec: dict, params: dict, trigger: str, actor, job_id=None):
        self.case, self.rec, self.params, self.trigger, self.actor, self.job_id = (case, rec, params, trigger, actor,
                                                                                   job_id)
        man = rec["manifest"]
        self.t0 = time.time()
        self.c = collections.Counter()
        self.errors: list[dict] = []
        self.log: list[str] = []
        self.limits: dict = {}
        self.extra: dict = {}
        self.id = case.db.execute(
            "INSERT INTO plugin_runs(plugin_key, plugin_id, version, package_sha256, kind, trigger, actor, job_id, "
            "started_at, status) VALUES (?,?,?,?,?,?,?,?,?, 'running')",
            (rec["key"], man["id"], man["version"], rec.get("sha256"), man["kind"], trigger, actor, job_id,
             self.t0)).lastrowid
        case.db.commit()

    def error(self, item_id, outcome: dict | str):
        self.c["errors"] += 1
        if len(self.errors) < ERROR_SAMPLE:
            if isinstance(outcome, str):
                outcome = {"status": "error", "error": outcome}
            self.errors.append({"item_id": item_id, "status": outcome.get("status"),
                                "error": str(outcome.get("error") or "")[:1000],
                                "traceback": (outcome.get("traceback") or "")[-1500:] or None})

    def finish(self, status: str | None = None) -> dict:
        man = self.rec["manifest"]
        if status is None:
            status = "ok" if not (self.c["errors"] or self.c["timeouts"] or self.c["crashes"]) else "partial"
        res = {"key": self.rec["key"], "id": man["id"], "name": man["name"], "version": man["version"],
               "sha256": self.rec.get("sha256"), "kind": man["kind"], "trigger": self.trigger, "status": status,
               "run_id": self.id, "params": self.params, "limits": {**man["limits"], "applied": self.limits},
               "permissions": man["permissions"], "api_version": man["api_version"], "counts": dict(self.c),
               "errors_sample": self.errors, "seconds": round(time.time() - self.t0, 3), **self.extra}
        c = self.c
        self.case.db.execute(
            "UPDATE plugin_runs SET finished_at=?, status=?, items_scanned=?, items_matched=?, artifacts=?, tags=?, "
            "errors=?, timeouts=?, crashes=?, result=?, log=? WHERE id=?",
            (time.time(), status, c["scanned"], c["matched"], c["artifacts"], c["tags"], c["errors"], c["timeouts"],
             c["crashes"], json.dumps(res, default=str), json.dumps(self.log[:api.LIMITS["log_lines"]]), self.id))
        self.case.audit("plugins.run", self.actor, self.rec["key"],
                        {"id": man["id"], "version": man["version"], "sha256": self.rec.get("sha256"),
                         "kind": man["kind"], "trigger": self.trigger, "status": status, "run_id": self.id,
                         "job_id": self.job_id, "items_scanned": c["scanned"], "items_matched": c["matched"],
                         "artifacts": c["artifacts"], "tags": c["tags"], "errors": c["errors"],
                         "timeouts": c["timeouts"], "crashes": c["crashes"]})
        self.case.db.commit()
        return res


def _worker(case, rec, params, access) -> host.Worker:
    return host.Worker(rec, access, params, case_info(case.db), host.deny_paths(case))


def _count(run: Run, out: dict) -> None:
    if out["status"] == "timeout":
        run.c["timeouts"] += 1
    elif out["status"] == "crash":
        run.c["crashes"] += 1


def run_parser(case, rec: dict, params: dict, actor, trigger: str, job_id=None, progress=None, cancelled=None,
               only_new: bool = False) -> dict:
    """Run a parser plugin over the items its plugin.json ``match`` selects (ingest: only items it never saw)."""
    from analyser.api import content
    db = case.db
    man = rec["manifest"]
    run = Run(case, rec, params, trigger, actor, job_id)
    access = host.CaseAccess(case, man["permissions"], on_log=run.log.append)
    w = _worker(case, rec, params, access)
    writer = Writer(db, rec, run.id, "item" if only_new else "replace")
    match = man["match"]
    span = M.magic_span(match)
    sql = f"SELECT {host.ITEM_COLS} FROM items WHERE is_dir=0 AND COALESCE(size,0) > 0 AND COALESCE(status,'') <> " \
          "'encrypted'"
    args: list = []
    if only_new:
        sql += " AND id NOT IN (SELECT item_id FROM plugin_scans WHERE plugin_key=?)"
        args.append(rec["key"])
    cands = [r for r in db.execute(sql + " ORDER BY id", args).fetchall()
             if M.matches(match, host.item_dict(r), None)]
    total = len(cands)
    consecutive = 0
    status = None
    try:
        if progress:
            progress(0, total, f"{man['name']}: {total} candidate item(s)")
        for n, r in enumerate(cands, 1):
            if cancelled and cancelled():
                from analyser.api import jobs as case_jobs
                raise case_jobs.Cancelled()
            item = host.item_dict(r)
            run.c["scanned"] += 1
            if span:
                src = content.locate(case, r)
                if src is None:
                    run.c["unavailable"] += 1
                    continue
                if not M.matches(match, item, content.read_range(case, src, 0, min(span, src[2]))):
                    continue
            try:
                h = access.open_item(r["id"])
            except api.PluginError:
                run.c["unavailable"] += 1
                writer.keep_item(r["id"])
                continue
            if db.in_transaction:
                db.commit()          # never hold the case write lock while plugin code runs
            out = w.call({"item": item, "stream": {"handle": h["handle"], "size": h["size"]}},
                         man["limits"]["timeout_s"])
            run.limits = w.limits_applied or run.limits
            if out.get("load"):
                run.error(None, out)
                status = "error"
                break
            st, k = "ok", 0
            if out["status"] == "ok" and not out.get("skipped"):
                try:
                    res = host.validate_parse_result(out.get("result"), man["permissions"])
                    k = writer.write_item(r["id"], res)
                    run.c["matched"] += 1
                    run.c["artifacts"] += k
                    consecutive = 0
                except host.ResultError as e:
                    run.error(r["id"], f"invalid result: {e}")
                    writer.keep_item(r["id"])
                    st = "invalid"
                    consecutive += 1
            elif out["status"] == "ok":
                st = "skipped"
                consecutive = 0
            else:
                _count(run, out)
                run.error(r["id"], out)
                writer.keep_item(r["id"])
                st = out["status"]
                consecutive += 1
            db.execute("INSERT OR REPLACE INTO plugin_scans(plugin_key, item_id, package_sha256, scanned_at, records, "
                       "status) VALUES (?,?,?,?,?,?)", (rec["key"], r["id"], rec.get("sha256"), time.time(), k, st))
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                run.error(None, f"stopped after {consecutive} consecutive failures")
                status = "error"
                break
            if progress and n % 10 == 0:
                db.commit()
                progress(n, total, f"{man['name']}: {run.c['matched']} item(s), {run.c['artifacts']} record(s)")
        # an aborted run removes nothing: earlier results stay until a complete run replaces them
        run.extra["writer"] = writer.finish() if status != "error" else dict(writer.stats)
        return run.finish(status)
    except BaseException:
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        run.error(None, "run interrupted")
        run.finish("error")
        raise
    finally:
        w.close()


def _single(case, rec, params, actor, trigger, payload: dict, job_id=None, progress=None):
    """Enricher / report / action: one call. Returns (run, outcome, access)."""
    man = rec["manifest"]
    run = Run(case, rec, params, trigger, actor, job_id)
    access = host.CaseAccess(case, man["permissions"], on_log=run.log.append, on_progress=progress)
    w = _worker(case, rec, params, access)
    try:
        if case.db.in_transaction:
            case.db.commit()
        out = w.call(payload, man["limits"]["timeout_s"])
        run.limits = w.limits_applied
    finally:
        w.close()
    _count(run, out)
    return run, out, access


def run_enricher(case, rec: dict, params: dict, actor, trigger: str, job_id=None, progress=None) -> dict:
    run, out, access = _single(case, rec, params, actor, trigger, {}, job_id, progress)
    if out["status"] != "ok":
        run.error(None, out)
        return run.finish("error")      # nothing written: previous results stay as they were
    w = Writer(case.db, rec, run.id, "replace")
    by_item: dict[int, list] = collections.defaultdict(list)
    for iid, a in access.artifacts:
        by_item[iid].append(a)
    for iid in sorted(by_item):
        run.c["artifacts"] += w.write_item(iid, {"artifacts": by_item[iid], "comms": [], "texts": []})
        run.c["matched"] += 1
    run.c["tags"] += w.write_tags(access.tags)
    run.extra["writer"] = w.finish(replace_tags=True)
    if isinstance(out.get("result"), dict):
        run.extra["summary"] = out["result"]
    return run.finish()


def run_report(case, rec: dict, params: dict, actor) -> tuple[dict, dict]:
    """(run result, validated section). Raises PluginRefused if the plugin failed."""
    run, out, _access = _single(case, rec, params, actor, "report", {})
    if out["status"] != "ok":
        run.error(None, out)
        res = run.finish("error")
        raise PluginRefused(f"the report plugin failed: {out.get('error')}") from None
    try:
        sec = host.validate_section(out.get("result"))
    except host.ResultError as e:
        run.error(None, f"invalid section: {e}")
        run.finish("error")
        raise PluginRefused(f"the report plugin returned an invalid section: {e}") from None
    run.extra["section_title"] = sec["title"]
    run.extra["blocks"] = len(sec["blocks"])
    res = run.finish()
    return res, sec


def run_action(case, rec: dict, params: dict, actor, item_ids: list[int]) -> dict:
    run, out, access = _single(case, rec, params, actor, "action", {"item_ids": item_ids})
    run.extra["selection"] = item_ids[:1000]
    run.c["scanned"] = len(item_ids)
    if out["status"] != "ok":
        run.error(None, out)
        res = run.finish("error")
        return {**res, "message": None, "section": None}
    w = Writer(case.db, rec, run.id, "add")
    by_item: dict[int, list] = collections.defaultdict(list)
    for iid, a in access.artifacts:
        by_item[iid].append(a)
    for iid in sorted(by_item):
        run.c["artifacts"] += w.write_item(iid, {"artifacts": by_item[iid], "comms": [], "texts": []})
    run.c["tags"] += w.write_tags(access.tags)
    r = out.get("result") if isinstance(out.get("result"), dict) else {}
    msg = str(r.get("message") or "")[:2000] or None
    sec = None
    if r.get("section") is not None:
        try:
            sec = host.validate_section(r["section"])
        except host.ResultError as e:
            run.error(None, f"invalid section: {e}")
    run.extra["message"] = msg
    res = run.finish()
    return {**res, "message": msg, "section": sec}


def run_ingest(case, actor) -> dict | None:
    """Ingest-finalise hook: enabled parser plugins over new items, then enabled enrichers."""
    out = []
    for rec, params in enabled_plugins(case, ("parser",), ingest_only=True):
        try:
            out.append(run_parser(case, rec, params, actor, "ingest", only_new=True))
        except Exception as e:  # noqa: BLE001 - a plugin never breaks ingest
            out.append({"key": rec["key"], "status": "error", "error": f"{type(e).__name__}: {e}"[:500]})
    for rec, params in enabled_plugins(case, ("enricher",), ingest_only=True):
        try:
            out.append(run_enricher(case, rec, params, actor, "ingest"))
        except Exception as e:  # noqa: BLE001
            out.append({"key": rec["key"], "status": "error", "error": f"{type(e).__name__}: {e}"[:500]})
    if not out:
        return None
    return {"plugins": [{"key": r.get("key"), "status": r.get("status"), "artifacts": (r.get("counts") or {}).get(
        "artifacts", 0), "tags": (r.get("counts") or {}).get("tags", 0)} for r in out]}
