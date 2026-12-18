"""Format coverage report: ingest tests/corpus through the real CLI and measure what the tool gets out of each file.

    python tools/coverage_report.py                    # writes docs/FORMATS.md + docs/formats_coverage.json
    python tools/coverage_report.py --update-expected  # also raise tests/corpus/expected.json baselines
    python tools/coverage_report.py --no-ocr --keep    # skip OCR; keep the temp workspace for inspection

Per corpus file: detected mime/category/ext, ext_mismatch, status (+detail), extracted text chars, metadata keys,
children expanded (all descendants, emails among them), the viewer's render result
(GET /api/cases/{c}/items/{id}/render: kind, fidelity, error) and a support level:

  Full            content extracted (text or expanded children) AND the viewer renders it natively
  Text+metadata   real content extraction (text / children / metadata), but only an approximate or no native view
  Partial         only printable-strings extraction (generic / unknown type) — content is searchable but not parsed
  Detected        type identified (or status encrypted/corrupt reported) but no content
  None            not identified, nothing extracted

The source folder is deleted before rendering, so the render column also proves the case is self-contained.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(ROOT, "tests", "corpus")
EXPECTED = os.path.join(CORPUS, "expected.json")
LEVELS = ["None", "Detected", "Partial", "Text+metadata", "Full"]
PASSWORDS = ["tika", "secret", "VelvetSweatshop", "password", "test"]
GENERIC_MIMES = {"application/octet-stream", "application/x-ole-storage", "", None}
GENERIC_CONTAINERS = {"application/zip"}        # a document format merely unpacked as a ZIP is not parsed
STRINGS_CATEGORIES = {"Unknown", "Executable"}
# extensions whose plain-text view IS the native view (for anything else a text view is only an approximation)
PLAIN_EXT = {"txt", "log", "csv", "tsv", "json", "xml", "md", "markdown", "yaml", "yml", "rst", "tex", "bib", "ics",
             "vcs", "vcf", "ini", "rdf", "slk"}
RICH_XML_LABELS = ("WordprocessingML", "SpreadsheetML")
NATIVE_KINDS = {"sheet", "document", "slides", "pdf", "email", "html", "text", "image", "media", "listing", "sqlite"}
MIN_TEXT = 1


def level_index(name: str) -> int:
    return LEVELS.index(name)


def _cli(*args: str, env=None) -> str:
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True, env=env,
                       timeout=3600)
    if r.returncode != 0:
        raise RuntimeError(f"analyser {' '.join(args[:2])} failed: {r.stderr[-2000:]}")
    return r.stdout


def corpus_manifest() -> list[dict]:
    with open(os.path.join(CORPUS, "manifest.json"), encoding="utf-8") as f:
        return json.load(f)


def support_level(r: dict) -> tuple[str, str]:
    """(level, why) for one result row."""
    content = r["text_chars"] >= MIN_TEXT or r["children"] > 0
    generic = r["mime"] in GENERIC_MIMES
    as_zip = r["mime"] in GENERIC_CONTAINERS and not r["format"].upper().startswith("ZIP")
    stringsy = r.get("extraction") == "strings" or (content and r["children"] == 0 and
                                                     (generic or r["category"] in STRINGS_CATEGORIES))
    detected = not generic and not as_zip and r["category"] not in ("Unknown", None)
    kind, fid = r.get("render_kind"), r.get("render_fidelity")
    native = (kind in NATIVE_KINDS and fid != "approximate" and not r.get("render_fallback")
              and not r.get("render_error"))
    name = r["path"].rsplit("/", 1)[-1].lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if native and kind == "text" and (ext not in PLAIN_EXT or any(x in r["format"] for x in RICH_XML_LABELS)):
        native = False        # e.g. MHT / FODT / mail store shown as raw source text
    st = r["status"] or "ok"
    if native and r["category"] == "Mail Store" and not r.get("child_emails"):
        native = False        # a mail store that yields no email records is not really supported
        r["render_note"] = "mail store expanded but no email records"
    if as_zip and content:
        return "Partial", "unpacked as a generic ZIP; format not parsed"
    if content and not stringsy and native and st == "ok":
        return "Full", ""
    if content and not stringsy:
        why = []
        if st != "ok":
            why.append(f"status {st}")
        if r.get("render_note"):
            why.append(r["render_note"])
        elif not native:
            why.append(f"viewer: {kind}{'/' + fid if fid else ''}" + (" (fallback)" if r.get("render_fallback") else "")
                       + (" (source text)" if kind == "text" else "")
                       + (f" error {str(r['render_error'])[:60]}" if r.get("render_error") else ""))
        return "Text+metadata", "; ".join(why)
    if content:
        return "Partial", "strings only" + ("" if detected else " (type not identified)")
    if detected or st in ("encrypted", "corrupt", "unsupported"):
        return "Detected", f"status {st}" + (f": {r['status_detail'][:80]}" if r.get("status_detail") else "")
    return "None", "not identified, no content"


def run(ocr: bool = True, keep: bool = False, workers: int | None = None, only: str | None = None) -> dict:
    manifest = corpus_manifest()
    if only:
        manifest = [m for m in manifest if only in m["path"]]
    tmp = tempfile.mkdtemp(prefix="fmtcov-")
    ws, src = os.path.join(tmp, "ws"), os.path.join(tmp, "src")
    try:
        for m in manifest:     # copy only manifest files (keeps the evidence folder exactly = corpus)
            dst = os.path.join(src, *m["path"].split("/")[1:])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(os.path.join(CORPUS, *m["path"].split("/")), dst)
        os.makedirs(ws)
        env = dict(os.environ, PYTHONPATH=ROOT + os.pathsep + os.environ.get("PYTHONPATH", ""))
        t0 = time.time()
        cid = _cli("create-case", "--workspace", ws, "--name", "Format coverage", "--examiner", "coverage",
                   env=env).strip().splitlines()[-1]
        args = ["ingest", "--workspace", ws, "--case", cid, "--path", src, "--label", "corpus"]
        for p in PASSWORDS:
            args += ["--password", p]
        if not ocr:
            args.append("--no-ocr")
        if workers:
            args += ["--workers", str(workers)]
        _cli(*args, env=env)
        ingest_secs = time.time() - t0
        shutil.rmtree(src)          # the case must not need the source any more
        rows = _collect(os.path.join(ws, cid + ".case"), manifest)
        _render_all(ws, cid, rows)
        for r in rows.values():
            r["level"], r["level_why"] = support_level(r)
        return {"generated": time.strftime("%Y-%m-%d %H:%M:%S"), "ocr": ocr, "ingest_secs": round(ingest_secs, 1),
                "files": len(manifest), "rows": [rows[m["path"]] for m in manifest]}
    finally:
        if keep:
            print("workspace kept:", tmp, file=sys.stderr)
        else:
            shutil.rmtree(tmp, ignore_errors=True)


def _collect(case_path: str, manifest: list[dict]) -> dict[str, dict]:
    con = sqlite3.connect(case_path + "/case.db")
    con.row_factory = sqlite3.Row
    by_vpath = {}
    for it in con.execute("SELECT * FROM items WHERE archive_depth=0 AND is_dir=0"):
        by_vpath[it["vpath"].split(":/", 1)[1]] = it
    rows = {}
    for m in manifest:
        rel = m["path"].split("/", 1)[1]
        it = by_vpath.get(rel)
        r = {"path": m["path"], "format": m["format"], "origin": m["origin"], "group": m["group"]}
        if it is None:
            r.update(item_id=None, mime=None, category=None, ext=None, ext_mismatch=False, status="missing",
                     status_detail="not ingested", text_chars=0, meta_keys=[], children=0, child_emails=0,
                     child_errors=0)
            rows[m["path"]] = r
            continue
        meta = {}
        try:
            meta = json.loads(it["meta"] or "{}") or {}
        except ValueError:
            pass
        like = it["vpath"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "!/%"
        ch = con.execute("SELECT count(*), sum(e.item_id IS NOT NULL), sum(i.status NOT IN ('ok')) FROM items i "
                         "LEFT JOIN emails e ON e.item_id=i.id WHERE i.vpath LIKE ? ESCAPE '\\'", (like,)).fetchone()
        own_email = con.execute("SELECT subject, from_addr FROM emails WHERE item_id=?", (it["id"],)).fetchone()
        r.update(item_id=it["id"], mime=it["mime"], category=it["category"], ext=it["ext"],
                 ext_mismatch=bool(it["ext_mismatch"]), status=it["status"], status_detail=it["status_detail"],
                 text_chars=it["text_len"] or 0, meta_keys=sorted(meta.keys()),
                 extraction=meta.get("extraction"), children=ch[0] or 0, child_emails=ch[1] or 0,
                 child_errors=ch[2] or 0, is_email=own_email is not None,
                 email_subject=(own_email["subject"] if own_email else None))
        rows[m["path"]] = r
    con.close()
    return rows


def _render_all(ws: str, cid: str, rows: dict[str, dict]):
    sys.path.insert(0, ROOT)
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    with TestClient(create_app(ws)) as client:
        for r in rows.values():
            if not r.get("item_id"):
                continue
            t = time.time()
            try:
                resp = client.get(f"/api/cases/{cid}/items/{r['item_id']}/render")
                if resp.status_code != 200:
                    r.update(render_kind=f"HTTP {resp.status_code}", render_error=resp.text[:200])
                else:
                    p = resp.json()
                    r.update(render_kind=p.get("kind"), render_fidelity=p.get("fidelity"),
                             render_fallback=bool(p.get("fallback")), render_error=p.get("error"),
                             render_reason=p.get("reason"))
            except Exception as e:  # noqa: BLE001
                r.update(render_kind="exception", render_error=f"{type(e).__name__}: {e}"[:200])
            r["render_ms"] = int((time.time() - t) * 1000)


# ------------------------------------------------------------------ outputs
def load_expected() -> dict:
    if os.path.exists(EXPECTED):
        with open(EXPECTED, encoding="utf-8") as f:
            return json.load(f)
    return {}


def update_expected(report: dict, allow_lower: bool = False) -> dict:
    """Raise each file's `min` to the level reached now (never lower it unless allow_lower); keep `target`."""
    exp = load_expected()
    out = {}
    for r in report["rows"]:
        e = exp.get(r["path"], {})
        cur = r["level"]
        mn = e.get("min", cur)
        if allow_lower or level_index(cur) > level_index(mn):
            mn = cur
        target = e.get("target", "Full")
        entry = {"min": mn, "target": target, "format": r["format"]}
        if e.get("reason_fixed"):
            entry["reason_fixed"] = e["reason_fixed"]
        if level_index(cur) < level_index(target):
            entry["reason"] = e.get("reason_fixed") or r["level_why"] or "below target"
        out[r["path"]] = entry
    with open(EXPECTED, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    return out


def markdown(report: dict, previous: dict | None = None) -> str:
    rows = report["rows"]
    count = {lv: sum(1 for r in rows if r["level"] == lv) for lv in reversed(LEVELS)}
    prev = {r["path"]: r["level"] for r in (previous or {}).get("rows", [])}
    out = ["# Document & mail format coverage", "",
           "Generated by `python tools/coverage_report.py` from the corpus in `tests/corpus/` (provenance and licences:",
           "`tests/corpus/README.md`). Do not edit by hand. Each file is ingested through the real CLI into a fresh case,",
           "the source is deleted, then the native viewer endpoint is called for it.", "",
           f"Run: {report['generated']} — {report['files']} files, ingest {report['ingest_secs']} s, "
           f"OCR {'on' if report['ocr'] else 'off'}.", "",
           "**Support levels** — **Full**: content extracted and rendered natively in the viewer; **Text+metadata**: "
           "text/children/metadata extracted, viewer shows an approximation; **Partial**: printable strings only; "
           "**Detected**: identified (or flagged encrypted/corrupt) but no content; **None**: not identified.", "",
           "| Level | Files |", "|---|---:|"] + [f"| {lv} | {n} |" for lv, n in count.items()] + [""]
    if prev:
        moved = [(r["path"], prev[r["path"]], r["level"]) for r in rows
                 if r["path"] in prev and prev[r["path"]] != r["level"]]
        if moved:
            out += ["## Changes since previous run", ""] + \
                   [f"* `{p}`: {a} → **{b}**" for p, a, b in moved] + [""]
    for group, title in (("word", "Word processing"), ("sheet", "Spreadsheets"), ("slides", "Presentations"),
                         ("other", "Other documents"), ("docs", "Other documents (synthetic)"),
                         ("mail", "Mail")):
        g = [r for r in rows if r["group"] == group]
        if not g:
            continue
        out += [f"## {title}", "",
                "| File | Format | Level | Detected (mime / category) | Mism. | Status | Text chars | Meta keys | "
                "Children (emails) | Viewer | Notes |",
                "|---|---|---|---|:-:|---|---:|---:|---|---|---|"]
        for r in g:
            mk = r.get("meta_keys") or []
            viewer = r.get("render_kind") or "-"
            if r.get("render_fidelity"):
                viewer += f" ({r['render_fidelity']})"
            if r.get("render_fallback"):
                viewer += " fallback"
            note = r["level_why"]
            if r.get("status_detail") and r["status"] not in ("ok", None) and r["status_detail"][:40] not in note:
                note += f" — {r['status_detail'][:80]}"
            out.append(f"| `{r['path'].split('/', 2)[2]}` | {r['format']} | **{r['level']}** | "
                       f"{r.get('mime') or '-'} / {r.get('category') or '-'} | {'x' if r.get('ext_mismatch') else ''} | "
                       f"{r['status']} | {r['text_chars']:,} | {len(mk)} | {r['children']} ({r['child_emails']}) | "
                       f"{viewer} | {note.replace('|', '/')} |")
        out.append("")
    out += _missing_section()
    return "\n".join(out) + "\n"


def _missing_section() -> list[str]:
    path = os.path.join(CORPUS, "missing.md")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return ["## Formats without a sample in the corpus", "", f.read().strip(), ""]
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--update-expected", action="store_true", help="raise tests/corpus/expected.json baselines")
    ap.add_argument("--allow-lower", action="store_true", help="with --update-expected: also lower baselines")
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the temp workspace")
    ap.add_argument("--workers", type=int)
    ap.add_argument("--only", help="substring filter on corpus paths (no docs written)")
    ap.add_argument("--json", default=os.path.join(ROOT, "docs", "formats_coverage.json"))
    ap.add_argument("--md", default=os.path.join(ROOT, "docs", "FORMATS.md"))
    a = ap.parse_args(argv)
    previous = None
    if os.path.exists(a.json):
        with open(a.json, encoding="utf-8") as f:
            previous = json.load(f)
    rep = run(ocr=not a.no_ocr, keep=a.keep, workers=a.workers, only=a.only)
    if a.only:
        for r in rep["rows"]:
            print(f"{r['level']:14} {r['path']}  {r['mime']} {r['status']} text={r['text_chars']} "
                  f"children={r['children']} view={r.get('render_kind')} {r['level_why']}")
        return 0
    with open(a.json, "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, ensure_ascii=False)
    with open(a.md, "w", encoding="utf-8") as f:
        f.write(markdown(rep, previous))
    if a.update_expected:
        update_expected(rep, a.allow_lower)
    count = {lv: sum(1 for r in rep["rows"] if r["level"] == lv) for lv in reversed(LEVELS)}
    print(json.dumps(count), f"ingest {rep['ingest_secs']}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
