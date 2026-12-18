"""Retry problem items in place (Case Processor "Retry with new settings").

A retry is an ingest job (jobs.kind='ingest', params.retry={...}) for one evidence source, queued and run
exactly like an ingest (one writer per case). It does NOT purge or re-scan the evidence. It:

* selects the evidence's problem items by status (limit / encrypted / error / corrupt / unsupported) and,
  optionally, by reason bucket (analyser/ingest/problems.py);
* works out what to re-open for each item: the item itself when its native is available (stored copy in
  the case store, or the original file for a top-level item), else the nearest enclosing container
  (placeholders of members that were never extracted have no content of their own);
* re-processes those natives with the new options (higher limits, more passwords) and MERGES the result
  into the existing tree: existing OK members are left untouched (no duplicates), placeholders that can
  now be read are filled in place (same item id and vpath), members not seen before are inserted with the
  normal vpath rules and family context, then processed normally (nested containers included);
* runs the usual finalise (dedup, threads, near-duplicates, keyword lists, feature hooks);
* records every change: items.meta.retry_history per touched item and a `process.retry` audit entry with
  counts. Original data is never modified; a native whose SHA-256 no longer matches the recorded value is
  not used.

Safe on cases processed by older versions: only columns present since the first schema are used, natives
missing from the store are reported as "unavailable" instead of failing the job.
"""
from __future__ import annotations

import collections
import json
import os
import tempfile
import time
import traceback

from .job import Cancelled, Ingestor, _rm, log
from .options import file_ext, fs_path, normalise_options
from .problems import RETRY_STATUSES, classify

LIMIT_KEYS = ("max_ratio", "ratio_min_bytes", "max_depth", "max_members", "max_expand_bytes")


def masked(options: dict | None) -> dict:
    o = {k: v for k, v in (options or {}).items() if k in LIMIT_KEYS and v is not None}
    pw = (options or {}).get("passwords") or []
    if pw:
        o["passwords"] = len(pw)
    return o


def select_targets(db, evidence_id: int | None, statuses, reasons=None) -> dict[int, list]:
    """Problem items matching statuses/reasons, grouped by evidence id: {ev: [(id, status, detail), ...]}."""
    sts = [s for s in (statuses or RETRY_STATUSES) if s in RETRY_STATUSES]
    if not sts:
        return {}
    q = (f"SELECT evidence_id, id, status, status_detail FROM items WHERE is_dir=0 "
         f"AND status IN ({','.join('?' * len(sts))})")
    args: list = list(sts)
    if isinstance(evidence_id, (list, tuple, set)):
        ids = sorted({int(x) for x in evidence_id})
        q += f" AND evidence_id IN ({','.join('?' * len(ids)) or 'NULL'})"
        args += ids
    elif evidence_id is not None:
        q += " AND evidence_id=?"
        args.append(int(evidence_id))
    want = set(reasons or [])
    out: dict[int, list] = collections.defaultdict(list)
    for ev, iid, st, det in db.execute(q + " ORDER BY id", args):
        if want and classify(st, det) not in want:
            continue
        out[ev].append((iid, st, det))
    return dict(out)


def create_retry_jobs(case, evidence_id: int | None, statuses, reasons, options: dict | None,
                      actor: str | None) -> list[dict]:
    """Queue one retry job per evidence that has matching problem items. New passwords are added to the
    evidence's password list (like passwords given when the evidence was added). Commits."""
    db = case.db
    targets = select_targets(db, evidence_id, statuses, reasons)
    opts = dict(options or {})
    limits = {k: opts[k] for k in LIMIT_KEYS if opts.get(k) is not None}
    normalise_options(limits)  # validates types (raises ValueError)
    new_pw = [str(p) for p in (opts.get("passwords") or []) if p not in (None, "")]
    jobs = []
    for ev_id, items in sorted(targets.items()):
        if new_pw:
            r = db.execute("SELECT options FROM evidence WHERE id=?", (ev_id,)).fetchone()
            eo = json.loads((r[0] if r else None) or "{}") or {}
            have = [str(p) for p in (eo.get("passwords") or [])]
            eo["passwords"] = have + [p for p in new_pw if p not in have]
            db.execute("UPDATE evidence SET options=? WHERE id=?", (json.dumps(eo), ev_id))
        params = {"evidence_id": ev_id, "actor": actor,
                  "retry": {"statuses": list(statuses or RETRY_STATUSES), "reasons": list(reasons or []),
                            "options": limits, "passwords_added": len(new_pw), "requested": len(items)}}
        cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                         (json.dumps(params),))
        case.audit("process.retry.request", actor=actor, target=f"ev{ev_id}",
                   detail={"job_id": cur.lastrowid, "items": len(items), "statuses": params["retry"]["statuses"],
                           "reasons": params["retry"]["reasons"], "options": masked(opts)})
        jobs.append({"evidence_id": ev_id, "job_id": cur.lastrowid, "items": len(items)})
    db.commit()
    return jobs


class RetryIngestor(Ingestor):
    def __init__(self, case, job_id: int, params: dict | None = None):
        super().__init__(case, job_id, params=params)
        self.rp = self.params.get("retry") or {}
        over = {k: v for k, v in (self.rp.get("options") or {}).items() if k in LIMIT_KEYS and v is not None}
        base = json.loads(self.ev["options"] or "{}") or {}
        self.opts = normalise_options({**base, **over})
        self.ev_status_before = self.ev["status"] if self.ev["status"] not in ("queued", "running") else "done"
        self.c = collections.Counter()
        self.scheduled: set[int] = set()
        self.targets: dict[int, tuple] = {}     # id -> (status, detail) before the retry
        self.touched: set[int] = set()
        self.unavailable: list[dict] = []

    # ------------------------------------------------------------------ run
    def run(self):
        db = self.db
        st = db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()[0]
        if st == "cancelled":
            self.case.job_update(self.job_id, commit=True, finished_at=time.time(), message="Cancelled by user")
            return
        self.case.job_update(self.job_id, commit=False, status="running", pid=os.getpid(),
                             started_at=time.time(), message=None, finished_at=None)
        db.execute("UPDATE evidence SET status='running' WHERE id=?", (self.ev_id,))
        db.commit()
        self.note(f"ev{self.ev_id} retry of problem items (statuses={self.rp.get('statuses')}, "
                  f"reasons={self.rp.get('reasons') or 'all'}, options={masked(self.rp.get('options'))})")
        try:
            os.makedirs(self.tmp_dir, exist_ok=True)
            self.set_phase("scan")
            self.select()
            self.set_phase("process")
            self.real_tasks = []
            self.process()
            self.set_phase("finalise")
            self.finish_evidence("running")
            self.commit(force=True)
            if self.touched:
                lo = min(self.touched)
                self.first_item_id = lo if self.first_item_id is None else min(lo, self.first_item_id)
            from .finalise import finalise
            stats = finalise(self)
            self.finish_evidence(self.ev_status_before)
            counts = self.reconcile()
            elapsed = time.monotonic() - self._started
            self.phase_seconds[self.phase] = round(time.monotonic() - self._phase_t0, 2)
            result = {"evidence_id": self.ev_id, "retry": counts, "items": self.n_items_total,
                      "errors": self.n_errors, "seconds": round(elapsed, 2), **stats}
            self.case.audit("process.retry", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "options": masked(self.rp.get("options")),
                                    "statuses": self.rp.get("statuses"), "reasons": self.rp.get("reasons"),
                                    **counts})
            msg = (f"Retry: {counts['targets']} problem items — {counts['resolved']} now OK, "
                   f"{counts['still_problem']} still problems, {counts['new_items']} new items")
            self.note(f"ev{self.ev_id} {msg}", echo=True)
            proc_s = self.phase_seconds.get("process") or 0
            job_result = {**result, "bytes": self.bytes_real, "bytes_processed": self.bytes_done,
                          "warnings": self.n_warn, "phases": dict(self.phase_seconds),
                          "items_per_sec": round(self.done_items / proc_s, 2) if proc_s > 0 else None,
                          "live": False, "log": list(self.log_tail)}
            cur = db.execute(
                "UPDATE jobs SET status='done', phase='done', finished_at=?, done=?, message=?, result=? "
                "WHERE id=? AND status='running'",
                (time.time(), self.total, msg, json.dumps(job_result), self.job_id))
            if cur.rowcount == 0:
                raise Cancelled()
            db.commit()
        except Cancelled:
            self._shutdown_pool(kill=True)
            db.rollback()
            db.execute("UPDATE evidence SET status=? WHERE id=?", (self.ev_status_before, self.ev_id))
            self.case.job_update(self.job_id, commit=False, finished_at=time.time(),
                                 message="Retry cancelled by user (items already re-processed are kept)",
                                 result=self.live_status(final=True))
            self.case.audit("process.retry.cancelled", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "done": self.done})
            db.commit()
        except BaseException as e:
            self._shutdown_pool(kill=True)
            try:
                db.rollback()
            except Exception:
                pass
            tb = traceback.format_exc()
            db.execute("UPDATE evidence SET status=? WHERE id=?", (self.ev_status_before, self.ev_id))
            self.case.job_update(self.job_id, commit=False, status="failed", finished_at=time.time(),
                                 message=f"Retry failed: {type(e).__name__}: {e}"[:2000],
                                 result={"error": f"{type(e).__name__}: {e}", "traceback": tb[-4000:],
                                         "live": False, "log": list(self.log_tail)})
            self.case.audit("process.retry.failed", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "error": f"{type(e).__name__}: {e}"})
            db.commit()
            log(f"ev{self.ev_id} retry FAILED: {type(e).__name__}: {e}")
            if not isinstance(e, Exception):
                raise

    @property
    def done_items(self) -> int:
        return self.c["reanalysed"] + self.c["new_items"]

    # --------------------------------------------------------------- select
    def select(self):
        db = self.db
        rows = select_targets(db, self.ev_id, self.rp.get("statuses"), self.rp.get("reasons")).get(self.ev_id, [])
        self.total = len(rows)
        cols = ("id, parent_id, vpath, name, status, status_detail, is_dir, archive_depth, sha256, stored, "
                "family_id, size")
        jobs = []
        for iid, st, det in rows:
            self.targets[iid] = (st, det)
            r = db.execute(f"SELECT {cols} FROM items WHERE id=?", (iid,)).fetchone()
            cont = r if self._native(r) else self._container_of(r)
            self.done += 1
            self.progress()
            if cont is None:
                self.unavailable.append({"id": iid, "vpath": r["vpath"]})
                self._history(iid, st, det, st, det, note="native not available - not retried")
                continue
            if cont["id"] in self.scheduled:
                continue
            nat = self._native(cont)
            if not nat:
                self.unavailable.append({"id": iid, "vpath": r["vpath"]})
                self._history(iid, st, det, st, det, note="enclosing container not available - not retried")
                continue
            job = self._task_for(cont, nat)
            if job is None:
                self.unavailable.append({"id": iid, "vpath": r["vpath"]})
                continue
            self.scheduled.add(cont["id"])
            self.c["containers" if cont["id"] != iid else "self"] += 1
            jobs.append(job)
        self.pending.extend(jobs)
        self.note(f"ev{self.ev_id} retry: {len(rows)} problem items -> {len(jobs)} natives to re-process"
                  + (f", {len(self.unavailable)} without an available native" if self.unavailable else ""))
        self.progress(force=True, message=f"{len(jobs)} items to re-process")
        self.commit(force=True)

    def _container_of(self, r):
        """Nearest enclosing non-folder item (the archive / mail store / e-mail the item came from)."""
        db = self.db
        pid = r["parent_id"]
        seen = 0
        while pid is not None and seen < 256:
            p = db.execute("SELECT id, parent_id, vpath, name, status, status_detail, is_dir, archive_depth, "
                           "sha256, stored, family_id, size FROM items WHERE id=?", (pid,)).fetchone()
            if p is None:
                return None
            if not p["is_dir"]:
                return p
            if p["archive_depth"] == 0 or "!/" not in p["vpath"]:
                return None  # reached the evidence folder tree: no enclosing container
            pid = p["parent_id"]
            seen += 1
        return None

    def _source_path(self, r) -> str | None:
        prefix = f"ev{self.ev_id}:/"
        vp = r["vpath"]
        if r["archive_depth"] or "!/" in vp or not vp.startswith(prefix):
            return None
        from .file_evidence import source_base
        p = os.path.join(source_base(self.db, self.ev_id, self.source_root), *vp[len(prefix):].split("/"))
        return p if os.path.isfile(fs_path(p)) else None

    def _native(self, r):
        """('cas', sha) for a stored native, ('path', p) for an original top-level file, else None."""
        if r is None or r["is_dir"]:
            return None
        if r["sha256"] and r["stored"] and self.cas.has(r["sha256"]):
            return ("cas", r["sha256"])
        if not r["archive_depth"]:   # item inside a disk image: re-open through its locator
            from .image_ingest import item_locator
            loc = item_locator(self.db, r["id"])
            if loc is not None:
                return ("locator", loc)
        sp = self._source_path(r)
        return ("path", sp) if sp else None

    def _task_for(self, r, nat) -> dict | None:
        fam = r["family_id"] if r["family_id"] not in (None, r["id"]) else None
        if nat[0] == "locator":
            job = self._new_task(r["id"], r["name"], r["vpath"], r["archive_depth"], real=True, fam_ctx=fam)
            job["task"]["locator"] = nat[1]
            job["task"]["return_native"] = self.opts.get("store_natives_profile") != "none"
        elif nat[0] == "path":
            job = self._new_task(r["id"], r["name"], r["vpath"], r["archive_depth"], path=fs_path(nat[1]),
                                 real=True, fam_ctx=fam)
        else:
            ext = file_ext(r["name"])
            fd, tmp = tempfile.mkstemp(prefix="r-", suffix="." + (ext or "bin"), dir=self.tmp_dir)
            try:
                with os.fdopen(fd, "wb") as fh:
                    for chunk in self.cas.iter_chunks(nat[1]):
                        fh.write(chunk)
            except Exception as e:  # noqa: BLE001 - damaged store: report, do not fail the job
                _rm(tmp)
                self.note(f"cannot read stored native of {r['vpath']}: {type(e).__name__}: {e}", "warn")
                return None
            job = self._new_task(r["id"], r["name"], r["vpath"], r["archive_depth"], path=tmp, fam_ctx=fam,
                                 tmp=tmp)
        job["meta"]["existing"] = True
        job["meta"]["expect_sha"] = r["sha256"]
        return job

    # ------------------------------------------------------------- results
    def _history(self, iid, st0, det0, st1, det1, note=None):
        db = self.db
        row = db.execute("SELECT meta FROM items WHERE id=?", (iid,)).fetchone()
        try:
            meta = json.loads(row[0]) if row and row[0] else {}
        except (TypeError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {"_meta": meta}
        h = meta.get("retry_history")
        h = h if isinstance(h, list) else []
        e = {"at": round(time.time(), 3), "job_id": self.job_id, "from": st0, "from_detail": (det0 or "")[:300],
             "to": st1, "to_detail": (det1 or "")[:300], "options": masked(self.rp.get("options"))}
        if note:
            e["note"] = note
        h.append(e)
        meta["retry_history"] = h[-20:]
        db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(meta, default=str, ensure_ascii=False), iid))
        self.touched.add(iid)

    def handle(self, job: dict, res: dict):
        meta = job["meta"]
        if not meta.get("existing"):
            if res.get("sha256") is not None:
                self.c["new_items"] += 1
            return super().handle(job, res)
        iid = job["task"]["item_id"]
        db = self.db
        row = db.execute("SELECT status, status_detail, meta, sha256 FROM items WHERE id=?", (iid,)).fetchone()
        expect = meta.get("expect_sha") or (row["sha256"] if row else None)
        if expect and res.get("sha256") and res["sha256"] != expect:
            # never replace a recorded item with different bytes
            self.done += 1
            self.c["hash_mismatch"] += 1
            if meta.get("tmp"):
                _rm(meta["tmp"])
            for ch in res.get("children") or []:
                if ch.get("tmp"):
                    _rm(ch["tmp"])
            self._history(iid, row["status"], row["status_detail"], row["status"], row["status_detail"],
                          note=f"native SHA-256 {res['sha256'][:16]}... differs from the recorded value - not used")
            return
        old_meta = {}
        try:
            old_meta = json.loads(row["meta"]) if row and row["meta"] else {}
        except (TypeError, ValueError):
            pass
        an = res.get("an")
        if isinstance(an, dict) and db.execute("SELECT 1 FROM artifacts WHERE item_id=? LIMIT 1", (iid,)).fetchone():
            an["artifacts"], an["comms"] = [], []   # already parsed earlier: keep the existing rows (ids)
        self.c["reanalysed"] += 1
        super().handle(job, res)
        new = db.execute("SELECT status, status_detail, meta FROM items WHERE id=?", (iid,)).fetchone()
        # keep earlier history (handle() replaced meta with the fresh analysis meta)
        if isinstance(old_meta, dict) and old_meta.get("retry_history"):
            try:
                nm = json.loads(new["meta"]) if new["meta"] else {}
            except (TypeError, ValueError):
                nm = {}
            if isinstance(nm, dict):
                nm["retry_history"] = old_meta["retry_history"]
                db.execute("UPDATE items SET meta=? WHERE id=?", (json.dumps(nm, default=str, ensure_ascii=False), iid))
        self._history(iid, row["status"], row["status_detail"], new["status"], new["status_detail"])

    def _add_children(self, cid, meta, task, children, child_ctx):
        """Merge a re-expanded container's members into the existing tree (no duplicates)."""
        db = self.db
        depth = task["depth"] + 1
        base = meta["vpath"] + "!/"
        hi = base[:-1] + chr(ord("/") + 1)
        existing = {r["vpath"]: r for r in db.execute(
            "SELECT id, vpath, status, status_detail, sha256, is_dir FROM items "
            "WHERE evidence_id=? AND archive_depth=? AND vpath>=? AND vpath<?", (self.ev_id, depth, base, hi))}
        dirs: dict[str, int] = {}
        used: set[str] = set()
        new_jobs = []
        for ch in children:
            if ch.get("is_dir"):   # explicit folder entry of a logical image: folders are created from paths
                continue
            member = ch["member"]
            parent_id = cid
            if "/" in member:
                acc = ""
                for p in member.split("/")[:-1]:
                    acc = f"{acc}/{p}" if acc else p
                    if acc not in dirs:
                        ex = existing.get(base + acc)
                        if ex is not None and ex["is_dir"]:
                            dirs[acc] = ex["id"]
                        else:
                            dirs[acc] = self.insert_item(parent_id, base + acc, p, is_dir=1, is_container=1,
                                                         depth=depth, category="Folder", family_id=child_ctx,
                                                         ext="")
                            self.touched.add(dirs[acc])
                            self.c["new_folders"] += 1
                        used.add(acc)
                    parent_id = dirs[acc]
            m = member
            n = 2
            while m in used or m in dirs:
                root, dot, ext = member.rpartition(".")
                m = f"{root} ({n}).{ext}" if dot and "/" not in ext else f"{member} ({n})"
                n += 1
            used.add(m)
            name = m.rsplit("/", 1)[-1]
            vpath = base + m
            ex = existing.get(vpath)
            if ex is not None and not ex["is_dir"]:
                drop = False
                if ex["status"] == "ok" or ex["id"] in self.scheduled:
                    self.c["already_present"] += 1
                    drop = True
                elif ch.get("status"):
                    if (ch["status"], (ch.get("detail") or "")[:1000]) != (ex["status"], ex["status_detail"] or ""):
                        db.execute("UPDATE items SET status=?, status_detail=? WHERE id=?",
                                   (ch["status"], (ch.get("detail") or "")[:1000], ex["id"]))
                    self._history(ex["id"], ex["status"], ex["status_detail"], ch["status"], ch.get("detail"))
                    drop = True
                if drop:
                    if ch.get("tmp"):
                        _rm(ch["tmp"])
                    ch["data"] = None
                    continue
                # a placeholder whose content can be read now: fill it in place
                data, tmp = ch.get("data"), ch.get("tmp")
                if data is not None:
                    self.pending_inline += len(data)
                job = self._new_task(ex["id"], name, vpath, depth, path=tmp, data=data, top_id=meta["top"],
                                     fam_ctx=child_ctx, tmp=tmp)
                job["meta"]["existing"] = True
                self.scheduled.add(ex["id"])
                self.c["filled"] += 1
                new_jobs.append(job)
                continue
            if ch.get("status"):
                from .worker import placeholder_typeinfo
                self.item_warning(ch["status"], vpath, ch.get("detail"))
                ti = placeholder_typeinfo(name)
                cat = "Encrypted" if ch["status"] == "encrypted" else (ti.get("category") or "Unknown")
                kid = self.insert_item(parent_id, vpath, name, depth=depth, size=ch.get("size"), mtime=ch.get("mtime"),
                                       category=cat, mime=ti.get("mime"), status=ch["status"],
                                       detail=(ch.get("detail") or "")[:1000], family_id=child_ctx)
                db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (kid, name, "", ""))
                self.c["new_placeholders"] += 1
                self.touched.add(kid)
                continue
            kid = self.insert_item(parent_id, vpath, name, depth=depth, size=ch.get("size"), mtime=ch.get("mtime"),
                                   family_id=child_ctx)
            self.touched.add(kid)
            data, tmp = ch.get("data"), ch.get("tmp")
            if data is not None:
                self.pending_inline += len(data)
            new_jobs.append(self._new_task(kid, name, vpath, depth, path=tmp, data=data, top_id=meta["top"],
                                           fam_ctx=child_ctx, tmp=tmp))
        self._link_sidecars(new_jobs)     # SQLite -wal / -journal siblings (analyser/extract/sqlite_sidecars.py)
        self.pending.extendleft(reversed(new_jobs))
        self.total += len(new_jobs)

    # ------------------------------------------------------------ reconcile
    def reconcile(self) -> dict:
        db = self.db
        before = collections.Counter(st for st, _ in self.targets.values())
        after: collections.Counter = collections.Counter()
        ids = list(self.targets)
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            for st, n in db.execute(f"SELECT status, COUNT(*) FROM items WHERE id IN ({','.join('?' * len(chunk))}) "
                                    "GROUP BY status", chunk):
                after[st] += n
        resolved = after.get("ok", 0)
        n = len(self.targets)
        return {"targets": n, "resolved": resolved, "still_problem": n - resolved,
                "unavailable": len(self.unavailable), "reprocessed": self.c["self"] + self.c["containers"],
                "containers": self.c["containers"], "reanalysed": self.c["reanalysed"],
                "filled": self.c["filled"], "new_items": self.c["new_items"],
                "new_placeholders": self.c["new_placeholders"], "new_folders": self.c["new_folders"],
                "already_present": self.c["already_present"],
                "hash_mismatch": self.c["hash_mismatch"],
                "before": dict(before), "after": dict(after)}
