"""User-supplied legal / statutory wording for the court-workflow documents (QA sign-off, case diary export).

The tool ships NO statutory text: every place where such wording belongs prints a clearly marked placeholder until
the user's agency enters its own text (Tools > Court workflow > Legal wording). Stored per computer in
<data dir>/court_texts.json; every document records whether a placeholder was printed.

  GET /api/court-texts          -> {items: [{key, title, used_in, text, is_placeholder}]}
  PUT /api/court-texts          {key: text, ...}  (empty text = back to the placeholder)
"""
from __future__ import annotations

import json
import os

from fastapi import APIRouter, Body, HTTPException

router = APIRouter()

MAX_TEXT = 8000
PLACEHOLDER = ("[PLACEHOLDER \u2014 {title}: the wording required by law or by your agency is not part of this "
               "software. Enter it under Tools \u203a Court workflow \u203a Legal wording.]")
TEXTS = {
    "qa_signoff_declaration": {"title": "Peer reviewer's declaration",
                               "used_in": "QA review sign-off statement and the report's peer-review annex"},
    "diary_declaration": {"title": "Examination record declaration",
                          "used_in": "Case diary (examination record) Word/PDF export"},
    "key_evidence_certificate": {"title": "Key evidence certificate (e.g. Section 63 certificate)",
                                 "used_in": "Key evidence document (Word / PDF / HTML) and key evidence package"},
}


def _path() -> str:
    from analyser.runtime import data_dir
    return os.path.join(data_dir(), "court_texts.json")


def _load() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            raw = json.load(f)
        return {k: v for k, v in raw.items() if k in TEXTS and isinstance(v, str)}
    except (OSError, ValueError):
        return {}


def get_text(key: str) -> tuple[str, bool]:
    """(text, is_placeholder)."""
    v = (_load().get(key) or "").strip()
    if v:
        return v, False
    return PLACEHOLDER.format(title=TEXTS[key]["title"]), True


@router.get("/court-texts")
def list_texts():
    out = []
    for k, meta in TEXTS.items():
        t, ph = get_text(k)
        out.append({"key": k, "title": meta["title"], "used_in": meta["used_in"], "text": "" if ph else t,
                    "placeholder": PLACEHOLDER.format(title=meta["title"]), "is_placeholder": ph})
    return {"items": out}


@router.put("/court-texts")
def put_texts(body: dict = Body(default={})):
    cur = _load()
    for k, v in (body or {}).items():
        if k not in TEXTS:
            raise HTTPException(400, f"Unknown text: {k}")
        if v is not None and not isinstance(v, str):
            raise HTTPException(400, f"{k} must be text")
        v = (v or "").replace("\r\n", "\n").strip()
        if len(v) > MAX_TEXT:
            raise HTTPException(400, f"{k} is too long (max {MAX_TEXT} characters)")
        if v:
            cur[k] = v
        else:
            cur.pop(k, None)
    p = _path()
    with open(p + ".tmp", "w", encoding="utf-8") as f:
        json.dump(cur, f, indent=2, ensure_ascii=False)
    os.replace(p + ".tmp", p)
    return list_texts()
