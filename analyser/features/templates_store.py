"""Case-template library (analyser/features/templates.py): bundled templates + the examiner's own.

* Bundled templates: ``analyser/data/templates/<id>.json`` (read through importlib.resources, so source and frozen
  builds behave the same). Versioned data files, reviewed in the repository.
* User templates: ``<data_dir>/templates/<id>.json``. Imported, edited or copied by the examiner. A user template with
  the same id as a bundled one overrides it on this workstation (shown as "modified"); deleting it restores the
  bundled one. Every library change is appended to ``<data_dir>/templates/audit.jsonl``.

Template format ``case-template/1`` (JSON) - see docs/validation/templates.md for the full description:

  id, name, version, status ('starter' | 'reviewed' | ...), summary, law[], sensitive, handling_note, review_note,
  packs[]:     {id, name, strength: strong|context, languages[], terms[], note}   (terms in keyword-list syntax:
               one term each; '/regex/' = regular expression; 'case:' prefix = case-sensitive; leading / trailing
               '*' = suffix / prefix wildcard)
  patterns[]:  {id, name, regex, case_sensitive, strength, description}
  entity_types[], artifact_categories[], processing{}, processing_notes[],
  rules[]:     {name, enabled, condition, action}   automation-rule format, plus condition
               {type: 'keyword_pack', packs: [pack id | 'patterns:<pattern id>' | 'patterns']}
  hash_sets:   {categories[], required, guidance}
  report_sections[]: {name, description}       -> finding folders (the report outline)
  checklist[]: {id, question, hint}

The canonical form (sorted keys, compact separators, UTF-8) is hashed (SHA-256); the hash and the full JSON are
stored with every application to a case, so the exact template used can always be reproduced.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from importlib import resources

SCHEMA = "case-template/1"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}(?:[-+][0-9A-Za-z.-]{1,30})?$")
STRENGTHS = ("strong", "context")
TERM_MAX = 300
TERMS_MAX = 2000
PROCESSING_KEYS: dict[str, type | tuple] = {
    # keys a template may preset (the Processor's ProcOptions, web/src/process/options.ts); the examiner can change
    # every one of them before processing starts
    "expand_archives": bool, "use_external_tools": bool, "ocr": bool, "ocr_images": bool, "ocr_langs": str,
    "ocr_engine": str, "ocr_max_pages": int, "ocr_timeout": int, "extract_entities": bool, "thumbnails": bool,
    "store_natives": bool, "max_depth": int, "transcribe": bool, "translate": bool,
}
OCR_ENGINES = ("auto", "tesseract", "rapidocr")
EXTRA_CATEGORIES = ("Financial",)          # artifact category used by the mobile decoders
INDIC = "\u0900-\u0DFF"                    # Devanagari ... Sinhala: scripts whose vowel signs are not 'alnum'
_INDIC_RE = re.compile(f"[{INDIC}]")
_lock = threading.Lock()


class TemplateError(ValueError):
    pass


# ================================================================================================ canonical form
def canonical(t: dict) -> str:
    return json.dumps(t, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_of(t: dict) -> str:
    return hashlib.sha256(canonical(t).encode("utf-8")).hexdigest()


# ================================================================================================ validation
def _s(v, name: str, maxlen: int = 500, required: bool = True) -> str:
    if v is None or v == "":
        if required:
            raise TemplateError(f"{name} is required")
        return ""
    if not isinstance(v, str):
        raise TemplateError(f"{name} must be text")
    v = v.strip()
    if len(v) > maxlen:
        raise TemplateError(f"{name} is too long (max {maxlen} characters)")
    return v


def _str_list(v, name: str, maxlen: int = 300, maxn: int = 200) -> list[str]:
    if v is None:
        return []
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise TemplateError(f"{name} must be a list of text values")
    if len(v) > maxn:
        raise TemplateError(f"{name}: too many entries (max {maxn})")
    out = []
    for x in v:
        x = x.strip()
        if len(x) > maxlen:
            raise TemplateError(f"{name}: entry too long (max {maxlen} characters)")
        if x:
            out.append(x)
    return out


def check_term(term: str) -> None:
    """Validate one keyword-list term (same syntax as analyser.api.jobs.parse_terms)."""
    s = term.strip()
    if s.lower().startswith("case:"):
        s = s[5:].strip()
    if len(s) >= 3 and s.startswith("/") and s.endswith("/"):
        try:
            re.compile(s[1:-1])
        except re.error as e:
            raise TemplateError(f"Invalid regular expression {s}: {e}")
    elif not s.strip("*").strip():
        raise TemplateError(f"Empty term: {term!r}")


def validate(t, source: str = "user") -> dict:
    """Normalised copy of a template, or TemplateError naming the first problem."""
    from analyser.core.categories import CATEGORIES, ENTITY_TYPES
    if not isinstance(t, dict):
        raise TemplateError("A template must be a JSON object")
    if t.get("schema", SCHEMA) != SCHEMA:
        raise TemplateError(f"Unsupported template schema {t.get('schema')!r} (expected {SCHEMA})")
    tid = _s(t.get("id"), "id", 63)
    if not ID_RE.match(tid):
        raise TemplateError("id must be 2-63 lower-case letters, digits or '-' (e.g. 'cyber-fraud')")
    out: dict = {"schema": SCHEMA, "id": tid, "name": _s(t.get("name"), "name", 120)}
    ver = _s(t.get("version"), "version", 40)
    if not VERSION_RE.match(ver):
        raise TemplateError("version must look like 1.0.0")
    out["version"] = ver
    out["status"] = _s(t.get("status"), "status", 40, required=False) or "starter"
    out["summary"] = _s(t.get("summary"), "summary", 1000, required=False)
    out["law"] = _str_list(t.get("law"), "law", 300, 30)
    out["sensitive"] = bool(t.get("sensitive"))
    for k in ("handling_note", "review_note"):
        v = _s(t.get(k), k, 2000, required=False)
        if v:
            out[k] = v

    packs, pids = [], set()
    for i, p in enumerate(t.get("packs") or []):
        if not isinstance(p, dict):
            raise TemplateError(f"packs[{i}] must be an object")
        pid = _s(p.get("id"), f"packs[{i}].id", 63)
        if not ID_RE.match(pid) or pid in pids:
            raise TemplateError(f"packs[{i}].id {pid!r} is not a valid, unique id")
        pids.add(pid)
        strength = p.get("strength") or "strong"
        if strength not in STRENGTHS:
            raise TemplateError(f"packs[{i}].strength must be strong or context")
        terms = _str_list(p.get("terms"), f"packs[{i}].terms", TERM_MAX, TERMS_MAX)
        if not terms:
            raise TemplateError(f"Keyword pack '{pid}' has no terms")
        for term in terms:
            try:
                check_term(term)
            except TemplateError as e:
                raise TemplateError(f"Keyword pack '{pid}': {e}")
        packs.append({"id": pid, "name": _s(p.get("name"), f"packs[{i}].name", 120), "strength": strength,
                      "languages": _str_list(p.get("languages"), f"packs[{i}].languages", 20, 20),
                      "terms": list(dict.fromkeys(terms)), "note": _s(p.get("note"), "note", 1000, required=False)})
    out["packs"] = packs

    pats, patids = [], set()
    for i, p in enumerate(t.get("patterns") or []):
        if not isinstance(p, dict):
            raise TemplateError(f"patterns[{i}] must be an object")
        pid = _s(p.get("id"), f"patterns[{i}].id", 63)
        if not ID_RE.match(pid) or pid in patids:
            raise TemplateError(f"patterns[{i}].id {pid!r} is not a valid, unique id")
        patids.add(pid)
        rx = _s(p.get("regex"), f"patterns[{i}].regex", TERM_MAX)
        try:
            re.compile(rx)
        except re.error as e:
            raise TemplateError(f"Pattern '{pid}': invalid regular expression: {e}")
        if re.compile(rx).match(""):
            raise TemplateError(f"Pattern '{pid}' matches empty text")
        strength = p.get("strength") or "strong"
        if strength not in STRENGTHS:
            raise TemplateError(f"patterns[{i}].strength must be strong or context")
        pats.append({"id": pid, "name": _s(p.get("name"), f"patterns[{i}].name", 120), "regex": rx,
                     "case_sensitive": bool(p.get("case_sensitive")), "strength": strength,
                     "description": _s(p.get("description"), "description", 500, required=False)})
    out["patterns"] = pats

    ets = _str_list(t.get("entity_types"), "entity_types", 40, 40)
    bad = [e for e in ets if e not in ENTITY_TYPES]
    if bad:
        raise TemplateError(f"Unknown entity type(s): {', '.join(bad)}")
    out["entity_types"] = ets
    cats = _str_list(t.get("artifact_categories"), "artifact_categories", 40, 40)
    bad = [c for c in cats if c not in CATEGORIES and c not in EXTRA_CATEGORIES]
    if bad:
        raise TemplateError(f"Unknown category(ies): {', '.join(bad)}")
    out["artifact_categories"] = cats

    proc = t.get("processing") or {}
    if not isinstance(proc, dict):
        raise TemplateError("processing must be an object")
    pout = {}
    for k, v in proc.items():
        typ = PROCESSING_KEYS.get(k)
        if typ is None:
            raise TemplateError(f"processing.{k} is not a processing option a template can set "
                                f"(allowed: {', '.join(sorted(PROCESSING_KEYS))})")
        if typ is int and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
            raise TemplateError(f"processing.{k} must be a whole number")
        if typ is not int and not isinstance(v, typ):
            raise TemplateError(f"processing.{k} must be {'true / false' if typ is bool else 'text'}")
        if k == "ocr_engine" and v not in OCR_ENGINES:
            raise TemplateError(f"processing.ocr_engine must be one of {', '.join(OCR_ENGINES)}")
        if k == "ocr_langs" and not re.fullmatch(r"[a-z_]{3,10}(?:\+[a-z_]{3,10}){0,9}", v):
            raise TemplateError("processing.ocr_langs must look like eng+hin")
        pout[k] = v
    out["processing"] = pout
    out["processing_notes"] = _str_list(t.get("processing_notes"), "processing_notes", 500, 20)

    rules = []
    for i, r in enumerate(t.get("rules") or []):
        if not isinstance(r, dict):
            raise TemplateError(f"rules[{i}] must be an object")
        name = _s(r.get("name"), f"rules[{i}].name", 160)
        cond, act = r.get("condition"), r.get("action")
        if not isinstance(cond, dict) or not isinstance(act, dict):
            raise TemplateError(f"Rule '{name}': condition and action must be objects")
        ct = cond.get("type")
        if ct == "keyword_pack":
            refs = cond.get("packs")
            if not isinstance(refs, list) or not refs:
                raise TemplateError(f"Rule '{name}': condition.packs must list pack ids")
            for ref in refs:
                if ref == "patterns" or (isinstance(ref, str) and ref.startswith("patterns:")
                                         and ref[9:] in patids) or ref in pids:
                    continue
                raise TemplateError(f"Rule '{name}': unknown keyword pack or pattern {ref!r}")
            cond = {"type": "keyword_pack", "packs": list(refs)}
        elif ct == "entity_type":
            et = cond.get("entity_type")
            vals = et if isinstance(et, list) else [et]
            if not vals or any(v not in ENTITY_TYPES for v in vals):
                raise TemplateError(f"Rule '{name}': unknown entity type in {et!r}")
            cond = {"type": "entity_type", "entity_type": vals}
        elif ct == "hash":
            if cond.get("category") not in ("known_bad", "known_good", "alert", "custom", "any"):
                raise TemplateError(f"Rule '{name}': hash category must be known_bad, known_good, alert, custom or any")
            cond = {"type": "hash", "category": cond["category"]}
        elif ct == "search":
            if not isinstance(cond.get("request"), dict):
                raise TemplateError(f"Rule '{name}': search condition needs a request object")
            cond = {"type": "search", "request": cond["request"]}
        else:
            raise TemplateError(f"Rule '{name}': condition.type must be keyword_pack, entity_type, hash or search")
        at = act.get("type")
        if at == "tag":
            act = {"type": "tag", "tag_name": _s(act.get("tag_name"), f"Rule '{name}': action.tag_name", 120)}
        elif at == "finding_folder":
            sig = act.get("significance") or "review"
            if sig not in ("key", "supporting", "review"):
                raise TemplateError(f"Rule '{name}': significance must be key, supporting or review")
            act = {"type": "finding_folder", "folder_name": _s(act.get("folder_name"), "action.folder_name", 120),
                   "significance": sig}
        elif at == "alert":
            lvl = act.get("level") or "warn"
            if lvl not in ("info", "warn", "alert"):
                raise TemplateError(f"Rule '{name}': alert level must be info, warn or alert")
            act = {"type": "alert", "level": lvl, "message": _s(act.get("message"), "action.message", 500)}
        else:
            raise TemplateError(f"Rule '{name}': action.type must be tag, finding_folder or alert")
        rules.append({"name": name, "enabled": r.get("enabled", True) is not False, "condition": cond, "action": act})
    out["rules"] = rules

    hs = t.get("hash_sets") or {}
    if not isinstance(hs, dict):
        raise TemplateError("hash_sets must be an object")
    hcats = _str_list(hs.get("categories"), "hash_sets.categories", 20, 5)
    if any(c not in ("known_bad", "known_good", "alert", "custom") for c in hcats):
        raise TemplateError("hash_sets.categories may contain known_bad, known_good, alert, custom")
    out["hash_sets"] = {"categories": hcats, "required": bool(hs.get("required")),
                        "guidance": _s(hs.get("guidance"), "hash_sets.guidance", 1000, required=False)}

    secs, names = [], set()
    for i, s in enumerate(t.get("report_sections") or []):
        if not isinstance(s, dict):
            raise TemplateError(f"report_sections[{i}] must be an object")
        n = _s(s.get("name"), f"report_sections[{i}].name", 120)
        if n.lower() in names:
            raise TemplateError(f"Duplicate report section {n!r}")
        names.add(n.lower())
        secs.append({"name": n, "description": _s(s.get("description"), "description", 1000, required=False)})
    out["report_sections"] = secs

    items, qids = [], set()
    for i, c in enumerate(t.get("checklist") or []):
        if not isinstance(c, dict):
            raise TemplateError(f"checklist[{i}] must be an object")
        qid = _s(c.get("id"), f"checklist[{i}].id", 63)
        if qid in qids:
            raise TemplateError(f"Duplicate checklist id {qid!r}")
        qids.add(qid)
        items.append({"id": qid, "question": _s(c.get("question"), f"checklist[{i}].question", 1000),
                      "hint": _s(c.get("hint"), "hint", 1000, required=False)})
    out["checklist"] = items
    if not (packs or pats or rules or secs or items):
        raise TemplateError("The template is empty (no keyword packs, patterns, rules, report sections or checklist)")
    return out


# ================================================================================================ keyword-list terms
def _rx_literal(s: str) -> str:
    return re.escape(s).replace("\\ ", " ")


def list_term(term: str) -> dict:
    """Template term -> keywords row {term, is_regex, case_sensitive}. Literal terms in Indic scripts become a regex
    with script-aware word boundaries: the literal matcher treats vowel signs (matras) as word breaks, so 'माल'
    would otherwise also hit inside 'मालिक'."""
    s = term.strip()
    cs = False
    if s.lower().startswith("case:"):
        cs, s = True, s[5:].strip()
    if len(s) >= 3 and s.startswith("/") and s.endswith("/"):
        return {"term": s[1:-1], "is_regex": True, "case_sensitive": cs}
    if s.startswith('"') and s.endswith('"') and len(s) >= 2:
        s = s[1:-1].strip()
    if _INDIC_RE.search(s):
        pre, suf = s.startswith("*"), s.endswith("*")
        core = s.strip("*")
        rx = ("" if pre else f"(?<![{INDIC}\\w])") + _rx_literal(core) + ("" if suf else f"(?![{INDIC}\\w])")
        return {"term": rx, "is_regex": True, "case_sensitive": cs}
    return {"term": s, "is_regex": False, "case_sensitive": cs}


def pattern_term(p: dict) -> dict:
    return {"term": p["regex"], "is_regex": True, "case_sensitive": bool(p.get("case_sensitive"))}


# ================================================================================================ library
def user_dir(create: bool = False) -> str:
    from analyser.runtime import data_dir
    d = os.path.join(data_dir(create=create), "templates")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def _bundled_files() -> dict[str, str]:
    out = {}
    try:
        root = resources.files("analyser.data").joinpath("templates")
        for f in root.iterdir():
            if f.name.endswith(".json"):
                out[f.name[:-5]] = f.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, ModuleNotFoundError):
        pass
    return out


def bundled() -> dict[str, dict]:
    out = {}
    for name, text in sorted(_bundled_files().items()):
        t = validate(json.loads(text), "bundled")
        out[t["id"]] = t
    return out


def _user() -> dict[str, tuple[dict | None, str | None]]:
    d = user_dir()
    out: dict = {}
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".json"):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf-8") as f:
                t = validate(json.load(f))
            out[t["id"]] = (t, None)
        except (OSError, ValueError) as e:      # TemplateError and JSONDecodeError are ValueErrors
            out[fn[:-5]] = (None, str(e))
    return out


def library() -> list[dict]:
    """Every template on this workstation: [{template, source, overrides_bundled, sha256, error?}]."""
    b = bundled()
    u = _user()
    out = []
    for tid in sorted(set(b) | set(u)):
        ut, err = u.get(tid, (None, None))
        if ut is not None:
            out.append({"template": ut, "source": "user", "overrides_bundled": tid in b,
                        "bundled_version": b[tid]["version"] if tid in b else None, "sha256": sha256_of(ut)})
        elif tid in b:
            item = {"template": b[tid], "source": "bundled", "overrides_bundled": False, "bundled_version": None,
                    "sha256": sha256_of(b[tid])}
            if err:
                item["user_error"] = err
            out.append(item)
        else:
            out.append({"template": None, "source": "user", "id": tid, "error": err})
    return out


def get(tid: str) -> dict:
    for e in library():
        t = e.get("template")
        if t and t["id"] == tid:
            return e
    raise KeyError(tid)


def _lib_audit(action: str, actor: str | None, detail: dict):
    d = user_dir(create=True)
    rec = {"at": time.time(), "actor": actor, "action": action, **detail}
    with open(os.path.join(d, "audit.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def save_user(t: dict, actor: str | None, action: str = "template.save") -> dict:
    t = validate(t)
    d = user_dir(create=True)
    path = os.path.join(d, t["id"] + ".json")
    with _lock:
        prev = None
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    prev = sha256_of(validate(json.load(f)))
            except (OSError, ValueError):
                prev = None
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(t, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, path)
        _lib_audit(action, actor, {"id": t["id"], "version": t["version"], "sha256": sha256_of(t),
                                   "previous_sha256": prev})
    return t


def delete_user(tid: str, actor: str | None) -> bool:
    if not ID_RE.match(tid or ""):
        return False
    path = os.path.join(user_dir(), tid + ".json")
    with _lock:
        if not os.path.exists(path):
            return False
        try:
            with open(path, encoding="utf-8") as f:
                sha = sha256_of(validate(json.load(f)))
        except (OSError, ValueError):
            sha = None
        os.remove(path)
        _lib_audit("template.delete", actor, {"id": tid, "sha256": sha})
    return True


def library_audit(limit: int = 500) -> list[dict]:
    path = os.path.join(user_dir(), "audit.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()[-limit:]
    out = []
    for ln in reversed(lines):
        try:
            out.append(json.loads(ln))
        except ValueError:
            continue
    return out
