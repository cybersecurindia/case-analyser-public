"""Tamper-evident audit log: a SHA-256 hash chain over the `audit` table.

Every audit row is *sealed* by a row in `audit_chain` (schema_audit_chain.sql):

    canonical = JSON (sorted keys, no whitespace, UTF-8) of
                {"v": 1, "id", "at", "actor", "action", "target", "detail", "sealed_at", "tool_version"}
    row_hash  = sha256( canonical_bytes + prev_hash_hex_ascii ).hexdigest()
    prev_hash = row_hash of the previous sealed row; for the first row the genesis hash
                sha256("case-analyser/audit-chain/v1:" + chain_id) where chain_id is a random id kept in case_info.

Sealing happens in the same transaction as the insert (Case.audit, the API audit-writer thread); rows written by
other code paths are sealed by the next writer or when the case is next opened. Sealing always runs while the
connection holds the SQLite write lock, so the chain is single-writer safe.

What the chain shows (and what it does not): changing, deleting, re-ordering or inserting an audit row after it was
sealed breaks the chain and is detected by verify(). Someone with write access to case.db who rewrites the *whole*
chain from the changed row onwards (and the anchors inside the case folder) is only detected by comparing with an
anchor held outside the case folder - the chain head printed in manifest.json, reports, certificates and validation
reports. Rows that existed before chaining was introduced are chained retroactively ("backfilled"); for them the
chain proves only that they did not change after `audit_chain_started_at`.

case_info keys: audit_chain_id, audit_chain_started_at, audit_chain_backfilled_through (audit id, 0 = none),
audit_chain_checkpoint (JSON {id, hash, count, at}: last fully verified position, makes open-time checks fast),
integrity_flag (JSON {kind: {...}}: set on any detected break, never cleared automatically).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import sqlite3
import threading
import time
import uuid

from .version import TOOL_VERSION

log = logging.getLogger(__name__)

CHAIN_VERSION = 1
ALGORITHM = "SHA-256 hash chain v1 (row_hash = sha256(canonical_json(row) || prev_hash))"
FULL_VERIFY_MAX_ROWS = 50_000        # on open: up to this many rows are verified in full, beyond -> incremental + sample
OPEN_SAMPLE = 2_000                  # rows before the checkpoint re-verified at random on an incremental open check
MAX_BREAKS_LISTED = 50
BACKFILL_NOTE = ("Audit rows up to id {n} were recorded before tamper-evident chaining was introduced and were "
                 "chained retroactively on {when}; for those rows the chain proves only that they were not changed "
                 "after that date.")

_OPEN_DONE: set[str] = set()
_OPEN_LOCK = threading.Lock()


# ---------------------------------------------------------------------------------------------- hashing
def canonical(row: dict) -> bytes:
    return json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def genesis(chain_id: str, source_head: str | None = None) -> str:
    """Genesis hash. A chain derived from another case (portable copy) binds the source chain head into it."""
    tail = f":{source_head}" if source_head else ""
    return hashlib.sha256(f"case-analyser/audit-chain/v1:{chain_id}{tail}".encode("utf-8")).hexdigest()


def _genesis_of(con, chain_id: str) -> str:
    return genesis(chain_id, (_source(con) or {}).get("head_hash"))


def _source(con) -> dict | None:
    try:
        v = json.loads(_info(con, "audit_chain_source") or "null")
        return v if isinstance(v, dict) else None
    except ValueError:
        return {"head_hash": "unreadable"}


def row_hash(rid, at, actor, action, target, detail, sealed_at, tool_version, prev_hash: str) -> str:
    body = canonical({"v": CHAIN_VERSION, "id": rid, "at": at, "actor": actor, "action": action, "target": target,
                      "detail": detail, "sealed_at": sealed_at, "tool_version": tool_version})
    return hashlib.sha256(body + prev_hash.encode("ascii")).hexdigest()


# ---------------------------------------------------------------------------------------------- helpers
def _info(con, key: str):
    r = con.execute("SELECT value FROM case_info WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def _set_info(con, key: str, value):
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES (?,?)", (key, None if value is None else str(value)))


def _has_table(con) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_chain'").fetchone() is not None


def _begin(con) -> bool:
    """Make sure the connection holds the write lock. Returns True if we opened the transaction (caller commits)."""
    if con.in_transaction:
        return False
    con.execute("BEGIN IMMEDIATE")
    return True


# ---------------------------------------------------------------------------------------------- sealing
def _start(con) -> str:
    """Start the chain for this case (first open with a chain-aware version). Caller holds the write lock."""
    chain_id = uuid.uuid4().hex
    now = time.time()
    last = con.execute("SELECT COALESCE(MAX(id), 0) FROM audit").fetchone()[0]
    _set_info(con, "audit_chain_id", chain_id)
    _set_info(con, "audit_chain_started_at", repr(now))
    _set_info(con, "audit_chain_backfilled_through", last)
    if last:
        _set_info(con, "audit_chain_note", BACKFILL_NOTE.format(
            n=last, when=time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(now))))
    return chain_id


def seal(con: sqlite3.Connection, tool_version: str = TOOL_VERSION) -> int:
    """Seal every audit row not yet in the chain (in id order). Must run while `con` holds the write lock: either
    inside a transaction that already wrote (e.g. right after INSERT INTO audit) or with no transaction open (then
    BEGIN IMMEDIATE is issued here and the caller must commit). Returns the number of rows sealed."""
    if not _has_table(con):
        return 0
    _begin(con)
    chain_id = _info(con, "audit_chain_id")
    started_now = False
    if not chain_id:
        chain_id = _start(con)
        started_now = True
    last = con.execute("SELECT audit_id, row_hash FROM audit_chain ORDER BY audit_id DESC LIMIT 1").fetchone()
    last_id, prev = (last[0], last[1]) if last else (0, _genesis_of(con, chain_id))
    rows = con.execute("SELECT id, at, actor, action, target, detail FROM audit WHERE id > ? ORDER BY id",
                       (last_id,)).fetchall()
    now = time.time()
    out = []
    for r in rows:
        h = row_hash(r[0], r[1], r[2], r[3], r[4], r[5], now, tool_version, prev)
        out.append((r[0], prev, h, now, tool_version))
        prev = h
    if out:
        con.executemany("INSERT INTO audit_chain(audit_id, prev_hash, row_hash, sealed_at, tool_version) "
                        "VALUES (?,?,?,?,?)", out)
    if started_now and out:
        con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                    (time.time(), None, "audit.chain_started", None,
                     json.dumps({"backfilled_rows": len(out), "backfilled_through": out[-1][0],
                                 "note": _info(con, "audit_chain_note"), "algorithm": ALGORITHM,
                                 "tool_version": tool_version})))
        return len(out) + seal(con, tool_version)
    return len(out)


def safe_seal(con: sqlite3.Connection) -> int:
    """seal() that never raises (an unsealed row is sealed by the next writer or on the next open)."""
    try:
        return seal(con)
    except sqlite3.Error as e:  # pragma: no cover - busy / read-only media
        log.warning("audit chain: sealing deferred (%s)", e)
        return 0


# ---------------------------------------------------------------------------------------------- verification
def _break(breaks: list, rid, reason: str):
    if len(breaks) < MAX_BREAKS_LISTED:
        breaks.append({"audit_id": rid, "reason": reason})


def _state(con) -> dict:
    return {"chain_id": _info(con, "audit_chain_id"), "started_at": _float(_info(con, "audit_chain_started_at")),
            "backfilled_through": int(_info(con, "audit_chain_backfilled_through") or 0),
            "note": _info(con, "audit_chain_note"), "derived_from": _source(con)}


def _float(v):
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def checkpoint(con) -> dict | None:
    try:
        cp = json.loads(_info(con, "audit_chain_checkpoint") or "null")
        return cp if isinstance(cp, dict) and "id" in cp else None
    except ValueError:
        return None


def verify(con: sqlite3.Connection, mode: str = "full", sample: int = OPEN_SAMPLE) -> dict:
    """Verify the chain. mode 'full' re-hashes every row; 'quick' verifies from the last checkpoint on, re-checks
    the checkpoint row and row counts before it, and re-hashes `sample` random earlier rows.
    Returns {status: ok|broken|not_started, mode, rows, sealed, pending, checked, head, breaks[], ...}."""
    t0 = time.time()
    st = _state(con)
    res = {"status": "ok", "mode": mode, "algorithm": ALGORITHM, **st, "rows": 0, "sealed": 0, "pending": 0,
           "checked": 0, "head": None, "breaks": []}
    if not _has_table(con) or not st["chain_id"]:
        res["status"] = "not_started"
        res["rows"] = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        res["pending"] = res["rows"]
        return res
    breaks: list = []
    gen = _genesis_of(con, st["chain_id"])
    res["rows"] = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
    res["sealed"] = con.execute("SELECT COUNT(*) FROM audit_chain").fetchone()[0]
    head = con.execute("SELECT audit_id, row_hash FROM audit_chain ORDER BY audit_id DESC LIMIT 1").fetchone()
    res["head"] = {"id": head[0], "hash": head[1]} if head else None

    # chain entries whose audit row is gone = deleted rows
    for (aid,) in con.execute("SELECT c.audit_id FROM audit_chain c LEFT JOIN audit a ON a.id=c.audit_id "
                              "WHERE a.id IS NULL ORDER BY c.audit_id LIMIT ?", (MAX_BREAKS_LISTED,)):
        _break(breaks, aid, "audit row deleted (its chain entry remains)")

    start_id, expected_prev = 0, gen
    cp = checkpoint(con) if mode == "quick" else None
    if cp:
        r = con.execute("SELECT a.id, a.at, a.actor, a.action, a.target, a.detail, c.prev_hash, c.row_hash, "
                        "c.sealed_at, c.tool_version FROM audit a JOIN audit_chain c ON c.audit_id=a.id "
                        "WHERE a.id=?", (cp["id"],)).fetchone()
        n_before = con.execute("SELECT COUNT(*) FROM audit_chain WHERE audit_id<=?", (cp["id"],)).fetchone()[0]
        a_before = con.execute("SELECT COUNT(*) FROM audit WHERE id<=?", (cp["id"],)).fetchone()[0]
        if r is None or r[7] != cp.get("hash") or row_hash(*r[:6], r[8], r[9], r[6]) != r[7]:
            _break(breaks, cp["id"], "checkpoint row changed or missing")
        elif cp.get("count") is not None and (n_before != cp["count"] or a_before != cp["count"]):
            _break(breaks, cp["id"], f"row count up to the checkpoint changed ({cp['count']} -> audit {a_before}, "
                                     f"chain {n_before})")
        else:
            start_id, expected_prev = cp["id"], cp["hash"]
        # random sample of earlier rows: each must hash correctly and link to its predecessor
        if sample and start_id:
            ids = [x[0] for x in con.execute("SELECT audit_id FROM audit_chain WHERE audit_id<=? ORDER BY RANDOM() "
                                             "LIMIT ?", (start_id, sample))]
            for aid in ids:
                r = con.execute("SELECT a.id, a.at, a.actor, a.action, a.target, a.detail, c.prev_hash, c.row_hash, "
                                "c.sealed_at, c.tool_version FROM audit_chain c LEFT JOIN audit a ON a.id=c.audit_id "
                                "WHERE c.audit_id=?", (aid,)).fetchone()
                res["checked"] += 1
                if r[0] is None:
                    continue    # reported above as deleted
                if row_hash(*r[:6], r[8], r[9], r[6]) != r[7]:
                    _break(breaks, aid, "row content changed after sealing")
                    continue
                p = con.execute("SELECT row_hash FROM audit_chain WHERE audit_id<? ORDER BY audit_id DESC LIMIT 1",
                                (aid,)).fetchone()
                if (p[0] if p else gen) != r[6]:
                    _break(breaks, aid, "previous-hash link broken (a row before it was deleted, inserted or changed)")

    seen_unsealed = None
    cur = con.execute("SELECT a.id, a.at, a.actor, a.action, a.target, a.detail, c.prev_hash, c.row_hash, "
                      "c.sealed_at, c.tool_version FROM audit a LEFT JOIN audit_chain c ON c.audit_id=a.id "
                      "WHERE a.id > ? ORDER BY a.id", (start_id,))
    # chain entries after start_id whose row is gone also break the prev link; walk the chain table alongside
    for r in cur:
        if r[7] is None:
            res["pending"] += 1
            if seen_unsealed is None:
                seen_unsealed = r[0]
            continue
        res["checked"] += 1
        if seen_unsealed is not None:
            _break(breaks, seen_unsealed, "unsealed audit row placed before sealed rows (inserted out of order)")
            seen_unsealed = None
        if r[6] != expected_prev:
            _break(breaks, r[0], "previous-hash link broken (a row before it was deleted, inserted or changed)")
        if row_hash(*r[:6], r[8], r[9], r[6]) != r[7]:
            _break(breaks, r[0], "row content changed after sealing")
        expected_prev = r[7]
    res["breaks"] = sorted(breaks, key=lambda b: b["audit_id"] or 0)
    if breaks:
        res["status"] = "broken"
    res["secs"] = round(time.time() - t0, 3)
    return res


def anchor(con) -> dict:
    """The chain head to publish outside the case database (manifest.json, reports, certificates)."""
    st = _state(con)
    if not _has_table(con) or not st["chain_id"]:
        return {"algorithm": ALGORITHM, "status": "not_started"}
    head = con.execute("SELECT audit_id, row_hash, sealed_at FROM audit_chain ORDER BY audit_id DESC LIMIT 1"
                       ).fetchone()
    n = con.execute("SELECT COUNT(*) FROM audit_chain").fetchone()[0]
    return {"algorithm": ALGORITHM, "chain_id": st["chain_id"], "started_at": st["started_at"],
            "backfilled_through": st["backfilled_through"], "sealed_rows": n,
            "head_id": head[0] if head else None, "head_hash": head[1] if head else _genesis_of(con, st["chain_id"]),
            "head_sealed_at": head[2] if head else None}


def check_anchor(con, head_id: int, head_hash: str) -> dict:
    """Is a previously published head (id, hash) still part of this chain?"""
    r = con.execute("SELECT row_hash FROM audit_chain WHERE audit_id=?", (int(head_id),)).fetchone()
    if r is None:
        return {"ok": False, "reason": f"audit row {head_id} is not in the chain"}
    if r[0] != head_hash:
        return {"ok": False, "reason": f"audit row {head_id} has a different hash now"}
    return {"ok": True, "reason": "the published chain head is still part of the chain"}


# ---------------------------------------------------------------------------------------------- derived chains
CHAIN_KEYS = ("audit_chain_id", "audit_chain_started_at", "audit_chain_backfilled_through", "audit_chain_note",
              "audit_chain_checkpoint", "audit_chain_last_verified", "audit_chain_source")


def source_anchor(con) -> dict:
    """Seal pending rows of a (source) case and return its anchor + a quick verification, for recording in a copy
    made from it. `con` must be a read-write connection with no open transaction."""
    try:
        seal(con)
        con.commit()
    except sqlite3.Error:
        try:
            con.rollback()
        except sqlite3.Error:
            pass
    a = anchor(con)
    a["verification"] = verify(con, mode="quick")["status"]
    return a


def start_derived_chain(con, source: dict, tool_version: str = TOOL_VERSION) -> dict:
    """Start a NEW chain in a case derived from another one (portable copy). The source case id and the source chain
    head at export time are recorded in case_info.audit_chain_source and bound into the genesis hash, and an
    'audit.chain_started' row records them in the log itself. Rows copied from the source are sealed into the new
    chain (their link to the source is the recorded source head). Caller holds the write lock and commits."""
    _begin(con)
    con.execute("DELETE FROM audit_chain")
    con.execute(f"DELETE FROM case_info WHERE key IN ({','.join('?' * len(CHAIN_KEYS))})", CHAIN_KEYS)
    src = {k: source.get(k) for k in ("case_id", "case_name", "chain_id", "head_id", "head_hash", "verification")}
    now = time.time()
    copied = con.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM audit").fetchone()
    chain_id = uuid.uuid4().hex
    _set_info(con, "audit_chain_id", chain_id)
    _set_info(con, "audit_chain_started_at", repr(now))
    _set_info(con, "audit_chain_source", json.dumps(src, sort_keys=True))
    _set_info(con, "audit_chain_backfilled_through", copied[1])
    _set_info(con, "audit_chain_note", (
        f"New audit chain of a copy of case {src.get('case_id')!r}. Audit rows up to id {copied[1]} were copied from "
        f"the source case, whose own chain head at export was row {src.get('head_id')} ({src.get('head_hash')}); "
        "they were sealed into this chain when the copy was made."))
    con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                (now, None, "audit.chain_started", src.get("case_id"),
                 json.dumps({"derived_from": src, "copied_rows": copied[0], "algorithm": ALGORITHM,
                             "tool_version": tool_version})))
    seal(con, tool_version)
    return anchor(con)


# ---------------------------------------------------------------------------------------------- flags
def flags(con) -> dict:
    try:
        v = json.loads(_info(con, "integrity_flag") or "{}")
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {"unreadable": {"reason": "integrity_flag value is not valid JSON"}}


def raise_flag(con, kind: str, summary: str, detail: dict | None = None, actor: str | None = None) -> bool:
    """Record a detected integrity problem: case_info flag + audit row (sealed). Idempotent for an unchanged finding.
    Caller holds / obtains the write lock and commits. Returns True when something new was recorded."""
    _begin(con)
    cur = flags(con)
    entry = {"summary": summary, "detail": detail or {}}
    old = cur.get(kind)
    if old and old.get("summary") == summary and old.get("detail") == entry["detail"]:
        return False
    entry["flagged_at"] = time.time()
    cur[kind] = entry
    _set_info(con, "integrity_flag", json.dumps(cur, sort_keys=True))
    con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                (time.time(), actor, f"integrity.{kind}_broken", None, json.dumps({"summary": summary, **(detail or {})})))
    seal(con)
    return True


# ---------------------------------------------------------------------------------------------- open check
def open_check(db_path: str, force: bool = False) -> dict | None:
    """Run once per process per case on open: seal pending rows, verify (full up to FULL_VERIFY_MAX_ROWS rows,
    else incremental from the checkpoint + random sample), advance the checkpoint, flag + audit any break.
    Never raises; returns the verification result (None when skipped)."""
    key = os.path.normcase(os.path.abspath(db_path))
    with _OPEN_LOCK:
        if key in _OPEN_DONE and not force:
            return None
        _OPEN_DONE.add(key)
    try:
        con = sqlite3.connect(db_path, timeout=10)
    except sqlite3.Error:
        return None
    try:
        con.execute("PRAGMA busy_timeout=10000")
        if not _has_table(con):
            return None
        ro = (_info(con, "read_only") or "").lower() in ("1", "true", "yes")
        if not ro:
            try:
                seal(con)
                con.commit()
            except sqlite3.Error as e:
                con.rollback()
                log.warning("audit chain: could not seal on open (%s)", e)
        n = con.execute("SELECT COUNT(*) FROM audit").fetchone()[0]
        res = verify(con, mode="full" if n <= FULL_VERIFY_MAX_ROWS else "quick")
        if ro:
            return res
        try:
            if res["status"] == "broken":
                b = res["breaks"][0]
                raise_flag(con, "audit_chain", f"Audit log hash chain broken at audit row {b['audit_id']}: {b['reason']}",
                           {"first_break": b, "breaks": len(res["breaks"]), "mode": res["mode"]})
            elif res["status"] == "ok" and res["head"]:
                _begin(con)
                _set_info(con, "audit_chain_checkpoint", json.dumps(
                    {"id": res["head"]["id"], "hash": res["head"]["hash"], "at": time.time(),
                     "count": con.execute("SELECT COUNT(*) FROM audit_chain WHERE audit_id<=?",
                                          (res["head"]["id"],)).fetchone()[0]}))
            _set_info(con, "audit_chain_last_verified", json.dumps(
                {"at": time.time(), "status": res["status"], "mode": res["mode"], "checked": res["checked"]}))
            con.commit()
        except sqlite3.Error as e:
            con.rollback()
            log.warning("audit chain: could not record the open check (%s)", e)
        return res
    except sqlite3.Error as e:
        log.warning("audit chain: open check skipped (%s)", e)
        return None
    finally:
        con.close()


# ---------------------------------------------------------------------------------------------- manifest anchors
PACK_HASH_BLOCK = 1 << 20


def _sha_range(path: str, start: int, end: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        f.seek(start)
        left = end - start
        while left > 0:
            b = f.read(min(PACK_HASH_BLOCK, left))
            if not b:
                break
            h.update(b)
            left -= len(b)
    return h.hexdigest()


def previous_manifest(case_path: str) -> dict:
    try:
        with open(os.path.join(case_path, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        return m if isinstance(m, dict) else {}
    except (OSError, ValueError):
        return {}


def pack_hashes(case_path: str, previous: dict | None = None) -> dict:
    """SHA-256 of every CAS pack file as a list of segments [start, end, sha256]. Packs are append-only, so only
    bytes appended since the previous manifest are hashed; earlier segments are carried over from it (and are
    re-checked by the integrity check). A pack that shrank or whose recorded size no longer fits restarts."""
    store = os.path.join(case_path, "store")
    prev = (previous or {}).get("pack_hashes") or {}
    out = {}
    if not os.path.isdir(store):
        return out
    for f in sorted(os.listdir(store)):
        if not (f.startswith("pack-") and f.endswith(".dat")):
            continue
        p = os.path.join(store, f)
        size = os.path.getsize(p)
        segs = []
        old = prev.get(f) or {}
        oseg = old.get("segments") if isinstance(old, dict) else None
        if isinstance(oseg, list) and oseg and all(isinstance(s, list) and len(s) == 3 for s in oseg):
            covered = oseg[-1][1]
            if oseg[0][0] == 0 and covered <= size:
                segs = [list(s) for s in oseg]
        start = segs[-1][1] if segs else 0
        if size > start or not segs:
            segs.append([start, size, _sha_range(p, start, size)])
        out[f] = {"size": size, "segments": segs}
    return out


def manifest_anchors(case) -> dict:
    """Extra manifest.json fields: version build info, audit chain head, pack segment hashes."""
    from .version import describe
    if not case.db.in_transaction:
        try:
            seal(case.db)
            case.db.commit()
        except sqlite3.Error:
            try:
                case.db.rollback()
            except sqlite3.Error:
                pass
    b = describe()
    return {"build": {k: b.get(k) for k in ("semver", "full_version", "git_sha", "git_dirty", "build_date")},
            "audit_chain": anchor(case.db),
            "pack_hashes": pack_hashes(case.path, previous_manifest(case.path)),
            "pack_hash_note": "SHA-256 per appended segment [start, end, sha256]; packs are append-only."}


# ---------------------------------------------------------------------------------------------- reports
def report_statement(con, as_of: float | None = None) -> dict:
    """Audit chain head + integrity status for the method / provenance section of generated reports.
    as_of = report generation time: the head is the last sealed row recorded at or before it, so re-rendering the
    same report later gives the same statement while the chain is intact. Read-only (quick check); never raises."""
    try:
        v = verify(con, mode="quick")
        a = anchor(con)
        fl = flags(con)
        if as_of is not None and a.get("chain_id"):
            r = con.execute("SELECT c.audit_id, c.row_hash FROM audit_chain c JOIN audit x ON x.id=c.audit_id "
                            "WHERE x.at <= ? ORDER BY c.audit_id DESC LIMIT 1", (float(as_of),)).fetchone()
            a = dict(a, head_id=r[0] if r else None, head_hash=r[1] if r else None)
    except sqlite3.Error as e:
        return {"status": "unavailable", "text": f"Audit log chain could not be read ({e})."}
    if v["status"] == "not_started":
        text = "The case audit log is not hash-chained yet (case not opened read-write by version 1.0.0 or later)."
    else:
        head = (f"row {a.get('head_id')}, {a.get('head_hash')}" if a.get("head_id") is not None
                else "no audit row recorded before this time")
        text = (f"Audit log SHA-256 hash chain {'verified' if v['status'] == 'ok' else 'BROKEN'} "
                f"({v['mode']} check); chain head at report generation: {head}")
        if fl:
            text += "; integrity flags: " + "; ".join(f.get("summary") or k for k, f in sorted(fl.items()))
        text += "."
    return {"status": v["status"], "mode": v["mode"], "head_id": a.get("head_id"), "head_hash": a.get("head_hash"),
            "chain_id": a.get("chain_id"), "flags": sorted(fl), "text": text}
