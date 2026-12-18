"""External reference-data validation harness (docs/validation/reference-datasets.md).

A dataset definition (validation/reference/datasets/<id>.yaml) records, for one public forensic reference image:
where to download it, its licence/terms, the hashes the publisher states for it, and checks whose expected values
are transcribed ONLY from the publisher's answer key (each check cites the page / table row it comes from). A check
whose answer is not published is of type `manual` and says what the examiner must look at.

The harness:
  1. resolves the image (a local file, a folder or the downloaded .zip that contains it; optional download),
  2. hashes it (MD5 / SHA-1 / SHA-256) and compares with the published hashes - a mismatch stops the run unless
     --force, because checks against a different image prove nothing,
  3. processes it with Case Analyser exactly as the application does (Case.create + add_evidence + run_job),
  4. evaluates every check against the case database,
  5. writes a report (JSON + HTML + PDF) with tool version, git commit, settings, timing, machine and a sign-off
     block, in the style of the validation report (validation/engine.py).

Check types (see docs/validation/reference-datasets.md for every field):
  fs_file      file at a file-system path (deleted or allocated, ADS as path:stream) with published hash / size
  any_file     content with a published hash exists anywhere (file system, inside archives, ADS, carved);
               optional expected media type (signature identification)
  carved_file  content with a published hash was produced by file carving
  keyword      the keyword engine reports the term in the published file(s); hits the answer key places outside
               file content (slack, unallocated, directory entries, journal) are reported as N/A (indexed search
               does not cover them - documented limitation) together with what the tool actually found
  volumes      partition / volume start sectors and file-system types
  volume_info  informational listing of volumes and file systems (no pass/fail)
  manual       no published machine-checkable answer: the examiner records the observation

Results: PASS, FAIL, INFO (informational check / summary), N/A (outside the documented scope), MANUAL (examiner
must review), SKIP (could not be evaluated, e.g. image hash mismatch).
"""
from __future__ import annotations

import collections
import fnmatch
import glob
import gzip
import hashlib
import html
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import traceback
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
DATASETS_DIR = os.path.join(ROOT, "validation", "reference", "datasets")
SUITE = "reference"
CHECK_TYPES = ("fs_file", "any_file", "carved_file", "keyword", "volumes", "volume_info", "manual")
RESULTS = ("PASS", "FAIL", "INFO", "N/A", "MANUAL", "SKIP")
HASH_ALGOS = ("md5", "sha1", "sha256")
FILE_SCOPES = ("file", "deleted_file", "ads")
USER_AGENT = "CaseAnalyser-reference-validation/1"


# ================================================================================================ definitions
def _yaml():
    try:
        import yaml  # PyYAML (MIT)
    except ImportError as e:  # pragma: no cover - PyYAML is installed with the requirements
        raise RuntimeError("PyYAML is needed to read dataset definitions (pip install pyyaml)") from e
    return yaml


def list_datasets(directory: str = DATASETS_DIR) -> list[dict]:
    out = []
    for p in sorted(glob.glob(os.path.join(directory, "*.yaml"))):
        try:
            d = load_dataset(p)
            out.append({"id": d["id"], "title": d.get("title"), "family": d.get("family"),
                        "status": d.get("status"), "checks": len(d.get("checks") or []), "path": p})
        except Exception as e:  # noqa: BLE001
            out.append({"id": os.path.basename(p)[:-5], "title": f"INVALID: {e}", "path": p, "checks": 0})
    return out


def load_dataset(ref: str, directory: str = DATASETS_DIR) -> dict:
    """Load a dataset definition by id or path and check it (raises ValueError listing every problem)."""
    path = ref if (os.path.sep in ref or ref.endswith((".yaml", ".yml"))) else os.path.join(directory, ref + ".yaml")
    if not os.path.exists(path):
        raise FileNotFoundError(f"dataset definition not found: {ref} (known: "
                                + ", ".join(os.path.basename(p)[:-5] for p in sorted(
                                    glob.glob(os.path.join(directory, '*.yaml')))) + ")")
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    d = _yaml().safe_load(raw)
    if not isinstance(d, dict):
        raise ValueError(f"{path}: not a mapping")
    d["_path"] = path
    d["_sha256"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    problems = check_definition(d)
    if problems:
        raise ValueError(f"{os.path.basename(path)}: " + "; ".join(problems))
    return d


def check_definition(d: dict) -> list[str]:
    """Structural rules. The important one: every check that has an expected value cites its source."""
    p = []
    for k in ("id", "title", "family", "publisher", "licence", "status", "images", "checks"):
        if k not in d:
            p.append(f"missing '{k}'")
    if d.get("status") not in ("answer-key-transcribed", "answer-key-pending", "self-test"):
        p.append("status must be answer-key-transcribed | answer-key-pending | self-test")
    imgs = d.get("images") or {}
    if not isinstance(imgs, dict) or not imgs:
        p.append("images must be a non-empty mapping key -> spec")
        imgs = {}
    for k, spec in imgs.items():
        if isinstance(spec, dict) and spec.get("evidence_kind", "image") not in ("image", "folder"):
            p.append(f"image {k}: evidence_kind must be image | folder")
        if not isinstance(spec, dict) or not spec.get("file"):
            p.append(f"image {k}: 'file' (file name or glob inside the download / folder) is required")
            continue
        pub = spec.get("published") or {}
        for a, v in pub.items():
            if a not in HASH_ALGOS:
                p.append(f"image {k}: unknown hash algorithm {a}")
            elif v and not re.fullmatch(r"[0-9a-f]+", str(v)):
                p.append(f"image {k}: {a} is not lowercase hex")
        if pub and not spec.get("published_source"):
            p.append(f"image {k}: published hashes need 'published_source'")
    seen = set()
    for i, c in enumerate(d.get("checks") or []):
        cid = c.get("id") or f"#{i + 1}"
        if cid in seen:
            p.append(f"duplicate check id {cid}")
        seen.add(cid)
        t = c.get("type")
        if t not in CHECK_TYPES:
            p.append(f"{cid}: unknown type {t}")
            continue
        if not c.get("title"):
            p.append(f"{cid}: title is required")
        if not c.get("source"):
            p.append(f"{cid}: 'source' (where the expected value is published) is required")
        if c.get("image") and c["image"] not in imgs:
            p.append(f"{cid}: unknown image {c['image']}")
        if c.get("expectation", "required") not in ("required", "informational"):
            p.append(f"{cid}: expectation must be required | informational")
        if t in ("fs_file", "any_file", "carved_file"):
            if not any(c.get(a) for a in HASH_ALGOS) and t != "fs_file":
                p.append(f"{cid}: a published hash (md5/sha1/sha256) is required")
            if t == "fs_file" and not c.get("path"):
                p.append(f"{cid}: path is required")
        if t == "keyword" and not c.get("term"):
            p.append(f"{cid}: term is required")
        if t == "keyword" and not (c.get("expect_in") or c.get("scope") or c.get("expect_found")
                                   or c.get("expect_hits") is not None):
            p.append(f"{cid}: expect_in, expect_found, expect_hits or scope is required")
        if t == "volumes" and not c.get("expected"):
            p.append(f"{cid}: expected volume list is required")
        if t == "manual" and not c.get("look_at"):
            p.append(f"{cid}: look_at (what the examiner must review) is required")
        for a in HASH_ALGOS:
            if c.get(a) and not re.fullmatch(r"[0-9a-f]+", str(c[a])):
                p.append(f"{cid}: {a} must be lowercase hex")
    return p


# ================================================================================================ images
def hash_file(path: str, progress=None) -> dict:
    hs = {a: hashlib.new(a) for a in HASH_ALGOS}
    n = 0
    t0 = time.monotonic()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(4 << 20), b""):
            for h in hs.values():
                h.update(b)
            n += len(b)
    return {"size": n, "seconds": round(time.monotonic() - t0, 2), **{a: h.hexdigest() for a, h in hs.items()}}


def download(ds: dict, download_dir: str, progress=None) -> list[str]:
    """Fetch the dataset's downloads into download_dir (skips files that are already there). Verifies the recorded
    download SHA-256 when one is recorded. Returns the local paths."""
    os.makedirs(download_dir, exist_ok=True)
    out = []
    for dl in ds.get("downloads") or []:
        dest = os.path.join(download_dir, dl["file"])
        if not os.path.exists(dest):
            if progress:
                progress("download", f"{dl['url']} -> {dest}")
            req = urllib.request.Request(dl["url"], headers={"User-Agent": USER_AGENT})
            tmp = dest + ".part"
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:  # noqa: S310 - fixed URLs
                shutil.copyfileobj(r, f, 1 << 20)
            os.replace(tmp, dest)
        if dl.get("sha256"):
            got = hash_file(dest)["sha256"]
            if got != dl["sha256"]:
                raise RuntimeError(f"{dest}: SHA-256 {got} differs from the recorded download hash {dl['sha256']} "
                                   "(the publisher may have re-packed it: compare the IMAGE hash with the published "
                                   "value, then update the definition)")
        out.append(dest)
    return out


def _zip_members(zpath: str, pattern: str) -> list[str]:
    with zipfile.ZipFile(zpath) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
    return sorted(n for n in names if fnmatch.fnmatch(n, pattern) or fnmatch.fnmatch(n, "*/" + pattern)
                  or n == pattern)


def _extract(zpath: str, members: list[str], dest_dir: str) -> list[str]:
    """Extract named members only, to flat names under dest_dir (never member-controlled paths)."""
    os.makedirs(dest_dir, exist_ok=True)
    out = []
    with zipfile.ZipFile(zpath) as z:
        for m in members:
            dest = os.path.join(dest_dir, os.path.basename(m))
            with z.open(m) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
            out.append(dest)
    return out


def locate_image(spec: dict, given: str | None, search_dirs: list[str]) -> str | None:
    """Where resolve_image would take the image from (no extraction); None when it is not available locally."""
    pat = spec["file"]
    base = os.path.basename(pat)
    if given and spec.get("evidence_kind") == "folder" and os.path.exists(given):
        return given
    for c in ([given] if given else []) + [d for d in search_dirs if d]:
        if os.path.isfile(c) and not c.lower().endswith(".zip"):
            return c
        if os.path.isfile(c) and c.lower().endswith(".zip"):
            try:
                if _zip_members(c, pat):
                    return c
            except zipfile.BadZipFile:
                continue
        if os.path.isdir(c):
            if any(os.path.isfile(h) for h in glob.glob(os.path.join(c, "**", base), recursive=True)):
                return c
            for z in glob.glob(os.path.join(c, "**", "*.zip"), recursive=True):
                try:
                    if _zip_members(z, pat):
                        return z
                except zipfile.BadZipFile:
                    continue
    return None


def resolve_image(spec: dict, given: str | None, search_dirs: list[str], work: str) -> tuple[str, str]:
    """-> (path to the image file to process, how it was found). `given` may be the image itself, a folder that
    contains it (searched recursively), or a .zip that contains it (the member is extracted into work).
    A gzip-compressed image (.gz) is expanded into work (self-test fixtures)."""
    pat = spec["file"]
    base = os.path.basename(pat)
    cands: list[str] = []
    if given:
        cands.append(given)
    cands += [d for d in search_dirs if d]
    if given and spec.get("evidence_kind") == "folder" and os.path.exists(given):
        return given, "given " + ("folder" if os.path.isdir(given) else "file") + " (processed as file evidence)"
    for c in cands:
        if os.path.isfile(c) and not c.lower().endswith(".zip"):
            return _maybe_gunzip(c, work), "given file"
        if os.path.isdir(c):
            hits = sorted(glob.glob(os.path.join(c, "**", base), recursive=True))
            hits = [h for h in hits if os.path.isfile(h)]
            if hits:
                return _maybe_gunzip(hits[0], work), f"found in folder {c}"
            for z in sorted(glob.glob(os.path.join(c, "**", "*.zip"), recursive=True)):
                try:
                    ms = _zip_members(z, pat)
                except zipfile.BadZipFile:
                    continue
                if ms:
                    paths = _extract(z, ms, os.path.join(work, "images"))
                    return paths[0], f"extracted from {z}"
        if os.path.isfile(c) and c.lower().endswith(".zip"):
            ms = _zip_members(c, pat)
            if ms:
                paths = _extract(c, ms, os.path.join(work, "images"))
                return paths[0], f"extracted from {c}"
    raise FileNotFoundError(f"image '{pat}' not found (looked in: {', '.join(cands) or 'nothing given'}); "
                            "pass --image <file|folder|zip> or --download")


def _maybe_gunzip(path: str, work: str) -> str:
    if not path.endswith(".gz"):
        return path
    dest = os.path.join(work, "images", os.path.basename(path)[:-3])
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with gzip.open(path, "rb") as src, open(dest, "wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    return dest


# ================================================================================================ processing
def process(paths: dict[str, str], work: str, options: dict, progress=None, kinds: dict | None = None) -> dict:
    """Create a case and process every image as its own evidence, as the application does (in this process,
    workers per options). -> {"case": path, "evidence": {key: id}, "seconds": {key: s}, "jobs": {...}}"""
    from analyser.core.case import Case
    from analyser.ingest import add_evidence, run_job
    case = Case.create(os.path.join(work, "case"), "Reference validation", examiner="validation")
    cp = case.path
    case.close()
    evs, secs, jobs = {}, {}, {}
    kinds = kinds or {}
    for key, p in paths.items():
        c = Case(cp)
        try:
            if kinds.get(key, "image") == "folder":
                src = p
                if not os.path.isdir(p):      # a mobile extraction archive (.zip/.tar): process its own folder
                    src = os.path.join(work, "evidence-" + key)
                    os.makedirs(src, exist_ok=True)
                    dest = os.path.join(src, os.path.basename(p))
                    try:
                        os.link(p, dest)
                    except OSError:
                        shutil.copyfile(p, dest)
                opts = {k: v for k, v in options.items() if k not in ("image_profile", "kind")}
                ev, job = add_evidence(c, src, key, None, opts, "validation")
            else:
                ev, job = add_evidence(c, p, key, None, dict(options, kind="image"), "validation", kind="image")
        finally:
            c.close()
        t0 = time.monotonic()
        run_job(cp, job)
        secs[key] = round(time.monotonic() - t0, 2)
        con = sqlite3.connect(os.path.join(cp, "case.db"))
        try:
            st = con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
        finally:
            con.close()
        jobs[key] = {"status": st[0], "message": st[1]}
        if progress:
            progress("process", f"{key}: {st[0]} - {st[1]} ({secs[key]} s)")
        evs[key] = ev
    return {"case": cp, "evidence": evs, "seconds": secs, "jobs": jobs}


# ================================================================================================ evaluation
def _norm(p: str) -> str:
    p = (p or "").replace("\\", "/").strip()
    p = re.sub(r"/+", "/", p)
    if not p.startswith("/"):
        p = "/" + p
    return p.rstrip("/") or "/"


def _comp_eq(want: str, got: str, fat_deleted: bool) -> bool:
    if want.lower() == got.lower():
        return True
    # FAT marks a deleted 8.3 entry by overwriting the first character of its name: tools show it as '_', '?',
    # '!' or 0xE5 - accept any first character when the remainder and the length agree.
    return fat_deleted and len(want) == len(got) and want[1:].lower() == got[1:].lower()


def path_matches(want: str, got: str, fat_deleted: bool = False) -> bool:
    w, g = _norm(want).split("/"), _norm(got).split("/")
    return len(w) == len(g) and all(_comp_eq(a, b, fat_deleted) for a, b in zip(w, g))


class CaseView:
    """Read-only view of the processed case used by the checks."""

    def __init__(self, case_path: str, evidence: dict[str, int]):
        self.path = case_path
        self.evidence = evidence
        self.con = sqlite3.connect(f"file:{os.path.join(case_path, 'case.db')}?mode=ro", uri=True)
        self.con.row_factory = sqlite3.Row
        self.items: dict[int, list[dict]] = {}
        for key, ev in evidence.items():
            rows = self.con.execute(
                "SELECT i.id, i.vpath, i.name, i.size, i.md5, i.sha1, i.sha256, i.mime, i.category, i.ext_mismatch, "
                "i.status, i.archive_depth, i.is_dir, i.meta, f.deleted, f.fs_path, f.stream, f.volume_id, "
                "f.allocated FROM items i LEFT JOIN fs_meta f ON f.item_id=i.id WHERE i.evidence_id=?",
                (ev,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                try:
                    m = json.loads(d.pop("meta") or "{}")
                except ValueError:
                    m = {}
                d["carved"] = m.get("carved") if isinstance(m, dict) else None
                out.append(d)
            self.items[ev] = out

    def close(self):
        self.con.close()

    def volumes(self, ev: int) -> list[dict]:
        r = self.con.execute("SELECT volumes FROM evidence_image WHERE evidence_id=?", (ev,)).fetchone()
        try:
            return json.loads(r[0]) if r and r[0] else []
        except ValueError:
            return []

    def image_notes(self, ev: int) -> dict:
        r = self.con.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (ev,)).fetchone()
        try:
            return json.loads(r[0]) if r and r[0] else {}
        except ValueError:
            return {}


def _hash_ok(item: dict, c: dict) -> tuple[bool | None, str]:
    """(True/False when the check has a hash, None when not), detail."""
    have = [(a, c[a]) for a in HASH_ALGOS if c.get(a)]
    if not have:
        return None, ""
    bad = [f"{a} {item.get(a) or 'not computed'}" for a, v in have if (item.get(a) or "").lower() != v.lower()]
    return not bad, ("; ".join(bad) if bad else ", ".join(f"{a} match" for a, _ in have))


def _exp_hash(c: dict) -> str:
    return ", ".join(f"{a} {c[a]}" for a in HASH_ALGOS if c.get(a))


def _short(vp: str) -> str:
    return vp.split(":/", 1)[-1] if vp else vp


class Evaluator:
    def __init__(self, ds: dict, view: CaseView, cases: list):
        self.ds = ds
        self.v = view
        self.cases = cases
        self.first_image = next(iter(ds["images"]))
        self.carving: dict = {"expected": 0, "found": 0, "items_carved": 0, "matched_items": set()}

    # ---------------------------------------------------------------------------------------------- helpers
    def add(self, c: dict, expected, actual, result, notes="", method=""):
        if c.get("expectation", "required") == "informational" and result in ("PASS", "FAIL"):
            notes = (f"informational check (tool result: {result}). " + notes).strip()
            result = "INFO"
        self.cases.append({"id": c["id"], "suite": SUITE, "title": c["title"],
                           "requirement": c.get("requirement") or c["type"], "method": method or c.get("method") or "",
                           "expected": expected, "actual": actual, "result": result, "source": c["source"],
                           "notes": (notes or "")[:1500], "type": c["type"]})

    def ev_items(self, c: dict) -> list[dict]:
        return self.v.items[self.v.evidence[c.get("image") or self.first_image]]

    # ---------------------------------------------------------------------------------------------- checks
    def run(self):
        for c in self.ds["checks"]:
            try:
                getattr(self, "check_" + c["type"])(c)
            except Exception as e:  # noqa: BLE001
                self.add(c, "evaluates", f"error: {type(e).__name__}: {e}", "FAIL", traceback.format_exc()[-600:])
        if self.carving["expected"]:
            self._carving_summary()

    def check_fs_file(self, c):
        items = [i for i in self.ev_items(c) if i["fs_path"] and bool(i["is_dir"]) == bool(c.get("is_dir", False))]
        fat = c.get("name_match") == "fat_deleted"
        mode = c.get("path_match", "exact")
        want = c["path"]
        if mode == "basename":
            base = _norm(want).rsplit("/", 1)[-1]
            hits = [i for i in items if _comp_eq(base, _norm(i["fs_path"]).rsplit("/", 1)[-1], fat)]
        else:
            hits = [i for i in items if path_matches(want, i["fs_path"], fat)]
        if c.get("volume"):
            hits = [i for i in hits if i["volume_id"] == c["volume"]]
        exp = [f"path {want}" + (" (FAT deleted: any first character)" if fat else "")
               + (" (file name; any folder)" if mode == "basename" else "")]
        if _exp_hash(c):
            exp.append(_exp_hash(c))
        if c.get("size") is not None:
            exp.append(f"size {c['size']}")
        if "deleted" in c:
            exp.append("deleted" if c["deleted"] else "allocated")
        method = ("look up the file-system path in the processed case (fs_meta.fs_path); compare the tool's hash of "
                  "the recovered content, the size and the deleted flag with the published values")
        if not hits:
            alt = [i for i in self.ev_items(c) if _hash_ok(i, c)[0]]
            note = ("content with the published hash was found at: " + "; ".join(_short(i["vpath"]) for i in alt[:5])
                    if alt else "no item with the published hash either")
            self.add(c, "; ".join(exp), "path not found", "FAIL", note, method)
            return
        best, best_detail, ok_any = hits[0], "", False
        for it in hits:
            okh, det = _hash_ok(it, c)
            oks = c.get("size") is None or it["size"] == c["size"]
            okd = "deleted" not in c or bool(it["deleted"]) == bool(c["deleted"])
            if (okh is not False) and oks and okd:
                best, best_detail, ok_any = it, det, True
                break
            best, best_detail = it, det
        act = [f"{_short(best['vpath'])}"]
        for a in HASH_ALGOS:
            if c.get(a):
                act.append(f"{a} {best.get(a) or 'not computed'}")
        if c.get("size") is not None:
            act.append(f"size {best['size']}")
        if "deleted" in c:
            act.append("deleted" if best["deleted"] else "allocated")
        notes = best_detail
        wrong = {h.lower(): why for h, why in (c.get("known_incorrect") or {}).items()}
        if (best.get("md5") or "") in wrong:
            notes = f"tool produced the publisher's KNOWN-INCORRECT hash: {wrong[best['md5']]}"
        if len(hits) > 1:
            notes += f" ({len(hits)} entries matched the path)"
        self.add(c, "; ".join(exp), "; ".join(act), "PASS" if ok_any else "FAIL", notes, method)

    def _hash_hits(self, c, where: str):
        out = []
        for i in self.ev_items(c):
            if i["is_dir"] or _hash_ok(i, c)[0] is not True:
                continue
            if where == "carved" and not i["carved"]:
                continue
            if where == "filesystem" and not i["fs_path"]:
                continue
            if where == "nested" and not i["archive_depth"]:
                continue
            out.append(i)
        return out

    def check_any_file(self, c):
        where = c.get("where", "any")
        hits = self._hash_hits(c, where)
        exp = f"{_exp_hash(c)} present ({where})"
        mt = c.get("expect_mime")
        if mt:
            exp += f"; identified as {mt} (by content signature)"
        method = ("search every item of the evidence (file system, archive members, alternate data streams, carved "
                  "files) for the published hash" + ("; compare the tool's detected media type" if mt else ""))
        if not hits:
            self.add(c, exp, "not found", "FAIL", "", method)
            return
        ok = True
        act = "; ".join(f"{_short(i['vpath'])} [{i['mime'] or '?'}"
                        + (", extension mismatch" if i["ext_mismatch"] else "") + "]" for i in hits[:4])
        if mt:
            prefixes = mt if isinstance(mt, list) else [mt]
            ok = any((i["mime"] or "").startswith(tuple(prefixes)) for i in hits)
        self.add(c, exp, act, "PASS" if ok else "FAIL", "", method)

    def check_carved_file(self, c):
        hits = self._hash_hits(c, "carved")
        self.carving["expected"] += c.get("expectation", "required") == "required"
        exp = f"carved file with {_exp_hash(c)}" + (f" (size {c['size']})" if c.get("size") else "")
        if c.get("offset") is not None:
            exp += f" at volume offset {c['offset']}"
        method = ("process with profile full_carve; look for a carved item (items under [Carved files], carve metadata) "
                  "whose MD5 equals the published MD5")
        if not hits:
            note = ""
            if c.get("offset") is not None:
                near = [i for i in self.ev_items(c) if i["carved"]
                        and i["carved"].get("source_offset") == c["offset"]]
                note = "; ".join(f"at that offset the tool carved {_short(i['vpath'])} ({i['size']} bytes, md5 "
                                 f"{i['md5']}, validation {i['carved'].get('validation')}, status "
                                 f"{i['carved'].get('status')})" for i in near) \
                    or "nothing carved at the published offset"
            self.add(c, exp, "not carved with that content", "FAIL", note, method)
            return
        if c.get("expectation", "required") == "required":
            self.carving["found"] += 1
        for i in hits:
            self.carving["matched_items"].add(i["id"])
        i = hits[0]
        off = i["carved"].get("source_offset")
        note = ""
        if c.get("offset") is not None and off != c["offset"]:
            note = f"carved at offset {off}, published sectors give {c['offset']}"
        self.add(c, exp, f"{_short(i['vpath'])} md5 {i['md5']} size {i['size']} offset {off} "
                         f"({i['carved'].get('validation')}/{i['carved'].get('status')})", "PASS", note, method)

    def _carving_summary(self):
        allc = [i for its in self.v.items.values() for i in its if i["carved"] and not i["is_dir"]]
        exp, found = self.carving["expected"], self.carving["found"]
        matched = len(self.carving["matched_items"])
        c = {"id": "CARVE-SUMMARY", "type": "carving_summary", "title": "Carving recall against the published file list",
             "source": "derived from the carved_file checks above", "requirement": "file carving"}
        self.add(c, f"{exp} published files", f"{found}/{exp} recovered byte-identical (recall "
                 f"{round(found / exp, 3) if exp else '-'}); {len(allc)} carved items, {matched} of them identical "
                 "to a published file", "INFO",
                 "Carved items that match no published file are not necessarily false positives (published lists "
                 "cover the planted files only); review them in the case.",
                 "count of required carved_file checks that passed")

    def _keyword_hits(self) -> dict[str, list[dict]]:
        if hasattr(self, "_kw"):
            return self._kw
        kws = [c for c in self.ds["checks"] if c["type"] == "keyword"]
        self._kw = {}
        if not kws:
            return self._kw
        from analyser.api import jobs
        from analyser.core.case import Case
        case = Case(self.v.path)
        try:
            lid = case.db.execute("INSERT INTO keyword_lists(name, created_at) VALUES (?,?)",
                                  ("reference validation", time.time())).lastrowid
            ids = {}
            for c in kws:
                term = c["term"]
                if c.get("regex") and c.get("syntax") == "posix":
                    term = posix_to_python(term)
                kid = case.db.execute("INSERT INTO keywords(list_id, term, is_regex, case_sensitive) VALUES (?,?,?,?)",
                                      (lid, term, int(bool(c.get("regex"))),
                                       int(bool(c.get("case_sensitive", True))))).lastrowid
                ids[kid] = c["id"]
            case.db.commit()
            job = case.job_create("keywords", {"list_id": lid})
        finally:
            case.close()
        jobs.run_keywords(self.v.path, job, lid)
        st = self.v.con.execute("SELECT status, message FROM jobs WHERE id=?", (job,)).fetchone()
        if st["status"] != "done":
            raise RuntimeError(f"keyword job {st['status']}: {st['message']}")
        by_id = {i["id"]: i for its in self.v.items.values() for i in its}
        for kid, iid, n in self.v.con.execute("SELECT keyword_id, item_id, count FROM keyword_hits WHERE keyword_id "
                                              f"IN ({','.join('?' * len(ids))})", list(ids)):
            it = by_id.get(iid)
            if it:
                self._kw.setdefault(ids[kid], []).append(dict(it, hits=n))
        return self._kw

    def check_keyword(self, c):
        hits = self._keyword_hits().get(c["id"], [])
        desc = (f"'{c['term']}' ({'regex' + (' POSIX' if c.get('syntax') == 'posix' else '') if c.get('regex') else 'literal'}"
                f", {'case-sensitive' if c.get('case_sensitive', True) else 'case-insensitive'})")
        method = ("keyword list run with the tool's keyword engine (the job the UI starts) over the indexed text of "
                  "every processed item" + ("; POSIX classes translated to Python syntax" if c.get("syntax") == "posix"
                                            else ""))
        locs = [f"{i['fs_path'] or _short(i['vpath'])} ({i['hits']})" for i in hits]
        actual = (f"{len(hits)} items: " + "; ".join(locs[:8]) + (" ..." if len(locs) > 8 else "")) if hits \
            else "no hits"
        fat = c.get("name_match") == "fat_deleted"
        want = c.get("expect_in") or []
        if want:
            missing = [w for w in want if not any(path_matches(w, i["fs_path"] or "", fat) for i in hits)]
            self.add(c, f"{desc} found in {', '.join(want)}", actual, "FAIL" if missing else "PASS",
                     ("not found in: " + ", ".join(missing)) if missing else "", method)
        elif c.get("expect_found"):
            self.add(c, f"{desc} found ({c.get('published_location') or 'anywhere in the evidence'})", actual,
                     "PASS" if hits else "FAIL", "", method)
        elif c.get("expect_hits") is not None:
            n = sum(i["hits"] for i in hits)
            self.add(c, f"{desc}: {c['expect_hits']} hits", f"{n} hits; {actual}",
                     "PASS" if n == c["expect_hits"] else "FAIL", "", method)
        else:
            self.add(c, f"{desc} - published location: {c.get('published_location') or c['scope']}", actual, "N/A",
                     f"The answer key places this hit in {c['scope'].replace('_', ' ')}, which the indexed keyword "
                     "search does not cover (it searches the extracted text of files, deleted files, streams and "
                     "carved files - not raw sectors, file slack or directory entries). Documented limitation; use a "
                     "raw/physical search tool for this requirement.", method)

    def check_volumes(self, c):
        ev = self.v.evidence[c.get("image") or self.first_image]
        vols = self.v.volumes(ev)
        ss = c.get("sector_size", 512)
        got = sorted(((v.get("offset") or 0) // ss, (v.get("fs_type") or "?").lower()) for v in vols)
        want = sorted((e["start_sector"], str(e.get("fs", "")).lower()) for e in c["expected"])
        got_starts = {g[0]: g[1] for g in got}
        miss = [f"{s} ({fs})" for s, fs in want if s not in got_starts or (fs and not got_starts[s].startswith(fs))]
        extra = [f"{s} ({fs})" for s, fs in got if s not in {w[0] for w in want}]
        self.add(c, "volumes at sectors " + ", ".join(f"{s} ({fs})" for s, fs in want),
                 "volumes at sectors " + ", ".join(f"{s} ({fs})" for s, fs in got),
                 "FAIL" if miss else "PASS",
                 ("missing/wrong: " + ", ".join(miss) + ". " if miss else "") + (
                     "additional volumes: " + ", ".join(extra) if extra else ""),
                 "volume list of the processed image (evidence_image.volumes: offset / sector size, file system)")

    def check_volume_info(self, c):
        ev = self.v.evidence[c.get("image") or self.first_image]
        vols = self.v.volumes(ev)
        act = "; ".join(f"{v.get('id')}: offset {v.get('offset')} size {v.get('size')} fs {v.get('fs_type')}"
                        + (f" ({v.get('label')})" if v.get("label") else "") for v in vols) or "no volumes"
        self.add(c, c.get("expected_text") or "see notes", act, "INFO", c.get("look_at") or "",
                 "volume and file-system detection of the processed image")

    def check_manual(self, c):
        self.add(c, c["look_at"], "to be completed by the examiner (record the observation and initial it)",
                 "MANUAL", c.get("notes") or "", "examiner review in the Examiner UI")


_POSIX = {"[:alpha:]": "a-zA-Z", "[:digit:]": "0-9", "[:alnum:]": "a-zA-Z0-9", "[:upper:]": "A-Z",
          "[:lower:]": "a-z", "[:space:]": r"\s", "[:blank:]": r" \t", "[:xdigit:]": "0-9A-Fa-f",
          "[:punct:]": r"!-/:-@\[-`{-~"}


def posix_to_python(rx: str) -> str:
    """Translate POSIX bracket classes ([[:alpha:]] ...) used by grep-style answer keys to Python `re` syntax."""
    for k, v in _POSIX.items():
        rx = rx.replace(k, v)
    return rx


# ================================================================================================ run
def run(dataset: str | dict, images: dict[str, str] | None = None, *, out_dir: str, search_dirs=(),
        download_dir: str | None = None, do_download: bool = False, workers: int | None = 0,
        examiner: str | None = None, keep: bool = False, force: bool = False, formats=("json", "html", "pdf"),
        progress=None) -> dict:
    ds = dataset if isinstance(dataset, dict) else load_dataset(dataset)
    say = progress or (lambda ph, m: None)
    images = dict(images or {})
    os.makedirs(out_dir, exist_ok=True)
    work = tempfile.mkdtemp(prefix="ca-refval-")
    t_start = time.time()
    timing: dict = {}
    cases: list[dict] = []
    errors: list[str] = []
    img_info: dict = {}
    proc: dict = {}
    options = {"image_profile": "full_carve", "workers": workers, "ocr": False, "store_natives": True}
    options.update(ds.get("processing") or {})
    if workers is not None:
        options["workers"] = workers
    try:
        if do_download:
            t0 = time.monotonic()
            if not download_dir:
                raise ValueError("--download needs --download-dir")
            download(ds, download_dir, say)
            timing["download_s"] = round(time.monotonic() - t0, 1)
        dirs = list(search_dirs) + ([download_dir] if download_dir else [])
        paths = {}
        for key, spec in ds["images"].items():
            extra = [os.path.join(ROOT, spec["repo_dir"])] if spec.get("repo_dir") else []
            p, how = resolve_image(spec, images.get(key), dirs + extra, work)
            paths[key] = p
            img_info[key] = {"path": os.path.abspath(images.get(key) or p), "processed_file": p, "resolved": how,
                             "file": spec["file"], "published": spec.get("published") or {},
                             "published_source": spec.get("published_source"),
                             "recorded_sha256": spec.get("sha256")}
        # ---- integrity of the reference image
        t0 = time.monotonic()
        hash_ok = True
        for key, p in paths.items():
            if os.path.isdir(p):
                img_info[key]["computed"] = {}
                cases.append(_tc(f"HASH-{key}", f"Reference data {key}: extracted folder given - not hashed",
                                 "integrity of the test data", "-", "hash of the published archive",
                                 "folder", "MANUAL", "dataset definition",
                                 "Pass the downloaded archive instead of the extracted folder to have it hashed and "
                                 "compared with the published hash."))
                continue
            say("hash", f"{key}: {p}")
            h = hash_file(p)
            img_info[key]["computed"] = h
            spec = ds["images"][key]
            pub = {a: v for a, v in (spec.get("published") or {}).items() if v}
            if spec.get("sha256") and "sha256" not in pub:
                pub_rec = {"sha256": spec["sha256"]}
            else:
                pub_rec = {}
            for a, v in pub.items():
                ok = h[a] == v.lower()
                hash_ok &= ok
                cases.append(_tc(f"HASH-{key}-{a.upper()}", f"Reference image {key}: {a.upper()} equals the published "
                                 "value", "integrity of the test data", f"{a} of {os.path.basename(p)}", v, h[a],
                                 "PASS" if ok else "FAIL", spec.get("published_source") or "",
                                 "" if ok else "WRONG IMAGE: results of the other checks are not meaningful"))
            for a, v in pub_rec.items():
                ok = h[a] == v.lower()
                hash_ok &= ok
                cases.append(_tc(f"HASH-{key}-{a.upper()}", f"Reference image {key}: {a.upper()} equals the value "
                                 "recorded in the dataset definition", "integrity of the test data",
                                 f"{a} of {os.path.basename(p)}", v, h[a], "PASS" if ok else "FAIL",
                                 spec.get("sha256_source") or "dataset definition", ""))
            if not pub and not pub_rec:
                cases.append(_tc(f"HASH-{key}", f"Reference image {key}: no published hash recorded",
                                 "integrity of the test data", "hash computed and reported", "published hash",
                                 f"sha256 {h['sha256']}", "MANUAL", "dataset definition",
                                 "Compare the computed hashes with the publisher's stated hash and record it in the "
                                 "dataset definition."))
        timing["hash_s"] = round(time.monotonic() - t0, 1)
        if not hash_ok and not force:
            errors.append("reference image hash mismatch - processing skipped (use --force to process anyway)")
            for c in ds["checks"]:
                cases.append(_tc(c["id"], c["title"], c.get("requirement") or c["type"], "-", "-", "not evaluated",
                                 "SKIP", c["source"], "image hash mismatch"))
        else:
            t0 = time.monotonic()
            say("process", f"profile {options.get('image_profile')}, workers {options.get('workers')}")
            proc = process(paths, work, options, say,
                           kinds={k: v.get("evidence_kind", "image") for k, v in ds["images"].items()})
            timing["process_s"] = round(time.monotonic() - t0, 1)
            for key, j in proc["jobs"].items():
                cases.append(_tc(f"PROC-{key}", f"Processing of {key} completes", "processing", "ingest job status",
                                 "done", f"{j['status']}: {j['message']}", "PASS" if j["status"] == "done" else "FAIL",
                                 "property"))
            t0 = time.monotonic()
            failed = [k for k, j in proc["jobs"].items() if j["status"] != "done"]
            view = CaseView(proc["case"], proc["evidence"])
            try:
                if failed:
                    errors.append(f"processing did not complete for {', '.join(failed)} - checks not evaluated")
                    for c in ds["checks"]:
                        cases.append(_tc(c["id"], c["title"], c.get("requirement") or c["type"], "-", "-",
                                         "not evaluated", "SKIP", c["source"], "processing did not complete"))
                else:
                    Evaluator(ds, view, cases).run()
                proc["image_notes"] = {k: view.image_notes(ev) for k, ev in proc["evidence"].items()}
                proc["volumes"] = {k: view.volumes(ev) for k, ev in proc["evidence"].items()}
            finally:
                view.close()
            timing["evaluate_s"] = round(time.monotonic() - t0, 1)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{type(e).__name__}: {e}")
        cases.append(_tc("RUN-ERR", "Reference validation run completes", "-", "-", "completes", f"error: {e}", "FAIL",
                         "property", traceback.format_exc()[-800:]))
    timing["total_s"] = round(time.time() - t_start, 1)
    rep = build_report(ds, cases, img_info, proc, options, timing, errors, examiner)
    try:
        rep["files"] = write_report(rep, out_dir, formats)
    finally:
        if keep:
            rep["workspace"] = work
            print("reference validation workspace kept:", work, file=sys.stderr)
        else:
            shutil.rmtree(work, ignore_errors=True)
    return rep


def _tc(id_, title, requirement, method, expected, actual, result, source, notes=""):
    return {"id": id_, "suite": SUITE, "title": title, "requirement": requirement, "method": method,
            "expected": expected, "actual": actual, "result": result, "source": source, "notes": notes}


def _machine() -> dict:
    import sqlite3 as _s
    return {"hostname": platform.node(), "os": platform.platform(), "machine": platform.machine(),
            "processor": platform.processor(), "cpu_count": os.cpu_count(), "python": sys.version.split()[0],
            "sqlite": _s.sqlite_version, "frozen": bool(getattr(sys, "frozen", False)), "executable": sys.executable}


def build_report(ds, cases, img_info, proc, options, timing, errors, examiner) -> dict:
    from analyser.core.version import TOOL_NAME, TOOL_VERSION, describe
    counts = collections.Counter(c["result"] for c in cases)
    verdict = "FAIL" if counts.get("FAIL") else ("PASS" if counts.get("PASS") else "INCOMPLETE")
    if verdict == "PASS" and ds.get("status") == "answer-key-pending":
        verdict = "INCOMPLETE"      # nothing was compared with a published answer yet
    gen = time.time()
    stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(gen))
    try:
        from validation import engine as E
        pkgs = [p for p in E.environment()["packages"]]
    except Exception:  # noqa: BLE001
        pkgs = []
    return {
        "format": "case-analyser-reference-validation", "format_version": 1,
        "report_id": f"REF-{ds['id']}-{stamp}", "generated_at": gen,
        "generated_utc": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(gen)),
        "tool": {"name": TOOL_NAME, "version": TOOL_VERSION, "build": describe()}, "run_by": examiner,
        "dataset": {k: ds.get(k) for k in ("id", "title", "family", "publisher", "page", "licence", "status",
                                           "answer_key", "downloads", "description", "limitations")}
        | {"definition_file": os.path.relpath(ds["_path"], ROOT) if ds["_path"].startswith(ROOT) else ds["_path"],
           "definition_sha256": ds["_sha256"]},
        "images": img_info, "settings": options, "timing": timing, "machine": _machine(),
        "processing": {k: v for k, v in (proc or {}).items() if k != "case"},
        "summary": {"verdict": verdict, "counts": dict(counts), "total": len(cases), "errors": errors,
                    "duration_secs": timing.get("total_s")},
        "test_cases": cases, "packages": pkgs,
        "sign_off": {"prepared_by": None, "reviewed_by": None, "approved_by": None,
                     "note": "To be completed and signed by the validating examiner and the approving officer."},
    }


# ================================================================================================ report output
RESULT_TEXT = {
    "PASS": "the tool's result equals the published answer",
    "FAIL": "the tool's result differs from the published answer (or nothing was found)",
    "INFO": "informational: shown for review, no pass/fail criterion is published",
    "N/A": "outside the tool's documented scope (see the note on each row)",
    "MANUAL": "no machine-checkable answer is published: the examiner records the observation",
    "SKIP": "not evaluated (see the note)",
}


def report_document(rep: dict) -> dict:
    """Document model (analyser/features/certificate_render) shared by the PDF and HTML outputs."""
    s, d, b = rep["summary"], rep["dataset"], rep["tool"]["build"]
    m = rep["machine"]
    B: list = [{"t": "title", "text": "Reference Data Validation Report"},
               {"t": "p", "style": "muted", "text": f"{rep['tool']['name']} {rep['tool']['version']} \u2014 report "
                                                    f"{rep['report_id']} \u2014 generated {rep['generated_utc']}"},
               {"t": "notice", "title": f"Overall result: {s['verdict']}",
                "text": (f"{d['title']}. {s['total']} test cases: "
                         + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items()))
                         + f". Duration {s['duration_secs']} s."
                         + ("\nErrors: " + "; ".join(s["errors"]) if s["errors"] else "")
                         + "\nExpected values are taken only from the publisher's answer key (column 'Source'). "
                           "This report records what was tested and the results; it is not an accreditation and "
                           "must be reviewed and signed off (section 6).")},
               {"t": "h1", "text": "1. Reference dataset"},
               {"t": "kv", "rows": [["Dataset", f"{d['title']} ({d['id']})"], ["Family", d.get("family")],
                                    ["Publisher", d.get("publisher")], ["Dataset page", d.get("page") or "\u2014"],
                                    ["Licence / terms", d.get("licence")],
                                    ["Answer key", _answer_key_text(d.get("answer_key"))],
                                    ["Definition status", d.get("status")],
                                    ["Definition file", f"{d['definition_file']} (sha256 {d['definition_sha256']})"]]}]
    if d.get("description"):
        B.append({"t": "p", "style": "small", "text": d["description"]})
    rows = []
    for k, i in rep["images"].items():
        h = i.get("computed") or {}
        rows.append([k, f"{i.get('path')}\n({i.get('resolved')})", str(h.get("size", "")),
                     f"MD5 {h.get('md5', '')}\nSHA-1 {h.get('sha1', '')}\nSHA-256 {h.get('sha256', '')}",
                     ", ".join(f"{a.upper()} {v}" for a, v in (i.get("published") or {}).items()) or "none"])
    B += [{"t": "h2", "text": "Images processed"},
          {"t": "table", "cols": ["Image", "File", "Bytes", "Computed hashes", "Published"],
           "widths": [0.08, 0.27, 0.1, 0.35, 0.2], "mono": [3], "rows": rows}]
    B += [{"t": "h1", "text": "2. Tool, settings, machine and timing"},
          {"t": "kv", "rows": [
              ["Tool version", b.get("full_version")],
              ["Git commit", f"{b.get('git_sha') or 'unknown'}{' (uncommitted changes)' if b.get('git_dirty') else ''}"],
              ["Build date", b.get("build_date") or "unknown"],
              ["Processing settings", json.dumps(rep["settings"], sort_keys=True)],
              ["Machine", f"{m['hostname']} \u2014 {m['os']} ({m['machine']}, {m['cpu_count']} CPUs)"],
              ["Python / SQLite", f"{m['python']} / {m['sqlite']}"
                                  f"{' (frozen build)' if m['frozen'] else ' (source installation)'}"],
              ["Timing (s)", ", ".join(f"{k[:-2]} {v}" for k, v in rep["timing"].items())],
              ["Run by", rep.get("run_by") or "\u2014"]]},
          {"t": "pagebreak"},
          {"t": "h1", "text": "3. Checks \u2014 expected (published) vs actual"},
          {"t": "p", "style": "small", "text": "; ".join(f"{k} = {v}" for k, v in RESULT_TEXT.items()) + "."},
          {"t": "table", "cols": ["ID", "Check", "Expected", "Actual", "Result", "Source"],
           "widths": [0.08, 0.24, 0.22, 0.24, 0.07, 0.15], "status_col": 4,
           "rows": [[c["id"], c["title"] + (f" \u2014 {c['notes']}" if c.get("notes") else ""), c["expected"],
                     c["actual"], c["result"], c["source"]] for c in rep["test_cases"]]}]
    B += [{"t": "h1", "text": "4. Method"},
          {"t": "p", "text": (
              "The reference image is hashed and compared with the publisher's stated hash; a mismatch stops the "
              "run. The image is then processed by the tool exactly as an examiner would (new case, image "
              "evidence, the settings above) and each check is evaluated against the case database: file-system "
              "paths, deleted flags and the tool's hash of recovered content; content hashes anywhere in the "
              "evidence (including archive members and alternate data streams) and the media type detected from "
              "the content signature; carved items; keyword hits from the tool's keyword engine; detected volumes. "
              "Harness: validation/reference/harness.py; dataset definitions: validation/reference/datasets; "
              "procedure: docs/validation/reference-datasets.md.")}]
    if d.get("limitations"):
        B += [{"t": "h1", "text": "5. Notes and limitations for this dataset"},
              {"t": "p", "text": d["limitations"]}]
    else:
        B += [{"t": "h1", "text": "5. Notes and limitations for this dataset"}, {"t": "p", "text": "None recorded."}]
    B += [{"t": "h1", "text": "6. Sign-off"},
          {"t": "p", "text": ("I have reviewed the checks, their sources, the results and the MANUAL items above (my "
                              "observations are recorded below), and I am satisfied that they are fit for the stated "
                              "purpose / I have recorded my reservations below. [Validating examiner to adapt or "
                              "replace this wording.]")},
          {"t": "blank", "label": "MANUAL items: observations", "lines": 4},
          {"t": "blank", "label": "Reservations / deviations", "lines": 3}]
    for who in ("Prepared by (validating examiner)", "Reviewed by", "Approved by"):
        B.append({"t": "sign", "who": who, "fields": ["Name", "Designation", "Signature", "Date"]})
    return {"meta": {"title": f"Reference validation {rep['report_id']}", "subject": "Reference data validation",
                     "creator": f"{rep['tool']['name']} {rep['tool']['version']}", "author": rep.get("run_by") or "",
                     "header": f"Reference validation {rep['report_id']} \u2014 result {s['verdict']}",
                     "footer": f"{rep['tool']['name']} {rep['tool']['version']} \u00b7 {rep['report_id']}"},
            "blocks": B}


def _answer_key_text(ak) -> str:
    if not ak:
        return "not published / not transcribed"
    if isinstance(ak, str):
        return ak
    parts = [ak.get("url") or ""]
    if ak.get("retrieved"):
        parts.append(f"retrieved {ak['retrieved']}")
    if ak.get("sha256"):
        parts.append(f"page sha256 {ak['sha256']}")
    return "; ".join(p for p in parts if p)


_CSS = """
body{font-family:'Noto Sans',Segoe UI,Arial,sans-serif;font-size:13px;color:#1b1f24;max-width:1100px;margin:24px auto;
padding:0 16px;line-height:1.45}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:22px 0 6px;border-bottom:1px solid #d0d7de;padding-bottom:3px}
h3{font-size:14px;margin:14px 0 4px}.muted{color:#57606a}.small{font-size:11.5px;color:#57606a}
.notice{border:1px solid #d0d7de;background:#f6f8fa;padding:8px 12px;border-radius:4px;white-space:pre-wrap}
.notice b{display:block;font-size:15px;margin-bottom:4px}
table{border-collapse:collapse;width:100%;margin:6px 0}td,th{border:1px solid #d0d7de;padding:3px 6px;vertical-align:top;
text-align:left;white-space:pre-wrap;word-break:break-word}th{background:#f6f8fa}
.kv td:first-child{width:22%;color:#57606a}.mono{font-family:'Noto Sans Mono',Consolas,monospace;font-size:11.5px}
.r-PASS{color:#116329;font-weight:600}.r-FAIL{color:#a40e26;font-weight:700;background:#ffebe9}
.r-MANUAL{color:#7d4e00;font-weight:600}td[class^="r-"],td[class*=" r-"]{white-space:nowrap}.r-N\\/A,.r-INFO,.r-SKIP{color:#57606a}
.blank{border-bottom:1px solid #8c959f;height:22px;margin:4px 0}.sign td{height:26px}
@media print{body{margin:0}.pagebreak{page-break-after:always}}
"""


def doc_to_html(doc: dict) -> str:
    e = html.escape
    out = ["<!DOCTYPE html>", "<html lang='en'><head><meta charset='utf-8'>",
           f"<title>{e(doc['meta']['title'])}</title><style>{_CSS}</style></head><body>"]
    for b in doc["blocks"]:
        t = b["t"]
        if t == "title":
            out.append(f"<h1>{e(b['text'])}</h1>")
        elif t in ("h1", "h2"):
            out.append(f"<{'h2' if t == 'h1' else 'h3'}>{e(b['text'])}</{'h2' if t == 'h1' else 'h3'}>")
        elif t == "p":
            out.append(f"<p class='{e(b.get('style') or '')}'>{e(str(b['text']))}</p>")
        elif t == "notice":
            out.append(f"<div class='notice'><b>{e(b['title'])}</b>{e(b['text'])}</div>")
        elif t == "kv":
            out.append("<table class='kv'>" + "".join(f"<tr><td>{e(str(r[0]))}</td><td>{e(str(r[1]))}</td></tr>"
                                                      for r in b["rows"]) + "</table>")
        elif t == "table":
            mono, sc = set(b.get("mono") or []), b.get("status_col")
            rows = []
            for r in b["rows"]:
                cells = []
                for j, v in enumerate(r):
                    cls = []
                    if j in mono:
                        cls.append("mono")
                    if j == sc:
                        cls.append(f"r-{v}")
                    cells.append(f"<td class='{' '.join(cls)}'>{e('' if v is None else str(v))}</td>")
                rows.append("<tr>" + "".join(cells) + "</tr>")
            out.append("<table><tr>" + "".join(f"<th>{e(str(c))}</th>" for c in b["cols"]) + "</tr>"
                       + "".join(rows) + "</table>")
        elif t == "blank":
            out.append(f"<p><b>{e(b['label'])}</b></p>" + "<div class='blank'></div>" * int(b.get("lines", 1)))
        elif t == "sign":
            out.append(f"<h3>{e(b['who'])}</h3><table class='sign'>"
                       + "".join(f"<tr><td style='width:22%'>{e(f)}</td><td></td></tr>" for f in b["fields"])
                       + "</table>")
        elif t == "pagebreak":
            out.append("<div class='pagebreak'></div>")
    out.append("</body></html>")
    return "\n".join(out)


def write_report(rep: dict, out_dir: str, formats=("json", "html", "pdf")) -> list[dict]:
    base = os.path.join(out_dir, f"reference-validation-{rep['dataset']['id']}-{rep['report_id'].rsplit('-', 2)[-2]}"
                                 f"-{rep['report_id'].rsplit('-', 1)[-1]}")
    files = []

    def put(fmt, data: bytes):
        p = f"{base}.{fmt}"
        with open(p, "wb") as f:
            f.write(data)
        files.append({"format": fmt, "file": os.path.basename(p), "path": p,
                      "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)})

    if "json" in formats:
        put("json", json.dumps(rep, indent=1, ensure_ascii=False, default=str).encode("utf-8"))
    doc = report_document(rep)
    if "html" in formats:
        put("html", doc_to_html(doc).encode("utf-8"))
    if "pdf" in formats:
        try:
            from analyser.features.certificate_render import render
            put("pdf", render(doc, "pdf"))
        except Exception as e:  # noqa: BLE001
            rep["summary"]["errors"].append(f"pdf: {type(e).__name__}: {e}")
    return files


def markdown_summary(rep: dict) -> str:
    """One-screen text summary for the console."""
    s = rep["summary"]
    lines = [f"{rep['dataset']['title']} ({rep['dataset']['id']}): {s['verdict']}  "
             + ", ".join(f"{k} {v}" for k, v in sorted(s["counts"].items())) + f"  ({s['duration_secs']} s)"]
    for c in rep["test_cases"]:
        if c["result"] in ("FAIL", "SKIP"):
            lines.append(f"  {c['result']:6s} {c['id']:14s} {c['title']}: expected {str(c['expected'])[:120]} / "
                         f"actual {str(c['actual'])[:160]}" + (f" ({c['notes'][:160]})" if c.get("notes") else ""))
    return "\n".join(lines)
