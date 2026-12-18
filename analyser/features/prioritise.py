"""Prioritised review — Relativity Active Learning–style ranking of unreviewed documents (offline, explainable).

A *project* links one review field + one choice ("Relevance = Relevant"). Documents coded with that choice are
positive training examples; documents coded with one of the project's negative choices are negative examples
(other choices, e.g. "Needs further review", are ignored). A model is trained from the current coding and every
document gets a score 0-100. Scores are DERIVED data: an AI-suggested priority, not a determination. Nothing is
ever coded automatically; reviewers decide.

Model (pure numpy, deterministic, no network, no third-party ML library):
  * features: TF-IDF (sublinear tf, smooth idf) over
      - words of the extracted text (Unicode words; Devanagari and other Indic scripts kept whole),
      - character 3-5-grams of those words (robust to Hindi spelling variants / transliteration / OCR noise),
      - e-mail subject words, file-name tokens, sender / recipient domains, custodian, category, file type;
    each block is L2-normalised and weighted (words 1.0, characters 0.6, metadata 0.5), then the whole vector;
  * classifier: L2-regularised logistic regression with balanced class weights, fitted with L-BFGS;
  * quality: stratified k-fold cross-validated AUC on the training labels (k = min(5, positives, negatives));
  * explanations: contribution of each feature = tf-idf value x coefficient; character n-grams are attributed
    back to the words that contain them, so the explanation lists readable words that can be highlighted.

Endpoints (under /api/cases/{c}; actor = X-Examiner; every write audited in the same transaction):
  GET    /prioritise/projects                         projects with model + coding summary
  POST   /prioritise/projects                         {field_key, positive, negatives?, name?, settings?}   prioritise.project.create
  GET    /prioritise/projects/{p}
  PUT    /prioritise/projects/{p}                     {name?, negatives?, settings?, active?}                prioritise.project.update
  POST   /prioritise/projects/{p}/train               {wait?, force?}  -> job_id | result                    prioritise.train
  GET    /prioritise/projects/{p}/queue?limit=        next documents: highest score first, with periodic uncertainty samples
  POST   /prioritise/projects/{p}/batch               {size, reviewer?, name?}  review batch in queue order prioritise.batch
  GET    /prioritise/projects/{p}/dashboard           progress, estimates, histogram, models, elusion tests
  GET    /prioritise/projects/{p}/models              model history (append-only)
  POST   /prioritise/projects/{p}/elusion             {cutoff, sample_size, seed?, create_batch?, reviewer?} prioritise.elusion.create
  GET    /prioritise/projects/{p}/elusion/{t}         elusion estimate (recall +- 95% Wilson interval) — an estimate
  GET    /prioritise/items/{i}?project=               score + explanation for one document (every active project)
  POST   /prioritise/scores                           {project_id, item_ids} -> {item_id: score}

Search integration: POST /review/query accepts `prioritise: {project_id, min?, max?, sort?: "desc"|"asc"}`
(score filter / sort; items then carry `priority`). Automatic retraining: review.code_items calls
`after_coding()` which starts a background job when `retrain_every` new decisions exist for a project's field.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import random
import re
import threading
import time
import zlib
from collections import Counter, OrderedDict

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Request

from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, int_list, iso, jloads, qmarks
from analyser.core.case import Case
from analyser.features import review as rv

router = APIRouter()

ALGORITHM = "tfidf-word+char3-5+meta / L2 logistic regression (L-BFGS, balanced) v1"
FEATURE_VERSION = "f1"
DISCLAIMER = "AI-suggested priority, not a determination. Scores rank documents for review; reviewers decide."
WORD_LIMIT = 30_000        # characters of extracted text used for word features
CHAR_LIMIT = 6_000         # characters used for character n-grams
MAX_FEATURES = 120_000
GROUP_WEIGHT = {"w": 1.0, "c": 0.6, "m": 0.5}
DEFAULT_SETTINGS = {"retrain_every": 20, "auto_retrain": True, "uncertainty_every": 10, "mode": "relevance",
                    "seed": 1729, "C": 4.0, "min_each": 5}
MODES = ("relevance", "uncertainty")
KIND_LABEL = {"w": "text", "s": "subject", "n": "file name", "fd": "sender domain", "td": "recipient domain",
              "cu": "custodian", "ca": "category", "ex": "file type", "c": "characters"}

_TOKEN = re.compile(r"[\w\u0900-\u0D7F\u200c\u200d]+")
_STOP = set("""a an and are as at be been but by can could did do does for from had has have he her his i if in into is it
its me my no not of on or our she so than that the their them then there these they this those to up us was we were what
when which who will with would you your re fw fwd am pm cc bcc subject sent www http https com
का की के है हैं में और से को पर यह वह भी था थे थी तो ही एक इस उस लिए नहीं कि जो""".split())


def _bad(msg: str, code: int = 400):
    raise HTTPException(code, msg)


# ================================================================================================ features
def _words(text: str) -> list[str]:
    out = []
    for tok in _TOKEN.findall(text.casefold()):
        for t in tok.split("_"):
            if 2 <= len(t) <= 40 and t not in _STOP and not (t.isdigit() and (len(t) < 3 or len(t) > 15)):
                out.append(t)
    return out


def _domain(addr: str | None) -> str | None:
    if not addr or "@" not in addr:
        return None
    return addr.rsplit("@", 1)[1].strip().strip(">").lower() or None


def doc_counts(row, text: str | None) -> tuple[Counter, dict[str, list[str]]]:
    """Raw feature counts for one document, and {char-gram feature: [words containing it]} for explanations."""
    cnt: Counter = Counter()
    text = text or ""
    wc = Counter(_words(text[:WORD_LIMIT]))
    for w, n in wc.items():
        cnt["w:" + w] += n
    grams: dict[str, list[str]] = {}
    for w, n in Counter(_words(text[:CHAR_LIMIT])).items():
        if len(w) < 3 or w.isdigit():
            continue
        p = f" {w} "
        seen = set()
        for k in (3, 4, 5):
            for i in range(len(p) - k + 1):
                g = "c:" + p[i:i + k]
                if g in seen:
                    continue
                seen.add(g)
                cnt[g] += n
                grams.setdefault(g, []).append(w)
    if row["subject"]:
        for w in _words(row["subject"]):
            cnt["s:" + w] += 1
    stem = (row["name"] or "").rsplit(".", 1)[0]
    for w in _words(re.sub(r"([a-z])([A-Z])", r"\1 \2", stem)):
        cnt["n:" + w] += 1
    fd = _domain(row["from_addr"])
    if fd:
        cnt["fd:" + fd] += 1
    for a in (jloads(row["to_addrs"], []) or []) + (jloads(row["cc_addrs"], []) or []):
        d = _domain(a if isinstance(a, str) else None)
        if d:
            cnt["td:" + d] = 1
    if row["custodian"]:
        cnt["cu:" + row["custodian"]] += 1
    if row["category"]:
        cnt["ca:" + row["category"]] += 1
    if row["ext"]:
        cnt["ex:" + row["ext"]] += 1
    return cnt, grams


def _group(f: str) -> str:
    p = f.split(":", 1)[0]
    return "w" if p in ("w", "s") else "c" if p == "c" else "m"


def vectorise(cnt: Counter, index: dict[str, int], idf: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """TF-IDF vector (sorted indices, float64 values) with per-block L2 normalisation and weighting."""
    blocks: dict[str, list[tuple[int, float]]] = {}
    for f, n in cnt.items():
        j = index.get(f)
        if j is None:
            continue
        blocks.setdefault(_group(f), []).append((j, (1.0 + math.log(n)) * float(idf[j])))
    idx, val = [], []
    for g, items in blocks.items():
        norm = math.sqrt(sum(v * v for _, v in items)) or 1.0
        wgt = GROUP_WEIGHT[g] / norm
        for j, v in items:
            idx.append(j)
            val.append(v * wgt)
    if not idx:
        return np.zeros(0, np.int32), np.zeros(0)
    order = np.argsort(np.asarray(idx, np.int64), kind="stable")
    i = np.asarray(idx, np.int32)[order]
    v = np.asarray(val)[order]
    nv = math.sqrt(_dot(v, v)) or 1.0
    return i, v / nv


_DOC_SQL = ("SELECT i.id, i.name, i.ext, i.category, cu.name AS custodian, e.subject, e.from_addr, e.to_addrs, e.cc_addrs "
            "FROM items i LEFT JOIN custodians cu ON cu.id=i.custodian_id LEFT JOIN emails e ON e.item_id=i.id ")
_REVIEWABLE = (f"i.is_dir=0 AND COALESCE(i.category,'') NOT IN ({qmarks(len(rv.NON_DOC_CATEGORIES))})")


def corpus_signature(con) -> str:
    r = con.execute(f"SELECT COUNT(*), MAX(i.id), SUM(i.text_len), SUM(COALESCE(i.size,0)) FROM items i WHERE {_REVIEWABLE}",
                    rv.NON_DOC_CATEGORIES).fetchone()
    return f"{FEATURE_VERSION}:{r[0]}:{r[1] or 0}:{r[2] or 0}:{r[3] or 0}"


def _texts(con, ids: list[int]) -> dict[int, str]:
    out = {}
    for part in chunks(ids, 500):
        for iid, t in con.execute(f"SELECT rowid, substr(content, 1, {WORD_LIMIT}) FROM fts_items WHERE rowid IN "
                                  f"({qmarks(len(part))})", part):
            out[iid] = t or ""
    return out


class Corpus:
    """All reviewable documents as a CSR tf-idf matrix (rows in ascending item id)."""

    def __init__(self, con, sig: str):
        self.sig = sig
        rows = con.execute(_DOC_SQL + f"WHERE {_REVIEWABLE} ORDER BY i.id", rv.NON_DOC_CATEGORIES).fetchall()
        ids = [r["id"] for r in rows]
        counts: list[Counter] = []
        df: Counter = Counter()
        for part in chunks(list(range(len(rows))), 500):
            texts = _texts(con, [ids[k] for k in part])
            for k in part:
                c, _ = doc_counts(rows[k], texts.get(ids[k], ""))
                counts.append(c)
                df.update(c.keys())
        n = len(rows)
        min_df = 2 if n >= 30 else 1
        cand = [(f, d) for f, d in df.items() if d >= min_df and not (n >= 50 and d > 0.9 * n)]
        cand.sort(key=lambda x: (-x[1], x[0]))
        cand = cand[:MAX_FEATURES]
        cand.sort(key=lambda x: x[0])                           # deterministic column order
        self.vocab = [f for f, _ in cand]
        self.index = {f: j for j, f in enumerate(self.vocab)}
        self.idf = np.array([math.log((1 + n) / (1 + d)) + 1.0 for _, d in cand], dtype=np.float64)
        indptr, ind, dat = [0], [], []
        for c in counts:
            i, v = vectorise(c, self.index, self.idf)
            ind.append(i)
            dat.append(v)
            indptr.append(indptr[-1] + len(i))
        self.ids = np.asarray(ids, np.int64)
        self.pos = {iid: k for k, iid in enumerate(ids)}
        self.indptr = np.asarray(indptr, np.int64)
        self.indices = np.concatenate(ind) if ind else np.zeros(0, np.int32)
        self.data = np.concatenate(dat) if dat else np.zeros(0)
        self.n_features = len(self.vocab)

    def rows(self, ks: np.ndarray) -> "Csr":
        lens = self.indptr[ks + 1] - self.indptr[ks]
        ptr = np.concatenate([[0], np.cumsum(lens)])
        take = np.concatenate([np.arange(self.indptr[k], self.indptr[k + 1]) for k in ks]) if len(ks) else np.zeros(0, np.int64)
        return Csr(ptr, self.indices[take], self.data[take], self.n_features)

    def all(self) -> "Csr":
        return Csr(self.indptr, self.indices, self.data, self.n_features)


class Csr:
    def __init__(self, indptr, indices, data, n_cols):
        self.indptr, self.indices, self.data, self.n_cols = indptr, indices, data, n_cols
        self.n_rows = len(indptr) - 1
        self._rowrep = np.repeat(np.arange(self.n_rows), np.diff(indptr))

    def dot(self, w: np.ndarray) -> np.ndarray:
        if not len(self.data):
            return np.zeros(self.n_rows)
        cs = np.concatenate([[0.0], np.cumsum(self.data * w[self.indices])])
        return cs[self.indptr[1:]] - cs[self.indptr[:-1]]

    def tdot(self, r: np.ndarray) -> np.ndarray:
        return np.bincount(self.indices, weights=self.data * r[self._rowrep], minlength=self.n_cols)


_CACHE: "OrderedDict[str, Corpus]" = OrderedDict()
_CACHE_LOCK = threading.Lock()


def get_corpus(con, path: str) -> Corpus:
    """Cached per case + document-set fingerprint: retraining after more coding reuses the vectors; a new ingest
    (different fingerprint) rebuilds them."""
    sig = corpus_signature(con)
    with _CACHE_LOCK:
        c = _CACHE.get(path)
        if c is not None and c.sig == sig:
            _CACHE.move_to_end(path)
            return c
    c = Corpus(con, sig)
    with _CACHE_LOCK:
        _CACHE[path] = c
        while len(_CACHE) > 3:
            _CACHE.popitem(last=False)
    return c


# ================================================================================================ model
def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def _dot(a: np.ndarray, b: np.ndarray) -> float:
    """Inner product without BLAS: multi-threaded ddot on long vectors stalls badly on a loaded machine."""
    return float(np.add.reduce(a * b))


def _lbfgs(fg, x0: np.ndarray, m: int = 10, max_iter: int = 400, gtol: float = 1e-6) -> np.ndarray:
    x = x0.copy()
    f, g = fg(x)
    S: list[np.ndarray] = []
    Y: list[np.ndarray] = []
    for _ in range(max_iter):
        if float(np.max(np.abs(g))) < gtol:
            break
        q = g.copy()
        al = []
        for s, y in zip(reversed(S), reversed(Y)):
            rho = 1.0 / _dot(y, s)
            a = rho * _dot(s, q)
            q -= a * y
            al.append((rho, a))
        r = q * (_dot(S[-1], Y[-1]) / _dot(Y[-1], Y[-1])) if S else q / max(1.0, float(np.linalg.norm(g)))
        for (s, y), (rho, a) in zip(zip(S, Y), reversed(al)):
            r += s * (a - rho * _dot(y, r))
        d = -r
        gd = _dot(g, d)
        if gd >= 0:
            d, gd, S, Y = -g, -_dot(g, g), [], []
        t = 1.0
        while True:
            xn = x + t * d
            fn, gn = fg(xn)
            if fn <= f + 1e-4 * t * gd or t < 1e-12:
                break
            t *= 0.5
        s, y = xn - x, gn - g
        if _dot(s, y) > 1e-12:
            S.append(s)
            Y.append(y)
            if len(S) > m:
                S.pop(0)
                Y.pop(0)
        done = abs(f - fn) <= 1e-10 * max(1.0, abs(f))
        x, f, g = xn, fn, gn
        if done:
            break
    return x


def fit(X: Csr, y: np.ndarray, C: float) -> tuple[np.ndarray, float]:
    """L2-regularised logistic regression, balanced class weights, unpenalised intercept."""
    n, npos = len(y), int(y.sum())
    sw = np.where(y == 1, n / (2.0 * max(1, npos)), n / (2.0 * max(1, n - npos)))
    ys = 2.0 * y - 1.0
    V = X.n_cols

    def fg(theta):
        w, b = theta[:V], theta[V]
        m = ys * (X.dot(w) + b)
        loss = float(np.sum(sw * np.logaddexp(0.0, -m))) + 0.5 / C * _dot(w, w)
        gz = -sw * ys * _sigmoid(-m)
        return loss, np.concatenate([X.tdot(gz) + w / C, [gz.sum()]])
    theta = _lbfgs(fg, np.zeros(V + 1))
    return theta[:V], float(theta[V])


def auc(scores, labels) -> float | None:
    """Area under the ROC curve (Mann-Whitney, ties counted half)."""
    s = np.asarray(scores, dtype=float)
    lab = np.asarray(labels, dtype=int)
    npos, nneg = int(lab.sum()), int(len(lab) - lab.sum())
    if not npos or not nneg:
        return None
    order = np.argsort(s, kind="mergesort")
    ranks = np.empty(len(s))
    ss = s[order]
    i = 0
    while i < len(ss):
        j = i
        while j + 1 < len(ss) and ss[j + 1] == ss[i]:
            j += 1
        ranks[order[i:j + 1]] = (i + j) / 2.0 + 1
        i = j + 1
    return float((ranks[lab == 1].sum() - npos * (npos + 1) / 2) / (npos * nneg))


def cross_validated_auc(corpus: Corpus, ks: np.ndarray, y: np.ndarray, C: float, seed: int) -> tuple[float | None, int]:
    npos, nneg = int(y.sum()), int(len(y) - y.sum())
    k = min(5, npos, nneg)
    if k < 2:
        return None, 0
    rng = random.Random(seed)
    fold = np.zeros(len(y), int)
    for cls in (1, 0):
        members = [i for i in range(len(y)) if y[i] == cls]
        rng.shuffle(members)
        for j, i in enumerate(members):
            fold[i] = j % k
    pred = np.zeros(len(y))
    for f in range(k):
        tr, te = fold != f, fold == f
        w, b = fit(corpus.rows(ks[tr]), y[tr], C)
        pred[te] = corpus.rows(ks[te]).dot(w) + b
    return auc(pred, y), k


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a, dtype=np.float32).tobytes()).decode("ascii")


def pack_model(corpus: Corpus, w: np.ndarray, b: float) -> bytes:
    return zlib.compress(json.dumps({"algorithm": ALGORITHM, "feature_version": FEATURE_VERSION, "vocab": corpus.vocab,
                                     "idf": _b64(corpus.idf), "coef": _b64(w), "intercept": b,
                                     "group_weight": GROUP_WEIGHT, "word_limit": WORD_LIMIT, "char_limit": CHAR_LIMIT},
                                    ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)


_MODELS: "OrderedDict[int, dict]" = OrderedDict()


def _model(con, model_id: int, path: str) -> dict | None:
    key = (path, model_id)
    with _CACHE_LOCK:
        m = _MODELS.get(key)
        if m is not None:
            return m
    r = con.execute("SELECT model FROM prio_models WHERE id=?", (model_id,)).fetchone()
    if not r or not r[0]:
        return None
    d = json.loads(zlib.decompress(r[0]).decode("utf-8"))
    m = {"index": {f: j for j, f in enumerate(d["vocab"])}, "vocab": d["vocab"],
         "idf": np.frombuffer(base64.b64decode(d["idf"]), dtype=np.float32).astype(np.float64),
         "coef": np.frombuffer(base64.b64decode(d["coef"]), dtype=np.float32).astype(np.float64),
         "intercept": float(d["intercept"])}
    with _CACHE_LOCK:
        _MODELS[key] = m
        while len(_MODELS) > 6:
            _MODELS.popitem(last=False)
    return m


# ================================================================================================ projects
def _settings(v, base: dict | None = None) -> dict:
    s = dict(base or DEFAULT_SETTINGS)
    if v is None:
        return s
    if not isinstance(v, dict):
        _bad("settings must be an object")
    for k, val in v.items():
        if k not in DEFAULT_SETTINGS:
            _bad(f"Unknown setting: {k}")
        try:
            if k == "retrain_every":
                val = int(val)
                if not 1 <= val <= 10_000:
                    _bad("retrain_every must be between 1 and 10000")
            elif k == "uncertainty_every":
                val = int(val)
                if not 0 <= val <= 1000:
                    _bad("uncertainty_every must be between 0 (off) and 1000")
            elif k == "mode":
                if val not in MODES:
                    _bad("mode must be relevance or uncertainty")
            elif k == "seed":
                val = int(val)
            elif k == "C":
                val = float(val)
                if not 0.01 <= val <= 1000:
                    _bad("C must be between 0.01 and 1000")
            elif k == "min_each":
                val = int(val)
                if not 2 <= val <= 1000:
                    _bad("min_each must be between 2 and 1000")
            elif k == "auto_retrain":
                val = bool(val)
        except (TypeError, ValueError):
            _bad(f"Invalid value for {k}")
        s[k] = val
    return s


def _need_project(con, pid: int):
    r = con.execute("SELECT * FROM prio_projects WHERE id=?", (pid,)).fetchone()
    if not r:
        _bad("Prioritisation project not found", 404)
    return r


def _field(con, proj) -> dict:
    for f in rv.load_fields(con):
        if f["id"] == proj["field_id"]:
            return f
    _bad("The project's coding field no longer exists", 409)


def labels(con, proj) -> dict[int, int]:
    """{item_id: 1 positive | 0 negative} from the CURRENT coding of the project's field."""
    pos, negs = proj["positive"], set(jloads(proj["negatives"], []) or [])
    out = {}
    for iid, val in con.execute("SELECT item_id, value FROM review_coding WHERE field_id=?", (proj["field_id"],)):
        v = jloads(val)
        vs = v if isinstance(v, list) else [v]
        if pos in vs:
            out[iid] = 1
        elif any(x in negs for x in vs):
            out[iid] = 0
    return out


def coded_ids(con, proj) -> set[int]:
    return {r[0] for r in con.execute("SELECT item_id FROM review_coding WHERE field_id=?", (proj["field_id"],))}


def _model_row(con, proj):
    if not proj["model_id"]:
        return None
    return con.execute("SELECT * FROM prio_models WHERE id=?", (proj["model_id"],)).fetchone()


def _model_out(r, full: bool = False) -> dict | None:
    if r is None:
        return None
    met = jloads(r["metrics"], {}) or {}
    out = {"id": r["id"], "version": r["version"], "trained_at": iso(r["trained_at"]), "trained_by": r["trained_by"],
           "trigger": r["trigger"], "positives": r["positives"], "negatives": r["negatives"], "documents": r["documents"],
           "features": r["features"], "labels_sha256": r["labels_sha256"], "model_sha256": r["model_sha256"],
           "cv_auc": met.get("cv_auc"), "cv_folds": met.get("cv_folds"), "seconds": met.get("seconds")}
    if full:
        out["params"] = jloads(r["params"], {})
        out["metrics"] = met
    return out


def _since_train(con, proj, model) -> int:
    hid = model["history_id"] if model is not None else 0
    return con.execute("SELECT COUNT(*) FROM review_coding_history WHERE field_id=? AND id>?",
                       (proj["field_id"], hid or 0)).fetchone()[0]


_RUNNING: set[tuple[str, int]] = set()
_RUN_LOCK = threading.Lock()


def _project_out(con, proj, path: str | None = None) -> dict:
    lab = labels(con, proj)
    npos = sum(lab.values())
    model = _model_row(con, proj)
    s = _settings(jloads(proj["settings"], {}))
    f = next((x for x in rv.load_fields(con) if x["id"] == proj["field_id"]), None)
    return {"id": proj["id"], "name": proj["name"], "field_key": proj["field_key"], "field_id": proj["field_id"],
            "field_label": f["label"] if f else proj["field_key"], "positive": proj["positive"],
            "negatives": jloads(proj["negatives"], []) or [], "settings": s, "active": bool(proj["active"]),
            "created_at": iso(proj["created_at"]), "created_by": proj["created_by"],
            "positives": npos, "negatives_coded": len(lab) - npos, "coded": len(coded_ids(con, proj)),
            "ready": npos >= s["min_each"] and len(lab) - npos >= s["min_each"],
            "since_train": _since_train(con, proj, model), "model": _model_out(model),
            "training": bool(path and (path, proj["id"]) in _RUNNING), "disclaimer": DISCLAIMER}


def _project_body(con, b: dict, current=None) -> dict:
    out = {}
    if current is None:
        key = b.get("field_key") or "relevance"
        f = next((x for x in rv.load_fields(con) if x["key"] == key), None)
        if not f:
            _bad(f"Unknown coding field: {key}")
        if f["kind"] not in ("single", "multi"):
            _bad("A prioritisation project needs a single- or multiple-choice field")
        pos = b.get("positive") or (f["choices"][0] if f["choices"] else None)
        if pos not in f["choices"]:
            _bad(f"positive must be one of {', '.join(f['choices'])}")
        out.update(field_id=f["id"], field_key=f["key"], positive=pos)
        choices, positive = f["choices"], pos
        default_neg = [c for c in f["choices"] if c != pos and "further" not in c.lower() and "review" not in c.lower()]
    else:
        f = next((x for x in rv.load_fields(con) if x["id"] == current["field_id"]), None)
        choices, positive = (f["choices"] if f else []), current["positive"]
        default_neg = jloads(current["negatives"], [])
    if "negatives" in b or current is None:
        neg = b.get("negatives", default_neg)
        if not isinstance(neg, list) or any(x not in choices or x == positive for x in neg):
            _bad("negatives must be other choices of the field")
        if not neg:
            _bad("At least one choice must count as a negative example")
        out["negatives"] = [c for c in choices if c in neg]
    if "name" in b or current is None:
        name = str(b.get("name") or "").strip()[:160] or f"{f['label'] if f else ''} = {positive}"
        out["name"] = name
    return out


@router.get("/cases/{c}/prioritise/projects")
def list_projects(c: str, request: Request):
    st = state_of(request)
    rv._fields_ready(st, c)
    with st.ro(c) as case:
        return [_project_out(case.db, r, case.path) for r in case.db.execute("SELECT * FROM prio_projects ORDER BY id")]


@router.post("/cases/{c}/prioritise/projects")
def create_project(c: str, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    st = state_of(request)
    rv._fields_ready(st, c)
    with st.rw(c) as case:
        rv._begin(case)
        vals = _project_body(case.db, b)
        s = _settings(b.get("settings"))
        if case.db.execute("SELECT 1 FROM prio_projects WHERE field_id=? AND positive=? AND active=1",
                           (vals["field_id"], vals["positive"])).fetchone():
            _bad("An active project already exists for this field and choice", 409)
        pid = case.db.execute(
            "INSERT INTO prio_projects(name, field_id, field_key, positive, negatives, settings, created_at, created_by) "
            "VALUES (?,?,?,?,?,?,?,?)", (vals["name"], vals["field_id"], vals["field_key"], vals["positive"],
                                         json.dumps(vals["negatives"]), json.dumps(s), time.time(), actor_of(request))).lastrowid
        case.audit("prioritise.project.create", actor_of(request), f"prioritise:{pid}",
                   dict(vals, settings=s, note=DISCLAIMER))
        return _project_out(case.db, _need_project(case.db, pid), case.path)


@router.get("/cases/{c}/prioritise/projects/{pid}")
def get_project(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        return _project_out(case.db, _need_project(case.db, pid), case.path)


@router.put("/cases/{c}/prioritise/projects/{pid}")
def update_project(c: str, pid: int, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    with state_of(request).rw(c) as case:
        rv._begin(case)
        r = _need_project(case.db, pid)
        vals = _project_body(case.db, b, r)
        sets, params, detail = [], [], {}
        if "name" in b:
            sets.append("name=?"); params.append(vals["name"]); detail["name"] = vals["name"]
        if "negatives" in b:
            sets.append("negatives=?"); params.append(json.dumps(vals["negatives"]))
            detail["negatives"] = {"old": jloads(r["negatives"], []), "new": vals["negatives"]}
        if "settings" in b:
            old = _settings(jloads(r["settings"], {}))
            new = _settings(b["settings"], old)
            sets.append("settings=?"); params.append(json.dumps(new)); detail["settings"] = {"old": old, "new": new}
        if "active" in b:
            sets.append("active=?"); params.append(1 if b["active"] else 0); detail["active"] = bool(b["active"])
        if sets:
            case.db.execute(f"UPDATE prio_projects SET {', '.join(sets)} WHERE id=?", (*params, pid))
            case.audit("prioritise.project.update", actor_of(request), f"prioritise:{pid}", detail)
        return _project_out(case.db, _need_project(case.db, pid), case.path)


# ================================================================================================ training
class NotReady(Exception):
    pass


def labels_hash(lab: dict[int, int]) -> str:
    return hashlib.sha256("\n".join(f"{i}:{lab[i]}" for i in sorted(lab)).encode()).hexdigest()


def train(case: Case, pid: int, actor: str | None, trigger: str = "manual", force: bool = False, progress=None) -> dict:
    """Train a new model version from the current coding and score every document. Idempotent: with the same
    labels, settings and document set the current model is kept (no new version) unless force=True."""
    con = case.db
    t0 = time.time()
    proj = _need_project(con, pid)
    s = _settings(jloads(proj["settings"], {}))
    hist_id = con.execute("SELECT COALESCE(MAX(id), 0) FROM review_coding_history").fetchone()[0]
    lab_all = labels(con, proj)
    if progress:
        progress("features", 0, 3)
    corpus = get_corpus(con, case.path)
    lab = {i: v for i, v in lab_all.items() if i in corpus.pos}
    npos = sum(lab.values())
    nneg = len(lab) - npos
    if npos < s["min_each"] or nneg < s["min_each"]:
        raise NotReady(f"Training needs at least {s['min_each']} positive and {s['min_each']} negative coded documents "
                       f"(currently {npos} positive, {nneg} negative)")
    lh = labels_hash(lab)
    params = {"algorithm": ALGORITHM, "C": s["C"], "seed": s["seed"], "class_weight": "balanced",
              "max_features": MAX_FEATURES, "word_limit": WORD_LIMIT, "char_limit": CHAR_LIMIT,
              "group_weight": GROUP_WEIGHT, "positive": proj["positive"], "negatives": jloads(proj["negatives"], [])}
    cur = _model_row(con, proj)
    if (cur is not None and not force and cur["labels_sha256"] == lh and cur["corpus_sig"] == corpus.sig
            and jloads(cur["params"], {}) == json.loads(json.dumps(params))):
        rv._begin(case)
        case.audit("prioritise.train.unchanged", actor, f"prioritise:{pid}",
                   {"version": cur["version"], "labels_sha256": lh, "trigger": trigger,
                    "note": "same training labels, settings and documents: current model kept"})
        con.commit()
        return {"unchanged": True, "model": _model_out(cur, True)}
    ids = sorted(lab)
    ks = np.array([corpus.pos[i] for i in ids], dtype=np.int64)
    y = np.array([lab[i] for i in ids], dtype=float)
    if progress:
        progress("train", 1, 3)
    w, b = fit(corpus.rows(ks), y, s["C"])
    w = w.astype(np.float32).astype(np.float64)                  # exactly the stored (float32) coefficients
    cv, folds = cross_validated_auc(corpus, ks, y, s["C"], s["seed"])
    if progress:
        progress("score", 2, 3)
    z = corpus.all().dot(w) + b
    scores = np.round(_sigmoid(z) * 100.0, 2)
    coded = coded_ids(con, proj)
    train_auc = auc(z[ks], y)
    order = sorted(range(len(scores)), key=lambda k: (-scores[k], int(corpus.ids[k])))
    rank, r = {}, 0
    for k in order:
        iid = int(corpus.ids[k])
        if iid not in coded:
            r += 1
            rank[iid] = r
    hist = [0] * 20
    for k in range(len(scores)):
        if int(corpus.ids[k]) not in coded:
            hist[min(19, int(scores[k] // 5))] += 1
    blob = pack_model(corpus, w, b)
    msha = hashlib.sha256(blob).hexdigest()
    top_pos = [corpus.vocab[j] for j in np.argsort(-w, kind="stable")[:15] if w[j] > 0]
    top_neg = [corpus.vocab[j] for j in np.argsort(w, kind="stable")[:10] if w[j] < 0]
    metrics = {"cv_auc": None if cv is None else round(cv, 4), "cv_folds": folds,
               "train_auc": None if train_auc is None else round(train_auc, 4), "histogram_uncoded": hist,
               "uncoded": r, "likely_positive_uncoded": int(sum(1 for k in range(len(scores))
                                                               if scores[k] >= 50 and int(corpus.ids[k]) not in coded)),
               "top_positive_features": top_pos, "top_negative_features": top_neg,
               "seconds": round(time.time() - t0, 2), "coded_ignored": len(coded) - len(lab_all),
               "coded_outside_documents": len(lab_all) - len(lab)}
    rv._begin(case)
    if _need_project(con, pid)["model_id"] != proj["model_id"]:
        con.rollback()
        raise NotReady("Another training run finished first; try again")
    version = con.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM prio_models WHERE project_id=?", (pid,)).fetchone()[0]
    mid = con.execute(
        "INSERT INTO prio_models(project_id, version, trained_at, trained_by, trigger, positives, negatives, documents, "
        "features, labels_sha256, corpus_sig, history_id, params, metrics, model, model_sha256) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, version, time.time(), actor, trigger, npos, nneg, len(scores), corpus.n_features, lh, corpus.sig, hist_id,
         json.dumps(params), json.dumps(metrics), blob, msha)).lastrowid
    con.execute("DELETE FROM prio_scores WHERE project_id=?", (pid,))
    con.executemany("INSERT INTO prio_scores(project_id, item_id, model_id, score, rank) VALUES (?,?,?,?,?)",
                    [(pid, int(corpus.ids[k]), mid, float(scores[k]), rank.get(int(corpus.ids[k]))) for k in range(len(scores))])
    con.execute("UPDATE prio_projects SET model_id=? WHERE id=?", (mid, pid))
    case.audit("prioritise.train", actor, f"prioritise:{pid}", {
        "version": version, "model_id": mid, "trigger": trigger, "positives": npos, "negatives": nneg,
        "documents": len(scores), "features": corpus.n_features, "labels_sha256": lh, "model_sha256": msha,
        "cv_auc": metrics["cv_auc"], "params": params, "note": DISCLAIMER})
    con.commit()
    return {"unchanged": False, "model": _model_out(con.execute("SELECT * FROM prio_models WHERE id=?", (mid,)).fetchone(), True)}


def run_train_job(path: str, job_id: int, pid: int, actor: str | None, trigger: str, force: bool):
    case = Case(path)
    try:
        case.job_update(job_id, status="running", phase="features", started_at=time.time(), message="Building features")

        def progress(phase, done, total):
            case.job_update(job_id, phase=phase, done=done, total=total,
                            message={"features": "Building features", "train": "Training model",
                                     "score": "Scoring documents"}.get(phase, phase))
        res = train(case, pid, actor, trigger, force, progress)
        m = res["model"]
        case.job_update(job_id, status="done", phase="done", done=3, total=3, finished_at=time.time(), result=res,
                        message=("Model unchanged (no new coding)" if res["unchanged"] else
                                 f"Prioritisation model v{m['version']}: {m['positives']} positive / {m['negatives']} negative"))
    except BaseException as exc:  # noqa: BLE001
        try:
            if case.db.in_transaction:
                case.db.rollback()
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc) if isinstance(exc, NotReady) else f"{type(exc).__name__}: {exc}"
            case.job_update(job_id, status="failed", message=str(detail)[:2000], finished_at=time.time())
        except Exception:  # noqa: BLE001
            pass
    finally:
        case.close()
        with _RUN_LOCK:
            _RUNNING.discard((path, pid))


def start_training(st, path: str, pid: int, actor, trigger: str, force: bool = False) -> int | None:
    with _RUN_LOCK:
        if (path, pid) in _RUNNING:
            return None
        _RUNNING.add((path, pid))
    try:
        with st.rw(path=path) as case:
            job_id = case.job_create("prioritise", {"project_id": pid, "trigger": trigger})
    except BaseException:
        with _RUN_LOCK:
            _RUNNING.discard((path, pid))
        raise
    st.start_job_thread(path, job_id, run_train_job, path, job_id, pid, actor, trigger, force)
    return job_id


def after_coding(st, c: str, actor) -> list[int]:
    """Called after review coding is committed: start background retraining for projects whose field received
    `retrain_every` new decisions since their last model (or which just became trainable)."""
    started = []
    path = st.case_path(c)
    with st.ro(c) as case:
        con = case.db
        due = []
        for proj in con.execute("SELECT * FROM prio_projects WHERE active=1").fetchall():
            s = _settings(jloads(proj["settings"], {}))
            if not s["auto_retrain"] or (path, proj["id"]) in _RUNNING:
                continue
            model = _model_row(con, proj)
            n = _since_train(con, proj, model)
            if model is None:
                lab = labels(con, proj)
                npos = sum(lab.values())
                if npos >= s["min_each"] and len(lab) - npos >= s["min_each"]:
                    due.append(proj["id"])
            elif n >= s["retrain_every"]:
                due.append(proj["id"])
    for pid in due:
        j = start_training(st, path, pid, actor, "auto")
        if j:
            started.append(j)
    return started


@router.post("/cases/{c}/prioritise/projects/{pid}/train")
def train_api(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    st = state_of(request)
    path = st.case_path(c)
    with st.ro(c) as case:
        _need_project(case.db, pid)
    if b.get("wait"):
        with _RUN_LOCK:
            if (path, pid) in _RUNNING:
                _bad("Training is already running for this project", 409)
            _RUNNING.add((path, pid))
        try:
            case = Case(path)
            try:
                return train(case, pid, actor_of(request), "manual", bool(b.get("force")))
            except NotReady as e:
                _bad(str(e), 409)
            finally:
                if case.db.in_transaction:
                    case.db.rollback()
                case.close()
        finally:
            with _RUN_LOCK:
                _RUNNING.discard((path, pid))
    job = start_training(st, path, pid, actor_of(request), "manual", bool(b.get("force")))
    if job is None:
        _bad("Training is already running for this project", 409)
    return {"job_id": job}


# ================================================================================================ queue
def _score_map(con, pid: int, ids: list[int] | None = None) -> dict[int, tuple[float, int | None]]:
    if ids is None:
        return {r[0]: (r[1], r[2]) for r in con.execute("SELECT item_id, score, rank FROM prio_scores WHERE project_id=?", (pid,))}
    out = {}
    for part in chunks(ids):
        for r in con.execute(f"SELECT item_id, score, rank FROM prio_scores WHERE project_id=? AND item_id IN ({qmarks(len(part))})",
                             (pid, *part)):
            out[r[0]] = (r[1], r[2])
    return out


def _reviewable_ids(con) -> list[int]:
    return [r[0] for r in con.execute(f"SELECT i.id FROM items i WHERE {_REVIEWABLE} ORDER BY i.id", rv.NON_DOC_CATEGORIES)]


def _seeded_order(ids: list[int], seed: int, salt: str = "q") -> list[int]:
    return sorted(ids, key=lambda i: hashlib.sha256(f"{salt}:{seed}:{i}".encode()).digest())


def queue_ids(con, proj, limit: int) -> tuple[list[tuple[int, str]], dict]:
    """Next documents to review: [(item_id, reason)]. reason: high_score | uncertainty | random | training_sample."""
    s = _settings(jloads(proj["settings"], {}))
    coded = coded_ids(con, proj)
    sc = _score_map(con, proj["id"]) if proj["model_id"] else {}
    pool = [i for i in _reviewable_ids(con) if i not in coded]
    if not sc:
        return [(i, "training_sample") for i in _seeded_order(pool, s["seed"])[:limit]], {"coded": len(coded), "remaining": len(pool)}
    pool_s = [i for i in pool if i in sc]
    pool_s += [i for i in pool if i not in sc]                 # documents added after the last training: score 50
    score = lambda i: sc.get(i, (50.0, None))[0]                # noqa: E731
    top = sorted(pool_s, key=lambda i: (-score(i), i))
    unc = sorted(pool_s, key=lambda i: (abs(score(i) - 50.0), i))
    rnd = _seeded_order(pool_s, s["seed"] + len(coded), "r")
    primary, prim_reason = (top, "high_score") if s["mode"] == "relevance" else (unc, "uncertainty")
    sample, samp_reason = (unc, "uncertainty") if s["mode"] == "relevance" else (rnd, "random")
    every = s["uncertainty_every"]
    out, taken, pi, si = [], set(), 0, 0
    while len(out) < min(limit, len(pool_s)):
        g = len(coded) + len(out)
        if every and g % every == every - 1:
            while si < len(sample) and sample[si] in taken:
                si += 1
            if si < len(sample):
                out.append((sample[si], samp_reason)); taken.add(sample[si])
                continue
        while pi < len(primary) and primary[pi] in taken:
            pi += 1
        if pi >= len(primary):
            break
        out.append((primary[pi], prim_reason)); taken.add(primary[pi])
    return out, {"coded": len(coded), "remaining": len(pool_s)}


@router.get("/cases/{c}/prioritise/projects/{pid}/queue")
def queue(c: str, pid: int, request: Request, limit: int = 25):
    limit = max(1, min(500, int(limit)))
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _need_project(con, pid)
        q, info = queue_ids(con, proj, limit)
        ids = [i for i, _ in q]
        sc = _score_map(con, pid, ids)
        items = rv.with_coding(con, ids)
        why = dict(q)
        for it in items:
            s = sc.get(it["id"])
            it["priority"] = {"score": s[0] if s else None, "rank": s[1] if s else None, "reason": why[it["id"]]}
        model = _model_row(con, proj)
        return {"project": _project_out(con, proj, case.path), "items": items, "coded": info["coded"],
                "remaining": info["remaining"], "model_version": model["version"] if model else None,
                "disclaimer": DISCLAIMER}


@router.post("/cases/{c}/prioritise/projects/{pid}/batch")
def queue_batch(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    try:
        size = int(b.get("size") or 50)
    except (TypeError, ValueError):
        _bad("size must be a number")
    if not 1 <= size <= 2000:
        _bad("size must be between 1 and 2000")
    reviewer = (str(b.get("reviewer")).strip()[:120] or None) if b.get("reviewer") else None
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        proj = _need_project(con, pid)
        inb = {r[0] for r in con.execute("SELECT DISTINCT bi.item_id FROM review_batch_items bi JOIN review_batches rb "
                                         "ON rb.id=bi.batch_id WHERE rb.status<>'completed'")}
        q, _ = queue_ids(con, proj, size + len(inb))
        q = [(i, r) for i, r in q if i not in inb][:size]
        if not q:
            _bad("No unreviewed documents left for this project (or they are all in open batches)")
        name = str(b.get("name") or "").strip()[:120] or f"Prioritised · {proj['name']}"
        model = _model_row(con, proj)
        rv._begin(case)
        ids = [i for i, _ in q]
        source = {"type": "items", "item_ids": ids, "origin": "prioritise", "project_id": pid,
                  "model_version": model["version"] if model else None}
        options = {"size": size, "order": "priority", "keep_families": False, "exclude_duplicates": False}
        n0 = con.execute("SELECT COUNT(*) FROM review_batches WHERE name LIKE ?", (name.replace("%", "") + " %",)).fetchone()[0]
        bname = f"{name} {n0 + 1:03d}"
        bid = con.execute("INSERT INTO review_batches(name, source, options, reviewer, created_at, created_by) VALUES (?,?,?,?,?,?)",
                          (bname, json.dumps(source), json.dumps(options), reviewer, time.time(), actor)).lastrowid
        con.executemany("INSERT INTO review_batch_items(batch_id, item_id, position) VALUES (?,?,?)",
                        [(bid, i, p) for p, i in enumerate(ids)])
        reasons = Counter(r for _, r in q)
        case.audit("review.batch.create", actor, f"batch:{bid}", {"name": bname, "documents": len(ids), "source": source,
                                                                  "options": options, "reviewer": reviewer})
        case.audit("prioritise.batch", actor, f"prioritise:{pid}", {"batch_id": bid, "documents": len(ids),
                                                                     "reasons": dict(reasons), "note": DISCLAIMER})
        return rv._batch_out(con, con.execute("SELECT * FROM review_batches WHERE id=?", (bid,)).fetchone())


# ================================================================================================ explanations
def explain_item(con, path: str, proj, iid: int, top: int = 8) -> dict | None:
    if not proj["model_id"]:
        return None
    m = _model(con, proj["model_id"], path)
    if m is None:
        return None
    row = con.execute(_DOC_SQL + "WHERE i.id=?", (iid,)).fetchone()
    if row is None:
        return None
    text = _texts(con, [iid]).get(iid, "")
    cnt, grams = doc_counts(row, text)
    idx, val = vectorise(cnt, m["index"], m["idf"])
    contrib = val * m["coef"][idx] if len(idx) else np.zeros(0)
    z = float(contrib.sum()) + m["intercept"]
    terms: dict[tuple[str, str], float] = {}
    chars_total = 0.0
    for j, cval in zip(idx.tolist(), contrib.tolist()):
        f = m["vocab"][j]
        p, t = f.split(":", 1)
        if p == "c":
            chars_total += cval
            ws = grams.get(f) or []
            for w in ws:
                terms[("w", w)] = terms.get(("w", w), 0.0) + cval / len(ws)
        else:
            terms[(p, t)] = terms.get((p, t), 0.0) + cval
    ranked = sorted(terms.items(), key=lambda kv: (-abs(kv[1]), kv[0]))

    def out(sign):
        sel = [kv for kv in ranked if (kv[1] > 0) == (sign > 0) and abs(kv[1]) > 1e-6][:top if sign > 0 else max(3, top // 2)]
        return [{"term": t, "kind": KIND_LABEL.get(p, p), "weight": round(v, 4), "highlight": p in ("w", "s")}
                for (p, t), v in sel]
    sc = con.execute("SELECT score, rank, model_id FROM prio_scores WHERE project_id=? AND item_id=?", (proj["id"], iid)).fetchone()
    model = _model_row(con, proj)
    return {"project_id": proj["id"], "project": proj["name"], "field_key": proj["field_key"], "positive": proj["positive"],
            "score": sc["score"] if sc else round(float(_sigmoid(z)) * 100, 2), "rank": sc["rank"] if sc else None,
            "model_version": model["version"] if model else None, "for": out(1), "against": out(-1),
            "baseline": round(m["intercept"], 4), "characters_share": round(chars_total, 4),
            "note": "Contributions = tf-idf value x model weight (log-odds). Character patterns are attributed to the words "
                    "containing them.", "disclaimer": DISCLAIMER}


@router.get("/cases/{c}/prioritise/items/{iid}")
def item_priority(c: str, iid: int, request: Request, project: int | None = None):
    with state_of(request).ro(c) as case:
        con = case.db
        rv._need_item(con, iid)
        rows = ([_need_project(con, project)] if project else
                con.execute("SELECT * FROM prio_projects WHERE active=1 AND model_id IS NOT NULL ORDER BY id").fetchall())
        out = []
        for p in rows:
            e = explain_item(con, case.path, p, iid)
            if e:
                out.append(e)
        return {"item_id": iid, "projects": out, "disclaimer": DISCLAIMER}


@router.post("/cases/{c}/prioritise/scores")
def scores(c: str, request: Request, body: dict = Body(...)):
    b = rv._dict(body)
    ids = int_list(b.get("item_ids"))[:5000]
    with state_of(request).ro(c) as case:
        _need_project(case.db, int(b.get("project_id") or 0))
        sc = _score_map(case.db, int(b["project_id"]), ids)
        return {"scores": {str(i): {"score": v[0], "rank": v[1]} for i, v in sc.items()}}


def apply_query(con, ids: list[int], spec: dict) -> tuple[list[int], dict[int, float], bool]:
    """review/query integration: filter ids by score range and/or sort by score. Returns (ids, scores, sorted)."""
    spec = rv._dict(spec, "prioritise")
    try:
        pid = int(spec.get("project_id"))
    except (TypeError, ValueError):
        _bad("prioritise.project_id is required")
    _need_project(con, pid)
    sc = {i: v[0] for i, v in _score_map(con, pid, ids).items()}
    lo, hi = spec.get("min"), spec.get("max")
    if lo is not None or hi is not None:
        lo = -1.0 if lo is None else float(lo)
        hi = 101.0 if hi is None else float(hi)
        ids = [i for i in ids if i in sc and lo <= sc[i] <= hi]
    srt = spec.get("sort")
    if srt in ("desc", "asc"):
        sgn = -1 if srt == "desc" else 1
        ids = sorted(ids, key=lambda i: (i not in sc, sgn * sc.get(i, 0.0), i))
        return ids, sc, True
    return ids, sc, False


# ================================================================================================ dashboard / elusion
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float, float]:
    if n <= 0:
        return 0.0, 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return p, max(0.0, c - h), min(1.0, c + h)


def _elusion_out(con, proj, r) -> dict:
    ids = [x[0] for x in con.execute("SELECT item_id FROM prio_elusion_items WHERE test_id=? ORDER BY position", (r["id"],))]
    lab = labels(con, proj)
    coded = coded_ids(con, proj)
    reviewed = [i for i in ids if i in coded]
    k = sum(1 for i in reviewed if lab.get(i) == 1)
    n = len(reviewed)
    p, lo, hi = wilson(k, n)
    pop, found = r["population"], r["found"]
    est = None
    if n:
        el, el_lo, el_hi = p * pop, lo * pop, hi * pop
        rec = lambda e: found / (found + e) if (found + e) > 0 else None   # noqa: E731
        est = {"elusion_rate": round(p, 4), "elusion_low": round(lo, 4), "elusion_high": round(hi, 4),
               "eluded": round(el, 1), "eluded_low": round(el_lo, 1), "eluded_high": round(el_hi, 1),
               "recall": None if rec(el) is None else round(rec(el), 4),
               "recall_low": None if rec(el_hi) is None else round(rec(el_hi), 4),
               "recall_high": None if rec(el_lo) is None else round(rec(el_lo), 4)}
    m = con.execute("SELECT version FROM prio_models WHERE id=?", (r["model_id"],)).fetchone()
    return {"id": r["id"], "cutoff": r["cutoff"], "population": pop, "found": found, "sample_size": r["sample_size"],
            "seed": r["seed"], "batch_id": r["batch_id"], "model_version": m[0] if m else None,
            "created_at": iso(r["created_at"]), "created_by": r["created_by"], "reviewed": n, "positives": k,
            "complete": n >= len(ids), "item_ids": ids, "estimate": est,
            "note": "Estimate: 95% Wilson interval of the elusion rate in a random sample of the discard pile; recall = "
                    "relevant found / (found + estimated relevant left in the discard pile)."}


@router.post("/cases/{c}/prioritise/projects/{pid}/elusion")
def create_elusion(c: str, pid: int, request: Request, body: dict = Body(default={})):
    b = rv._dict(body)
    try:
        cutoff = float(b.get("cutoff", 50))
        n = int(b.get("sample_size") or 100)
    except (TypeError, ValueError):
        _bad("cutoff and sample_size must be numbers")
    if not 0 < cutoff <= 100:
        _bad("cutoff must be between 0 and 100")
    if not 1 <= n <= 5000:
        _bad("sample_size must be between 1 and 5000")
    actor = actor_of(request)
    with state_of(request).rw(c) as case:
        con = case.db
        rv._begin(case)
        proj = _need_project(con, pid)
        if not proj["model_id"]:
            _bad("Train a model before running an elusion test", 409)
        s = _settings(jloads(proj["settings"], {}))
        seed = int(b.get("seed", s["seed"]))
        coded = coded_ids(con, proj)
        pile = [r[0] for r in con.execute("SELECT item_id FROM prio_scores WHERE project_id=? AND score<? ORDER BY item_id",
                                          (pid, cutoff)) if r[0] not in coded]
        if not pile:
            _bad("No uncoded documents score below the cutoff")
        rng = random.Random(seed)
        sample = sorted(rng.sample(pile, min(n, len(pile))))
        rng.shuffle(sample)
        found = sum(labels(con, proj).values())
        tid = con.execute("INSERT INTO prio_elusion(project_id, model_id, cutoff, population, found, sample_size, seed, "
                          "created_at, created_by) VALUES (?,?,?,?,?,?,?,?,?)",
                          (pid, proj["model_id"], cutoff, len(pile), found, len(sample), seed, time.time(), actor)).lastrowid
        sc = _score_map(con, pid, sample)
        con.executemany("INSERT INTO prio_elusion_items(test_id, item_id, position, score) VALUES (?,?,?,?)",
                        [(tid, i, p, sc.get(i, (None,))[0]) for p, i in enumerate(sample)])
        bid = None
        if b.get("create_batch", True):
            name = f"Elusion test {tid} · {proj['name']}"
            src = {"type": "items", "item_ids": sample, "origin": "prioritise.elusion", "project_id": pid, "test_id": tid}
            opts = {"size": len(sample), "order": "random", "keep_families": False, "exclude_duplicates": False}
            reviewer = (str(b.get("reviewer")).strip()[:120] or None) if b.get("reviewer") else None
            bid = con.execute("INSERT INTO review_batches(name, source, options, reviewer, created_at, created_by) VALUES (?,?,?,?,?,?)",
                              (name, json.dumps(src), json.dumps(opts), reviewer, time.time(), actor)).lastrowid
            con.executemany("INSERT INTO review_batch_items(batch_id, item_id, position) VALUES (?,?,?)",
                            [(bid, i, p) for p, i in enumerate(sample)])
            con.execute("UPDATE prio_elusion SET batch_id=? WHERE id=?", (bid, tid))
            case.audit("review.batch.create", actor, f"batch:{bid}", {"name": name, "documents": len(sample), "source": src,
                                                                      "options": opts, "reviewer": reviewer})
        case.audit("prioritise.elusion.create", actor, f"prioritise:{pid}", {
            "test_id": tid, "cutoff": cutoff, "population": len(pile), "sample_size": len(sample), "seed": seed,
            "found": found, "batch_id": bid, "model_id": proj["model_id"]})
        return _elusion_out(con, proj, con.execute("SELECT * FROM prio_elusion WHERE id=?", (tid,)).fetchone())


@router.get("/cases/{c}/prioritise/projects/{pid}/elusion/{tid}")
def get_elusion(c: str, pid: int, tid: int, request: Request):
    with state_of(request).ro(c) as case:
        proj = _need_project(case.db, pid)
        r = case.db.execute("SELECT * FROM prio_elusion WHERE id=? AND project_id=?", (tid, pid)).fetchone()
        if not r:
            _bad("Elusion test not found", 404)
        return _elusion_out(case.db, proj, r)


@router.get("/cases/{c}/prioritise/projects/{pid}/models")
def models(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        _need_project(case.db, pid)
        return [_model_out(r, True) for r in case.db.execute(
            "SELECT id, version, trained_at, trained_by, trigger, positives, negatives, documents, features, labels_sha256, "
            "model_sha256, params, metrics FROM prio_models WHERE project_id=? ORDER BY version DESC", (pid,))]


@router.get("/cases/{c}/prioritise/projects/{pid}/dashboard")
def dashboard(c: str, pid: int, request: Request):
    with state_of(request).ro(c) as case:
        con = case.db
        proj = _need_project(con, pid)
        lab = labels(con, proj)
        coded = coded_ids(con, proj)
        docs_ids = _reviewable_ids(con)
        docs = len(docs_ids)
        sc = _score_map(con, pid) if proj["model_id"] else {}
        bins = [{"from": k * 5, "to": k * 5 + 5, "uncoded": 0, "positive": 0, "negative": 0} for k in range(20)]
        exp, likely = 0.0, 0
        for iid, (s, _) in sc.items():
            bn = bins[min(19, int(s // 5))]
            if iid in lab:
                bn["positive" if lab[iid] else "negative"] += 1
            elif iid not in coded:
                bn["uncoded"] += 1
                exp += s / 100.0
                likely += s >= 50
        npos = sum(lab.values())
        tests = [_elusion_out(con, proj, r) for r in con.execute(
            "SELECT * FROM prio_elusion WHERE project_id=? ORDER BY id DESC", (pid,))]
        for t in tests:
            t.pop("item_ids", None)
        hist = [_model_out(r) for r in con.execute(
            "SELECT id, version, trained_at, trained_by, trigger, positives, negatives, documents, features, labels_sha256, "
            "model_sha256, metrics FROM prio_models WHERE project_id=? ORDER BY version DESC LIMIT 50", (pid,))]
        by_day = [{"day": d, "positive": p, "coded": n} for d, n, p in con.execute(
            "SELECT date(h.at, 'unixepoch') d, COUNT(DISTINCT h.item_id), "
            "COUNT(DISTINCT CASE WHEN h.new_value LIKE ? THEN h.item_id END) FROM review_coding_history h "
            "WHERE h.field_id=? GROUP BY d ORDER BY d DESC LIMIT 30", (f"%{json.dumps(proj['positive'])[1:-1]}%", proj["field_id"]))][::-1]
        return {"project": _project_out(con, proj, case.path), "documents": docs, "coded": len(coded), "positives": npos,
                "negatives": len(lab) - npos, "ignored": len(coded) - len(lab), "uncoded": docs - len(coded & set(docs_ids)),
                "histogram": bins if sc else [], "estimate": {"likely_relevant_uncoded": likely, "expected_relevant_uncoded": round(exp, 1),
                                                              "note": "Model estimate (sum of scores of uncoded documents). "
                                                                      "Validate with an elusion test."} if sc else None,
                "models": hist, "elusion": tests, "by_day": by_day, "disclaimer": DISCLAIMER}
