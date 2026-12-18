"""YARA engine wrapper (docs/validation/threat.md). Optional: needs ``yara-python`` (Apache-2.0, bundles libyara
BSD-3-Clause). Everything here degrades to ``available() == False`` when it is not installed; the Threat page then
hides YARA.

* ``compile_files({name: text})`` validates and compiles a rule set. ``include`` directives are refused (a rule set
  is self-contained and versioned by the SHA-256 of its files). The externals ``filename``, ``filepath``,
  ``extension`` and ``filetype`` (used by many public rule sets) are defined, empty by default, and set per item
  at scan time.
* ``scan(rules, data, externals)`` returns bounded match records: rule, namespace, tags, meta, and at most
  ``MAX_STRINGS`` string instances with offset, length and a short preview of the matched bytes.
"""
from __future__ import annotations

import hashlib

MAX_STRINGS = 20            # string instances kept per rule match
PREVIEW = 48                # bytes of matched data shown (hex + printable)
TIMEOUT_S = 60              # per item
EXTERNALS = {"filename": "", "filepath": "", "extension": "", "filetype": ""}


def available() -> bool:
    try:
        import yara  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def version() -> str | None:
    try:
        import yara
        return f"yara-python {getattr(yara, '__version__', '?')} (libyara {getattr(yara, 'YARA_VERSION', '?')})"
    except Exception:  # noqa: BLE001
        return None


def _ns(name: str) -> str:
    base = name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return base.rsplit(".", 1)[0] or "default"


def compile_files(files: dict[str, str]):
    """Compile every file in its own namespace. Returns (rules | None, rule names, errors[{file, error}],
    warnings[{file, warning}]). Errors are reported per file (each file is first compiled alone)."""
    import yara
    errors, warnings_, ok = [], [], {}
    per_file: dict[str, list[str]] = {}
    for name in sorted(files):
        text = files[name]
        try:
            r = yara.compile(source=text, includes=False, externals=EXTERNALS, error_on_warning=False)
            ok[name] = text
            per_file[name] = [x.identifier for x in r]
            del r
        except yara.SyntaxError as e:
            errors.append({"file": name, "error": str(e)[:500]})
        except yara.Error as e:
            errors.append({"file": name, "error": str(e)[:500]})
    if not ok:
        return None, [], errors, warnings_
    nss: dict[str, str] = {}
    names = []
    for name in sorted(ok):
        ns = _ns(name)
        while ns in nss:
            ns += "_"
        nss[ns] = ok[name]
        names += [f"{ns}:{i}" for i in per_file[name]]
    rules = yara.compile(sources=nss, includes=False, externals=EXTERNALS, error_on_warning=False)
    for w in getattr(rules, "warnings", None) or []:
        warnings_.append({"file": None, "warning": str(w)[:500]})
    names.sort()
    return rules, names, errors, warnings_


def _preview(b: bytes) -> dict:
    p = b[:PREVIEW]
    return {"hex": p.hex(), "text": "".join(chr(c) if 32 <= c < 127 else "." for c in p),
            "truncated": len(b) > PREVIEW}


def _meta_val(v):
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def scan(rules, data: bytes, externals: dict | None = None, timeout: int = TIMEOUT_S) -> list[dict]:
    """Match compiled rules against bytes. Deterministic order (namespace, rule)."""
    ext = {**EXTERNALS, **{k: str(v or "") for k, v in (externals or {}).items() if k in EXTERNALS}}
    ms = rules.match(data=data, externals=ext, timeout=timeout)
    out = []
    for m in sorted(ms, key=lambda x: (x.namespace, x.rule)):
        strs, total = [], 0
        for s in getattr(m, "strings", []) or []:
            inst = getattr(s, "instances", None)
            if inst is None:                     # yara-python < 4.3: tuples (offset, identifier, data)
                total += 1
                if len(strs) < MAX_STRINGS:
                    off, ident, md = s
                    strs.append({"id": ident, "offset": off, "length": len(md), **_preview(md)})
                continue
            for i in inst:
                total += 1
                if len(strs) < MAX_STRINGS:
                    md = bytes(i.matched_data)
                    strs.append({"id": s.identifier, "offset": i.offset, "length": i.matched_length,
                                 **_preview(md)})
        strs.sort(key=lambda x: (x["offset"], x["id"]))
        out.append({"rule": m.rule, "namespace": m.namespace, "tags": list(m.tags or []),
                    "meta": {str(k): _meta_val(v) for k, v in (m.meta or {}).items()},
                    "strings": strs, "string_matches": total, "strings_truncated": total > len(strs)})
    return out


def files_sha256(files: dict[str, str]) -> str:
    h = hashlib.sha256()
    for n in sorted(files):
        h.update(f"{n}\t{hashlib.sha256(files[n].encode('utf-8')).hexdigest()}\n".encode())
    return h.hexdigest()
