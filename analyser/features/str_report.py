"""Search term report (docs/FEATURES_B1.md §6): per-term hit statistics for a keyword list or ad-hoc terms.

  POST /api/cases/{c}/reports/search-terms        {list_id?: number, terms?: string[] | string, scope?: SearchRequest}
       -> compute() result (JSON)
  GET|POST /api/cases/{c}/reports/search-terms.csv   same parameters (GET: ?list_id=&terms=&terms=&scope=<json>)
  GET|POST /api/cases/{c}/reports/search-terms.html  printable, self-contained (GET adds ?download=1 for attachment)
  Exports (csv/html) are audited as ``report.search_terms`` with the SHA-256 of the produced file.

Public API for other modules (the report builder): ``compute()``, ``render_csv()``, ``render_html()``,
``html_fragment()`` (the tables only, for embedding in a larger report).
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import Response

from analyser.api.search import QueryError, matching_ids
from analyser.api.state import actor_of, state_of
from analyser.api.util import chunks, iso, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION

router = APIRouter()
SCAN_BATCH = 400

DEFINITIONS = [
    ("Term", "The search term exactly as entered. Literal terms match on word boundaries (a match may not be part of "
             "a longer word), case-insensitively unless marked case-sensitive; a trailing * allows a prefix match "
             "(launder* = laundering), a leading * a suffix match. Regular expressions (shown as /…/) use Python "
             "'re' syntax with MULTILINE, case-insensitive unless marked case-sensitive."),
    ("Items", "Number of distinct items (files, e-mails, attachments, archive members, embedded objects) with at "
              "least one match of the term. Every copy of a duplicated file is counted."),
    ("Hits", "Total number of matches of the term across those items (a regular expression is evaluated on the "
             "first 2,000,000 characters of an item's text)."),
    ("Unique items", "Items matched by this term and by no other term in this report."),
    ("Items incl. family", "The matched items plus every member of their families - the top-level e-mail or loose "
                           "document (family root) and all of its attachments and embedded items at any depth - "
                           "each item counted once. Family members are added even if they are outside the scope."),
    ("By custodian / By category", "The matched items broken down by the custodian assigned to their evidence and "
                                   "by file category."),
    ("Total (any term)", "Items: distinct items matched by at least one term. Hits: sum of all hits. Items incl. "
                         "family: the union of all terms' family-expanded item sets (each item counted once)."),
    ("Scope", "The set of items the terms were evaluated against: the whole case (all items except folders), or "
              "the items returned by the stated search."),
    ("Text searched", "Keyword-list results are the hits stored when the list was run (Run keyword list) or when "
                      "evidence was processed. Ad-hoc terms are evaluated when the report is generated, against each "
                      "item's file name and indexed text, with the same matcher as keyword lists; they are not "
                      "stored."),
]


# =========================================================================== compute
def _case_header(con) -> dict:
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    return {"name": info.get("name"), "case_number": info.get("case_number") or None,
            "agency": info.get("agency") or None, "unit": info.get("unit") or None,
            "examiner": info.get("examiner") or None}


def term_display(term: str, is_regex: bool, case_sensitive: bool) -> str:
    """The term in keyword-list input syntax: '/regex/', 'case:' prefix for case-sensitive."""
    return ("case:" if case_sensitive else "") + (f"/{term}/" if is_regex else term)


def _parse_adhoc(terms) -> list[dict]:
    from fastapi import HTTPException as _H

    from analyser.api.jobs import parse_terms
    if isinstance(terms, str):
        text = terms
    else:
        text = "\n".join(str(t) for t in terms if t is not None)
    try:
        return parse_terms(text)
    except _H as e:
        raise ValueError(e.detail)


def _scope_request(scope) -> dict:
    if not isinstance(scope, dict):
        raise ValueError("scope must be a SearchRequest object ({q?, filters?, include_dirs?})")
    return {"q": scope.get("q") or "", "filters": scope.get("filters") or {},
            "include_dirs": bool(scope.get("include_dirs"))}


def describe_scope(scope: dict | None) -> str:
    if not scope:
        return "Entire case (all items except folders)"
    parts = []
    if (scope.get("q") or "").strip():
        parts.append(f"query: {scope['q'].strip()}")
    f = {k: v for k, v in (scope.get("filters") or {}).items() if v not in (None, [], "", False)}
    if f:
        parts.append("filters: " + json.dumps(f, sort_keys=True, ensure_ascii=False))
    if scope.get("include_dirs"):
        parts.append("folders included")
    return "Search - " + "; ".join(parts) if parts else "Search with no criteria (all items except folders)"


def _scan(con, matcher, scope_ids: set[int] | None) -> dict[int, dict[int, int]]:
    """Ad-hoc matching over file name + indexed text (exactly what the keyword-list job scans)."""
    out: dict[int, dict[int, int]] = {}

    def feed(rows):
        for rowid, name, content in rows:
            for kid, cnt, _snip in matcher.scan((name or "") + "\n" + (content or "")):
                out.setdefault(kid, {})[rowid] = cnt

    if scope_ids is not None:
        for part in chunks(sorted(scope_ids), SCAN_BATCH):
            feed(con.execute(f"SELECT rowid, name, content FROM fts_items WHERE rowid IN ({qmarks(len(part))}) "
                             f"ORDER BY rowid", part).fetchall())
    else:
        last = -1
        while True:
            rows = con.execute("SELECT rowid, name, content FROM fts_items WHERE rowid > ? ORDER BY rowid LIMIT ?",
                               (last, SCAN_BATCH)).fetchall()
            if not rows:
                break
            feed(rows)
            last = rows[-1][0]
    return out


def compute(con, list_id: int | None = None, terms: list[str] | None = None, scope: dict | None = None) -> dict:
    """Search term report.

    Exactly one of ``list_id`` (stored keyword-list hits) or ``terms`` (ad-hoc, keyword-list syntax: one term per
    entry, '/regex/', 'case:' prefix; evaluated now, never stored) must be given. ``scope`` is an optional
    SearchRequest ({q, filters, include_dirs}); only items it returns are counted (family expansion is not scoped).
    Raises ValueError (bad input / invalid regex / invalid scope query) or LookupError (unknown list).

    Returns::

        {
          "report": "search_terms",
          "generated_at": "2026-12-17T10:00:00Z",                # UTC
          "tool": {"name": "Case Analyser", "version": "0.1.0"},
          "case": {"name", "case_number", "agency", "unit", "examiner"},     # case_info; null when not recorded
          "source": {"type": "keyword_list", "list_id": 3, "list_name": "Drugs", "list_last_run": iso|null}
                  | {"type": "ad_hoc"},
          "scope": SearchRequest | null, "scope_description": str,
          "items_in_scope": int,                                  # items the terms were evaluated against
          "terms": [{
              "term": str,                  # exact stored/entered term (regex without slashes)
              "display": str,               # input syntax: "/regex/", "case:Term", "term*"
              "is_regex": bool, "case_sensitive": bool,
              "keyword_id": int | null,     # keyword-list term id (null for ad-hoc)
              "items": int, "hits": int, "unique_items": int, "items_with_family": int,
              "by_custodian": [{"name": str | null, "items": int}],     # items desc, then name
              "by_category": [{"category": str, "items": int}],        # items desc, then category
              "error": str                  # only when the term could not be evaluated (invalid regex)
          }],                               # in list order / order given
          "totals": {"terms": int, "items_any": int, "hits": int, "with_family": int,
                     "by_custodian": [...], "by_category": [...]},      # over items hit by any term
          "definitions": [{"column": str, "definition": str}],
          "notes": [str]
        }
    """
    has_terms = bool(terms) and (isinstance(terms, str) and terms.strip() or not isinstance(terms, str))
    if list_id is not None and has_terms:
        raise ValueError("Give either list_id or terms, not both")
    if list_id is None and not has_terms:
        raise ValueError("Give a keyword list (list_id) or at least one term")
    scope_req = _scope_request(scope) if scope else None
    scope_ids: set[int] | None = None
    if scope_req is not None:
        try:
            scope_ids = set(matching_ids(con, scope_req))
        except QueryError as e:
            raise ValueError(f"Invalid scope query: {e}")
    notes: list[str] = []
    errors: dict[int, str] = {}
    if list_id is not None:
        lst = con.execute("SELECT id, name, last_run FROM keyword_lists WHERE id = ?", (int(list_id),)).fetchone()
        if lst is None:
            raise LookupError(f"Keyword list not found: {list_id}")
        kws = [{"id": r[0], "term": r[1], "is_regex": bool(r[2]), "case_sensitive": bool(r[3])}
               for r in con.execute("SELECT id, term, is_regex, case_sensitive FROM keywords WHERE list_id = ? "
                                    "ORDER BY id", (lst[0],))]
        source = {"type": "keyword_list", "list_id": lst[0], "list_name": lst[1], "list_last_run": iso(lst[2])}
        hits: dict[int, dict[int, int]] = {k["id"]: {} for k in kws}
        for part in chunks([k["id"] for k in kws]):
            for kid, iid, cnt in con.execute(f"SELECT keyword_id, item_id, count FROM keyword_hits "
                                             f"WHERE keyword_id IN ({qmarks(len(part))})", part):
                if scope_ids is None or iid in scope_ids:
                    hits[kid][iid] = int(cnt or 0)
        notes.append("Counts are the stored keyword-list hits"
                     + (f" (list last run {source['list_last_run']})." if source["list_last_run"] else "."))
        try:
            from analyser.extract.keywords import Matcher
            errors = dict(Matcher([k for k in kws if k["is_regex"]]).errors)
        except ImportError:
            errors = {}
    else:
        parsed = _parse_adhoc(terms)
        if not parsed:
            raise ValueError("At least one search term is required")
        kws = [dict(t, id=i) for i, t in enumerate(parsed, 1)]
        source = {"type": "ad_hoc"}
        from analyser.api.jobs import make_matcher
        matcher = make_matcher(kws)
        errors = dict(getattr(matcher, "errors", {}) or {})
        hits = {k["id"]: {} for k in kws}
        hits.update(_scan(con, matcher, scope_ids))
        notes.append("Ad-hoc terms were evaluated when this report was generated and are not stored in the case.")

    # ------------------------------------------------------------- item facts
    all_items = sorted({i for h in hits.values() for i in h})
    facts: dict[int, tuple] = {}      # id -> (family_id, custodian_id, category)
    for part in chunks(all_items):
        for iid, fid, cid, cat in con.execute(f"SELECT id, family_id, custodian_id, category FROM items "
                                              f"WHERE id IN ({qmarks(len(part))})", part):
            facts[iid] = (fid, cid, cat)
    fam: dict[int, set[int]] = {}
    fids = sorted({f[0] for f in facts.values() if f[0] is not None})
    for part in chunks(fids):
        for iid, fid in con.execute(f"SELECT id, family_id FROM items WHERE family_id IN ({qmarks(len(part))})",
                                    part):
            fam.setdefault(fid, set()).add(iid)
    for fid in fids:
        fam.setdefault(fid, set()).add(fid)   # the family root itself
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    n_terms: dict[int, int] = {}
    for h in hits.values():
        for iid in h:
            n_terms[iid] = n_terms.get(iid, 0) + 1

    def family_of(ids) -> set[int]:
        out = set(ids)
        for iid in ids:
            fid = facts.get(iid, (None,))[0]
            if fid is not None:
                out |= fam.get(fid, set())
        return out

    def breakdown(ids) -> tuple[list, list]:
        bc: dict = {}
        bk: dict = {}
        for iid in ids:
            f = facts.get(iid, (None, None, None))
            name = cust.get(f[1])
            bc[name] = bc.get(name, 0) + 1
            cat = f[2] or "Unknown"
            bk[cat] = bk.get(cat, 0) + 1
        by_c = [{"name": k, "items": v} for k, v in sorted(bc.items(), key=lambda kv: (-kv[1], kv[0] is None,
                                                                                         kv[0] or ""))]
        by_k = [{"category": k, "items": v} for k, v in sorted(bk.items(), key=lambda kv: (-kv[1], kv[0]))]
        return by_c, by_k

    rows = []
    any_items: set[int] = set()
    any_family: set[int] = set()
    total_hits = 0
    for k in kws:
        h = hits.get(k["id"], {})
        ids = set(h)
        fam_ids = family_of(ids)
        by_c, by_k = breakdown(ids)
        row = {"term": k["term"], "display": term_display(k["term"], k["is_regex"], k["case_sensitive"]),
               "is_regex": k["is_regex"], "case_sensitive": k["case_sensitive"],
               "keyword_id": k["id"] if source["type"] == "keyword_list" else None,
               "items": len(ids), "hits": sum(h.values()),
               "unique_items": sum(1 for i in ids if n_terms.get(i) == 1),
               "items_with_family": len(fam_ids), "by_custodian": by_c, "by_category": by_k}
        if k["id"] in errors:
            row["error"] = f"invalid regular expression: {errors[k['id']]}"
        rows.append(row)
        any_items |= ids
        any_family |= fam_ids
        total_hits += row["hits"]
    t_c, t_k = breakdown(any_items)
    if scope_ids is not None:
        in_scope = len(scope_ids)
    else:
        in_scope = con.execute("SELECT COUNT(*) FROM items WHERE is_dir = 0").fetchone()[0]
    return {
        "report": "search_terms",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION},
        "case": _case_header(con),
        "source": source,
        "scope": scope_req,
        "scope_description": describe_scope(scope_req),
        "items_in_scope": in_scope,
        "terms": rows,
        "totals": {"terms": len(rows), "items_any": len(any_items), "hits": total_hits,
                   "with_family": len(any_family), "by_custodian": t_c, "by_category": t_k},
        "definitions": [{"column": c, "definition": d} for c, d in DEFINITIONS],
        "notes": notes,
    }


# =========================================================================== render
def _source_text(rep: dict) -> str:
    s = rep["source"]
    if s["type"] == "keyword_list":
        return (f"Keyword list \"{s['list_name']}\" (id {s['list_id']}; last run "
                f"{s['list_last_run'] or 'not recorded'})")
    return "Ad-hoc terms (evaluated at report time, not stored)"


def _cust_text(lst: list) -> str:
    return "; ".join(f"{x['name'] or '(no custodian)'}: {x['items']}" for x in lst)


def _cat_text(lst: list) -> str:
    return "; ".join(f"{x['category']}: {x['items']}" for x in lst)


def header_rows(rep: dict, actor: str | None = None) -> list[tuple[str, str]]:
    c = rep["case"]
    rows = [("Case", c.get("name") or "")]
    if c.get("case_number"):
        rows.append(("Case number / reference", c["case_number"]))
    ag = " / ".join(x for x in (c.get("agency"), c.get("unit")) if x)
    if ag:
        rows.append(("Agency / unit", ag))
    rows += [("Case examiner", c.get("examiner") or "(not recorded)")]
    if actor:
        rows.append(("Report generated by", actor))
    rows += [("Generated (UTC)", rep["generated_at"]),
             ("Tool", f"{rep['tool']['name']} {rep['tool']['version']}"),
             ("Terms source", _source_text(rep)),
             ("Scope", rep["scope_description"]),
             ("Items in scope", str(rep["items_in_scope"]))]
    return rows


TABLE_COLUMNS = ["#", "Term", "Type", "Case-sensitive", "Items", "Hits", "Unique items", "Items incl. family",
                 "By custodian", "By category"]


def render_csv(rep: dict, actor: str | None = None) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["Search term report"])
    for k, v in header_rows(rep, actor):
        w.writerow([k, v])
    w.writerow([])
    w.writerow(TABLE_COLUMNS)
    for i, t in enumerate(rep["terms"], 1):
        w.writerow([i, t["display"], "Regular expression" if t["is_regex"] else "Literal",
                    "yes" if t["case_sensitive"] else "no", t["items"], t["hits"], t["unique_items"],
                    t["items_with_family"], _cust_text(t["by_custodian"]), _cat_text(t["by_category"])]
                   + ([t["error"]] if t.get("error") else []))
    tot = rep["totals"]
    w.writerow(["", "Total (any term)", "", "", tot["items_any"], tot["hits"], "", tot["with_family"],
                _cust_text(tot["by_custodian"]), _cat_text(tot["by_category"])])
    w.writerow([])
    for n in rep.get("notes") or []:
        w.writerow(["Note", n])
    w.writerow([])
    w.writerow(["Definitions"])
    for d in rep["definitions"]:
        w.writerow([d["column"], d["definition"]])
    return "\ufeff" + buf.getvalue()


_CSS = """
*{box-sizing:border-box}
body{font:10.5pt/1.45 "Segoe UI",Arial,Helvetica,sans-serif;color:#111;margin:24px auto;max-width:1100px;padding:0 16px}
h1{font-size:18pt;margin:0 0 4px}
h2{font-size:12.5pt;margin:22px 0 6px;border-bottom:1px solid #999;padding-bottom:2px}
.sub{color:#444;margin:0 0 14px}
table{border-collapse:collapse;width:100%;margin:6px 0 10px}
th,td{border:1px solid #9a9a9a;padding:4px 6px;vertical-align:top;text-align:left}
th{background:#ececec;font-weight:600}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
table.kv th{width:210px}
code{font-family:Consolas,"Courier New",monospace;font-size:9.5pt;white-space:pre-wrap;word-break:break-all}
tr.total td{font-weight:600;background:#f6f6f6}
ul.b{margin:0;padding-left:16px}
.err{color:#a00000}
.defs dt{font-weight:600;margin-top:6px}
.defs dd{margin:0 0 0 16px}
.foot{margin-top:20px;color:#555;font-size:9pt;border-top:1px solid #bbb;padding-top:6px}
@page{size:A4 landscape;margin:14mm}
@media print{body{margin:0;max-width:none;padding:0}h2{break-after:avoid}tr{break-inside:avoid}}
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _blist(lst: list, key: str) -> str:
    if not lst:
        return "&ndash;"
    return "<ul class=b>" + "".join(
        f"<li>{_e(x[key] if x[key] is not None else '(no custodian)')}: {x['items']}</li>" for x in lst) + "</ul>"


def html_fragment(rep: dict, actor: str | None = None, heading_level: int = 2) -> str:
    """The report body (header table, results, notes, definitions) without <html>/<head>, for embedding."""
    h = f"h{heading_level}"
    out = ["<table class=kv>"]
    for k, v in header_rows(rep, actor):
        out.append(f"<tr><th>{_e(k)}</th><td>{_e(v)}</td></tr>")
    out.append("</table>")
    out.append(f"<{h}>Results</{h}><table><thead><tr>")
    for col in TABLE_COLUMNS:
        cls = " class=n" if col in ("#", "Items", "Hits", "Unique items", "Items incl. family") else ""
        out.append(f"<th{cls}>{_e(col)}</th>")
    out.append("</tr></thead><tbody>")
    for i, t in enumerate(rep["terms"], 1):
        err = f"<div class=err>{_e(t['error'])}</div>" if t.get("error") else ""
        out.append(
            f"<tr><td class=n>{i}</td><td><code>{_e(t['display'])}</code>{err}</td>"
            f"<td>{'Regular expression' if t['is_regex'] else 'Literal'}</td>"
            f"<td>{'yes' if t['case_sensitive'] else 'no'}</td><td class=n>{t['items']}</td>"
            f"<td class=n>{t['hits']}</td><td class=n>{t['unique_items']}</td>"
            f"<td class=n>{t['items_with_family']}</td><td>{_blist(t['by_custodian'], 'name')}</td>"
            f"<td>{_blist(t['by_category'], 'category')}</td></tr>")
    tot = rep["totals"]
    out.append(f"<tr class=total><td></td><td>Total (any term)</td><td></td><td></td>"
               f"<td class=n>{tot['items_any']}</td><td class=n>{tot['hits']}</td><td></td>"
               f"<td class=n>{tot['with_family']}</td><td>{_blist(tot['by_custodian'], 'name')}</td>"
               f"<td>{_blist(tot['by_category'], 'category')}</td></tr>")
    out.append("</tbody></table>")
    if rep.get("notes"):
        out.append("<p>" + "<br>".join(_e(n) for n in rep["notes"]) + "</p>")
    out.append(f"<{h}>Definitions</{h}><dl class=defs>")
    for d in rep["definitions"]:
        out.append(f"<dt>{_e(d['column'])}</dt><dd>{_e(d['definition'])}</dd>")
    out.append("</dl>")
    return "".join(out)


def render_html(rep: dict, actor: str | None = None) -> str:
    """Self-contained printable HTML document (inline CSS, no external resources, no scripts)."""
    title = f"Search term report - {rep['case'].get('name') or ''}".strip(" -")
    return ("<!DOCTYPE html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=generator content=\"{_e(rep['tool']['name'])} {_e(rep['tool']['version'])}\">"
            f"<title>{_e(title)}</title><style>{_CSS}</style></head><body>"
            f"<h1>Search term report</h1><p class=sub>{_e(rep['case'].get('name') or '')}"
            f"{' &middot; ' + _e(rep['case']['case_number']) if rep['case'].get('case_number') else ''}</p>"
            + html_fragment(rep, actor) +
            f"<div class=foot>Generated {_e(rep['generated_at'])} (UTC) by {_e(rep['tool']['name'])} "
            f"{_e(rep['tool']['version'])}. Derived statistics; every count can be reproduced from the case "
            f"database with the same terms and scope.</div></body></html>")


# =========================================================================== HTTP
def _body_params(body: dict | None) -> tuple:
    body = body or {}
    if not isinstance(body, dict):
        raise HTTPException(400, "Body must be a JSON object")
    lid = body.get("list_id")
    if lid is not None:
        try:
            lid = int(lid)
        except (TypeError, ValueError):
            raise HTTPException(400, f"Invalid list_id: {lid!r}")
    terms = body.get("terms")
    if terms is not None and not isinstance(terms, (list, str)):
        raise HTTPException(400, "terms must be a list of strings")
    return lid, terms or None, body.get("scope") or None


def _run(request: Request, c: str, lid, terms, scope) -> tuple[dict, str]:
    st = state_of(request)
    with st.ro(c) as case:
        try:
            rep = compute(case.db, lid, terms, scope)
        except LookupError as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return rep, case.path


def _export(request: Request, c: str, lid, terms, scope, fmt: str, download: bool):
    rep, path = _run(request, c, lid, terms, scope)
    actor = actor_of(request)
    if fmt == "csv":
        body = render_csv(rep, actor).encode("utf-8")
        media = "text/csv; charset=utf-8"
    else:
        body = render_html(rep, actor).encode("utf-8")
        media = "text/html; charset=utf-8"
    sha = hashlib.sha256(body).hexdigest()
    st = state_of(request)
    st.audit(path, "report.search_terms", actor,
             f"list:{rep['source']['list_id']}" if rep["source"]["type"] == "keyword_list" else "ad-hoc",
             {"format": fmt, "terms": [t["display"] for t in rep["terms"]][:200], "scope": rep["scope"],
              "items_any": rep["totals"]["items_any"], "with_family": rep["totals"]["with_family"],
              "generated_at": rep["generated_at"], "sha256": sha, "bytes": len(body)})
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    fname = f"search-term-report-{c}-{stamp}.{fmt}"
    disp = "attachment" if (fmt == "csv" or download) else "inline"
    return Response(body, media_type=media, headers={"Content-Disposition": f'{disp}; filename="{fname}"',
                                                     "X-Content-SHA256": sha})


def _query_params(list_id: int | None, terms: list[str] | None, scope: str | None) -> tuple:
    sc = None
    if scope:
        try:
            sc = json.loads(scope)
        except ValueError:
            raise HTTPException(400, "scope must be a JSON SearchRequest")
    return list_id, [t for t in (terms or []) if t is not None] or None, sc


@router.post("/cases/{c}/reports/search-terms")
def str_json(c: str, request: Request, body: dict = Body(default={})):
    lid, terms, scope = _body_params(body)
    rep, _ = _run(request, c, lid, terms, scope)
    return rep


@router.get("/cases/{c}/reports/search-terms.csv")
def str_csv_get(c: str, request: Request, list_id: int | None = None, terms: list[str] | None = Query(None),
                scope: str | None = None):
    return _export(request, c, *_query_params(list_id, terms, scope), "csv", True)


@router.post("/cases/{c}/reports/search-terms.csv")
def str_csv_post(c: str, request: Request, body: dict = Body(default={})):
    return _export(request, c, *_body_params(body), "csv", True)


@router.get("/cases/{c}/reports/search-terms.html")
def str_html_get(c: str, request: Request, list_id: int | None = None, terms: list[str] | None = Query(None),
                 scope: str | None = None, download: bool = False):
    return _export(request, c, *_query_params(list_id, terms, scope), "html", download)


@router.post("/cases/{c}/reports/search-terms.html")
def str_html_post(c: str, request: Request, body: dict = Body(default={}), download: bool = False):
    return _export(request, c, *_body_params(body), "html", download)
