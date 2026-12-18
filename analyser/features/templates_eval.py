"""False-positive review for template keyword packs: run every pack / pattern over a set of texts with the same
matcher keyword lists use (analyser.extract.keywords.Matcher, after the template -> keyword-list conversion) and
report, per pack and per term, how many texts are hit.

Used by tests/test_templates_fp.py (synthetic benign corpus + demo corpus) and by the per-case 'Test on this case'
endpoint (GET /api/cases/{c}/templates/library/{id}/test) so examiners can prune noisy terms before applying.
Hit rates are a screening aid: a term that hits many benign texts is noisy; a term that hits nothing in a benign
corpus is not thereby proven reliable.
"""
from __future__ import annotations

import time

from . import templates_store as S


def compiled_terms(t: dict) -> list[dict]:
    """[{kid, pack, pack_name, strength, term (as written in the template), row (keyword-list row)}]"""
    out, kid = [], 0
    for p in t.get("packs") or []:
        for term in p["terms"]:
            kid += 1
            out.append({"kid": kid, "pack": p["id"], "pack_name": p["name"], "strength": p["strength"], "term": term,
                        "row": S.list_term(term)})
    for p in t.get("patterns") or []:
        kid += 1
        out.append({"kid": kid, "pack": f"patterns:{p['id']}", "pack_name": p["name"], "strength": p["strength"],
                    "term": p["regex"], "row": S.pattern_term(p)})
    return out


def hit_rates(t: dict, texts, budget_s: float | None = None, sample: int = 3) -> dict:
    """texts: iterable of (doc_id, text). Returns {docs, partial, packs: [...], terms: [...]} with item counts."""
    from analyser.api.jobs import make_matcher
    terms = compiled_terms(t)
    matcher = make_matcher([{"id": x["kid"], **x["row"]} for x in terms])
    by_kid = {x["kid"]: x for x in terms}
    term_docs: dict[int, int] = {}
    term_examples: dict[int, list] = {}
    pack_docs: dict[str, set] = {}
    strong_docs: set = set()
    n, partial, t0 = 0, False, time.monotonic()
    for doc_id, text in texts:
        if budget_s is not None and time.monotonic() - t0 > budget_s:
            partial = True
            break
        n += 1
        if not text:
            continue
        for kid, _cnt, snip in matcher.scan(text):
            x = by_kid[kid]
            term_docs[kid] = term_docs.get(kid, 0) + 1
            ex = term_examples.setdefault(kid, [])
            if len(ex) < sample:
                ex.append({"doc": doc_id, "snippet": snip})
            pack_docs.setdefault(x["pack"], set()).add(doc_id)
            if x["strength"] == "strong":
                strong_docs.add(doc_id)
    rate = (lambda k: round(k / n, 4) if n else 0.0)
    packs = []
    seen = []
    for x in terms:
        if x["pack"] in seen:
            continue
        seen.append(x["pack"])
        k = len(pack_docs.get(x["pack"], ()))
        packs.append({"pack": x["pack"], "name": x["pack_name"], "strength": x["strength"], "docs_hit": k,
                      "rate": rate(k)})
    out_terms = [{"pack": x["pack"], "term": x["term"], "strength": x["strength"], "docs_hit": term_docs.get(x["kid"], 0),
                  "rate": rate(term_docs.get(x["kid"], 0)), "examples": term_examples.get(x["kid"], [])}
                 for x in terms]
    out_terms.sort(key=lambda r: (-r["docs_hit"], r["pack"], r["term"]))
    return {"template": t["id"], "version": t["version"], "docs": n, "partial": partial,
            "strong_docs_hit": len(strong_docs), "strong_rate": rate(len(strong_docs)), "packs": packs,
            "terms": out_terms, "errors": {str(k): v for k, v in getattr(matcher, "errors", {}).items()}}
