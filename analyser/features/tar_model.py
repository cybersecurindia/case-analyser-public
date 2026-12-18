"""Technology-assisted review — model and statistics (no FastAPI; used by analyser/features/tar.py).

Everything here is a REVIEW AID. Rankings and estimates order and measure the examiner's review; relevance decisions
are the examiner's.

Features (feature version FEATURE_VERSION):
  * word unigrams of the extracted text (first WORD_LIMIT characters), tokenised with the same rules as the case's
    full-text index (analyser/core/fts_tokenizer.py: Unicode letters / digits plus the combining marks of Indic
    scripts, so Devanagari words stay whole; Latin diacritics folded é -> e; lower-cased) — English and Hindi alike;
  * e-mail subject words, file-name words, sender / recipient domains, custodian, category, file type;
  * TF-IDF (sublinear tf, smooth idf over every reviewable document of the case), text and metadata blocks each
    L2-normalised and weighted (text 1.0, metadata 0.5; same weights as prioritise.py), then the whole vector.
  Character n-grams (used by prioritise.py) are NOT used: they multiply memory ~10x and the TAR literature's baseline
  (word unigrams + logistic regression) is the reference method.

Classifier: L2-regularised logistic regression, balanced class weights, fitted with prioritise.fit (L-BFGS, pure
numpy) on the training documents only — columns that occur in no training document get weight 0 exactly, so they
are dropped before fitting (identical optimum, much faster). Cold start from zero every time: the model depends
only on the labels, never on the order or timing of earlier retrains, so the same coding history always gives the
same ranking (ties broken by item id).

Statistics: exact Clopper-Pearson binomial intervals, sample-size planning for elusion tests, the knee stopping
heuristic (after Cormack & Grossman 2016) and recent-yield checks.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import zlib
from collections import Counter, OrderedDict

import numpy as np

from analyser.api.util import chunks, jloads, qmarks
from analyser.core.fts_tokenizer import TOKENCHARS
from analyser.features import prioritise as pr
from analyser.features import review as rv

FEATURE_VERSION = "tar-f1"
TOKENIZER_VERSION = "fts-unicode61-indic-v1"
ALGORITHM = ("tf-idf word unigrams (FTS tokenizer rules) + metadata / L2 logistic regression "
             "(L-BFGS, balanced class weights, cold start) tar-v1")
WORD_LIMIT = 30_000
MAX_FEATURES = 200_000
GROUP_WEIGHT = {"w": 1.0, "m": 0.5}
KIND_LABEL = {"w": "text", "s": "subject", "n": "file name", "fd": "sender domain", "td": "recipient domain",
              "cu": "custodian", "ca": "category", "ex": "file type"}

# ------------------------------------------------------------------------------------------------ tokenizer
_TC = frozenset(TOKENCHARS)
_TOKEN = re.compile("(?:[^\\W_]|[" + re.escape(TOKENCHARS) + "])+")
_STOP = pr._STOP


def _fold_latin(tok: str) -> str:
    """unicode61 remove_diacritics: fold Latin letters with diacritics (é -> e); Indic marks are token characters."""
    if tok.isascii():
        return tok
    import unicodedata
    out = []
    for ch in tok:
        o = ord(ch)
        if 0x00C0 <= o <= 0x024F or 0x1E00 <= o <= 0x1EFF:
            d = unicodedata.normalize("NFD", ch)
            out.append("".join(c for c in d if not unicodedata.combining(c)) or ch)
        elif unicodedata.combining(ch) and ch not in _TC:
            continue
        else:
            out.append(ch)
    return "".join(out)


def tokens(text: str) -> list[str]:
    """Words as the full-text index sees them (lower-case, diacritics folded, Indic words whole)."""
    return [_fold_latin(t) for t in _TOKEN.findall(text.lower())]


def words(text: str) -> list[str]:
    out = []
    for t in tokens(text):
        if 2 <= len(t) <= 40 and t not in _STOP and not (t.isdigit() and (len(t) < 3 or len(t) > 15)):
            out.append(t)
    return out


def _domain(addr) -> str | None:
    if not isinstance(addr, str) or "@" not in addr:
        return None
    return addr.rsplit("@", 1)[1].strip().strip(">").lower() or None


def doc_counts(row, text: str | None) -> Counter:
    cnt: Counter = Counter()
    for w, n in Counter(words((text or "")[:WORD_LIMIT])).items():
        cnt["w:" + w] += n
    if row["subject"]:
        for w in words(row["subject"]):
            cnt["s:" + w] += 1
    stem = (row["name"] or "").rsplit(".", 1)[0]
    for w in words(re.sub(r"([a-z])([A-Z])", r"\1 \2", stem)):
        cnt["n:" + w] += 1
    fd = _domain(row["from_addr"])
    if fd:
        cnt["fd:" + fd] += 1
    for a in (jloads(row["to_addrs"], []) or []) + (jloads(row["cc_addrs"], []) or []):
        d = _domain(a)
        if d:
            cnt["td:" + d] = 1
    if row["custodian"]:
        cnt["cu:" + row["custodian"]] += 1
    if row["category"]:
        cnt["ca:" + row["category"]] += 1
    if row["ext"]:
        cnt["ex:" + str(row["ext"]).lower()] += 1
    return cnt


def _is_text(f: str) -> bool:
    p = f.split(":", 1)[0]
    return p in ("w", "s")


# ------------------------------------------------------------------------------------------------ corpus
def corpus_signature(con) -> str:
    return FEATURE_VERSION + ":" + pr.corpus_signature(con).split(":", 1)[1]


class Corpus:
    """Every reviewable document of the case as a CSR tf-idf matrix (rows in ascending item id, float32)."""

    def __init__(self, con, sig: str, progress=None):
        t0 = time.time()
        self.sig = sig
        rows = con.execute(pr._DOC_SQL + f"WHERE {pr._REVIEWABLE} ORDER BY i.id", rv.NON_DOC_CATEGORIES).fetchall()
        ids = [r["id"] for r in rows]
        fid: dict[str, int] = {}
        ptr = [0]
        f_all: list[int] = []
        c_all: list[int] = []
        for n_done, part in enumerate(chunks(list(range(len(rows))), 1000)):
            texts = pr._texts(con, [ids[k] for k in part])
            for k in part:
                cnt = doc_counts(rows[k], texts.get(ids[k], ""))
                for f, n in cnt.items():
                    j = fid.get(f)
                    if j is None:
                        j = fid[f] = len(fid)
                    f_all.append(j)
                    c_all.append(n)
                ptr.append(len(f_all))
            if progress:
                progress(min(len(rows), (n_done + 1) * 1000), len(rows))
        n = len(rows)
        F = np.asarray(f_all, dtype=np.int64)
        Cn = np.asarray(c_all, dtype=np.float64)
        names = list(fid)
        df = np.bincount(F, minlength=len(names)) if len(F) else np.zeros(len(names), np.int64)
        min_df = 2 if n >= 30 else 1
        keep = [(names[j], int(df[j])) for j in range(len(names))
                if df[j] >= min_df and not (n >= 50 and df[j] > 0.9 * n)]
        keep.sort(key=lambda x: (-x[1], x[0]))
        keep = keep[:MAX_FEATURES]
        keep.sort(key=lambda x: x[0])                       # deterministic column order (feature name)
        self.vocab = [f for f, _ in keep]
        self.index = {f: j for j, f in enumerate(self.vocab)}
        self.idf = np.array([math.log((1 + n) / (1 + d)) + 1.0 for _, d in keep], dtype=np.float64)
        self.is_meta = np.array([0 if _is_text(f) else 1 for f in self.vocab], dtype=np.int64)
        remap = np.full(len(names), -1, dtype=np.int64)
        for j, f in enumerate(self.vocab):
            remap[fid[f]] = j
        doc = np.repeat(np.arange(n, dtype=np.int64), np.diff(np.asarray(ptr, dtype=np.int64)))
        col = remap[F] if len(F) else np.zeros(0, np.int64)
        ok = col >= 0
        doc, col, Cn = doc[ok], col[ok], Cn[ok]
        val = (1.0 + np.log(Cn)) * self.idf[col] if len(col) else np.zeros(0)
        g = self.is_meta[col] if len(col) else np.zeros(0, np.int64)
        key = doc * 2 + g
        gn = np.sqrt(np.bincount(key, weights=val * val, minlength=2 * n))
        wgt = np.where(g == 1, GROUP_WEIGHT["m"], GROUP_WEIGHT["w"])
        val = val * wgt / np.where(gn[key] > 0, gn[key], 1.0)
        dn = np.sqrt(np.bincount(doc, weights=val * val, minlength=n))
        val = val / np.where(dn[doc] > 0, dn[doc], 1.0)
        order = np.lexsort((col, doc))
        self.indices = col[order].astype(np.int32)
        self.data = val[order].astype(np.float32)
        self.indptr = np.concatenate([[0], np.cumsum(np.bincount(doc, minlength=n))]).astype(np.int64)
        self.ids = np.asarray(ids, dtype=np.int64)
        self.pos = {iid: k for k, iid in enumerate(ids)}
        self.n_features = len(self.vocab)
        h = hashlib.sha256()
        h.update(json.dumps(self.vocab, ensure_ascii=False).encode("utf-8"))
        h.update(np.ascontiguousarray(self.idf).tobytes())
        self.vectors_sha256 = h.hexdigest()
        self.build_seconds = round(time.time() - t0, 2)

    def rows(self, ks: np.ndarray, f64: bool = True) -> pr.Csr:
        ks = np.asarray(ks, dtype=np.int64)
        starts = self.indptr[ks]
        lens = self.indptr[ks + 1] - starts
        ptr = np.concatenate([[0], np.cumsum(lens)]).astype(np.int64)
        total = int(ptr[-1])
        take = np.repeat(starts - ptr[:-1], lens) + np.arange(total, dtype=np.int64) if total else np.zeros(0, np.int64)
        d = self.data[take]
        return pr.Csr(ptr, self.indices[take], d.astype(np.float64) if f64 else d, self.n_features)

    def ks(self, item_ids) -> np.ndarray:
        return np.array([self.pos[i] for i in item_ids if i in self.pos], dtype=np.int64)


_CACHE: "OrderedDict[str, Corpus]" = OrderedDict()
_SCOPE: "OrderedDict[tuple, pr.Csr]" = OrderedDict()
_LOCK = threading.Lock()
_BUILD = threading.Lock()


def get_corpus(con, path: str, progress=None) -> Corpus:
    sig = corpus_signature(con)
    with _LOCK:
        c = _CACHE.get(path)
        if c is not None and c.sig == sig:
            _CACHE.move_to_end(path)
            return c
    with _BUILD:                         # one build at a time (CPU / memory); re-check after waiting
        with _LOCK:
            c = _CACHE.get(path)
            if c is not None and c.sig == sig:
                return c
        c = Corpus(con, sig, progress)
        with _LOCK:
            _CACHE[path] = c
            while len(_CACHE) > 2:
                _CACHE.popitem(last=False)
            for k in [k for k in _SCOPE if k[0] == path]:
                del _SCOPE[k]
    return c


def scope_matrix(corpus: Corpus, path: str, key: str, ks: np.ndarray) -> pr.Csr:
    k = (path, corpus.sig, key)
    with _LOCK:
        m = _SCOPE.get(k)
        if m is not None:
            return m
    m = corpus.rows(ks, f64=False)
    m._rowrep = None                     # only .dot via score() is used on scope matrices
    with _LOCK:
        _SCOPE[k] = m
        while len(_SCOPE) > 6:
            _SCOPE.popitem(last=False)
    return m


def clear_cache():
    with _LOCK:
        _CACHE.clear()
        _SCOPE.clear()


# ------------------------------------------------------------------------------------------------ model
FIT_GTOL = 1e-5          # max |gradient| at convergence (ranking is insensitive below this; deterministic either way)
FIT_MAX_ITER = 300
SCORE_THREADS = 4


def fit(X: pr.Csr, y: np.ndarray, C: float) -> tuple[np.ndarray, float]:
    """L2-regularised logistic regression, balanced class weights, unpenalised intercept (same objective as
    prioritise.fit), L-BFGS from zero with the TAR tolerance."""
    n, npos = len(y), int(y.sum())
    sw = np.where(y == 1, n / (2.0 * max(1, npos)), n / (2.0 * max(1, n - npos)))
    ys = 2.0 * y - 1.0
    V = X.n_cols

    def fg(theta):
        w, b = theta[:V], theta[V]
        m = ys * (X.dot(w) + b)
        loss = float(np.sum(sw * np.logaddexp(0.0, -m))) + 0.5 / C * pr._dot(w, w)
        gz = -sw * ys * pr._sigmoid(-m)
        return loss, np.concatenate([X.tdot(gz) + w / C, [gz.sum()]])
    theta = pr._lbfgs(fg, np.zeros(V + 1), max_iter=FIT_MAX_ITER, gtol=FIT_GTOL)
    return theta[:V], float(theta[V])


def train_model(corpus: Corpus, train_ks: np.ndarray, y: np.ndarray, C: float) -> tuple[np.ndarray, np.ndarray, float]:
    """Fit on the training rows only. Returns (feature columns, their coefficients, intercept)."""
    X = corpus.rows(train_ks)
    cols, inv = np.unique(X.indices, return_inverse=True)
    Xc = pr.Csr(X.indptr, inv.astype(np.int64), X.data, len(cols))
    w, b = fit(Xc, y.astype(float), C)
    w = w.astype(np.float32).astype(np.float64)        # exactly the stored coefficients
    return cols.astype(np.int64), w, float(b)


def score(X: pr.Csr, wfull: np.ndarray, b: float) -> np.ndarray:
    """X @ w + b, rows split over SCORE_THREADS threads (numpy releases the GIL). Each row's sum is computed the same
    way whatever the split, so the result is identical."""
    n = X.n_rows
    out = np.zeros(n)
    if not n or not len(X.data):
        return out + b

    def part(lo, hi):
        s, e = int(X.indptr[lo]), int(X.indptr[hi])
        if e <= s:
            return
        p = np.empty(e - s + 1)
        np.multiply(X.data[s:e], wfull[X.indices[s:e]], out=p[:-1])
        p[-1] = 0.0
        starts = X.indptr[lo:hi] - s
        z = np.add.reduceat(p, starts)
        z[X.indptr[lo + 1:hi + 1] == X.indptr[lo:hi]] = 0.0     # empty rows
        out[lo:hi] = z
    k = max(1, min(SCORE_THREADS, n // 5000))
    bounds = [n * i // k for i in range(k + 1)]
    if k == 1:
        part(0, n)
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(k) as ex:
            list(ex.map(lambda i: part(bounds[i], bounds[i + 1]), range(k)))
    return out + b


def full_weights(n_features: int, cols: np.ndarray, w: np.ndarray) -> np.ndarray:
    full = np.zeros(n_features)
    full[cols] = w
    return full


def rank_order(z: np.ndarray, ids: np.ndarray) -> np.ndarray:
    """Indices sorted by score descending, then item id ascending (deterministic tie-break)."""
    return np.lexsort((ids, -z))


def pack_model(corpus: Corpus, cols: np.ndarray, w: np.ndarray, b: float) -> bytes:
    import base64
    return zlib.compress(json.dumps({
        "algorithm": ALGORITHM, "feature_version": FEATURE_VERSION, "tokenizer": TOKENIZER_VERSION,
        "features": [corpus.vocab[j] for j in cols.tolist()],
        "idf": base64.b64encode(np.ascontiguousarray(corpus.idf[cols], dtype=np.float64).tobytes()).decode("ascii"),
        "coef": base64.b64encode(np.ascontiguousarray(w, dtype=np.float32).tobytes()).decode("ascii"),
        "intercept": b, "group_weight": GROUP_WEIGHT, "word_limit": WORD_LIMIT,
        "vectors_sha256": corpus.vectors_sha256}, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)


def unpack_model(blob: bytes) -> dict:
    import base64
    d = json.loads(zlib.decompress(blob).decode("utf-8"))
    d["coef"] = np.frombuffer(base64.b64decode(d["coef"]), dtype=np.float32).astype(np.float64)
    d["idf"] = np.frombuffer(base64.b64decode(d["idf"]), dtype=np.float64)
    return d


def pack_labels(lab: dict[int, int]) -> bytes:
    return zlib.compress(json.dumps([[i, lab[i]] for i in sorted(lab)], separators=(",", ":")).encode(), 6)


def unpack_labels(blob: bytes | None) -> dict[int, int]:
    if not blob:
        return {}
    return {int(i): int(v) for i, v in json.loads(zlib.decompress(blob).decode())}


def labels_sha(lab: dict[int, int]) -> str:
    return pr.labels_hash(lab)


def ranking_sha(ranked_ids) -> str:
    return hashlib.sha256(",".join(str(int(i)) for i in ranked_ids).encode()).hexdigest()


def explain(corpus: Corpus, k: int, wfull: np.ndarray, b: float, top: int = 8) -> dict:
    """Contribution of each feature of one document = tf-idf value x coefficient (log-odds)."""
    s, e = int(corpus.indptr[k]), int(corpus.indptr[k + 1])
    cols = corpus.indices[s:e].astype(np.int64)
    vals = corpus.data[s:e].astype(np.float64)
    contrib = vals * wfull[cols]
    z = float(contrib.sum()) + b
    items = [(corpus.vocab[j], float(c)) for j, c in zip(cols.tolist(), contrib.tolist()) if abs(c) > 1e-6]
    items.sort(key=lambda x: (-abs(x[1]), x[0]))

    def out(sign, n):
        sel = [x for x in items if (x[1] > 0) == (sign > 0)][:n]
        res = []
        for f, c in sel:
            p, t = f.split(":", 1)
            res.append({"term": t, "kind": KIND_LABEL.get(p, p), "weight": round(c, 4), "highlight": p in ("w", "s")})
        return res
    return {"for": out(1, top), "against": out(-1, max(3, top // 2)), "baseline": round(b, 4), "log_odds": round(z, 4),
            "probability": round(1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, z)))), 4)}


def top_features(corpus: Corpus, cols: np.ndarray, w: np.ndarray, n: int = 15) -> dict:
    o = np.lexsort((cols, -w))
    pos = [corpus.vocab[int(cols[i])] for i in o[:n] if w[i] > 0]
    o2 = np.lexsort((cols, w))
    neg = [corpus.vocab[int(cols[i])] for i in o2[:max(5, n // 2)] if w[i] < 0]
    return {"positive": pos, "negative": neg}


# ------------------------------------------------------------------------------------------------ statistics
def _log_binom_pmf(i: int, n: int, p: float) -> float:
    return (math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * math.log(p)
            + (n - i) * math.log1p(-p))


def binom_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p)."""
    if k < 0:
        return 0.0
    if k >= n or p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    logs = [_log_binom_pmf(i, n, p) for i in range(k + 1)]
    m = max(logs)
    return min(1.0, math.exp(m) * sum(math.exp(x - m) for x in logs))


def clopper_pearson(k: int, n: int, confidence: float = 0.95) -> tuple[float, float]:
    """Exact (Clopper-Pearson) two-sided interval for a binomial proportion k/n."""
    if n <= 0:
        return 0.0, 1.0
    a = (1.0 - confidence) / 2.0

    def solve(f, target):            # f increasing in p on [0, 1]; find p with f(p) = target
        lo, hi = 0.0, 1.0
        for _ in range(80):
            mid = (lo + hi) / 2
            if f(mid) < target:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2
    lower = 0.0 if k <= 0 else solve(lambda p: 1.0 - binom_cdf(k - 1, n, p), a)
    upper = 1.0 if k >= n else solve(lambda p: 1.0 - binom_cdf(k, n, p), 1.0 - a)
    return lower, upper


def suggested_sample_size(population: int, found: int, target_recall: float, confidence: float = 0.95) -> dict:
    """Smallest n such that, if the sample contains NO relevant document, the lower confidence bound of recall
    reaches the target: upper CP bound of the elusion rate with k=0 is 1 - (a/2)^(1/n)."""
    a2 = (1.0 - confidence) / 2.0
    if population <= 0:
        return {"n": 0, "basis": "nothing left to sample"}
    if found <= 0:
        n = min(population, 400)
        return {"n": n, "basis": "no relevant document found yet: recall cannot be estimated; default sample"}
    p_max = found * (1.0 - target_recall) / (target_recall * population)
    if p_max >= 1.0:
        n = min(population, 30)
    else:
        n = math.ceil(math.log(a2) / math.log1p(-p_max))
    n = max(1, min(population, n))
    return {"n": n, "max_elusion_rate": round(min(1.0, p_max), 6),
            "basis": (f"with 0 relevant in a sample of {n} the {confidence:.0%} upper bound of the elusion rate is "
                      f"<= {min(1.0, p_max):.4%}, so the lower bound of recall would be >= {target_recall:.0%}")}


def elusion_estimate(k: int, n: int, population: int, found: int, confidence: float) -> dict:
    p = k / n if n else 0.0
    lo, hi = clopper_pearson(k, n, confidence)

    def rec(e):
        return None if found + e <= 0 else found / (found + e)
    return {"elusion_rate": round(p, 6), "elusion_low": round(lo, 6), "elusion_high": round(hi, 6),
            "eluded": round(p * population, 1), "eluded_low": round(lo * population, 1),
            "eluded_high": round(hi * population, 1),
            "recall": None if rec(p * population) is None else round(rec(p * population), 4),
            "recall_low": None if rec(hi * population) is None else round(rec(hi * population), 4),
            "recall_high": None if rec(lo * population) is None else round(rec(lo * population), 4),
            "confidence": confidence, "method": "Clopper-Pearson exact binomial interval (two-sided)"}


def knee(curve: list[int], min_reviewed: int = 150) -> dict:
    """Knee stopping heuristic (after Cormack & Grossman, SIGIR 2016). curve[i] = relevant found after i+1 documents.
    Knee = point of the gain curve furthest from the straight line (0,0)-(s, r_s). Slope ratio
    rho = (r_k / k) / ((r_s - r_k + 1) / (s - k)); the criterion is met when rho >= 156 - min(r_s, 150) and at least
    `min_reviewed` documents have been reviewed."""
    s = len(curve)
    if s == 0:
        return {"met": False, "reviewed": 0, "reason": "nothing reviewed yet"}
    rs = curve[-1]
    need = 156 - min(rs, 150)
    if rs == 0:
        return {"met": False, "reviewed": s, "relevant": 0, "threshold": need, "reason": "no relevant document found yet"}
    y = np.asarray(curve, dtype=np.float64)
    x = np.arange(1, s + 1, dtype=np.float64)
    d = (rs * x - s * y)          # signed distance (scaled) from the chord; knee = most above the chord
    kidx = int(np.argmin(d))
    k = kidx + 1
    rk = int(curve[kidx])
    if k >= s:
        return {"met": False, "reviewed": s, "relevant": rs, "knee_at": k, "threshold": need,
                "reason": "the knee is the last reviewed document"}
    rho = (rk / k) / ((rs - rk + 1) / (s - k))
    met = rho >= need and s >= min_reviewed
    return {"met": bool(met), "reviewed": s, "relevant": rs, "knee_at": k, "relevant_at_knee": rk,
            "rho": round(rho, 3), "threshold": need, "min_reviewed": min_reviewed}


def recent_yield(flags: list[int], window: int, max_rate: float) -> dict:
    """Relevant share of the last `window` top-ranked queue decisions."""
    if len(flags) < window:
        return {"met": False, "window": window, "available": len(flags), "max_rate": max_rate,
                "reason": f"fewer than {window} top-ranked decisions so far"}
    last = flags[-window:]
    k = int(sum(last))
    rate = k / window
    return {"met": rate <= max_rate, "window": window, "relevant": k, "rate": round(rate, 4), "max_rate": max_rate}


def downsample(points: list, n: int = 400) -> list:
    if len(points) <= n:
        return points
    step = len(points) / n
    idx = sorted({int(i * step) for i in range(n)} | {len(points) - 1})
    return [points[i] for i in idx]


def in_clause(ids: list[int]) -> str:
    return f"({qmarks(len(ids))})"
