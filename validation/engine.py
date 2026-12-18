"""Validation suite engine (docs/validation/validation-plan.md). Used by tools/validate.py and the Court readiness
page (analyser/features/court.py). Loaded by file path (this folder is not an installed package).

Suites (test-case id prefixes):
  DS  demo dataset   - the fictional demo data set is generated, walked by an INDEPENDENT reference
                       (demo/verify_demo_data.py: stdlib zip/tar/gzip/email + py7zr/openpyxl/pypdf, no analyser code)
                       and processed by the tool; results are compared with the reference and with the reviewed
                       baseline in validation/datasets/demo/ground_truth.json.
  FC  format corpus  - tests/corpus (211 files, provenance in manifest.json) processed by the tool; each file's
                       support level must reach the `min` recorded in tests/corpus/expected.json.
  DT  determinism    - the same source is processed twice (different worker counts); item / hash / text / entity /
                       e-mail thread / keyword-hit sets must be identical; byte identity of case files is reported.
  IN  integrity      - audit hash chain verifies, every stored native re-hashes to its SHA-256, the tamper test
                       (a modified audit row is detected) passes, evidence manifests recompute.

Each test case: {id, suite, title, requirement, method, expected, actual, result PASS|FAIL|SKIP|INFO, source,
notes}. `source` says where the expected value comes from: independent (reference implementation), planted
(values written into the data set by its generator), corpus-expected (tests/corpus/expected.json), baseline
(earlier reviewed run of this tool - a regression check, not an independent proof), property (must hold by design).
"""
from __future__ import annotations

import collections
import hashlib
import importlib.util
import json
import os
import platform
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VAL_DIR = os.path.join(ROOT, "validation")
DEMO_GT = os.path.join(VAL_DIR, "datasets", "demo", "ground_truth.json")
DEMO_PASSWORDS = ["Harbour2024!"]
DEMO_KEYWORDS = os.path.join(ROOT, "demo", "keywords_operation_silver_harbour.txt")
ALL_SUITES = ("demo", "corpus", "determinism", "integrity", "images")
OCR_DEPENDENT = {"files/other/testOCR.pdf"}

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


# ------------------------------------------------------------------------------------------------ utilities
class Ctx:
    def __init__(self, work: str, ocr: bool, progress=None, workers: int | None = None):
        self.work = work
        self.ocr = ocr
        self.workers = workers
        self.cases: list[dict] = []
        self.progress = progress or (lambda phase, msg: None)
        self.log: list[str] = []

    def say(self, phase: str, msg: str):
        self.log.append(f"{time.strftime('%H:%M:%S')} [{phase}] {msg}")
        self.progress(phase, msg)


def _env() -> dict:
    return dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))


def _cli(*args: str) -> str:
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       env=_env(), timeout=6 * 3600)
    if r.returncode != 0:
        raise RuntimeError(f"analyser {' '.join(args[:1])} failed (exit {r.returncode}): {r.stderr[-1500:]}")
    return r.stdout


def tc(cases: list, id_, suite, title, requirement, method, expected, actual, ok, source, notes=""):
    result = ok if isinstance(ok, str) else ("PASS" if ok else "FAIL")
    cases.append({"id": id_, "suite": suite, "title": title, "requirement": requirement, "method": method,
                  "expected": expected, "actual": actual, "result": result, "source": source, "notes": notes})


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load_keywords(path: str = DEMO_KEYWORDS) -> list[dict]:
    out = []
    with open(path, encoding="utf-8") as f:
        for ln in f:
            t = ln.strip()
            if not t or t.startswith("#"):
                continue
            if len(t) > 2 and t.startswith("/") and t.endswith("/"):
                out.append({"term": t[1:-1], "is_regex": True, "case_sensitive": False, "label": t})
            else:
                out.append({"term": t, "is_regex": False, "case_sensitive": False, "label": t})
    return out


# ------------------------------------------------------------------------------------------------ processing
def process(ctx: Ctx, name: str, sources: list[tuple[str, str]], passwords=(), workers: int | None = None) -> str:
    """Create a case and process each (path, label) exactly as the application does: evidence row + ingest job in
    this process, the job itself in a separate process (analyser.runtime.ingest_command - `python -m analyser
    ingest-job` from source, `<exe> --ingest-job` in a frozen build). Returns the case folder path."""
    from analyser import runtime
    from analyser.core.case import Case
    from analyser.ingest import add_evidence
    ws = os.path.join(ctx.work, "ws-" + name)
    os.makedirs(ws, exist_ok=True)
    case = Case.create(ws, f"Validation {name}", examiner="validation")
    path = case.path
    case.close()
    for src, label in sources:
        opts = {"store_natives": True, "passwords": list(passwords), "ocr": bool(ctx.ocr)}
        if workers or ctx.workers:
            opts["workers"] = workers or ctx.workers
        c = Case(path)
        try:
            _ev, job = add_evidence(c, os.path.abspath(src), label, None, opts, actor="validation")
        finally:
            c.close()
        t0 = time.time()
        r = subprocess.run(runtime.ingest_command(path, job), cwd=ROOT, capture_output=True, text=True,
                           env=runtime.child_env() if runtime.is_frozen() else _env(), timeout=6 * 3600)
        if r.returncode != 0:
            raise RuntimeError(f"ingest of {label} failed (exit {r.returncode}): {(r.stderr or r.stdout)[-1500:]}")
        ctx.say("process", f"{name}: ingested {label} in {time.time() - t0:.1f}s")
    con = sqlite3.connect(os.path.join(path, "case.db"))
    try:
        bad = con.execute("SELECT label, status FROM evidence WHERE status != 'done'").fetchall()
        msgs = [r[0] for r in con.execute("SELECT message FROM jobs WHERE kind='ingest' AND status='failed'")]
    finally:
        con.close()
    if bad:
        raise RuntimeError(f"processing did not complete for {', '.join(f'{l} ({s})' for l, s in bad)}: "
                           + "; ".join(m[:300] for m in msgs if m))
    ctx.cases.append({"name": name, "path": path})
    return path


def run_keywords(case_path: str, keywords: list[dict]) -> dict:
    """Run the tool's keyword engine (the same job the UI starts) -> {label: (items, total hits)}."""
    from analyser.api import jobs
    from analyser.core.case import Case
    c = Case(case_path)
    try:
        lid = c.db.execute("INSERT INTO keyword_lists(name, created_at) VALUES (?,?)",
                           ("validation", time.time())).lastrowid
        ids = {}
        for k in keywords:
            ids[c.db.execute("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (?,?,?,?)",
                             (lid, k["term"], int(k["is_regex"]), int(k["case_sensitive"]))).lastrowid] = k["label"]
        c.db.commit()
        job = c.job_create("keywords", {"list_id": lid})
    finally:
        c.close()
    jobs.run_keywords(case_path, job, lid)
    con = sqlite3.connect(os.path.join(case_path, "case.db"))
    try:
        st = con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
        if st[0] != "done":
            raise RuntimeError(f"keyword job {st[0]}: {st[1]}")
        out = {lbl: [0, 0] for lbl in ids.values()}
        for kid, n, total in con.execute("SELECT keyword_id, COUNT(*), SUM(count) FROM keyword_hits GROUP BY keyword_id"):
            if kid in ids:
                out[ids[kid]] = [n, total or 0]
        return out
    finally:
        con.close()


def snapshot(case_path: str) -> dict:
    """Content sets used for comparisons (independent of row ids and timestamps)."""
    con = sqlite3.connect(os.path.join(case_path, "case.db"))
    try:
        vp = {i: v for i, v in con.execute("SELECT id, vpath FROM items")}
        items = sorted((r[0], r[1] or "", r[2], r[3] or "", r[4] or "", r[5] or "", r[6]) for r in con.execute(
            "SELECT vpath, sha256, size, category, status, mime, is_dir FROM items"))
        text = {}
        try:
            for rowid, content in con.execute("SELECT rowid, content FROM fts_items"):
                if rowid in vp:
                    text[vp[rowid]] = hashlib.sha256((content or "").encode("utf-8")).hexdigest()
        except sqlite3.Error:
            pass
        ents = sorted(con.execute("SELECT type, value FROM entities").fetchall())
        ent_hits = sorted((t, v, vp.get(i, "?"), n) for t, v, i, n in con.execute(
            "SELECT e.type, e.value, h.item_id, h.count FROM entity_hits h JOIN entities e ON e.id=h.entity_id"))
        threads = collections.defaultdict(list)
        emails = []
        for iid, mid, tid, subj in con.execute("SELECT item_id, message_id, thread_id, subject FROM emails"):
            emails.append((vp.get(iid, "?"), mid or "", subj or ""))
            threads[tid].append(vp.get(iid, "?"))
        blobs = sorted(r[0] for r in con.execute("SELECT sha256 FROM blobs"))
        kw = []
        try:
            kw = sorted((t, vp.get(i, "?"), n) for t, i, n in con.execute(
                "SELECT k.term, h.item_id, h.count FROM keyword_hits h JOIN keywords k ON k.id=h.keyword_id"))
        except sqlite3.Error:
            pass
        return {"items": items, "text": text, "entities": ents, "entity_hits": ent_hits, "emails": sorted(emails),
                "threads": sorted(sorted(v) for v in threads.values() if v), "blobs": blobs, "keyword_hits": kw,
                "evidence": sorted(r for r in con.execute("SELECT label, item_count, manifest_sha256 FROM evidence"))}
    finally:
        con.close()


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------------------------------------ reference walk
def reference_walk(root: str) -> dict:
    """Independent reference (demo/verify_demo_data.py Checker): hashes of every file and nested member, e-mails
    parsed, IBANs / card numbers found by its own regexes. Returns plain data."""
    from demo import verify_demo_data as V
    c = V.Checker()
    top = {}
    for r, _, fs in os.walk(root):
        for fn in fs:
            full = os.path.join(r, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            data = open(full, "rb").read()
            top[rel] = {"sha256": hashlib.sha256(data).hexdigest(), "md5": hashlib.md5(data).hexdigest(),
                        "size": len(data)}
            if fn in ("History", "places.sqlite") or fn.endswith(".exe"):
                c.hashes[top[rel]["sha256"]].append(rel)
                continue
            c.item(fn, data, rel)
    nested = {}
    for sha, wheres in c.hashes.items():
        for w in wheres:
            if "!/" in w:
                nested.setdefault(w, sha)
    return {"files": top, "nested": nested, "emails": c.counts.get("email parsed", 0),
            "ibans": sorted(c.ibans), "cards": sorted(c.cards), "problems": list(c.problems),
            "expected_traps": list(c.expected)}


# ------------------------------------------------------------------------------------------------ suites
def suite_demo(ctx: Ctx, cases: list, demo_dir: str | None = None, keep_case: bool = False) -> str | None:
    from demo import story as S
    gt = {}
    if os.path.exists(DEMO_GT):
        with open(DEMO_GT, encoding="utf-8") as f:
            gt = json.load(f)
    if not demo_dir:
        demo_dir = os.path.join(ctx.work, "demo_data")
        ctx.say("demo", "generating the demo data set")
        from demo.make_demo_data import generate
        generate(demo_dir, 1)
    ref = reference_walk(demo_dir)
    ctx.say("demo", f"reference walk: {len(ref['files'])} files, {len(ref['nested'])} nested members")
    tops = sorted(d for d in os.listdir(demo_dir) if os.path.isdir(os.path.join(demo_dir, d)))
    loose = sorted(f for f in os.listdir(demo_dir) if os.path.isfile(os.path.join(demo_dir, f)))
    sources = [(os.path.join(demo_dir, d), d) for d in tops]
    case_path = process(ctx, "demo", sources, DEMO_PASSWORDS)
    con = sqlite3.connect(os.path.join(case_path, "case.db"))
    try:
        labels = {i: l for i, l in con.execute("SELECT id, label FROM evidence")}
        tool_top = {}
        for ev, vpath, sha, md5, size in con.execute(
                "SELECT evidence_id, vpath, sha256, md5, size FROM items WHERE archive_depth=0 AND is_dir=0"):
            tool_top[labels[ev] + "/" + vpath.split(":/", 1)[1]] = (sha, md5, size)
        exp_top = {k: v for k, v in ref["files"].items() if k not in loose}
        missing = sorted(set(exp_top) - set(tool_top))
        extra = sorted(set(tool_top) - set(exp_top))
        tc(cases, "DS-01", "demo", "Every source file is processed", "R1 completeness",
           "Compare the list of files on disk (os.walk) with depth-0 items of the case",
           f"{len(exp_top)} files", f"{len(tool_top)} items; missing {len(missing)}, unexpected {len(extra)}",
           not missing and not extra, "independent", "; ".join((missing + extra)[:10]))
        bad = [k for k, v in exp_top.items() if k in tool_top and tool_top[k][0] != v["sha256"]]
        bad_md5 = [k for k, v in exp_top.items() if k in tool_top and tool_top[k][1] and tool_top[k][1] != v["md5"]]
        bad_size = [k for k, v in exp_top.items() if k in tool_top and tool_top[k][2] != v["size"]]
        tc(cases, "DS-02", "demo", "SHA-256, MD5 and size of every source file", "R2 hash accuracy",
           "Python hashlib over the original bytes vs the values recorded by the tool",
           f"{len(exp_top)} matching SHA-256/MD5/size", f"SHA-256 mismatches {len(bad)}, MD5 {len(bad_md5)}, "
           f"size {len(bad_size)}", not (bad or bad_md5 or bad_size), "independent", "; ".join((bad + bad_md5)[:10]))
        tool_sha = {r[0] for r in con.execute("SELECT sha256 FROM items WHERE archive_depth>0 AND sha256 IS NOT NULL")}
        members = dict(ref["nested"])
        miss = sorted(w for w, s in members.items() if s not in tool_sha)
        tc(cases, "DS-03", "demo", "Hash of every member extracted from archives and e-mails", "R2 hash accuracy",
           "Reference unpacks zip / 7z / tar / gz / e-mail attachments with independent libraries; every member's "
           "SHA-256 must appear among the tool's nested items", f"{len(members)} member hashes found",
           f"{len(members) - len(miss)} found, {len(miss)} not found", not miss, "independent",
           "; ".join(miss[:10]))
        # entities
        ent = collections.defaultdict(set)
        for t, v in con.execute("SELECT type, value FROM entities"):
            ent[t].add(v)
        planted = {"iban": sorted({S.IBAN_MERIDIAN, S.IBAN_NORTHGATE, S.IBAN_BALTIC, S.IBAN_KESTREL,
                                   S.IBAN_HARBOURLINE, S.IBAN_SAM_PERSONAL}),
                   "card": sorted({S.CARD_RAVI.replace(" ", ""), S.CARD_LAURA.replace(" ", ""),
                                   S.CARD_SAM.replace(" ", "")}),
                   "btc": sorted({S.BTC_RAVI, S.BTC_DOCTOR, S.BTC_OTC}), "eth": sorted({S.ETH_RAVI, S.ETH_DOCTOR})}
        for i, (t, vals) in enumerate(sorted(planted.items()), 1):
            got = {_norm_entity(t, v) for v in ent.get(t, set())}
            want = {_norm_entity(t, v) for v in vals}
            miss_e = sorted(want - got)
            src = "planted"
            if t in ("iban", "card"):
                indep = {_norm_entity(t, v) for v in ref["ibans" if t == "iban" else "cards"]}
                want_note = f"reference regex found {len(indep)}; "
            else:
                want_note = ""
            tc(cases, f"DS-04.{i}", "demo", f"Planted {t.upper()} values are extracted", "R3 entity extraction",
               "Values written into the data set by its generator (demo/story.py) must appear as entities",
               f"{len(want)} values", f"{len(want) - len(miss_e)} found; tool total {len(got)}", not miss_e, src,
               want_note + ("missing: " + ", ".join(miss_e) if miss_e else ""))
        if gt.get("entities"):
            for t in sorted(gt["entities"]):
                want = set(gt["entities"][t])
                got = ent.get(t, set())
                tc(cases, f"DS-04.b-{t}", "demo", f"{t} entities equal the reviewed baseline", "R3 entity extraction",
                   "Set comparison with validation/datasets/demo/ground_truth.json", f"{len(want)} values",
                   f"{len(got)} values; missing {len(want - got)}, new {len(got - want)}", want == got, "baseline",
                   _diff_note(want, got))
        n_email = con.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
        n_threads = con.execute("SELECT COUNT(DISTINCT thread_id) FROM emails WHERE thread_id IS NOT NULL").fetchone()[0]
        exp_e = gt.get("emails", {}).get("count")
        tc(cases, "DS-05", "demo", "E-mail count", "R4 e-mail parsing",
           "Messages recorded by the tool vs reference parser (eml, mbox, zip/7z contents, attachments) and baseline",
           f"reference parser {ref['emails']}; baseline {exp_e if exp_e is not None else 'n/a'}", str(n_email),
           (n_email == exp_e) if exp_e is not None else "INFO", "independent + baseline",
           f"The reference parser does not open the Thunderbird / PST / MSG stores, so its count ({ref['emails']}) "
           "is a lower bound" + ("" if n_email >= ref["emails"] else " - BELOW the lower bound"))
        if n_email < ref["emails"]:
            cases[-1]["result"] = "FAIL"
        exp_t = gt.get("emails", {}).get("threads")
        tc(cases, "DS-06", "demo", "E-mail thread count", "R4 e-mail parsing", "Distinct conversation ids",
           str(exp_t if exp_t is not None else "n/a"), str(n_threads),
           (n_threads == exp_t) if exp_t is not None else "INFO", "baseline")
        cats = dict(con.execute("SELECT category, COUNT(*) FROM items WHERE is_dir=0 GROUP BY category").fetchall())
        if gt.get("category_counts"):
            tc(cases, "DS-07", "demo", "Item counts per category", "R5 classification",
               "Per-category counts vs baseline", json.dumps(gt["category_counts"], sort_keys=True),
               json.dumps(cats, sort_keys=True), cats == gt["category_counts"], "baseline",
               _diff_note(set(gt["category_counts"].items()), set(cats.items())))
        sts = dict(con.execute("SELECT status, COUNT(*) FROM items GROUP BY status").fetchall())
        trap_ok = sts.get("encrypted", 0) >= 1 and sts.get("corrupt", 0) >= 1
        tc(cases, "DS-08", "demo", "Encrypted / corrupt containers are reported, not skipped", "R6 error reporting",
           "The data set contains an unknown-password 7z and a corrupt zip (reference: "
           + "; ".join(ref["expected_traps"]) + ")", "status encrypted >= 1 and corrupt >= 1",
           json.dumps(sts, sort_keys=True), trap_ok, "planted")
    finally:
        con.close()
    kws = load_keywords()
    hits = run_keywords(case_path, kws)
    ctx.keyword_lists = [kws]
    exp_k = gt.get("keyword_hits") or {}
    diffs = [f"{k}: expected {exp_k.get(k)} got {hits.get(k)}" for k in sorted(set(exp_k) | set(hits))
             if exp_k and list(exp_k.get(k) or []) != list(hits.get(k) or [])]
    tc(cases, "DS-09", "demo", f"Keyword hits for the fixed list ({len(kws)} terms)", "R7 search",
       "Tool keyword engine (same job as the UI) - items and total hits per term vs baseline",
       f"{len(exp_k)} terms as in baseline" if exp_k else "baseline not recorded",
       f"{sum(1 for v in hits.values() if v[0])} terms with hits", (not diffs) if exp_k else "INFO", "baseline",
       "; ".join(diffs[:12]))
    ctx.demo_actual = {"category_counts": cats, "emails": {"count": n_email, "threads": n_threads},
                       "entities": {t: sorted(ent.get(t, set())) for t in ("iban", "card", "btc", "eth", "phone")},
                       "keyword_hits": hits, "statuses": sts}
    ctx.demo_case = case_path
    ctx.demo_dir = demo_dir
    ctx.demo_sources = sources
    return case_path


def _norm_entity(t: str, v: str) -> str:
    v = str(v).strip()
    if t in ("iban", "card"):
        return v.replace(" ", "").replace("-", "").upper()
    if t == "eth":
        return v.lower()
    return v


def _diff_note(want: set, got: set) -> str:
    a, b = sorted(map(str, want - got)), sorted(map(str, got - want))
    out = []
    if a:
        out.append("missing: " + ", ".join(a[:8]) + (" ..." if len(a) > 8 else ""))
    if b:
        out.append("new: " + ", ".join(b[:8]) + (" ..." if len(b) > 8 else ""))
    return "; ".join(out)


def suite_corpus(ctx: Ctx, cases: list, only: str | None = None):
    tools = os.path.join(ROOT, "tools", "coverage_report.py")
    if not os.path.exists(tools):
        tc(cases, "FC-00", "corpus", "Format corpus", "R8 format support", "tools/coverage_report.py", "present",
           "not present in this installation", "SKIP", "corpus-expected")
        return
    spec = importlib.util.spec_from_file_location("ca_coverage_report", tools)
    cr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cr)
    from analyser import runtime
    if runtime.is_frozen():          # no `python -m analyser` in a frozen build: same steps through process()
        cr._cli = _corpus_cli(ctx)
    exp = cr.load_expected()
    ctx.say("corpus", "processing tests/corpus")
    rep = cr.run(ocr=ctx.ocr, only=only)
    order = cr.LEVELS
    n = 0
    for r in rep["rows"]:
        n += 1
        e = exp.get(r["path"], {})
        mn = e.get("min")
        if mn is None:
            ok = "INFO"
        elif r["path"] in OCR_DEPENDENT and not ctx.ocr:
            ok = "SKIP"
        else:
            ok = order.index(r["level"]) >= order.index(mn)
        tc(cases, f"FC-{n:03d}", "corpus", f"{r['path'].split('/', 1)[1]} ({r['format']})", "R8 format support",
           "Ingest + viewer render; support level per tools/coverage_report.py", f">= {mn}", r["level"], ok,
           "corpus-expected", r.get("level_why") or "")


def _corpus_cli(ctx: Ctx):
    """Stand-in for tools/coverage_report._cli (create-case / ingest) that works in a frozen build."""
    state = {}

    def cli(*args: str) -> str:
        a = list(args)
        opt = lambda k: a[a.index(k) + 1] if k in a else None  # noqa: E731
        if a[0] == "create-case":
            from analyser.core.case import Case
            c = Case.create(opt("--workspace"), opt("--name"), examiner=opt("--examiner") or "")
            state["path"] = c.path
            c.close()
            return c.id + "\n"
        if a[0] == "ingest":
            from analyser import runtime
            from analyser.core.case import Case
            from analyser.ingest import add_evidence
            pw = [a[i + 1] for i, x in enumerate(a) if x == "--password"]
            c = Case(state["path"])
            try:
                _ev, job = add_evidence(c, opt("--path"), opt("--label") or "corpus", None,
                                        {"passwords": pw, "ocr": "--no-ocr" not in a}, actor="validation")
            finally:
                c.close()
            subprocess.run(runtime.ingest_command(state["path"], job), check=True, capture_output=True,
                           env=runtime.child_env(), timeout=6 * 3600)
            return ""
        raise RuntimeError(f"unsupported command in a frozen build: {a[0]}")
    return cli


def suite_determinism(ctx: Ctx, cases: list, sources: list[tuple[str, str]] | None = None, passwords=(),
                      first_case: str | None = None):
    if not sources:
        tc(cases, "DT-00", "determinism", "Repeatability", "R9 repeatability", "-", "-", "no data set", "SKIP",
           "property")
        return
    a = first_case or process(ctx, "repeat-a", sources, passwords)
    b = process(ctx, "repeat-b", sources, passwords, workers=2)
    for kws in getattr(ctx, "keyword_lists", []):      # same keyword lists as were run on the first case
        run_keywords(b, kws)
    sa, sb = snapshot(a), snapshot(b)
    checks = [("items", "Item set (virtual path, SHA-256, size, category, status, MIME)"),
              ("blobs", "Stored content (set of SHA-256 in the content store)"),
              ("text", "Extracted text (SHA-256 of the text of every item)"),
              ("entities", "Entity set"), ("entity_hits", "Entity occurrences per item"),
              ("emails", "E-mail set (message id, subject)"), ("threads", "E-mail thread grouping"),
              ("evidence", "Evidence source manifest hashes")]
    for i, (k, title) in enumerate(checks, 1):
        tc(cases, f"DT-{i:02d}", "determinism", title, "R9 repeatability",
           "Process the same source twice (default workers, then 2 workers) and compare",
           f"identical (digest {digest(sa[k])[:16]})", f"digest {digest(sb[k])[:16]}; {len(sb[k])} entries",
           sa[k] == sb[k], "property", "" if sa[k] == sb[k] else _diff_note(set(map(str, sa[k])), set(map(str, sb[k]))))
    if sa["keyword_hits"] or sb["keyword_hits"]:
        tc(cases, "DT-09", "determinism", "Keyword hits", "R9 repeatability", "compare", "identical",
           "identical" if sa["keyword_hits"] == sb["keyword_hits"] else "different",
           sa["keyword_hits"] == sb["keyword_hits"], "property")
    same_db = sha_file(os.path.join(a, "case.db")) == sha_file(os.path.join(b, "case.db"))
    pa = {f: sha_file(os.path.join(a, "store", f)) for f in os.listdir(os.path.join(a, "store")) if f.endswith(".dat")}
    pb = {f: sha_file(os.path.join(b, "store", f)) for f in os.listdir(os.path.join(b, "store")) if f.endswith(".dat")}
    tc(cases, "DT-10", "determinism", "Byte identity of the case files (informational)", "R9 repeatability",
       "SHA-256 of case.db and of each content-store pack", "reported",
       f"case.db identical: {'yes' if same_db else 'no'}; packs identical: {'yes' if pa == pb else 'no'}", "INFO",
       "property", "case.db contains processing timestamps, job ids and audit rows, and packs store blobs in the "
                   "order workers finish, so byte identity is not expected; the content comparisons above are the "
                   "acceptance criteria.")


def suite_integrity(ctx: Ctx, cases: list, case_path: str | None):
    if not case_path:
        tc(cases, "IN-00", "integrity", "Integrity checks", "R10 integrity", "-", "-", "no case", "SKIP", "property")
        return
    from analyser.core import audit_chain
    from analyser.core.case import Case
    c = Case(case_path)
    try:
        audit_chain.seal(c.db)
        c.db.commit()
        v = audit_chain.verify(c.db, mode="full")
        tc(cases, "IN-01", "integrity", "Audit log hash chain verifies", "R10 integrity",
           "Re-hash every audit row (full mode)", "status ok", f"{v['status']} ({v['checked']} rows)",
           v["status"] == "ok", "property")
        shas = [r[0] for r in c.db.execute("SELECT sha256 FROM blobs")]
        bad = [s for s in shas if not c.cas.verify(s)]
        tc(cases, "IN-02", "integrity", "Every stored native re-hashes to its SHA-256", "R10 integrity",
           "Decompress every blob in the content store and hash it", f"{len(shas)} blobs ok",
           f"{len(shas) - len(bad)} ok, {len(bad)} failed", not bad, "property")
        import hashlib as _h
        bad_ev = []
        for ev_id, stored in c.db.execute("SELECT id, manifest_sha256 FROM evidence WHERE status='done'").fetchall():
            h = _h.sha256()
            pre = f"ev{ev_id}:/"
            for vp, size, sha in c.db.execute("SELECT vpath, size, sha256 FROM items WHERE evidence_id=? AND "
                                              "archive_depth=0 AND is_dir=0 ORDER BY vpath", (ev_id,)):
                h.update(f"{vp[len(pre):]}\t{size if size is not None else ''}\t{sha or ''}\n".encode("utf-8"))
            if h.hexdigest() != stored:
                bad_ev.append(ev_id)
        tc(cases, "IN-03", "integrity", "Evidence source manifest hashes recompute", "R10 integrity",
           "Recompute each source manifest from the item table", "all equal",
           f"{len(bad_ev)} differ", not bad_ev, "property")
    finally:
        c.close()
    # tamper test on copies of case.db (the case itself is not touched)
    tmp = os.path.join(ctx.work, "tamper-copy")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    detected = {}

    def copy(name):
        src = sqlite3.connect(os.path.join(case_path, "case.db"))
        dst = sqlite3.connect(os.path.join(tmp, name))
        src.backup(dst)
        src.close()
        return dst

    d1 = copy("modify.db")
    ids = [r[0] for r in d1.execute("SELECT audit_id FROM audit_chain ORDER BY audit_id")]
    if len(ids) >= 3:
        d1.execute("UPDATE audit SET detail=? WHERE id=?", (json.dumps({"tampered": True}), ids[len(ids) // 2]))
        d1.commit()
        detected["modify"] = audit_chain.verify(d1, mode="full")["status"] == "broken"
        d2 = copy("delete.db")
        d2.execute("DELETE FROM audit WHERE id=?", (ids[1],))
        d2.execute("DELETE FROM audit_chain WHERE audit_id=?", (ids[1],))
        d2.commit()
        detected["delete"] = audit_chain.verify(d2, mode="full")["status"] == "broken"
        d2.close()
    d1.close()
    tc(cases, "IN-04", "integrity", "Tamper test: a modified or deleted audit row is detected", "R10 integrity",
       "On a copy of case.db: change one audit row; separately delete a row with its chain entry; verify",
       "both detected", json.dumps(detected), bool(detected) and all(detected.values()), "property")


# ------------------------------------------------------------------------------------------------ environment
def environment() -> dict:
    import importlib.metadata as md
    from analyser.core.version import describe
    pkgs = []
    for d in md.distributions():
        name = d.metadata.get("Name") or "?"
        rec = None
        try:
            t = d.read_text("RECORD")
            if t is not None:
                rec = hashlib.sha256(t.encode("utf-8")).hexdigest()
        except Exception:  # noqa: BLE001
            pass
        pkgs.append({"name": name, "version": d.version, "licence": licence_of(d), "record_sha256": rec})
    pkgs.sort(key=lambda p: p["name"].lower())
    tools = {}
    try:
        from analyser.extract import ocr
        caps = ocr.capabilities()
        tools["ocr"] = {k: caps.get(k) for k in ("available", "engines", "languages") if k in caps}
    except Exception as e:  # noqa: BLE001
        tools["ocr"] = {"error": str(e)}
    try:
        from analyser.ingest.archivetools import status
        tools["archives"] = json.loads(json.dumps(status(), default=str))
    except Exception as e:  # noqa: BLE001
        tools["archives"] = {"error": str(e)}
    import sqlite3 as _s
    return {"tool": describe(), "os": platform.platform(), "machine": platform.machine(),
            "python": sys.version.split()[0], "python_impl": platform.python_implementation(),
            "executable": sys.executable, "frozen": bool(getattr(sys, "frozen", False)),
            "sqlite": _s.sqlite_version, "cpu_count": os.cpu_count(), "packages": pkgs, "tools": tools}


def licence_of(dist) -> str:
    m = dist.metadata
    lic = (m.get("License-Expression") or "").strip()
    if not lic:
        cls = [c.split("::")[-1].strip() for c in (m.get_all("Classifier") or []) if c.startswith("License ::")]
        if cls:
            lic = "; ".join(cls)
    if not lic:
        lic = (m.get("License") or "").strip().splitlines()[0][:80] if (m.get("License") or "").strip() else ""
    return lic or "UNKNOWN (check the package)"


def known_limitations() -> list[dict]:
    out = []
    p = os.path.join(ROOT, "docs", "formats_coverage.json")
    try:
        with open(p, encoding="utf-8") as f:
            cov = json.load(f)
        for r in cov.get("rows", []):
            if r.get("level") != "Full":
                out.append({"area": "format", "item": f"{r['format']} ({r['path'].rsplit('/', 1)[-1]})",
                            "level": r["level"], "detail": r.get("level_why") or ""})
    except (OSError, ValueError):
        pass
    p = os.path.join(VAL_DIR, "known_limitations.json")
    try:
        with open(p, encoding="utf-8") as f:
            out = json.load(f) + out
    except (OSError, ValueError):
        pass
    return out


# ------------------------------------------------------------------------------------------------ run
def run(out_dir: str, suites=ALL_SUITES, ocr: bool = False, demo_dir: str | None = None,
        dataset: dict | None = None, corpus_only: str | None = None, progress=None, keep: bool = False,
        examiner: str | None = None, workers: int | None = None) -> dict:
    """Run the requested suites and write validation-report-<ts>.json/.pdf into out_dir.
    dataset = {"path", "label", "ground_truth": {...}} runs DS-style checks on a custom folder instead of the demo
    (used by the fast test)."""
    from analyser.core.version import TOOL_NAME, TOOL_VERSION
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="ca-validate-")
    ctx = Ctx(work, ocr, progress, workers)
    cases: list[dict] = []
    t0 = time.time()
    errors = []
    try:
        case_for_followups, sources, pw = None, None, ()
        if "demo" in suites:
            try:
                case_for_followups = suite_demo(ctx, cases, demo_dir)
                sources, pw = ctx.demo_sources, DEMO_PASSWORDS
            except Exception as e:  # noqa: BLE001
                errors.append(f"demo: {type(e).__name__}: {e}")
                tc(cases, "DS-ERR", "demo", "Demo data set suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        if dataset:
            try:
                case_for_followups = suite_dataset(ctx, cases, dataset)
                sources, pw = [(dataset["path"], dataset.get("label", "dataset"))], dataset.get("passwords", ())
            except Exception as e:  # noqa: BLE001
                errors.append(f"dataset: {type(e).__name__}: {e}")
                tc(cases, "DS-ERR", "dataset", "Custom data set suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        if "corpus" in suites:
            try:
                suite_corpus(ctx, cases, corpus_only)
            except Exception as e:  # noqa: BLE001
                errors.append(f"corpus: {type(e).__name__}: {e}")
                tc(cases, "FC-ERR", "corpus", "Format corpus suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        if "determinism" in suites:
            try:
                suite_determinism(ctx, cases, sources, pw, first_case=case_for_followups)
            except Exception as e:  # noqa: BLE001
                errors.append(f"determinism: {type(e).__name__}: {e}")
                tc(cases, "DT-ERR", "determinism", "Determinism suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        if "integrity" in suites:
            try:
                suite_integrity(ctx, cases, case_for_followups)
            except Exception as e:  # noqa: BLE001
                errors.append(f"integrity: {type(e).__name__}: {e}")
                tc(cases, "IN-ERR", "integrity", "Integrity suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        if "images" in suites:
            try:
                from validation.image_validation import suite_images
                suite_images(cases, os.path.join(out_dir, "images-work"))
            except Exception as e:  # noqa: BLE001
                errors.append(f"images: {type(e).__name__}: {e}")
                tc(cases, "IM-ERR", "images", "Disk image suite", "-", "-", "completes", f"error: {e}", False,
                   "property", traceback.format_exc()[-800:])
        counts = collections.Counter(c["result"] for c in cases)
        verdict = "FAIL" if counts.get("FAIL") else ("PASS" if counts.get("PASS") else "INCOMPLETE")
        gen = time.time()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
        report = {
            "format": "case-analyser-validation-report", "format_version": 1,
            "report_id": f"VAL-{stamp}", "generated_at": gen,
            "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(gen)),
            "tool": {"name": TOOL_NAME, "version": TOOL_VERSION}, "run_by": examiner,
            "options": {"suites": list(suites), "ocr": ocr, "corpus_only": corpus_only,
                        "dataset": dataset.get("label") if dataset else None, "workers": workers},
            "summary": {"verdict": verdict, "counts": dict(counts), "total": len(cases),
                        "duration_secs": round(time.time() - t0, 1), "errors": errors},
            "environment": environment(), "test_cases": cases, "known_limitations": known_limitations(),
            "log": ctx.log,
            "sign_off": {"prepared_by": None, "reviewed_by": None, "approved_by": None,
                         "note": "To be completed and signed by the validating examiner and the approving officer."},
        }
        if getattr(ctx, "demo_actual", None):
            report["demo_actual"] = ctx.demo_actual
        if "demo" in suites and os.path.exists(DEMO_GT):
            with open(DEMO_GT, encoding="utf-8") as f:
                g = json.load(f)
            report["baseline"] = {k: g.get(k) for k in ("captured_with", "captured_at", "reviewed_by", "reviewed_at")}
        base = os.path.join(out_dir, f"validation-report-{stamp}")
        data = json.dumps(report, indent=1, ensure_ascii=False, default=str).encode("utf-8")
        with open(base + ".json", "wb") as f:
            f.write(data)
        report["files"] = [{"format": "json", "file": os.path.basename(base + ".json"),
                            "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}]
        try:
            from analyser.features.certificate_render import render
            pdf = render(report_document(report), "pdf")
            with open(base + ".pdf", "wb") as f:
                f.write(pdf)
            report["files"].append({"format": "pdf", "file": os.path.basename(base + ".pdf"),
                                    "sha256": hashlib.sha256(pdf).hexdigest(), "bytes": len(pdf)})
        except Exception as e:  # noqa: BLE001
            report["summary"]["errors"].append(f"pdf: {type(e).__name__}: {e}")
        return report
    finally:
        if keep:
            print("validation workspace kept:", work, file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)


def suite_dataset(ctx: Ctx, cases: list, ds: dict) -> str:
    """Generic DS checks on a custom folder with a ground truth dict:
    {"files": {relpath: sha256}, "nested": [sha256...], "entities": {type: [values]}, "emails": n,
     "keyword_hits": {label: [items, hits]}, "keywords": [label...]}"""
    gt = ds.get("ground_truth") or {}
    label = ds.get("label", "dataset")
    case_path = process(ctx, "dataset", [(ds["path"], label)], ds.get("passwords", ()))
    con = sqlite3.connect(os.path.join(case_path, "case.db"))
    try:
        top = {vp.split(":/", 1)[1]: sha for vp, sha in con.execute(
            "SELECT vpath, sha256 FROM items WHERE archive_depth=0 AND is_dir=0")}
        want = gt.get("files") or {}
        bad = sorted(k for k, v in want.items() if top.get(k) != v)
        tc(cases, "DS-01", "dataset", "Every source file processed with the correct SHA-256", "R1/R2",
           "hashlib vs tool", f"{len(want)} files", f"{len(want) - len(bad)} match; {len(top)} processed",
           not bad and len(top) == len(want), "independent", "; ".join(bad[:10]))
        nested = set(gt.get("nested") or [])
        have = {r[0] for r in con.execute("SELECT sha256 FROM items WHERE archive_depth>0")}
        tc(cases, "DS-03", "dataset", "Nested member hashes", "R2", "reference unpack vs tool",
           f"{len(nested)} found", f"{len(nested & have)} found", nested <= have, "independent")
        ent = collections.defaultdict(set)
        for t, v in con.execute("SELECT type, value FROM entities"):
            ent[t].add(v)
        for t, vals in sorted((gt.get("entities") or {}).items()):
            w = {_norm_entity(t, v) for v in vals}
            g = {_norm_entity(t, v) for v in ent.get(t, set())}
            tc(cases, f"DS-04-{t}", "dataset", f"{t} entities extracted", "R3", "planted values", f"{len(w)}",
               f"{len(w & g)}", w <= g, "planted", _diff_note(w, g))
        if "emails" in gt:
            n = con.execute("SELECT COUNT(*) FROM emails").fetchone()[0]
            tc(cases, "DS-05", "dataset", "E-mail count", "R4", "count", str(gt["emails"]), str(n), n == gt["emails"],
               "planted")
    finally:
        con.close()
    if gt.get("keywords"):
        kws = [{"term": k, "is_regex": False, "case_sensitive": False, "label": k} for k in gt["keywords"]]
        hits = run_keywords(case_path, kws)
        ctx.keyword_lists = [kws]
        exp = gt.get("keyword_hits") or {}
        bad = [k for k in exp if list(hits.get(k) or []) != list(exp[k])]
        tc(cases, "DS-09", "dataset", "Keyword hits", "R7", "keyword engine", json.dumps(exp, sort_keys=True),
           json.dumps(hits, sort_keys=True), not bad, "planted")
    return case_path


# ------------------------------------------------------------------------------------------------ PDF model
def report_document(rep: dict) -> dict:
    env = rep["environment"]
    s = rep["summary"]
    B: list = []
    B.append({"t": "title", "text": "Validation Report"})
    B.append({"t": "p", "style": "muted", "text": (
        f"{rep['tool']['name']} {rep['tool']['version']} \u2014 report {rep['report_id']} \u2014 generated "
        f"{rep['generated_utc']}")})
    B.append({"t": "notice", "title": f"Overall result: {s['verdict']}",
              "text": (f"{s['total']} test cases: " + ", ".join(f"{k} {v}" for k, v in sorted(s['counts'].items()))
                       + f". Duration {s['duration_secs']} s."
                       + ("\nErrors: " + "; ".join(s["errors"]) if s["errors"] else "")
                       + "\nThis report records what was tested and the results. It is not an accreditation; it "
                         "must be reviewed and signed off by the validating examiner (section 6).")})
    B.append({"t": "h1", "text": "1. Scope and method"})
    B.append({"t": "p", "text": (
        "Methodology: docs/validation/validation-plan.md (requirements R1-R10, test cases, expected results, "
        "acceptance criteria, repeatability). Each test case states where its expected value comes from: "
        "'independent' = reference implementation not using this tool's code; 'planted' = value written into the "
        "data set by its generator; 'corpus-expected' = tests/corpus/expected.json; 'baseline' = an earlier "
        "reviewed run of this tool (a regression check, not an independent proof); 'property' = must hold by "
        "design.")})
    B.append({"t": "kv", "rows": [["Suites", ", ".join(rep["options"]["suites"])],
                                  ["OCR", "on" if rep["options"]["ocr"] else "off (results independent of the "
                                                                              "installed OCR engine)"],
                                  ["Run by", rep.get("run_by") or "\u2014"]]
              + ([["Demo baseline", f"captured with {rep['baseline'].get('captured_with')} on "
                                    f"{rep['baseline'].get('captured_at')}; reviewed by "
                                    f"{rep['baseline'].get('reviewed_by') or 'NOT YET REVIEWED'}"]]
                 if rep.get("baseline") else [])})
    B.append({"t": "h1", "text": "2. Tool and environment"})
    t = env["tool"]
    B.append({"t": "kv", "rows": [
        ["Tool version", t.get("full_version")], ["Git commit", f"{t.get('git_sha') or 'unknown'}"
                                                               f"{' (uncommitted changes)' if t.get('git_dirty') else ''}"],
        ["Build date", t.get("build_date") or "unknown"], ["Build identifiers from", t.get("source")],
        ["Operating system", env["os"]], ["Python", f"{env['python']} ({env['python_impl']})"],
        ["SQLite", env["sqlite"]], ["Frozen build", "yes" if env["frozen"] else "no (source installation)"],
        ["OCR", json.dumps(env["tools"].get("ocr"), default=str)[:300]],
    ]})
    B.append({"t": "h2", "text": "Installed libraries (SHA-256 of each wheel's RECORD file)"})
    B.append({"t": "table", "cols": ["Package", "Version", "Licence", "RECORD SHA-256"],
              "widths": [0.22, 0.12, 0.24, 0.42], "mono": [3],
              "rows": [[p["name"], p["version"], p["licence"][:60], p["record_sha256"] or "no RECORD"]
                       for p in env["packages"]]})
    B.append({"t": "pagebreak"})
    B.append({"t": "h1", "text": "3. Test cases \u2014 expected vs actual"})
    by_suite = collections.OrderedDict()
    for c in rep["test_cases"]:
        by_suite.setdefault(c["suite"], []).append(c)
    for suite, cs in by_suite.items():
        cnt = collections.Counter(c["result"] for c in cs)
        B.append({"t": "h2", "text": f"{suite} \u2014 " + ", ".join(f"{k} {v}" for k, v in sorted(cnt.items()))})
        B.append({"t": "table", "cols": ["ID", "Test", "Expected", "Actual", "Result", "Source"],
                  "widths": [0.08, 0.3, 0.2, 0.22, 0.08, 0.12], "status_col": 4,
                  "rows": [[c["id"], c["title"] + (f" \u2014 {c['notes']}" if c["notes"] and c["result"] != "PASS"
                                                   else ""), c["expected"], c["actual"], c["result"], c["source"]]
                           for c in cs]})
    B.append({"t": "h1", "text": "4. Known limitations"})
    B.append({"t": "p", "style": "small", "text": (
        "From docs/validation/known-limitations.md, validation/known_limitations.json and the format coverage "
        "report (docs/FORMATS.md, files below the 'Full' level).")})
    B.append({"t": "table", "cols": ["Area", "Item", "Level / impact", "Detail"], "widths": [0.1, 0.35, 0.15, 0.4],
              "rows": [[k.get("area"), k.get("item"), k.get("level"), k.get("detail")]
                       for k in rep["known_limitations"]]})
    B.append({"t": "h1", "text": "5. Output files"})
    B.append({"t": "p", "style": "small", "text": (
        "The JSON report written with this PDF contains every value shown here plus the run log; its SHA-256 is "
        "listed in the job result / tools/validate.py output.")})
    B.append({"t": "h1", "text": "6. Sign-off"})
    B.append({"t": "p", "text": (
        "I have reviewed the test cases, their results and the known limitations above, and I am satisfied that "
        "they are fit for the stated purpose / I have recorded my reservations below. [Validating examiner to "
        "adapt or replace this wording.]")})
    B.append({"t": "blank", "label": "Reservations / deviations", "lines": 3})
    for who in ("Prepared by (validating examiner)", "Reviewed by", "Approved by"):
        B.append({"t": "sign", "who": who, "fields": ["Name", "Designation", "Signature", "Date"]})
    return {"meta": {"title": f"Validation report {rep['report_id']}", "subject": "Tool validation report",
                     "creator": f"{rep['tool']['name']} {rep['tool']['version']}", "author": rep.get("run_by") or "",
                     "header": f"Validation report {rep['report_id']} \u2014 result {s['verdict']}",
                     "footer": f"{rep['tool']['name']} {rep['tool']['version']} \u00b7 {rep['report_id']}"},
            "blocks": B}


def build_baseline(rep: dict) -> dict:
    """Ground-truth baseline from a run (must be reviewed by a person before it is committed)."""
    a = rep.get("demo_actual") or {}
    return {"dataset": "demo data set: python -m analyser demo-data --scale 1 (fixed seed 20240314)",
            "options": {"ocr": rep["options"]["ocr"], "passwords": DEMO_PASSWORDS,
                        "keywords": os.path.relpath(DEMO_KEYWORDS, ROOT).replace(os.sep, "/")},
            "captured_with": rep["tool"]["version"], "captured_at": rep["generated_utc"],
            "reviewed_by": None, "reviewed_at": None,
            "review_note": ("Baseline values are the tool's own output on the demo data set. They become ground truth "
                            "only after a person has checked them against the data set (e.g. demo/DEMO_SCRIPT.md, "
                            "opening the files) and filled in reviewed_by / reviewed_at."),
            "category_counts": a.get("category_counts"), "emails": a.get("emails"),
            "entities": a.get("entities"), "keyword_hits": a.get("keyword_hits")}


# ------------------------------------------------------------------------------------------------ components
BUNDLED_TOOLS = {   # licences of the third-party programs installed by windows/install.ps1 (versions.json)
    "python": ("CPython (embedded runtime)", "PSF-2.0", "https://docs.python.org/3/license.html"),
    "sevenzr": ("7-Zip standalone extractor 7zr.exe", "LGPL-2.1-or-later (+ BSD-3-Clause parts)",
                "https://www.7-zip.org/license.txt"),
    "sevenzip": ("7-Zip", "LGPL-2.1-or-later + BSD-3-Clause parts + unRAR licence restriction",
                 "https://www.7-zip.org/license.txt"),
    "tesseract": ("Tesseract OCR (UB Mannheim Windows build)", "Apache-2.0",
                  "https://github.com/tesseract-ocr/tesseract/blob/main/LICENSE"),
    "tessdata_eng": ("Tesseract language data: English", "Apache-2.0", "https://github.com/tesseract-ocr/tessdata"),
    "tessdata_hin": ("Tesseract language data: Hindi", "Apache-2.0", "https://github.com/tesseract-ocr/tessdata"),
    "tessdata_osd": ("Tesseract orientation/script data", "Apache-2.0", "https://github.com/tesseract-ocr/tessdata"),
    "webview2": ("Microsoft Edge WebView2 Runtime (bootstrapper)", "Microsoft software licence (proprietary, "
                 "redistributable) - verify terms", "https://developer.microsoft.com/microsoft-edge/webview2/"),
    "webview2_offline": ("Microsoft Edge WebView2 Runtime (offline installer)", "Microsoft software licence "
                         "(proprietary, redistributable) - verify terms",
                         "https://developer.microsoft.com/microsoft-edge/webview2/"),
}


def _req_names(fn: str) -> set[str]:
    out = set()
    try:
        with open(os.path.join(ROOT, fn), encoding="utf-8") as f:
            for ln in f:
                ln = ln.split("#", 1)[0].strip()
                if ln and not ln.startswith("-"):
                    import re as _re
                    out.add(_re.split(r"[<>=!~\[; ]", ln, 1)[0].strip().lower().replace("_", "-"))
    except OSError:
        pass
    return out


def components_markdown() -> str:
    import importlib.metadata as md
    req = {"runtime": _req_names("requirements.txt"), "optional": _req_names("requirements-optional.txt"),
           "dev": _req_names("requirements-dev.txt")}
    L = ["# Third-party components and licences", "",
         f"Generated by `python tools/validate.py --components` on {time.strftime('%Y-%m-%d', time.gmtime())} from the "
         "installed Python packages, `windows/versions.json`, `web/package.json` and the bundled data/font licence "
         "files. Licence strings are taken from package metadata as published by each project; entries marked "
         "'verify' or 'UNKNOWN' must be checked by a person before distribution. This list is informational and "
         "is not legal advice.", "",
         "## Python packages (this environment)", "",
         "'Declared in' = the requirements file that names the package; 'transitive' = installed as a dependency "
         "of a declared package; 'environment' = present in the build/test environment only.", "",
         "| Package | Version | Licence (metadata) | Declared in |", "|---|---|---|---|"]
    seen = set()
    for d in sorted(md.distributions(), key=lambda d: (d.metadata.get("Name") or "").lower()):
        name = d.metadata.get("Name") or "?"
        key = name.lower().replace("_", "-")
        if key in seen:
            continue
        seen.add(key)
        where = next((k for k in ("runtime", "optional", "dev") if key in req[k]), None)
        if where is None:
            where = "transitive / environment"
        L.append(f"| {name} | {d.version} | {licence_of(d).replace('|', '/')} | {where} |")
    L += ["", "## Programs installed alongside the application (windows/versions.json)", "",
          "| Component | Version | Licence | Source | SHA-256 pinned |", "|---|---|---|---|---|"]
    try:
        with open(os.path.join(ROOT, "windows", "versions.json"), encoding="utf-8") as f:
            vj = json.load(f).get("files", {})
    except (OSError, ValueError):
        vj = {}
    for k, v in vj.items():
        name, lic, url = BUNDLED_TOOLS.get(k, (k, "UNKNOWN - verify", v.get("url", "")))
        L.append(f"| {name} | {v.get('version')} | {lic} | {url} | {'yes' if v.get('sha256') else 'no (Authenticode)'} |")
    L += ["", "## Fonts", "", "| Font | Licence | Where |", "|---|---|---|",
          "| Noto Sans, Noto Sans Devanagari, Noto Sans Mono | SIL Open Font License 1.1 | "
          "analyser/features/report_render/fonts (OFL-*.txt) - reports, certificates, validation reports |",
          "| Inter, Manrope | SIL Open Font License 1.1 | web/src/ui/fonts (OFL-*.txt) - user interface |", "",
          "## User-interface libraries (bundled into analyser/api/static)", "",
          "| Package | Version | Licence |", "|---|---|---|"]
    try:
        with open(os.path.join(ROOT, "web", "package.json"), encoding="utf-8") as f:
            deps = json.load(f).get("dependencies", {})
    except (OSError, ValueError):
        deps = {}
    for dep in sorted(deps):
        lic, ver = "UNKNOWN - verify", deps[dep]
        try:
            with open(os.path.join(ROOT, "web", "node_modules", *dep.split("/"), "package.json"), encoding="utf-8") as f:
                pj = json.load(f)
            lic, ver = pj.get("license") or lic, pj.get("version") or ver
        except (OSError, ValueError):
            pass
        L.append(f"| {dep} | {ver} | {lic} |")
    L += ["", "Transitive JavaScript dependencies are bundled by Vite; list them with `npx license-checker "
          "--production` in web/ before a release (not run here).", "",
          "## Data", "", "| Data | Licence | Details |", "|---|---|---|",
          "| analyser/data/places.csv (Natural Earth populated places) | Public domain | analyser/data/PLACES_LICENSE.txt |",
          "| analyser/data/gazetteers/in_states.csv, in_places_hi.csv (Natural Earth) | Public domain | "
          "analyser/data/gazetteers/LICENCES.txt |",
          "| analyser/data/gazetteers/ifsc_banks.csv (razorpay/ifsc) | MIT | analyser/data/gazetteers/LICENCES.txt |",
          "| analyser/data/gazetteers/upi_handles.txt | compiled for Case Analyser - see LICENCES.txt | "
          "analyser/data/gazetteers/LICENCES.txt |",
          "| tests/corpus (test data, not needed at run time) | Apache-2.0 / MIT / BSD-2-Clause / CC0-1.0 per file | "
          "tests/corpus/manifest.json, tests/corpus/README.md |", ""]
    return "\n".join(L)
