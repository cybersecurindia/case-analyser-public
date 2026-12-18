"""Export summary PDF of the data export (court report styles: analyser/features/report_render).

summary_pdf(plan, results, out_path, case=..., generated_at=..., actor=..., sign=...) writes one PDF:
  1. Export summary     title, mode, case, examiner, generated (UTC + zone), tool version, destination, headline counts
  2. Scope and options  scope, filters, options, output (the request as given; the password is never printed)
  3. Counts             per category and status (planned and, when given, written), app data / database record tables
  4. Not exported       skipped / manifest-only entries with their reasons, warnings, errors
  5. Integrity and signature   manifest SHA-256, hash verification, audit note, signature block placeholder
Deterministic: the same plan / results / generation time give byte-identical PDFs (fixed document time stamps).

Inputs are read tolerantly (the engine owns their shape; docs/validation/data-export.md lists the keys used):
  plan     {request?: {mode, scope, filters, options, output, title}, mode?, scope?, filters?, options?, output?,
            title?, counts?, bytes?, files?, skipped?, warnings?, app_data?}
  results  {manifest_sha256?, files_written?, bytes_written?, verified?, hash_mismatch?, failed?, errors?,
            started_at?, finished_at?, dest?, job_id?, counts?, skipped?, warnings?, app_data?, deleted_db?,
            examiner?, tool_version?, timezone?}
  counts   {category: n} | {category: {status: n}} | [{category, status, files|count, bytes?}]
  skipped  [{reason, count?|path?}] | {reason: n}

Optional DSC signing (features/signing.py, PAdES as an incremental update to a new file ``<name>.signed.pdf``; the
unsigned PDF is kept): sign = {signer: {kind: pkcs11|pfx, ...}, pin, reason?, location?, timestamp?}. Recorded in
sign_records and audited (signing.sign) when ``case`` is given. Skipped with a reason when the signing feature or
pyHanko is not available.
"""
from __future__ import annotations

import hashlib
import json
import os
import time

from .common import RenderError, sha256_file

STATUS_ORDER = ["export", "exported", "manifest_only", "skip", "skipped", "failed"]
STATUS_LABEL = {"export": "To export", "exported": "Exported", "manifest_only": "Manifest only", "skip": "Skipped",
                "skipped": "Skipped", "failed": "Failed"}
MODE_LABEL = {"tree": "Full tree (original folder structure)", "category": "By category",
              "deleted": "Deleted data (by category)", "carved": "Carved data (by type)"}
SECRET_KEYS = {"password", "pin", "secret", "key"}


def _redact(v):
    if isinstance(v, dict):
        return {k: ("(set - not shown)" if k.lower() in SECRET_KEYS and v[k] else _redact(x)) for k, x in v.items()}
    if isinstance(v, list):
        return [_redact(x) for x in v]
    return v


def _txt(v) -> str:
    if v is None or v == "" or v == [] or v == {}:
        return "\u2014"
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _count_table(counts) -> tuple[list[str], list[list]]:
    """counts in any accepted shape -> (status columns, rows [category, n per status..., total])."""
    per: dict[str, dict[str, int]] = {}
    if isinstance(counts, dict):
        for cat, v in counts.items():
            if isinstance(v, dict):
                for st, n in v.items():
                    if isinstance(n, dict):
                        n = n.get("files", n.get("count", 0))
                    per.setdefault(str(cat), {})[str(st)] = int(n or 0)
            else:
                per.setdefault(str(cat), {})["total"] = int(v or 0)
    elif isinstance(counts, list):
        for r in counts:
            if not isinstance(r, dict):
                continue
            cat = str(r.get("category") or r.get("group") or "(none)")
            st = str(r.get("status") or "total")
            n = r.get("files", r.get("count", 0))
            per.setdefault(cat, {})[st] = per.get(cat, {}).get(st, 0) + int(n or 0)
    sts = sorted({s for v in per.values() for s in v},
                 key=lambda s: (STATUS_ORDER.index(s) if s in STATUS_ORDER else 99, s))
    rows = []
    for cat in sorted(per, key=str.lower):
        v = per[cat]
        rows.append([cat, *(v.get(s, 0) for s in sts), sum(v.values()) if "total" not in v else v["total"]])
    if rows:
        rows.append(["Total", *(sum(r[i + 1] for r in rows) for i in range(len(sts))), sum(r[-1] for r in rows)])
    return sts, rows


def _skipped_rows(sk) -> list[list]:
    agg: dict[str, int] = {}
    if isinstance(sk, dict):
        for reason, n in sk.items():
            agg[str(reason)] = agg.get(str(reason), 0) + (int(n) if isinstance(n, (int, float)) else
                                                           len(n) if isinstance(n, list) else 1)
    elif isinstance(sk, list):
        for r in sk:
            if isinstance(r, dict):
                reason = str(r.get("reason") or r.get("status") or "(no reason recorded)")
                agg[reason] = agg.get(reason, 0) + int(r.get("count") or 1)
            else:
                agg[str(r)] = agg.get(str(r), 0) + 1
    return [[k, v] for k, v in sorted(agg.items(), key=lambda kv: (-kv[1], kv[0]))]


def _table(cols, rows, empty="None.") -> dict:
    return {"t": "table", "columns": cols, "rows": [[_txt(x) for x in r] for r in rows], "empty": empty}


def build_model(plan: dict, results: dict | None, *, case=None, generated_at: float | None = None,
                actor: str | None = None, title: str | None = None, tz: str | None = None) -> dict:
    from analyser.core.case import TOOL_NAME, TOOL_VERSION

    from ...report_render import common as C
    from ...report_render.model import DEFAULT_MARKING
    plan = dict(plan or {})
    res = dict(results or {})
    req = dict(plan.get("request") or {})
    for k in ("mode", "scope", "filters", "options", "output", "title"):
        if k not in req and k in plan:
            req[k] = plan[k]
    opts = req.get("options") or {}
    gen = float(time.time() if generated_at is None else generated_at)
    info = {}
    con = getattr(case, "db", None)
    if con is not None:
        try:
            info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
        except Exception:  # noqa: BLE001
            info = {}
    info = {**(plan.get("case") or {}), **info}
    tzname = tz or res.get("timezone") or opts.get("timezone") or info.get("timezone") or "UTC"
    tzi, tzl = C.resolve_tz(tzname)
    if tzi is None:
        tzi, tzl = C.resolve_tz("UTC")
    examiner = res.get("examiner") or info.get("examiner") or actor
    tool_line = f"{TOOL_NAME} {res.get('tool_version') or TOOL_VERSION}"
    ttl = title or req.get("title") or "Data export"
    digest = hashlib.sha256(json.dumps({"plan": _redact(plan), "results": _redact(res)}, sort_keys=True,
                                       default=str).encode()).hexdigest()
    code = "DX-" + time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    meta = {"report_id": 0, "report_code": code, "title": "Data export summary",
            "case_name": info.get("name") or "Case", "case_number": info.get("case_number") or None,
            "agency": info.get("agency") or None, "offence": info.get("offence") or None, "examiner": examiner,
            "generated_at": gen, "generated_utc": C.fmt_utc(gen),
            "generated_local": None if tzl == "UTC" else C.fmt_in_zone(gen, tzi, tzl),
            "generated_human": C.fmt_human(gen, tzi), "timezone_label": tzl, "tool": TOOL_NAME,
            "tool_version": res.get("tool_version") or TOOL_VERSION, "tool_line": tool_line,
            "marking": DEFAULT_MARKING, "settings_sha256": digest, "layout": "detailed", "lang": "en"}
    mode = req.get("mode")
    out = _redact(req.get("output") or {})
    manifest = res.get("manifest_sha256") or plan.get("manifest_sha256")
    fields = [{"k": k, "v": str(v)} for k, v in (
        ("Export", ttl), ("Case number", meta["case_number"]), ("Examiner", examiner),
        ("Mode", MODE_LABEL.get(mode, mode)), ("Date of document", meta["generated_human"]), ("Reference", code),
        ("Times shown in", tzl)) if v]
    cover = {"kicker": "Data export", "title": "Data export summary", "subtitle": meta["case_name"], "fields": fields,
             "statement": (f"Produced with {tool_line} on {meta['generated_utc']}. "
                           + (f"Manifest SHA-256: {manifest}. " if manifest else "")
                           + "The export and its manifest hash are recorded in the case audit trail "
                             "(actions \u201cdata_export.*\u201d).")}
    # ---- 1 summary
    files = res.get("files_written", res.get("files", plan.get("files")))
    nbytes = res.get("bytes_written", res.get("bytes", plan.get("bytes")))
    s1 = [{"t": "kv", "rows": [{"k": k, "v": _txt(v), "mono": k in ("Destination", "Manifest SHA-256")} for k, v in (
        ("Export title", ttl), ("Mode", MODE_LABEL.get(mode, mode)), ("Case", meta["case_name"]),
        ("Case number", meta["case_number"]), ("Examiner", examiner), ("Generated (UTC)", meta["generated_utc"]),
        (f"Generated ({tzl})", meta["generated_local"]), ("Time zone used in the export", tzl),
        ("Tool", tool_line), ("Destination", res.get("dest") or out.get("dest")),
        ("Output", out.get("kind")), ("Job", res.get("job_id")),
        ("Started (UTC)", C.fmt_utc(res["started_at"]) if res.get("started_at") else None),
        ("Finished (UTC)", C.fmt_utc(res["finished_at"]) if res.get("finished_at") else None),
        ("Manifest SHA-256", manifest)) if v not in (None, "")]}]
    stats = [(lab, _txt(v)) for lab, v in (("Files exported", files), ("Bytes", C.human_size(nbytes) if nbytes
                                                                       is not None else None),
                                          ("Hashes verified", res.get("verified")),
                                          ("Hash mismatches", res.get("hash_mismatch")),
                                          ("Failed", len(res["failed"]) if isinstance(res.get("failed"), list)
                                           else res.get("failed"))) if v is not None]
    if stats:
        s1.append({"t": "stats", "items": stats})
    s1.append({"t": "p", "text": (
        "This summary describes a copy of case data written outside the case for review or production. Exported "
        "files are copies of the originals as held in the case; every file is listed with its original virtual "
        "path, status and hashes in the manifest (manifest.csv / .xlsx / .json at the export root). Overwritten "
        "deleted files are listed in the manifest only; their content is not exported. App data tables (CSV, XLSX, "
        "HTML) are derived listings of parsed records, not original files.")})
    # ---- 2 scope / options
    s2 = []
    for lab, key in (("Scope", "scope"), ("Filters", "filters"), ("Options", "options"), ("Output", "output")):
        v = _redact(req.get(key))
        s2.append({"t": "subhead", "text": lab})
        if isinstance(v, dict) and v:
            s2.append({"t": "kv", "rows": [{"k": str(k), "v": _txt(x)} for k, x in sorted(v.items())]})
        else:
            s2.append({"t": "p", "text": _txt(v)})
    # ---- 3 counts
    s3 = []
    for lab, src in (("Planned", plan.get("counts")), ("Written", res.get("counts"))):
        if not src:
            continue
        sts, rows = _count_table(src)
        cols = [{"label": "Category", "w": 30}] + [{"label": STATUS_LABEL.get(s, s.replace("_", " ").capitalize()),
                                                    "w": 12, "align": "right"} for s in sts] + \
               [{"label": "Total", "w": 12, "align": "right"}]
        s3 += [{"t": "subhead", "text": f"{lab}: files per category and status"}, _table(cols, rows)]
    for lab, key in (("App data", "app_data"), ("Deleted database records", "deleted_db")):
        r = res.get(key) or plan.get(key)
        if isinstance(r, dict) and isinstance(r.get("rows"), dict) and r["rows"]:
            s3 += [{"t": "subhead", "text": f"{lab}: rows written"},
                   _table([{"label": "Table", "w": 60}, {"label": "Rows", "w": 15, "align": "right"}],
                          sorted(r["rows"].items(), key=lambda kv: kv[0].lower()))]
            if key == "app_data" and r.get("attachments"):
                a = r["attachments"]
                s3.append({"t": "p", "style": "small", "text": (
                    f"Chat attachments: {a.get('linked', 0):,} linked to files in the case, "
                    f"{a.get('exported', 0):,} exported next to their conversation, {a.get('not_exported', 0):,} "
                    f"not exported, {a.get('unresolved', 0):,} named in messages but not found in the case.")})
    if not s3:
        s3 = [{"t": "p", "text": "No counts were recorded."}]
    # ---- 4 skipped / warnings
    sk = _skipped_rows(res.get("skipped") if res.get("skipped") is not None else plan.get("skipped"))
    s4 = [{"t": "p", "text": "Entries in scope that were not exported as files, with the reason recorded for each "
                             "(every entry is also listed in the manifest)."},
          _table([{"label": "Reason", "w": 70}, {"label": "Entries", "w": 15, "align": "right"}], sk,
                 "Nothing was skipped.")]
    warns = [str(w) for w in (plan.get("warnings") or []) + (res.get("warnings") or [])]
    for k in ("app_data", "deleted_db"):
        if isinstance(res.get(k), dict):
            warns += [str(w) for w in res[k].get("warnings") or []]
    errs = res.get("errors") or (res.get("failed") if isinstance(res.get("failed"), list) else [])
    if warns:
        s4 += [{"t": "subhead", "text": "Warnings"}, {"t": "list", "items": sorted(dict.fromkeys(warns))[:200]}]
    if errs:
        s4 += [{"t": "subhead", "text": "Errors"},
               {"t": "list", "items": [_txt(e) for e in errs[:200]] + ([f"... and {len(errs) - 200:,} more (see "
                                                                        "export_log.txt)"] if len(errs) > 200 else [])}]
    # ---- 5 integrity / signature
    s5 = [{"t": "kv", "rows": [{"k": k, "v": _txt(v), "mono": "SHA" in k} for k, v in (
        ("Manifest SHA-256", manifest), ("Hash verification", "Every written file was re-hashed and compared with the "
                                         "hash recorded in the case" if opts.get("verify_hashes", True) else
                                         "Not requested"),
        ("Hashes verified", res.get("verified")), ("Hash mismatches", res.get("hash_mismatch")),
        ("Summary parameters SHA-256", digest))]},
        {"t": "note", "tone": "info", "text": (
            "The manifest SHA-256 above identifies the complete file list of this export. A copy can be checked by "
            "re-hashing manifest.csv and the files it lists. The SHA-256 of this PDF is recorded in the case audit "
            "trail.")},
        {"t": "subhead", "text": "Examiner's signature"},
        {"t": "kv", "rows": [{"k": k, "v": "\u2003" * 20} for k in ("Name", "Designation", "Place", "Date",
                                                                      "Signature")]},
        {"t": "p", "style": "small", "text": (
            "This document may additionally carry a digital signature (DSC, PAdES) applied with Tools \u203a Signing; "
            "a signed copy is saved as a separate file and the original is kept unchanged.")}]
    sections = []
    for i, (anchor, t, blocks) in enumerate((("sec-dx-summary", "Export summary", s1),
                                             ("sec-dx-scope", "Scope, filters and options", s2),
                                             ("sec-dx-counts", "Counts", s3),
                                             ("sec-dx-skipped", "Not exported, warnings and errors", s4),
                                             ("sec-dx-integrity", "Integrity and signature", s5)), 1):
        sections.append({"anchor": anchor, "number": str(i), "title": t, "heading": f"{i}. {t}", "level": 1,
                         "appendix": False, "front": False, "blocks": blocks})
    return {"version": 2, "layout": "detailed", "meta": meta, "cover": cover, "toc": False, "toc_entries": [],
            "sections": sections}


def summary_pdf(plan: dict, results: dict | None, out_path: str, *, case=None, generated_at: float | None = None,
                actor: str | None = None, title: str | None = None, tz: str | None = None,
                sign: dict | None = None) -> dict:
    """Write the summary PDF to out_path. Returns {path, sha256, bytes, signed: {...} | None, sign_skipped?}."""
    from ...report_render import render
    model = build_model(plan, results, case=case, generated_at=generated_at, actor=actor, title=title, tz=tz)
    data = render(model, "pdf")
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    with open(out_path, "wb") as f:
        f.write(data)
    out = {"path": out_path, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "signed": None}
    if sign:
        try:
            out["signed"] = _sign(case, out_path, data, sign, actor)
        except RenderError as e:
            out["sign_skipped"] = str(e)
    return out


def _sign(case, path: str, data: bytes, sign: dict, actor) -> dict:
    try:
        from fastapi import HTTPException

        from ... import signing as SG
        from ... import signing_core as SC
    except Exception as e:  # noqa: BLE001 - feature absent
        raise RenderError(f"Signing is not available: {type(e).__name__}: {e}")
    if not SC.available().get("can_sign"):
        raise RenderError("Signing is not available (pyHanko is not installed)")
    try:
        spec = SG.resolve_spec(sign.get("signer"))
        tsa = SG.tsa_for(sign)
    except HTTPException as e:
        raise RenderError(str(e.detail))
    reason = sign.get("reason") or "Data export summary"
    location = sign.get("location")
    try:
        with SC.open_signer(spec, sign.get("pin")) as s:
            cert = SC.signer_cert_info(s)
            signed = SC.sign_pdf(data, s, reason=reason, location=location, name=cert.get("subject_cn"), tsa_url=tsa)
    except SC.SigningError as e:
        raise RenderError(f"Signing failed: {e}")
    spath = path[:-4] + ".signed.pdf" if path.lower().endswith(".pdf") else path + ".signed.pdf"
    with open(spath, "wb") as f:
        f.write(signed)
    level = "PAdES-B-T" if tsa else "PAdES-B-B"
    src_sha, out_sha = hashlib.sha256(data).hexdigest(), sha256_file(spath)
    rec_id = None
    if case is not None and getattr(case, "db", None) is not None:
        try:
            rec_id = SG.record(case, kind="pades", level=level, purpose="data_export_summary",
                               source_file=os.path.basename(path), source_sha256=src_sha,
                               output_file=os.path.basename(spath), output_sha256=out_sha, cert=cert, spec=spec,
                               tsa_url=tsa, reason=reason, location=location, actor=actor)
            case.db.commit()
        except Exception:  # noqa: BLE001 - sign_records table absent: the signature itself is still valid
            rec_id = None
    return {"path": spath, "sha256": out_sha, "level": level, "signer": cert.get("subject"), "sign_record": rec_id}
