"""Threat / IOC analysis (docs/validation/threat.md): malware-triage aids like AXIOM / FTK.

Four scans, each run as a case job (or at ingest finalise when enabled in the settings), each recorded
(``threat_runs``), each hit stored with a snapshot of its source (``threat_hits``), each run audited in the case
('threat.run') and library changes audited in the workstation store:

* ``yara``    - YARA rule sets (optional ``yara-python``) over item content (CAS / source file / disk image),
                bounded by size, scoped by category / tag / item ids; identical content is scanned once.
* ``sigma``   - Sigma rule sets over Windows event logs: every record of every ``.evtx`` item is re-read from its
                native (all EventData fields), evaluated by the native subset evaluator (threat_sigma.py). Without
                pyevtx or the native, the stored ``win.event`` / ``win.evtx.record`` artifacts are used (fewer
                fields - recorded in the run).
* ``ioc``     - IOC lists (CSV / TXT / STIX 2.1) matched against item hashes, entities, parsed records and the
                full-text indexes (threat_ioc.py).
* ``entropy`` - high-entropy content without a recognised compressed / encrypted format; PE quick facts
                (threat_entropy.py).

All results are investigative leads. A YARA / Sigma / IOC hit means "the rule / indicator matched", not "this is
malware" or "this happened"; rule quality is the rule author's. The UI and exports say so.

Library: /api/threat/...  (workstation store, threat_store.py). Case: /api/cases/{c}/threat/...
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import Response

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

from . import threat_store as store

router = APIRouter()

KINDS = ("yara", "sigma", "ioc", "entropy")
RULE_KINDS = ("yara", "sigma")
MAX_FILES = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_SET_BYTES = 64 * 1024 * 1024
MAX_HITS = 50_000
SIGMA_MAX_PER_RULE = 5000
EVTX_MAX = 1024 * 1024 * 1024
YARA_MAX_MB_LIMIT = 1024
LEAD_NOTE = ("Investigative aid: a hit means a rule or indicator matched - verify before relying on it. Rule and "
             "indicator quality is that of their author / source.")
SEVERITIES = ("critical", "high", "medium", "low", "informational")


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


def _j(v) -> str:
    return json.dumps(v, default=str, ensure_ascii=False)


def _jl(s, default=None):
    try:
        return json.loads(s) if s else default
    except ValueError:
        return default


# ================================================================================================ engines
def engines() -> dict:
    from . import threat_yara
    out = {"yara": {"available": threat_yara.available(), "version": threat_yara.version(),
                    "licence": "yara-python Apache-2.0; libyara BSD-3-Clause"},
           "sigma": {"available": True, "version": _sigma_engine(), "licence": "native (this tool)"}}
    try:
        import pyevtx  # noqa: F401
        out["evtx"] = {"available": True, "version": "libevtx-python (LGPL-3.0, used as a library)"}
    except Exception:  # noqa: BLE001
        out["evtx"] = {"available": False, "version": None}
    try:
        import pefile
        out["pefile"] = {"available": True, "version": f"pefile {getattr(pefile, '__version__', '?')} (MIT)"}
    except Exception:  # noqa: BLE001
        out["pefile"] = {"available": False, "version": None}
    return out


def _sigma_engine() -> str:
    from .threat_sigma import ENGINE
    return ENGINE


# ================================================================================================ rule files
def _read_rule_path(path: str, kind: str) -> dict[str, str]:
    """A .yar / .yara / .yml / .yaml file, or a folder (recursive, sorted). Names are relative to the folder."""
    exts = (".yar", ".yara", ".rule", ".rules") if kind == "yara" else (".yml", ".yaml")
    if not path or not os.path.exists(path):
        _bad(f"Path not found: {path}")
    files: dict[str, str] = {}
    total = 0
    if os.path.isfile(path):
        cands = [(os.path.basename(path), path)]
    else:
        cands = []
        for root, dirs, fns in os.walk(path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for fn in sorted(fns):
                if fn.lower().endswith(exts):
                    p = os.path.join(root, fn)
                    cands.append((os.path.relpath(p, path).replace(os.sep, "/"), p))
    for name, p in cands:
        if len(files) >= MAX_FILES:
            _bad(f"Too many rule files (max {MAX_FILES})")
        sz = os.path.getsize(p)
        if sz > MAX_FILE_BYTES:
            _bad(f"Rule file too large: {name} ({sz} bytes, max {MAX_FILE_BYTES})")
        total += sz
        if total > MAX_SET_BYTES:
            _bad("Rule set too large")
        with open(p, "rb") as fh:
            files[name] = fh.read().decode("utf-8", "replace")
    if not files:
        _bad(f"No {'YARA (.yar / .yara)' if kind == 'yara' else 'Sigma (.yml / .yaml)'} files found in {path}")
    return files


def _files_from_body(body: dict, kind: str) -> tuple[dict[str, str], str]:
    files = body.get("files")
    if isinstance(files, dict) and files:
        if len(files) > MAX_FILES:
            _bad(f"Too many rule files (max {MAX_FILES})")
        out = {}
        for k, v in files.items():
            if not isinstance(v, str):
                _bad("files must map file name -> text")
            if len(v.encode("utf-8")) > MAX_FILE_BYTES:
                _bad(f"Rule file too large: {k}")
            out[str(k).replace("\\", "/")[:300]] = v
        return out, "upload"
    if isinstance(body.get("text"), str) and body["text"].strip():
        name = str(body.get("filename") or ("rules.yar" if kind == "yara" else "rule.yml"))
        return {name: body["text"]}, "pasted"
    if body.get("path"):
        return _read_rule_path(str(body["path"]), kind), f"path:{body['path']}"
    _bad("Provide files {name: text}, text, or a path (file or folder)")
    return {}, ""


def validate(kind: str, files: dict[str, str]) -> dict:
    """Compile / parse without saving: rules, problems (per file), engine, sha256."""
    if kind == "yara":
        from . import threat_yara as Y
        if not Y.available():
            _bad("YARA is not available: install the optional package yara-python", 409)
        _, names, errors, warns = Y.compile_files(files)
        return {"kind": kind, "rule_count": len(names), "rules": [{"title": n} for n in names],
                "problems": [{"file": e["file"], "error": e["error"]} for e in errors] +
                            [{"file": w["file"], "error": "warning: " + w["warning"]} for w in warns],
                "engine": Y.version(), "sha256": Y.files_sha256(files), "files": len(files)}
    from . import threat_sigma as S
    rules, problems = S.load_rules(files)
    return {"kind": kind, "rule_count": len(rules),
            "rules": [{"title": r.title, "id": r.id, "level": r.level, "attack": r.attack, "source": r.source,
                       "logsource": r.logsource} for r in rules],
            "problems": problems, "engine": S.ENGINE, "sha256": S.files_sha256(files), "files": len(files)}


def _ruleset_out(r, v=None) -> dict:
    d = {k: r[k] for k in ("uid", "kind", "name", "description", "current_version", "auto_tag", "created_by",
                           "updated_by")}
    d.update(enabled=bool(r["enabled"]), created_at=iso(r["created_at"]), updated_at=iso(r["updated_at"]))
    if v is not None:
        d.update(sha256=v["sha256"], rule_count=v["rule_count"], problems=len(_jl(v["problems"], [])),
                 files=len(_jl(v["file_hashes"], {})), engine=v["engine"], imported_at=iso(v["imported_at"]),
                 imported_by=v["imported_by"], origin=v["origin"])
    return d


def _get_ruleset(scon, uid: str):
    r = scon.execute("SELECT * FROM rulesets WHERE uid=?", (uid,)).fetchone()
    if r is None:
        _bad(f"Rule set not found: {uid}", 404)
    return r


def _version(scon, uid: str, version: int | None):
    if version is None:
        return None
    return scon.execute("SELECT * FROM ruleset_versions WHERE ruleset_uid=? AND version=?", (uid, version)).fetchone()


def add_version(scon, uid: str, kind: str, files: dict[str, str], origin: str, actor: str | None) -> dict:
    """Validate and store a new version (caller holds a store transaction). Unchanged files -> no new version."""
    res = validate(kind, files)
    if res["rule_count"] == 0:
        _bad("No valid rules: " + "; ".join(f"{p['file']}: {p['error']}" for p in res["problems"][:5]))
    cur = scon.execute("SELECT current_version FROM rulesets WHERE uid=?", (uid,)).fetchone()
    cv = cur[0] if cur else None
    old = _version(scon, uid, cv)
    if old is not None and old["sha256"] == res["sha256"]:
        return {"version": cv, "unchanged": True, **{k: res[k] for k in ("rule_count", "problems", "sha256")}}
    n = (scon.execute("SELECT MAX(version) FROM ruleset_versions WHERE ruleset_uid=?", (uid,)).fetchone()[0] or 0) + 1
    hashes = {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in sorted(files.items())}
    now = time.time()
    scon.execute("INSERT INTO ruleset_versions(ruleset_uid, version, sha256, files, file_hashes, rule_count, rules, "
                 "problems, engine, origin, imported_at, imported_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                 (uid, n, res["sha256"], _j(files), _j(hashes), res["rule_count"], _j(res["rules"]),
                  _j(res["problems"]), res["engine"], origin[:1000], now, actor))
    scon.execute("UPDATE rulesets SET current_version=?, updated_at=?, updated_by=? WHERE uid=?", (n, now, actor, uid))
    store.audit(scon, "threat.ruleset.version", actor, uid,
                {"version": n, "sha256": res["sha256"], "files": hashes, "rule_count": res["rule_count"],
                 "problems": len(res["problems"]), "origin": origin, "engine": res["engine"]})
    return {"version": n, "unchanged": False, **{k: res[k] for k in ("rule_count", "problems", "sha256")}}


# ================================================================================================ IOC lists
def _list_out(r, n: int | None = None, by_type: dict | None = None) -> dict:
    d = {k: r[k] for k in ("uid", "name", "description", "source", "auto_tag", "created_by", "updated_by")}
    d.update(enabled=bool(r["enabled"]), created_at=iso(r["created_at"]), updated_at=iso(r["updated_at"]))
    if n is not None:
        d["indicators"] = n
    if by_type is not None:
        d["by_type"] = by_type
    return d


def _get_list(scon, uid: str):
    r = scon.execute("SELECT * FROM ioc_lists WHERE uid=?", (uid,)).fetchone()
    if r is None:
        _bad(f"IOC list not found: {uid}", 404)
    return r


def import_indicators(scon, uid: str, text: str, fmt: str | None, filename: str | None, origin: str,
                      actor: str | None) -> dict:
    from . import threat_ioc as I
    try:
        rows, bad, info = I.parse_any(text, fmt, filename)
    except ValueError as e:
        _bad(str(e))
    have = scon.execute("SELECT COUNT(*) FROM ioc_indicators WHERE list_uid=?", (uid,)).fetchone()[0]
    added = dup = 0
    invalid = list(bad)
    now = time.time()
    for x in rows:
        try:
            v = I.normalise(x["type"], str(x["value"]))
        except ValueError as e:
            invalid.append({"row": x.get("_row"), "value": str(x["value"])[:200], "error": str(e)})
            continue
        if have + added >= I.MAX_INDICATORS:
            invalid.append({"row": x.get("_row"), "value": v[:200], "error": "list is full"})
            continue
        cur = scon.execute("INSERT OR IGNORE INTO ioc_indicators(list_uid, type, value, display, context, ref, labels, "
                           "added_at) VALUES (?,?,?,?,?,?,?,?)",
                           (uid, x["type"], v, str(x["value"])[:500], (x.get("context") or None),
                            x.get("ref"), _j(x["labels"]) if x.get("labels") else None, now))
        if cur.rowcount:
            added += 1
        else:
            dup += 1
    sha = hashlib.sha256((text or "").encode("utf-8")).hexdigest()
    detail = {"format": info.get("format"), "added": added, "duplicates": dup, "invalid": len(invalid),
              "origin": origin, "sha256": sha, **{k: v for k, v in info.items() if k != "format"}}
    scon.execute("INSERT INTO ioc_imports(list_uid, at, actor, format, origin, sha256, added, duplicates, invalid, "
                 "detail) VALUES (?,?,?,?,?,?,?,?,?,?)", (uid, now, actor, info.get("format"), origin[:1000], sha,
                                                         added, dup, len(invalid), _j(info)))
    scon.execute("UPDATE ioc_lists SET updated_at=?, updated_by=? WHERE uid=?", (now, actor, uid))
    store.audit(scon, "threat.ioc.import", actor, uid, detail)
    return {**detail, "invalid_rows": invalid[:200]}


def _ioc_text_from_body(body: dict) -> tuple[str, str]:
    if isinstance(body.get("text"), str) and body["text"].strip():
        return body["text"], "pasted" if not body.get("filename") else f"upload:{body['filename']}"
    if body.get("path"):
        p = str(body["path"])
        if not os.path.isfile(p):
            _bad(f"File not found: {p}")
        if os.path.getsize(p) > 200 * 1024 * 1024:
            _bad("File too large (max 200 MB)")
        with open(p, "rb") as fh:
            return fh.read().decode("utf-8-sig", "replace"), f"file:{p}"
    _bad("Provide text or a path")
    return "", ""


# ================================================================================================ scanning
def _scope_rows(con, scope: dict, min_size: int = 1):
    """Items in scope (files with content), ordered by id."""
    w = ["i.is_dir = 0", "COALESCE(i.size, 0) >= ?"]
    p: list = [max(1, int(min_size))]
    cats = [c for c in (scope.get("categories") or []) if isinstance(c, str) and c]
    if cats:
        w.append(f"i.category IN ({qmarks(len(cats))})")
        p += cats
    ids = [int(x) for x in (scope.get("item_ids") or []) if str(x).isdigit()]
    if ids:
        w.append(f"i.id IN ({qmarks(len(ids))})")
        p += ids
    if scope.get("tag"):
        w.append("i.id IN (SELECT it.item_id FROM item_tags it JOIN tags t ON t.id = it.tag_id WHERE lower(t.name) = "
                 "lower(?))")
        p.append(str(scope["tag"]))
    if scope.get("exts"):
        ex = [str(e).lower().lstrip(".") for e in scope["exts"]][:100]
        w.append(f"i.ext IN ({qmarks(len(ex))})")
        p += ex
    return con.execute(f"SELECT i.* FROM items i WHERE {' AND '.join(w)} ORDER BY i.id", p).fetchall()


def _read(case: Case, row, ranges: list[tuple[int, int]]) -> bytes | None:
    from analyser.api import content as cm
    try:
        src = cm.locate(case, row)
    except Exception:  # noqa: BLE001
        src = None
    if src is None:
        return None
    try:
        return b"".join(cm.read_range(case, src, a, min(b, src[2])) for a, b in ranges)
    except Exception:  # noqa: BLE001
        return None


def _group_by_content(rows) -> list[list]:
    """Items grouped by SHA-256 (identical content scanned once); items without a hash stay alone."""
    groups: dict[str, list] = {}
    out = []
    for r in rows:
        sha = r["sha256"]
        if sha:
            g = groups.get(sha)
            if g is None:
                g = groups[sha] = []
                out.append(g)
            g.append(r)
        else:
            out.append([r])
    return out


class Run:
    """Collects hits of one run; writes them in one transaction at the end."""

    def __init__(self, case: Case, kind: str, params: dict, actor: str | None, trigger: str, job_id=None):
        self.case, self.kind, self.params, self.actor, self.trigger = case, kind, params, actor, trigger
        self.hits: list[dict] = []
        self.capped = 0
        self.stats: dict = {}
        self.sources: list[dict] = []
        self.engine: dict = {}
        self.t0 = time.time()
        self.id = case.db.execute("INSERT INTO threat_runs(kind, trigger, actor, started_at, status, params, job_id) "
                                  "VALUES (?,?,?,?, 'running', ?, ?)",
                                  (kind, trigger, actor, self.t0, _j(params), job_id)).lastrowid
        case.db.commit()

    def hit(self, **h):
        if len(self.hits) >= MAX_HITS:
            self.capped += 1
            return
        self.hits.append(h)

    def finish(self, replace_sources: list[str], status: str = "done") -> dict:
        db = self.case.db
        now = time.time()
        if self.capped:
            self.stats["hits_not_stored"] = self.capped
        self.stats["seconds"] = round(now - self.t0, 2)
        self.stats["hits"] = len(self.hits)
        tag_actions = []
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        try:
            if replace_sources:
                q = qmarks(len(replace_sources))
                db.execute(f"DELETE FROM threat_hit_items WHERE hit_id IN (SELECT id FROM threat_hits WHERE kind=? "
                           f"AND source_uid IN ({q}))", (self.kind, *replace_sources))
                db.execute(f"DELETE FROM threat_hits WHERE kind=? AND source_uid IN ({q})",
                           (self.kind, *replace_sources))
            for h in self.hits:
                item_ids = h.get("item_ids") or ([h["item_id"]] if h.get("item_id") else [])
                art_ids = h.get("artifact_ids") or []
                hid = db.execute(
                    "INSERT INTO threat_hits(run_id, kind, source_uid, source_name, source_version, source_sha256, "
                    "rule, rule_ref, severity, tags, where_found, matched, item_id, artifact_id, ts, items, detail, at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (self.id, self.kind, h["source_uid"], h.get("source_name"), h.get("source_version"),
                     h.get("source_sha256"), str(h["rule"])[:500], h.get("rule_ref"), h.get("severity"),
                     _j(h.get("tags") or []), h.get("where"), (h.get("matched") or "")[:500] or None,
                     item_ids[0] if item_ids else None, h.get("artifact_id") or (art_ids[0] if art_ids else None),
                     h.get("ts"), max(1, len(item_ids)), _j(h.get("detail") or {}), now)).lastrowid
                if item_ids:
                    amap = h.get("item_artifact") or {}
                    db.executemany("INSERT INTO threat_hit_items(hit_id, item_id, artifact_id) VALUES (?,?,?)",
                                   [(hid, i, amap.get(i)) for i in item_ids])
            tag_actions = self._auto_tag()
            db.execute("UPDATE threat_runs SET finished_at=?, status=?, sources=?, engine=?, stats=? WHERE id=?",
                       (now, status, _j(self.sources), _j(self.engine), _j(self.stats), self.id))
            detail = {"run_id": self.id, "kind": self.kind, "trigger": self.trigger, "params": self.params,
                      "sources": self.sources, "engine": self.engine, "stats": self.stats, "tags": tag_actions,
                      "hits": [{"source": h.get("source_name"), "rule": str(h["rule"])[:200],
                                "item_id": (h.get("item_ids") or [h.get("item_id")])[0],
                                "matched": (h.get("matched") or "")[:120]} for h in self.hits[:200]]}
            self.case.audit("threat.run", actor=self.actor, target=self.kind, detail=detail)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        return {"run_id": self.id, "kind": self.kind, "hits": len(self.hits), "sources": self.sources,
                "stats": self.stats, "engine": self.engine, "tags": tag_actions, "note": LEAD_NOTE}

    def _auto_tag(self) -> list[dict]:
        if not self.params.get("auto_tag", True):
            return []
        from . import automation as auto
        by_tag: dict[str, set] = {}
        for h in self.hits:
            t = h.get("auto_tag")
            if t:
                by_tag.setdefault(t, set()).update(h.get("item_ids") or ([h["item_id"]] if h.get("item_id") else []))
        out = []
        for tag, ids in sorted(by_tag.items()):
            rule = {"id": None, "name": f"Threat scan ({self.kind})", "condition": {"type": "threat", "run": self.id}}
            try:
                res = auto._apply_tag(self.case.db, rule, {"type": "tag", "tag_id": None, "tag_name": tag},
                                      sorted(ids), f"threat:{self.kind}", time.time())
                out.append({"tag": tag, **{k: res[k] for k in ("tagged", "already_tagged", "tag_created")}})
            except Exception as e:  # noqa: BLE001
                out.append({"tag": tag, "error": f"{type(e).__name__}: {e}"[:300]})
        return out


def _rulesets_for(scon, kind: str, uids: list[str] | None) -> list[dict]:
    if uids:
        rows = scon.execute(f"SELECT * FROM rulesets WHERE kind=? AND uid IN ({qmarks(len(uids))})",
                            (kind, *uids)).fetchall()
        missing = set(uids) - {r["uid"] for r in rows}
        if missing:
            _bad(f"Rule set not found: {', '.join(sorted(missing))}", 404)
    else:
        rows = scon.execute("SELECT * FROM rulesets WHERE kind=? AND enabled=1 ORDER BY name", (kind,)).fetchall()
    out = []
    for r in rows:
        v = _version(scon, r["uid"], r["current_version"])
        if v is None:
            continue
        out.append({"uid": r["uid"], "name": r["name"], "version": v["version"], "sha256": v["sha256"],
                    "files": _jl(v["files"], {}), "auto_tag": r["auto_tag"], "rule_count": v["rule_count"]})
    return out


def _yara_sev(meta: dict) -> str | None:
    for k in ("severity", "level", "threat_level", "score"):
        v = meta.get(k)
        if v is None:
            continue
        s = str(v).lower()
        if s in SEVERITIES:
            return s
        try:
            n = float(s)
        except ValueError:
            continue
        if k == "score":
            return "critical" if n >= 90 else "high" if n >= 70 else "medium" if n >= 40 else "low"
        return "critical" if n >= 9 else "high" if n >= 7 else "medium" if n >= 4 else "low"
    return None


def scan_yara(case: Case, params: dict, actor, trigger, job_id=None, progress=None, cancelled=None) -> dict:
    from . import threat_yara as Y
    if not Y.available():
        _bad("YARA is not available: install the optional package yara-python", 409)
    scon = store.connect()
    try:
        sets = _rulesets_for(scon, "yara", params.get("sources"))
        max_mb = float(params.get("max_mb") or store.settings(scon)["yara_max_mb"])
    finally:
        scon.close()
    if not sets:
        _bad("No enabled YARA rule set - import one first", 400)
    max_bytes = max(1, int(min(YARA_MAX_MB_LIMIT, max_mb) * 1024 * 1024))
    compiled = []
    for s in sets:
        rules, names, errors, _ = Y.compile_files(s["files"])
        if rules is not None:
            compiled.append((s, rules))
    run = Run(case, "yara", {**params, "max_mb": max_mb}, actor, trigger, job_id)
    run.sources = [{k: s[k] for k in ("uid", "name", "version", "sha256", "rule_count")} for s in sets]
    run.engine = {"yara": Y.version()}
    rows = _scope_rows(case.db, params.get("scope") or {})
    groups = _group_by_content(rows)
    st = {"items_in_scope": len(rows), "distinct_contents": len(groups), "scanned": 0, "bytes_scanned": 0,
          "skipped_too_large": 0, "skipped_no_content": 0, "errors": 0, "timeouts": 0}
    for n, g in enumerate(groups):
        if cancelled and n % 20 == 0 and cancelled():
            raise case_jobs.Cancelled()
        if progress and n % 50 == 0:
            progress(done=n, total=len(groups), message=f"YARA: {n} / {len(groups)} contents")
        r0 = g[0]
        size = int(r0["size"] or 0)
        if size > max_bytes:
            st["skipped_too_large"] += len(g)
            continue
        data = _read(case, r0, [(0, size)])
        if data is None:
            st["skipped_no_content"] += len(g)
            continue
        st["scanned"] += 1
        st["bytes_scanned"] += len(data)
        for s, rules in compiled:
            try:
                ms = Y.scan(rules, data, {"filename": r0["name"], "filepath": r0["vpath"], "extension": r0["ext"] or "",
                                          "filetype": r0["mime"] or ""})
            except Exception as e:  # noqa: BLE001 - one item must not stop the run
                if "timeout" in str(e).lower():
                    st["timeouts"] += 1
                else:
                    st["errors"] += 1
                continue
            for m in ms:
                for r in g:
                    run.hit(source_uid=s["uid"], source_name=s["name"], source_version=s["version"],
                            source_sha256=s["sha256"], rule=f"{m['namespace']}:{m['rule']}", rule_ref=m["rule"],
                            severity=_yara_sev(m["meta"]), tags=m["tags"], where="content",
                            matched=", ".join(sorted({x["id"] for x in m["strings"]}))[:300] or "(condition only)",
                            item_id=r["id"], ts=r["doc_time"] or r["mtime"], auto_tag=s["auto_tag"],
                            detail={"meta": m["meta"], "strings": m["strings"],
                                    "string_matches": m["string_matches"],
                                    "strings_truncated": m["strings_truncated"], "sha256": r["sha256"],
                                    "identical_content_items": len(g)})
    st["skipped_note"] = (f"Items larger than {max_mb:g} MB are not scanned; items whose content is neither stored "
                          f"in the case nor reachable are not scanned.")
    run.stats = st
    return run.finish([s["uid"] for s in sets])


def _evtx_rows(con, scope: dict):
    w = ["i.is_dir = 0", "(lower(i.ext) = 'evtx' OR i.meta LIKE '%\"windows_artifact\": \"evtx\"%')"]
    p: list = []
    ids = [int(x) for x in (scope.get("item_ids") or []) if str(x).isdigit()]
    if ids:
        w.append(f"i.id IN ({qmarks(len(ids))})")
        p += ids
    return con.execute(f"SELECT i.* FROM items i WHERE {' AND '.join(w)} ORDER BY i.id", p).fetchall()


def scan_sigma(case: Case, params: dict, actor, trigger, job_id=None, progress=None, cancelled=None) -> dict:
    from . import threat_sigma as S
    scon = store.connect()
    try:
        sets = _rulesets_for(scon, "sigma", params.get("sources"))
    finally:
        scon.close()
    if not sets:
        _bad("No enabled Sigma rule set - import one first", 400)
    loaded = []
    for s in sets:
        rules, _ = S.load_rules(s["files"])
        loaded += [(s, r) for r in rules]
    run = Run(case, "sigma", params, actor, trigger, job_id)
    run.sources = [{k: s[k] for k in ("uid", "name", "version", "sha256", "rule_count")} for s in sets]
    eng = engines()
    run.engine = {"sigma": S.ENGINE, "evtx": eng["evtx"]["version"]}
    rows = _evtx_rows(case.db, params.get("scope") or {})
    groups = _group_by_content(rows)
    per_rule: dict[int, int] = {}
    st = {"logs": len(rows), "distinct_logs": len(groups), "records": 0, "records_evaluated": 0,
          "logs_from_native": 0, "logs_from_artifacts": 0, "logs_unreadable": 0, "rules": len(loaded),
          "rules_capped": 0}
    have_evtx = eng["evtx"]["available"]

    def evaluate(g, ev_raw: dict, ts, rec_meta: dict, aid=None):
        st["records"] += 1
        ch, eid = ev_raw.get("Channel") or "", ev_raw.get("EventID")
        prepared: dict[int, dict] = {}
        for idx, (s, rule) in enumerate(loaded):
            al = rule.applies(ch, eid if isinstance(eid, int) else None)
            if al is None:
                continue
            key = id(al)
            ev = prepared.get(key)
            if ev is None:
                ev = prepared[key] = S.prepare(ev_raw, al)
            try:
                ok = rule.match(ev)
            except Exception:  # noqa: BLE001
                ok = False
            if not ok:
                continue
            c = per_rule.get(idx, 0) + 1
            per_rule[idx] = c
            if c > SIGMA_MAX_PER_RULE:
                continue
            for r in g:
                run.hit(source_uid=s["uid"], source_name=s["name"], source_version=s["version"],
                        source_sha256=s["sha256"], rule=rule.title, rule_ref=rule.id, severity=rule.level,
                        tags=rule.tags, where="event log record" if aid is None else "event log artifact",
                        matched=f"EventID {eid} · record {rec_meta.get('record_id')}", item_id=r["id"],
                        artifact_id=aid, ts=ts, auto_tag=s["auto_tag"],
                        detail={**rec_meta, "fields": S.shown_fields(rule, ev), "rule_file": rule.source,
                                "attack": rule.attack, "description": rule.description,
                                "falsepositives": rule.falsepositives, "references": rule.references,
                                "author": rule.author, "condition": rule.condition_text, "status": rule.status})
        if prepared:
            st["records_evaluated"] += 1

    for n, g in enumerate(groups):
        if cancelled and cancelled():
            raise case_jobs.Cancelled()
        if progress:
            progress(done=n, total=len(groups), message=f"Sigma: event log {n + 1} / {len(groups)}")
        r0 = g[0]
        data = None
        if have_evtx and int(r0["size"] or 0) <= EVTX_MAX:
            data = _read(case, r0, [(0, int(r0["size"] or 0))])
        if data:
            from analyser.extract.parsers.windows import evtx as E
            try:
                for rec in E.iter_records(lambda: io.BytesIO(data)):
                    xml = E._safe(lambda: rec["_rec"].xml_string) or ""
                    ev = S.event_fields(xml) if xml else {}
                    ev.setdefault("EventID", rec["event_id"])
                    ev.setdefault("Channel", rec["channel"])
                    ev.setdefault("Provider_Name", rec["provider"])
                    ev.setdefault("Computer", rec["computer"])
                    evaluate(g, ev, rec["ts"], {"record_id": rec["record_id"], "event_id": rec["event_id"],
                                                "channel": rec["channel"], "computer": rec["computer"],
                                                "provider": rec["provider"], "time": iso(rec["ts"]),
                                                "recovered": rec["recovered"] or None})
                st["logs_from_native"] += 1
                continue
            except Exception:  # noqa: BLE001 - fall back to the stored records
                pass
        arts = case.db.execute("SELECT id, ts, data FROM artifacts WHERE item_id=? AND type IN ('win.event', "
                               "'win.evtx.record') ORDER BY id", (r0["id"],)).fetchall()
        if not arts:
            st["logs_unreadable"] += 1
            continue
        st["logs_from_artifacts"] += 1
        for aid, ts, dj in arts:
            d = _jl(dj, {}) or {}
            ev = {k: v for k, v in d.items() if isinstance(v, (str, int, float))}
            ev.update(EventID=d.get("event_id"), Channel=d.get("channel"), Provider_Name=d.get("provider"),
                      Computer=d.get("computer"))
            evaluate(g, ev, ts, {"record_id": d.get("record_id"), "event_id": d.get("event_id"),
                                 "channel": d.get("channel"), "computer": d.get("computer"),
                                 "provider": d.get("provider"), "time": iso(ts), "from_artifact": True}, aid)
    capped = {loaded[i][1].title: c for i, c in per_rule.items() if c > SIGMA_MAX_PER_RULE}
    if capped:
        st["rules_capped"] = len(capped)
        st["capped"] = {k: v for k, v in list(capped.items())[:50]}
        st["capped_note"] = f"At most {SIGMA_MAX_PER_RULE} hits are stored per rule; the counts are complete."
    st["rule_hit_counts"] = {loaded[i][1].title: c for i, c in sorted(per_rule.items())[:500]}
    if st["logs_from_artifacts"]:
        st["fallback_note"] = ("Some logs were evaluated from the stored event records (curated fields only) because "
                               "the native log or the EVTX reader was not available; rules on other fields cannot "
                               "match there.")
    run.stats = st
    return run.finish([s["uid"] for s in sets])


def _ioc_lists_for(scon, uids: list[str] | None) -> list[dict]:
    if uids:
        rows = scon.execute(f"SELECT * FROM ioc_lists WHERE uid IN ({qmarks(len(uids))})", uids).fetchall()
        missing = set(uids) - {r["uid"] for r in rows}
        if missing:
            _bad(f"IOC list not found: {', '.join(sorted(missing))}", 404)
    else:
        rows = scon.execute("SELECT * FROM ioc_lists WHERE enabled=1 ORDER BY name").fetchall()
    out = []
    for r in rows:
        inds = [dict(x) for x in scon.execute("SELECT id, list_uid, type, value, display, context, labels FROM "
                                              "ioc_indicators WHERE list_uid=? ORDER BY id", (r["uid"],))]
        h = hashlib.sha256()
        for x in inds:
            h.update(f"{x['type']}\t{x['value']}\n".encode())
        for x in inds:
            x["list_name"] = r["name"]
        out.append({"uid": r["uid"], "name": r["name"], "auto_tag": r["auto_tag"], "indicators": inds,
                    "sha256": h.hexdigest(), "count": len(inds)})
    return out


def scan_ioc(case: Case, params: dict, actor, trigger, job_id=None, progress=None, cancelled=None) -> dict:
    from . import threat_ioc as I
    scon = store.connect()
    try:
        lists = _ioc_lists_for(scon, params.get("sources"))
    finally:
        scon.close()
    if not lists:
        _bad("No enabled IOC list - import one first", 400)
    run = Run(case, "ioc", params, actor, trigger, job_id)
    run.sources = [{"uid": x["uid"], "name": x["name"], "version": None, "sha256": x["sha256"],
                    "rule_count": x["count"]} for x in lists]
    run.engine = {"ioc": "case-analyser-ioc/1"}
    if progress:
        progress(done=0, total=1, message="Matching indicators")
    by_list = {x["uid"]: x for x in lists}
    inds = [i for x in lists for i in x["indicators"]]
    hits, st = I.match_case(case.db, inds, cancelled=cancelled)
    if cancelled and cancelled():
        raise case_jobs.Cancelled()
    for h in hits:
        x = h["indicator"]
        lst = by_list[x["list_uid"]]
        amap = {}
        if h["artifact_ids"]:
            for part in range(0, min(len(h["artifact_ids"]), 2000), 500):
                ids = h["artifact_ids"][part:part + 500]
                for aid, iid in case.db.execute(f"SELECT id, item_id FROM artifacts WHERE id IN ({qmarks(len(ids))})",
                                                ids):
                    amap.setdefault(iid, aid)
        run.hit(source_uid=lst["uid"], source_name=lst["name"], source_sha256=lst["sha256"], rule=x["value"],
                rule_ref=x["type"], severity=None, tags=_jl(x.get("labels"), []) or [], where=h["where"],
                matched=h["matched"], item_ids=h["item_ids"], artifact_ids=h["artifact_ids"], item_artifact=amap,
                auto_tag=lst["auto_tag"],
                detail={"indicator_type": x["type"], "indicator": x["value"], "as_imported": x.get("display"),
                        "context": x.get("context"), "artifacts": len(h["artifact_ids"]),
                        "where_note": {"item hash": "the item's content hash equals the indicator",
                                       "entity": "extracted identifier in the item",
                                       "artifact": "value in a parsed record (browser history, connection, e-mail, "
                                                   "chat ...)",
                                       "text": "phrase found in indexed text - verify in context"}[h["where"]]})
    run.stats = st
    return run.finish([x["uid"] for x in lists])


def scan_entropy(case: Case, params: dict, actor, trigger, job_id=None, progress=None, cancelled=None) -> dict:
    from . import threat_entropy as T
    scon = store.connect()
    try:
        cfg = store.settings(scon)
    finally:
        scon.close()
    thr = float(params.get("threshold") or cfg["entropy_threshold"])
    if not 0 < thr <= 8:
        _bad("threshold must be between 0 and 8 bits per byte")
    min_size = int(params.get("min_size") or T.MIN_SIZE)
    tag = (params.get("tag") or "").strip() or None
    run = Run(case, "entropy", {**params, "threshold": thr, "min_size": min_size}, actor, trigger, job_id)
    eng = engines()
    run.engine = {"entropy": "shannon bits/byte, case-analyser/1", "pefile": eng["pefile"]["version"]}
    run.sources = [{"uid": "entropy", "name": "Entropy / PE scan", "version": None, "sha256": None,
                    "rule_count": None}]
    rows = _scope_rows(case.db, params.get("scope") or {}, min_size=min_size)
    groups = _group_by_content(rows)
    st = {"items_in_scope": len(rows), "distinct_contents": len(groups), "scanned": 0, "flagged": 0,
          "known_format_high_entropy": 0, "pe_files": 0, "skipped_no_content": 0, "threshold": thr,
          "min_size": min_size}
    ent_rows = []
    now = time.time()
    for n, g in enumerate(groups):
        if cancelled and n % 20 == 0 and cancelled():
            raise case_jobs.Cancelled()
        if progress and n % 100 == 0:
            progress(done=n, total=len(groups), message=f"Entropy: {n} / {len(groups)}")
        r0 = g[0]
        size = int(r0["size"] or 0)
        rngs = T.sampled_ranges(size)
        data = _read(case, r0, rngs)
        if data is None:
            st["skipped_no_content"] += len(g)
            continue
        st["scanned"] += 1
        e = round(T.entropy(data), 4)
        head = data[:64]
        known = T.known_compressed(r0["mime"], r0["ext"], head)
        pe = None
        if T.is_pe(data[:4096]):
            st["pe_files"] += len(g)
            pdata = data if len(rngs) == 1 else _read(case, r0, [(0, min(size, T.PE_MAX))]) or data
            pe = T.pe_facts(pdata)
        flagged = e >= thr and not known and r0["status"] != "encrypted"
        if e >= thr and known:
            st["known_format_high_entropy"] += len(g)
        reason = (f"entropy {e:.3f} >= {thr:g} and no recognised compressed / encrypted / media format"
                  if flagged else (f"high entropy explained by {known}" if e >= thr and known else None))
        for r in g:
            ent_rows.append((r["id"], run.id, r["sha256"], e, len(data), int(len(rngs) > 1), int(flagged), reason,
                             _j(pe) if pe else None, now))
            if flagged:
                st["flagged"] += 1
                run.hit(source_uid="entropy", source_name="Entropy / PE scan", rule="High entropy, unrecognised format",
                        rule_ref="entropy", severity="medium", tags=["entropy"], where="content",
                        matched=f"{e:.3f} bits/byte", item_id=r["id"], ts=r["doc_time"] or r["mtime"], auto_tag=tag,
                        detail={"entropy": e, "threshold": thr, "bytes_read": len(data), "sampled": len(rngs) > 1,
                                "mime": r["mime"], "ext": r["ext"],
                                "note": "Possible encrypted container, packed / encrypted payload or random data - "
                                        "a heuristic lead, not a finding."})
            if pe and pe.get("packed_hint"):
                hi = [s["name"] for s in pe.get("sections") or [] if (s.get("entropy") or 0) >= 7.2]
                run.hit(source_uid="entropy", source_name="Entropy / PE scan",
                        rule="Executable with high-entropy section", rule_ref="pe_packed", severity="low",
                        tags=["pe", "packed?"], where="content", matched=", ".join(hi)[:200], item_id=r["id"],
                        ts=r["doc_time"] or r["mtime"], auto_tag=tag,
                        detail={"pe": pe, "note": "A section with entropy >= 7.2 often means a packer or embedded "
                                                  "compressed / encrypted data (installers and resources too)."})
    db = case.db
    db.execute("BEGIN IMMEDIATE")
    try:
        db.executemany("INSERT OR REPLACE INTO threat_entropy(item_id, run_id, sha256, entropy, scanned, sampled, "
                       "flagged, reason, pe, at) VALUES (?,?,?,?,?,?,?,?,?,?)", ent_rows)
    except BaseException:
        db.rollback()
        raise
    run.stats = st
    return run.finish(["entropy"])


SCANNERS = {"yara": scan_yara, "sigma": scan_sigma, "ioc": scan_ioc, "entropy": scan_entropy}


def _clean_params(kind: str, body: dict) -> dict:
    if kind not in KINDS:
        _bad(f"kind must be one of {', '.join(KINDS)}")
    p: dict = {"auto_tag": bool(body.get("auto_tag", True))}
    if body.get("sources") is not None:
        s = body["sources"]
        if not isinstance(s, list) or not all(isinstance(x, str) and x for x in s):
            _bad("sources must be a list of rule set / IOC list uids")
        p["sources"] = list(dict.fromkeys(s))
    sc = body.get("scope") or {}
    if not isinstance(sc, dict):
        _bad("scope must be an object")
    scope = {}
    if sc.get("categories"):
        scope["categories"] = [str(c) for c in sc["categories"]][:100]
    if sc.get("item_ids"):
        scope["item_ids"] = [int(i) for i in sc["item_ids"] if str(i).isdigit()][:100_000]
    if sc.get("tag"):
        scope["tag"] = str(sc["tag"])[:200]
    if sc.get("exts"):
        scope["exts"] = [str(e) for e in sc["exts"]][:100]
    p["scope"] = scope
    for k in ("max_mb", "threshold"):
        if body.get(k) not in (None, ""):
            try:
                p[k] = float(body[k])
            except (TypeError, ValueError):
                _bad(f"{k} must be a number")
            if p[k] <= 0:
                _bad(f"{k} must be greater than 0")
    if body.get("min_size") not in (None, ""):
        p["min_size"] = int(body["min_size"])
    if body.get("tag"):
        p["tag"] = str(body["tag"])[:200]
    return p


def run_job(case_path: str, job_id: int, kind: str, params: dict, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, kind)

        def progress(done=None, total=None, message=None):
            f = {k: v for k, v in (("done", done), ("total", total), ("message", message)) if v is not None}
            if f:
                case.job_update(job_id, **f)

        try:
            res = SCANNERS[kind](case, params, actor, "manual", job_id, progress,
                                 lambda: case_jobs._cancelled(case, job_id))
        except HTTPException as e:
            raise RuntimeError(e.detail)
        msg = f"{res['hits']} hit(s)"
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(), message=msg)
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
            case.db.execute("UPDATE threat_runs SET status=?, finished_at=? WHERE job_id=? AND status='running'",
                            ("cancelled" if isinstance(exc, case_jobs.Cancelled) else "failed", time.time(), job_id))
            case.db.commit()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


# ================================================================================================ hits (case side)
def _hit_out(r, full: bool = False) -> dict:
    d = {k: r[k] for k in ("id", "run_id", "kind", "source_uid", "source_name", "source_version", "source_sha256",
                           "rule", "rule_ref", "severity", "where_found", "matched", "item_id", "artifact_id",
                           "items")}
    d["tags"] = _jl(r["tags"], [])
    d["ts"] = iso(r["ts"])
    d["at"] = iso(r["at"])
    det = _jl(r["detail"], {}) or {}
    if full:
        d["detail"] = det
    else:
        d["attack"] = det.get("attack") or []
    for k in ("item_name", "item_vpath"):
        if k in r.keys():
            d[k] = r[k]
    return d


def hits_page(con, kind=None, source_uid=None, severity=None, q=None, item_id=None, page=1, page_size=100) -> dict:
    w, p = [], []
    if kind:
        w.append("h.kind = ?")
        p.append(kind)
    if source_uid:
        w.append("h.source_uid = ?")
        p.append(source_uid)
    if severity:
        sv = [s for s in severity.split(",") if s]
        w.append(f"COALESCE(h.severity, 'none') IN ({qmarks(len(sv))})")
        p += sv
    if q:
        w.append("(h.rule LIKE ? OR h.matched LIKE ? OR h.tags LIKE ? OR i.name LIKE ?)")
        p += [f"%{q}%"] * 4
    if item_id:
        w.append("h.id IN (SELECT hit_id FROM threat_hit_items WHERE item_id = ?)")
        p.append(item_id)
    where = (" WHERE " + " AND ".join(w)) if w else ""
    base = f"FROM threat_hits h LEFT JOIN items i ON i.id = h.item_id{where}"
    total = con.execute(f"SELECT COUNT(*) {base}", p).fetchone()[0]
    sev_order = "CASE h.severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 " \
                "WHEN 'informational' THEN 4 ELSE 5 END"
    rows = con.execute(f"SELECT h.*, i.name AS item_name, i.vpath AS item_vpath {base} ORDER BY {sev_order}, "
                       f"h.kind, h.source_name, h.rule, h.id LIMIT ? OFFSET ?", (*p, page_size, (page - 1) * page_size)
                       ).fetchall()
    return {"total": total, "page": page, "page_size": page_size, "hits": [_hit_out(r) for r in rows],
            "facets": facets(con), "note": LEAD_NOTE}


def facets(con) -> dict:
    out = {"kind": {}, "severity": {}, "sources": []}
    for k, n in con.execute("SELECT kind, COUNT(*) FROM threat_hits GROUP BY kind"):
        out["kind"][k] = n
    for s, n in con.execute("SELECT COALESCE(severity, 'none'), COUNT(*) FROM threat_hits GROUP BY 1"):
        out["severity"][s] = n
    out["sources"] = [{"kind": r[0], "uid": r[1], "name": r[2], "hits": r[3], "items": r[4]} for r in con.execute(
        "SELECT h.kind, h.source_uid, MAX(h.source_name), COUNT(*), COUNT(DISTINCT x.item_id) FROM threat_hits h "
        "LEFT JOIN threat_hit_items x ON x.hit_id = h.id GROUP BY h.kind, h.source_uid ORDER BY h.kind, 3")]
    return out


def summary(con) -> dict:
    try:
        f = facets(con)
        items = con.execute("SELECT COUNT(DISTINCT item_id) FROM threat_hit_items").fetchone()[0]
    except Exception:  # noqa: BLE001 - schema not yet applied
        return {"hits": 0, "items": 0, "kind": {}, "severity": {}, "sources": []}
    return {"hits": sum(f["kind"].values()), "items": items, **f}


def item_section(con, iid: int) -> dict:
    rows = con.execute("SELECT DISTINCT h.* FROM threat_hits h JOIN threat_hit_items x ON x.hit_id = h.id "
                       "WHERE x.item_id = ? ORDER BY h.kind, h.source_name, h.rule, h.id LIMIT 500", (iid,)).fetchall()
    e = con.execute("SELECT * FROM threat_entropy WHERE item_id=?", (iid,)).fetchone()
    ent = None
    if e is not None:
        ent = {"entropy": e["entropy"], "scanned": e["scanned"], "sampled": bool(e["sampled"]),
               "flagged": bool(e["flagged"]), "reason": e["reason"], "pe": _jl(e["pe"]), "at": iso(e["at"]),
               "run_id": e["run_id"]}
        if ent["pe"] and ent["pe"].get("compile_time"):
            ent["pe"]["compile_time_iso"] = iso(ent["pe"]["compile_time"])
    return {"item_id": iid, "hits": [_hit_out(r, full=True) for r in rows], "entropy": ent, "note": LEAD_NOTE}


def threat_insights(con, add):
    """Overview insights (called by analyser.api.insights)."""
    s = summary(con)
    if not s["hits"]:
        return
    k = s["kind"]
    sev = s["severity"]
    hi = sev.get("critical", 0) + sev.get("high", 0)
    parts = [f"{n} {lbl}" for lbl, n in (("YARA", k.get("yara", 0)), ("Sigma", k.get("sigma", 0)),
                                         ("IOC", k.get("ioc", 0)), ("entropy / PE", k.get("entropy", 0))) if n]
    add("alert" if (hi or k.get("yara") or k.get("ioc")) else "warn",
        f"Threat scan: {s['hits']} hit{'s' if s['hits'] != 1 else ''} in {s['items']} item{'s' if s['items'] != 1 else ''}",
        f"{', '.join(parts)}" + (f"; {hi} high / critical" if hi else "") +
        ". Rule / indicator matches are investigative leads - verify before relying on them.",
        {"view": "threat", "params": {}})


# ================================================================================================ hook
def on_ingest_finalise(case, actor):
    if not os.path.exists(store.store_path()):
        return None
    from analyser.edition import case_flags
    if case_flags(case.db)["read_only"]:
        return None
    scon = store.connect()
    try:
        cfg = store.settings(scon)
        has = {"yara": bool(scon.execute("SELECT 1 FROM rulesets WHERE kind='yara' AND enabled=1").fetchone()),
               "sigma": bool(scon.execute("SELECT 1 FROM rulesets WHERE kind='sigma' AND enabled=1").fetchone()),
               "ioc": bool(scon.execute("SELECT 1 FROM ioc_lists WHERE enabled=1").fetchone()), "entropy": True}
    finally:
        scon.close()
    from . import threat_yara
    out = {}
    case.db.commit()
    for kind in KINDS:
        if not cfg[f"auto_{kind}"] or not has[kind] or (kind == "yara" and not threat_yara.available()):
            continue
        try:
            res = SCANNERS[kind](case, {"auto_tag": True, "scope": {}}, actor, "after_ingest")
            out[kind] = res["hits"]
        except HTTPException as e:
            out[kind] = f"skipped: {e.detail}"
        except Exception as e:  # noqa: BLE001 - a threat scan must not fail the ingest
            try:
                case.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            out[kind] = f"error: {type(e).__name__}: {e}"[:300]
    return out or None


# ================================================================================================ routes: library
@router.get("/threat/status")
def get_status():
    scon = store.connect()
    try:
        cfg = store.settings(scon)
        counts = {"yara": 0, "sigma": 0}
        for k, n in scon.execute("SELECT kind, COUNT(*) FROM rulesets GROUP BY kind"):
            counts[k] = n
        counts["ioc_lists"] = scon.execute("SELECT COUNT(*) FROM ioc_lists").fetchone()[0]
        counts["indicators"] = scon.execute("SELECT COUNT(*) FROM ioc_indicators").fetchone()[0]
    finally:
        scon.close()
    from .threat_ioc import TYPES
    return {"engines": engines(), "settings": cfg, "counts": counts, "ioc_types": TYPES, "note": LEAD_NOTE,
            "store": store.store_path()}


@router.put("/threat/settings")
def put_settings(request: Request, body: dict = Body(...)):
    ch = {}
    for k in ("auto_yara", "auto_sigma", "auto_ioc", "auto_entropy"):
        if k in body:
            ch[k] = "1" if body[k] else "0"
    if "yara_max_mb" in body:
        v = float(body["yara_max_mb"])
        if not 0 < v <= YARA_MAX_MB_LIMIT:
            _bad(f"yara_max_mb must be between 0 and {YARA_MAX_MB_LIMIT}")
        ch["yara_max_mb"] = v
    if "entropy_threshold" in body:
        v = float(body["entropy_threshold"])
        if not 0 < v <= 8:
            _bad("entropy_threshold must be between 0 and 8")
        ch["entropy_threshold"] = v
    scon = store.connect()
    try:
        with store.tx(scon):
            for k, v in ch.items():
                store.set_setting(scon, k, v)
            store.audit(scon, "threat.settings", actor_of(request), None, ch)
        return store.settings(scon)
    finally:
        scon.close()


@router.get("/threat/rulesets")
def list_rulesets(kind: str | None = None):
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM rulesets" + (" WHERE kind=?" if kind else "") +
                            " ORDER BY kind, name COLLATE NOCASE", (kind,) if kind else ()).fetchall()
        return [_ruleset_out(r, _version(scon, r["uid"], r["current_version"])) for r in rows]
    finally:
        scon.close()


@router.post("/threat/rulesets/validate")
def post_validate(body: dict = Body(...)):
    kind = body.get("kind")
    if kind not in RULE_KINDS:
        _bad("kind must be yara or sigma")
    files, _ = _files_from_body(body, kind)
    return validate(kind, files)


@router.post("/threat/rulesets")
def create_ruleset(request: Request, body: dict = Body(...)):
    kind = body.get("kind")
    if kind not in RULE_KINDS:
        _bad("kind must be yara or sigma")
    name = str(body.get("name") or "").strip()
    files, origin = _files_from_body(body, kind)
    if not name:
        name = os.path.basename(str(body.get("path") or "").rstrip("/\\")) or next(iter(files))
    actor = actor_of(request)
    uid = uuid.uuid4().hex
    now = time.time()
    scon = store.connect()
    try:
        with store.tx(scon):
            scon.execute("INSERT INTO rulesets(uid, kind, name, description, enabled, auto_tag, created_at, created_by, "
                         "updated_at, updated_by) VALUES (?,?,?,?,1,?,?,?,?,?)",
                         (uid, kind, name[:200], (body.get("description") or None), (body.get("auto_tag") or None),
                          now, actor, now, actor))
            store.audit(scon, "threat.ruleset.create", actor, uid, {"kind": kind, "name": name})
            res = add_version(scon, uid, kind, files, origin, actor)
        r = _get_ruleset(scon, uid)
        return {**_ruleset_out(r, _version(scon, uid, r["current_version"])), "import": res}
    finally:
        scon.close()


@router.get("/threat/rulesets/{uid}")
def get_ruleset(uid: str, version: int | None = None):
    scon = store.connect()
    try:
        r = _get_ruleset(scon, uid)
        v = _version(scon, uid, version or r["current_version"])
        versions = [{"version": x["version"], "sha256": x["sha256"], "rule_count": x["rule_count"],
                     "problems": len(_jl(x["problems"], [])), "imported_at": iso(x["imported_at"]),
                     "imported_by": x["imported_by"], "origin": x["origin"], "engine": x["engine"]}
                    for x in scon.execute("SELECT * FROM ruleset_versions WHERE ruleset_uid=? ORDER BY version DESC",
                                          (uid,))]
        out = _ruleset_out(r, v)
        out["versions"] = versions
        if v is not None:
            out.update(version=v["version"], rules=_jl(v["rules"], []), problem_list=_jl(v["problems"], []),
                       file_hashes=_jl(v["file_hashes"], {}))
        return out
    finally:
        scon.close()


@router.get("/threat/rulesets/{uid}/files")
def get_ruleset_files(uid: str, version: int | None = None):
    scon = store.connect()
    try:
        r = _get_ruleset(scon, uid)
        v = _version(scon, uid, version or r["current_version"])
        if v is None:
            _bad("Version not found", 404)
        return {"uid": uid, "version": v["version"], "sha256": v["sha256"], "files": _jl(v["files"], {})}
    finally:
        scon.close()


@router.post("/threat/rulesets/{uid}/import")
def import_ruleset(uid: str, request: Request, body: dict = Body(...)):
    scon = store.connect()
    try:
        r = _get_ruleset(scon, uid)
        files, origin = _files_from_body(body, r["kind"])
        with store.tx(scon):
            res = add_version(scon, uid, r["kind"], files, origin, actor_of(request))
        r = _get_ruleset(scon, uid)
        return {**_ruleset_out(r, _version(scon, uid, r["current_version"])), "import": res}
    finally:
        scon.close()


@router.put("/threat/rulesets/{uid}")
def update_ruleset(uid: str, request: Request, body: dict = Body(...)):
    f = {}
    if "name" in body:
        n = str(body["name"] or "").strip()
        if not n:
            _bad("name is required")
        f["name"] = n[:200]
    for k in ("description", "auto_tag"):
        if k in body:
            f[k] = (str(body[k]).strip()[:500] or None) if body[k] is not None else None
    if "enabled" in body:
        f["enabled"] = 1 if body["enabled"] else 0
    if "current_version" in body:
        f["current_version"] = int(body["current_version"])
    scon = store.connect()
    try:
        with store.tx(scon):
            old = _get_ruleset(scon, uid)
            if "current_version" in f and _version(scon, uid, f["current_version"]) is None:
                _bad("Version not found", 404)
            if f:
                f.update(updated_at=time.time(), updated_by=actor_of(request))
                scon.execute(f"UPDATE rulesets SET {', '.join(k + '=?' for k in f)} WHERE uid=?", [*f.values(), uid])
                store.audit(scon, "threat.ruleset.update", actor_of(request), uid,
                            {"before": {k: old[k] for k in f if k in old.keys()}, "after": f})
        r = _get_ruleset(scon, uid)
        return _ruleset_out(r, _version(scon, uid, r["current_version"]))
    finally:
        scon.close()


@router.delete("/threat/rulesets/{uid}")
def delete_ruleset(uid: str, request: Request):
    scon = store.connect()
    try:
        with store.tx(scon):
            r = _get_ruleset(scon, uid)
            n = scon.execute("DELETE FROM ruleset_versions WHERE ruleset_uid=?", (uid,)).rowcount
            scon.execute("DELETE FROM rulesets WHERE uid=?", (uid,))
            store.audit(scon, "threat.ruleset.delete", actor_of(request), uid,
                        {"name": r["name"], "kind": r["kind"], "versions": n,
                         "note": "case hits keep their snapshot (name, version, SHA-256)"})
        return {"deleted": uid}
    finally:
        scon.close()


@router.get("/threat/ioc-lists")
def list_ioc_lists():
    scon = store.connect()
    try:
        counts: dict = {}
        for uid, t, n in scon.execute("SELECT list_uid, type, COUNT(*) FROM ioc_indicators GROUP BY list_uid, type"):
            counts.setdefault(uid, {})[t] = n
        rows = scon.execute("SELECT * FROM ioc_lists ORDER BY name COLLATE NOCASE").fetchall()
        return [_list_out(r, sum(counts.get(r["uid"], {}).values()), counts.get(r["uid"], {})) for r in rows]
    finally:
        scon.close()


@router.post("/threat/ioc-lists")
def create_ioc_list(request: Request, body: dict = Body(...)):
    name = str(body.get("name") or "").strip()
    if not name:
        _bad("name is required")
    actor = actor_of(request)
    uid = uuid.uuid4().hex
    now = time.time()
    scon = store.connect()
    try:
        with store.tx(scon):
            scon.execute("INSERT INTO ioc_lists(uid, name, description, source, enabled, auto_tag, created_at, "
                         "created_by, updated_at, updated_by) VALUES (?,?,?,?,1,?,?,?,?,?)",
                         (uid, name[:200], body.get("description") or None, body.get("source") or None,
                          body.get("auto_tag") or None, now, actor, now, actor))
            store.audit(scon, "threat.ioc.create", actor, uid, {"name": name, "source": body.get("source")})
            res = None
            if body.get("text") or body.get("path"):
                text, origin = _ioc_text_from_body(body)
                res = import_indicators(scon, uid, text, body.get("format"), body.get("filename"), origin, actor)
        out = _list_out(_get_list(scon, uid),
                        scon.execute("SELECT COUNT(*) FROM ioc_indicators WHERE list_uid=?", (uid,)).fetchone()[0])
        if res:
            out["import"] = res
        return out
    finally:
        scon.close()


@router.put("/threat/ioc-lists/{uid}")
def update_ioc_list(uid: str, request: Request, body: dict = Body(...)):
    f = {}
    if "name" in body:
        n = str(body["name"] or "").strip()
        if not n:
            _bad("name is required")
        f["name"] = n[:200]
    for k in ("description", "source", "auto_tag"):
        if k in body:
            f[k] = (str(body[k]).strip()[:1000] or None) if body[k] is not None else None
    if "enabled" in body:
        f["enabled"] = 1 if body["enabled"] else 0
    scon = store.connect()
    try:
        with store.tx(scon):
            old = _get_list(scon, uid)
            if f:
                f.update(updated_at=time.time(), updated_by=actor_of(request))
                scon.execute(f"UPDATE ioc_lists SET {', '.join(k + '=?' for k in f)} WHERE uid=?", [*f.values(), uid])
                store.audit(scon, "threat.ioc.update", actor_of(request), uid,
                            {"before": {k: old[k] for k in f if k in old.keys()}, "after": f})
        return _list_out(_get_list(scon, uid))
    finally:
        scon.close()


@router.delete("/threat/ioc-lists/{uid}")
def delete_ioc_list(uid: str, request: Request):
    scon = store.connect()
    try:
        with store.tx(scon):
            r = _get_list(scon, uid)
            n = scon.execute("DELETE FROM ioc_indicators WHERE list_uid=?", (uid,)).rowcount
            scon.execute("DELETE FROM ioc_lists WHERE uid=?", (uid,))
            store.audit(scon, "threat.ioc.delete", actor_of(request), uid, {"name": r["name"], "indicators": n})
        return {"deleted": uid, "indicators": n}
    finally:
        scon.close()


@router.post("/threat/ioc-lists/{uid}/import")
def import_ioc(uid: str, request: Request, body: dict = Body(...)):
    text, origin = _ioc_text_from_body(body)
    scon = store.connect()
    try:
        with store.tx(scon):
            _get_list(scon, uid)
            return import_indicators(scon, uid, text, body.get("format"), body.get("filename"), origin,
                                     actor_of(request))
    finally:
        scon.close()


@router.get("/threat/ioc-lists/{uid}/indicators")
def list_indicators(uid: str, q: str | None = None, type: str | None = None, page: int = 1, page_size: int = 200):
    page, page_size = max(1, page), min(2000, max(1, page_size))
    w, p = ["list_uid=?"], [uid]
    if type:
        w.append("type=?")
        p.append(type)
    if q:
        w.append("(value LIKE ? OR context LIKE ?)")
        p += [f"%{q}%"] * 2
    scon = store.connect()
    try:
        _get_list(scon, uid)
        total = scon.execute(f"SELECT COUNT(*) FROM ioc_indicators WHERE {' AND '.join(w)}", p).fetchone()[0]
        rows = scon.execute(f"SELECT * FROM ioc_indicators WHERE {' AND '.join(w)} ORDER BY id LIMIT ? OFFSET ?",
                            (*p, page_size, (page - 1) * page_size)).fetchall()
        imports = [{"at": iso(r["at"]), "actor": r["actor"], "format": r["format"], "origin": r["origin"],
                    "sha256": r["sha256"], "added": r["added"], "duplicates": r["duplicates"], "invalid": r["invalid"]}
                   for r in scon.execute("SELECT * FROM ioc_imports WHERE list_uid=? ORDER BY id DESC LIMIT 20", (uid,))]
    finally:
        scon.close()
    return {"total": total, "page": page, "page_size": page_size, "imports": imports,
            "indicators": [{"id": r["id"], "type": r["type"], "value": r["value"], "display": r["display"],
                            "context": r["context"], "ref": r["ref"], "labels": _jl(r["labels"], []),
                            "added_at": iso(r["added_at"])} for r in rows]}


@router.delete("/threat/ioc-lists/{uid}/indicators/{iid}")
def delete_indicator(uid: str, iid: int, request: Request):
    scon = store.connect()
    try:
        with store.tx(scon):
            r = scon.execute("SELECT * FROM ioc_indicators WHERE id=? AND list_uid=?", (iid, uid)).fetchone()
            if r is None:
                _bad("Indicator not found", 404)
            scon.execute("DELETE FROM ioc_indicators WHERE id=?", (iid,))
            store.audit(scon, "threat.ioc.indicator.delete", actor_of(request), uid,
                        {"type": r["type"], "value": r["value"]})
        return {"deleted": iid}
    finally:
        scon.close()


@router.post("/threat/ioc-lists/{uid}/to-watchlist")
def to_watchlist(uid: str, request: Request, body: dict = Body(...)):
    """Copy the IP and e-mail indicators of an IOC list into a watch list (cross-case matching; analyser/features/
    watchlists.py). Domains / URLs become keyword entries; hashes are not copied (hash sets cover those)."""
    from . import intel_store as wstore
    from . import watchlists as W
    wl = str(body.get("watchlist_uid") or "")
    scon = store.connect()
    try:
        lst = _get_list(scon, uid)
        rows = scon.execute("SELECT type, value, context FROM ioc_indicators WHERE list_uid=? AND type IN "
                            "('ipv4','ipv6','email','domain','url') ORDER BY id", (uid,)).fetchall()
    finally:
        scon.close()
    kind = {"ipv4": "ip", "ipv6": "ip", "email": "email", "domain": "keyword", "url": "keyword"}
    entries = [{"kind": kind[r["type"]], "value": r["value"], "note": f"IOC list '{lst['name']}'" +
                (f": {r['context']}" if r["context"] else "")} for r in rows]
    if not entries:
        _bad("This list has no IP, e-mail, domain or URL indicators")
    w = wstore.connect()
    try:
        with wstore.tx(w):
            W._get_list(w, wl)
            res = W.add_entries(w, wl, entries, actor_of(request), source=f"threat-ioc:{uid}")
    finally:
        w.close()
    scon = store.connect()
    try:
        with store.tx(scon):
            store.audit(scon, "threat.ioc.to_watchlist", actor_of(request), uid,
                        {"watchlist_uid": wl, "added": res["added"], "duplicates": res["duplicates"]})
    finally:
        scon.close()
    return {k: res[k] for k in ("added", "duplicates", "invalid_count")}


@router.get("/threat/audit")
def get_audit(limit: int = 200):
    scon = store.connect()
    try:
        rows = scon.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(5000, max(1, limit)),)).fetchall()
    finally:
        scon.close()
    return [{"id": r["id"], "at": iso(r["at"]), "actor": r["actor"], "action": r["action"], "target": r["target"],
             "detail": _jl(r["detail"])} for r in rows]


# ================================================================================================ routes: case
@router.post("/cases/{c}/threat/run")
def post_run(c: str, request: Request, body: dict = Body(...)):
    kind = (body or {}).get("kind")
    params = _clean_params(kind, body or {})
    if kind == "yara":
        from . import threat_yara
        if not threat_yara.available():
            _bad("YARA is not available: install the optional package yara-python", 409)
    scon = store.connect()
    try:
        if kind in RULE_KINDS:
            _rulesets_for(scon, kind, params.get("sources")) or _bad(f"No enabled {kind.upper() if kind == 'yara' else 'Sigma'} rule set - import one first")
        elif kind == "ioc":
            _ioc_lists_for(scon, params.get("sources")) or _bad("No enabled IOC list - import one first")
    finally:
        scon.close()
    st = state_of(request)
    with st.rw(c) as case:
        job_id = case.job_create(f"threat_{kind}", params)
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, kind, params, actor_of(request))
    return {"job_id": job_id}


@router.get("/cases/{c}/threat/runs")
def get_runs(c: str, request: Request, limit: int = 100):
    with state_of(request).ro(c) as case:
        rows = case.db.execute("SELECT * FROM threat_runs ORDER BY id DESC LIMIT ?",
                               (min(1000, max(1, limit)),)).fetchall()
    return [{"id": r["id"], "kind": r["kind"], "trigger": r["trigger"], "actor": r["actor"],
             "started_at": iso(r["started_at"]), "finished_at": iso(r["finished_at"]), "status": r["status"],
             "params": _jl(r["params"], {}), "sources": _jl(r["sources"], []), "engine": _jl(r["engine"], {}),
             "stats": _jl(r["stats"], {}), "job_id": r["job_id"]} for r in rows]


@router.get("/cases/{c}/threat/summary")
def get_summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return summary(case.db)


@router.get("/cases/{c}/threat/hits")
def get_hits(c: str, request: Request, kind: str | None = None, source_uid: str | None = None,
             severity: str | None = None, q: str | None = None, item_id: int | None = None, page: int = 1,
             page_size: int = 100):
    page, page_size = max(1, page), min(1000, max(1, page_size))
    with state_of(request).ro(c) as case:
        return hits_page(case.db, kind, source_uid, severity, q, item_id, page, page_size)


@router.get("/cases/{c}/threat/hits/{hid}")
def get_hit(c: str, hid: int, request: Request):
    with state_of(request).ro(c) as case:
        r = case.db.execute("SELECT h.*, i.name AS item_name, i.vpath AS item_vpath FROM threat_hits h "
                            "LEFT JOIN items i ON i.id = h.item_id WHERE h.id=?", (hid,)).fetchone()
        if r is None:
            _bad("Hit not found", 404)
        items = [{"item_id": x[0], "artifact_id": x[1], "name": x[2], "vpath": x[3]} for x in case.db.execute(
            "SELECT x.item_id, x.artifact_id, i.name, i.vpath FROM threat_hit_items x LEFT JOIN items i ON "
            "i.id = x.item_id WHERE x.hit_id=? ORDER BY x.item_id LIMIT 500", (hid,))]
        run = case.db.execute("SELECT * FROM threat_runs WHERE id=?", (r["run_id"],)).fetchone()
    out = _hit_out(r, full=True)
    out["item_list"] = items
    if run is not None:
        out["run"] = {"id": run["id"], "started_at": iso(run["started_at"]), "actor": run["actor"],
                      "trigger": run["trigger"], "engine": _jl(run["engine"], {}), "params": _jl(run["params"], {})}
    out["note"] = LEAD_NOTE
    return out


@router.get("/cases/{c}/threat/items/{iid}")
def get_item_section(c: str, iid: int, request: Request):
    with state_of(request).ro(c) as case:
        return item_section(case.db, iid)


@router.get("/cases/{c}/threat/hits.xlsx")
def get_hits_xlsx(c: str, request: Request, kind: str | None = None, source_uid: str | None = None,
                  severity: str | None = None, q: str | None = None):
    """Excel workbook of the (filtered) hits with a Source & integrity sheet; audited ('threat.export')."""
    import tempfile

    from .report_render.common import resolve_tz
    from .xlsx_export import Book, col
    st = state_of(request)
    gen = time.time()
    with st.ro(c) as case:
        res = hits_page(case.db, kind, source_uid, severity, q, None, 1, 1_000_000)
        runs = {r[0]: r for r in case.db.execute("SELECT id, engine, started_at FROM threat_runs")}
        ci = {r[0]: r[1] for r in case.db.execute("SELECT key, value FROM case_info")}
        path = case.path
        dets = {r[0]: _jl(r[1], {}) for r in case.db.execute("SELECT id, detail FROM threat_hits")}
    tz, label = resolve_tz("UTC")
    book = Book(tz, label)
    sh = book.sheet("Threat hits", [col("kind", "Kind"), col("source", "Rule set / list"), col("ver", "Version", "int"),
                                    col("sha", "Source SHA-256", "hash"), col("rule", "Rule / indicator", "long"),
                                    col("sev", "Severity"), col("tags", "Tags"), col("where", "Where"),
                                    col("matched", "Matched", "long"), col("item", "Item id", "int"),
                                    col("name", "Item"), col("path", "Path", "path"), col("items", "Items", "int"),
                                    col("ts", "Time (UTC)", "date"), col("detail", "Detail", "long"),
                                    col("run", "Run", "int")])
    for h in res["hits"]:
        d = dets.get(h["id"], {})
        brief = {k: d[k] for k in ("strings", "fields", "context", "entropy", "record_id", "channel") if k in d}
        sh.append([h["kind"], h["source_name"], h["source_version"], h["source_sha256"], h["rule"], h["severity"],
                   h["tags"], h["where_found"], h["matched"], h["item_id"], h.get("item_name"),
                   h.get("item_vpath"), h["items"], h["ts"], json.dumps(brief, ensure_ascii=False)[:30000],
                   h["run_id"]])
    filt = {k: v for k, v in (("kind", kind), ("source_uid", source_uid), ("severity", severity), ("q", q)) if v}
    book.write_source([("Export", "Threat / IOC hits"), ("Case", ci.get("name")), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
                       ("Generated at (UTC)", datetime.fromtimestamp(gen, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")),
                       ("Generated by", actor_of(request) or "(not recorded)"), ("Filters", filt or "none"),
                       ("Rows", res["total"]), ("Engines", {r: _jl(v[1], {}) for r, v in runs.items()}),
                       ("Note", LEAD_NOTE),
                       ("File integrity", "The SHA-256 of this workbook is recorded in the case audit log "
                                          "(action 'threat.export').")])
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as fh:
        tmp = fh.name
    try:
        book.save(tmp, when=gen)
        with open(tmp, "rb") as fh:
            data = fh.read()
    finally:
        os.remove(tmp)
    sha = hashlib.sha256(data).hexdigest()
    st.audit(path, "threat.export", actor_of(request), "hits.xlsx",
             {"rows": res["total"], "filters": filt, "sha256": sha, "bytes": len(data)})
    fn = re.sub(r"[^A-Za-z0-9._-]+", "_", f"threat-hits-{ci.get('name') or c}")[:80]
    return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{fn}.xlsx"', "X-Content-SHA256": sha})
