"""Finalise phase (parent process, SQL-heavy): dedup, email threading,
near-duplicates, keyword lists, statistics."""
from __future__ import annotations

import json
import re
import time

_SUBJ_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|wg|sv|vs|tr|r|antw|rif|enc)\s*(\[\d+\])?\s*[:：]\s*)+", re.I)


def norm_subject(s: str | None) -> str:
    if not s:
        return ""
    s = _SUBJ_PREFIX.sub("", s)
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def finalise(ing) -> dict:
    db = ing.db
    stats = {}
    t = time.monotonic()
    steps = ["dedup", "threads", "near-dups", "keywords", "optimise"]
    ing.total = len(steps)

    prof = getattr(ing, "prof", None)   # per-step timing (analyser/ingest/speed.py)
    last = [None, time.monotonic()]

    def step(i, msg):
        now = time.monotonic()
        if prof is not None and last[0]:
            prof.step(last[0], now - last[1])
        last[0], last[1] = (steps[i] if i < len(steps) else None), now
        ing.done = i
        ing.progress(force=True, message=msg)
        ing.commit(force=True)

    step(0, "deduplicating")
    stats.update(dedup(db))
    step(1, "threading emails")
    stats["threads"] = thread_emails(db)
    step(2, "near-duplicates")
    stats["near_dup_items"] = near_dups(db)
    step(3, "keyword lists")
    stats["keyword_hits"] = run_keywords(ing)
    if prof is not None and last[0]:   # hooks are timed one by one below
        prof.step(last[0], time.monotonic() - last[1])
        last[0] = None
    # feature hooks (hash-set matching, automation rules ...) - docs/FEATURES_B1.md
    try:
        from analyser.features import finalise_hooks
        from .targeted import allowed_hook
        for hook in finalise_hooks():
            name = f"{hook.__module__.rsplit('.', 1)[-1]}"
            if not allowed_hook(ing, name):   # targeted processing: only the modules' features + mandatory steps
                stats.setdefault("targeted_skipped_hooks", []).append(name)
                continue
            ing.progress(force=True, message=f"running {name}")
            t_hook = time.monotonic()
            try:
                r = hook(ing.case, ing.actor)
                db.commit()
                if r:
                    stats[name] = r
            except Exception as e:  # a feature must never break ingest; record it
                db.rollback()
                stats[name] = {"error": f"{type(e).__name__}: {e}"}
                ing.case.audit("ingest.hook_failed", actor=ing.actor, target=name, detail={"error": str(e)[:500]})
            if prof is not None:
                prof.step(f"hook:{name}", time.monotonic() - t_hook)
    except Exception:  # noqa: BLE001
        pass
    try:   # targeted processing bookkeeping / "Process fully" completion (analyser/ingest/targeted.py)
        from .targeted import after_finalise
        after_finalise(ing, stats)
        db.commit()
    except Exception as e:  # noqa: BLE001
        stats["targeted_error"] = f"{type(e).__name__}: {e}"
    step(4, "optimising index")
    try:
        db.commit()
        n_fts = db.execute("SELECT COUNT(*) FROM items").fetchone()[0]
        if n_fts < 300_000:
            db.execute("INSERT INTO fts_items(fts_items) VALUES('optimize')")
            db.execute("INSERT INTO fts_artifacts(fts_artifacts) VALUES('optimize')")
        db.execute("ANALYZE")
        db.execute("PRAGMA optimize")
        db.commit()
    except Exception:
        pass
    step(5, "finalised")
    stats["finalise_seconds"] = round(time.monotonic() - t, 2)
    return stats


def dedup(db) -> dict:
    """Exact duplicates across the whole case: first occurrence = lowest id."""
    db.execute("UPDATE items SET is_duplicate=0, dup_of=NULL WHERE is_duplicate<>0 OR dup_of IS NOT NULL")
    db.execute("""
        WITH f AS (SELECT sha256, MIN(id) AS first FROM items
                   WHERE sha256 IS NOT NULL AND is_dir=0 GROUP BY sha256 HAVING COUNT(*) > 1)
        UPDATE items SET is_duplicate=1, dup_of=f.first
        FROM f WHERE items.sha256=f.sha256 AND items.id<>f.first AND items.is_dir=0""")
    # Same message in different formats (mbox member vs loose .eml): emails.msg_hash
    db.execute("""
        WITH f AS (SELECT msg_hash, MIN(item_id) AS first FROM emails
                   WHERE msg_hash IS NOT NULL AND msg_hash<>'' GROUP BY msg_hash HAVING COUNT(*) > 1)
        UPDATE items SET is_duplicate=1, dup_of=f.first
        FROM emails e JOIN f ON e.msg_hash=f.msg_hash
        WHERE items.id=e.item_id AND items.id<>f.first AND items.is_duplicate=0""")
    n = db.execute("SELECT COUNT(*) FROM items WHERE is_duplicate=1").fetchone()[0]
    return {"duplicates": n}


class _UF:
    def __init__(self):
        self.p = {}

    def find(self, x):
        p = self.p
        p.setdefault(x, x)
        root = x
        while p[root] != root:
            root = p[root]
        while p[x] != root:
            p[x], x = root, p[x]
        return root

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.p[rb] = ra
            else:
                self.p[ra] = rb


_MID = re.compile(r"<[^<>\s]+>")


def _ids(s: str | None) -> list[str]:
    if not s:
        return []
    found = _MID.findall(s)
    if found:
        return [x.lower() for x in found]
    return [x.strip().lower() for x in s.split() if x.strip()]


def thread_emails(db) -> int:
    """thread_id via Message-ID / In-Reply-To / References (union-find),
    fallback: normalised subject + overlapping participants. thread_id = min item_id of the thread."""
    rows = db.execute("SELECT item_id, message_id, in_reply_to, refs, subject, from_addr, to_addrs, cc_addrs "
                      "FROM emails").fetchall()
    if not rows:
        return 0
    uf = _UF()
    by_mid: dict[str, int] = {}
    for r in rows:
        uf.find(r[0])
        for m in _ids(r[1]):
            if m in by_mid:
                uf.union(r[0], by_mid[m])  # same message twice (duplicates)
            else:
                by_mid[m] = r[0]
    # Messages referenced but absent are joined through a virtual node keyed by the id string.
    virt: dict[str, int] = {}
    vnext = -1
    for r in rows:
        refs = _ids(r[2]) + _ids(r[3])
        for m in refs:
            if m in by_mid:
                uf.union(r[0], by_mid[m])
            else:
                if m not in virt:
                    virt[m] = vnext
                    vnext -= 1
                uf.union(r[0], virt[m])
    # fallback: same normalised subject and shared participant
    by_subj: dict[str, list] = {}
    for r in rows:
        ns = norm_subject(r[4])
        if not ns:
            continue
        parts = set()
        if r[5]:
            parts.add(r[5].lower())
        for col in (r[6], r[7]):
            parts.update(_addr_list(col))
        by_subj.setdefault(ns, []).append((r[0], parts))
    for ns, lst in by_subj.items():
        if len(lst) < 2:
            continue
        owner: dict[str, int] = {}
        for iid, parts in lst:
            for p in parts:
                if p in owner:
                    uf.union(iid, owner[p])
                else:
                    owner[p] = iid
    # thread id = smallest real item id in the component
    comp_min: dict[int, int] = {}
    for r in rows:
        root = uf.find(r[0])
        if root not in comp_min or r[0] < comp_min[root]:
            comp_min[root] = r[0]
    db.executemany("UPDATE emails SET thread_id=? WHERE item_id=?",
                   [(comp_min[uf.find(r[0])], r[0]) for r in rows])
    return len(set(comp_min.values()))


def _addr_list(v) -> list[str]:
    if not v:
        return []
    try:
        x = json.loads(v)
        if isinstance(x, list):
            return [str(a).lower() for a in x if a]
    except Exception:
        pass
    return [a.strip().lower() for a in re.split(r"[;,]", str(v)) if a.strip()]


def near_dups(db) -> int:
    try:
        from analyser.extract.simhash import group_near_duplicates
    except Exception:
        return 0
    rows = [(r[0], r[1]) for r in db.execute(
        "SELECT id, simhash FROM items WHERE simhash IS NOT NULL AND simhash<>'' AND is_duplicate=0")]
    db.execute("UPDATE items SET near_dup_group=NULL WHERE near_dup_group IS NOT NULL")
    if len(rows) < 2:
        return 0
    groups = group_near_duplicates(rows)
    db.executemany("UPDATE items SET near_dup_group=? WHERE id=?", [(g, i) for i, g in groups.items()])
    return len(groups)


def run_keywords(ing) -> int:
    db = ing.db
    kws = [dict(id=r[0], term=r[1], is_regex=bool(r[2]), case_sensitive=bool(r[3]))
           for r in db.execute("SELECT id, term, is_regex, case_sensitive FROM keywords")]
    if not kws or ing.first_item_id is None:
        return 0
    from analyser.extract.keywords import Matcher
    m = Matcher(kws)
    lo = ing.first_item_id
    hi = db.execute("SELECT MAX(id) FROM items WHERE evidence_id=?", (ing.ev_id,)).fetchone()[0]
    n = 0
    batch = []
    cur = db.cursor()  # separate cursor: we write while iterating in chunks
    last = lo - 1
    while True:
        rows = cur.execute("SELECT rowid, name, content FROM fts_items WHERE rowid>? AND rowid<=? ORDER BY rowid "
                           "LIMIT 500", (last, hi)).fetchall()
        if not rows:
            break
        for rid, name, content in rows:
            last = rid
            # same text as the keyword-list job (analyser/api/jobs.py): file name + extracted text,
            # so counts are identical whichever way a list is run
            text = (name or "") + "\n" + (content or "")
            for kid, count, snip in m.scan(text):
                batch.append((kid, rid, count, snip))
        if batch:
            db.executemany("INSERT OR REPLACE INTO keyword_hits(keyword_id, item_id, count, snippet) "
                           "VALUES (?,?,?,?)", batch)
            n += len(batch)
            batch = []
        ing.commit()
    return n
