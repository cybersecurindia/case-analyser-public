"""Problem-item reasons: normalise items.status_detail into a small set of reason buckets.

Used by the Case Processor problem summary (GET /api/cases/{c}/process/problem-summary), the problem
list filter (reason=...), and the retry job (analyser/ingest/retry.py) to select items by reason.

A bucket key is "<status>:<reason>", e.g. "limit:ratio", "encrypted:password", "corrupt:BadZipFile".
Each bucket has a plain-words explanation and what the examiner can do about it, and says whether
"Retry with new settings" can help (and which settings).
"""
from __future__ import annotations

import re

_EXC = re.compile(r"\b([A-Z][A-Za-z0-9]*(?:Error|Exception|Zip\w*|Warning|Fault))\b")

# status -> ordered (reason, regex on the lower-cased detail)
_RULES: dict[str, list[tuple[str, re.Pattern]]] = {
    "limit": [
        ("ratio", re.compile(r"expansion ratio")),
        ("depth", re.compile(r"max_depth")),
        ("members", re.compile(r"max_members")),
        ("bytes", re.compile(r"max_expand_bytes")),
    ],
    "encrypted": [
        ("wrong_password", re.compile(r"none of the supplied passwords|no valid password")),
        ("headers", re.compile(r"header")),
        ("password", re.compile(r"password|encrypt|aes")),
    ],
    "unsupported": [
        ("vendor", re.compile(r"vendor mobile format")),
        ("link", re.compile(r"symbolic link|junction|link entry")),
        ("special", re.compile(r"special file")),
        ("tool", re.compile(r"tool|install|requires|7-zip|unrar|libpff|readpst")),
        ("method", re.compile(r"method|not supported")),
    ],
    "error": [
        ("crash", re.compile(r"crashed|timed out|timeout")),
        ("folder", re.compile(r"cannot list folder")),
        ("permission", re.compile(r"permission|access is denied|errno 13")),
    ],
    "corrupt": [
        ("hash_mismatch", re.compile(r"stored hash mismatch")),
        ("truncated", re.compile(r"truncat|unexpected end|eof|end of (data|stream|file)")),
        ("picture", re.compile(r"cannot identify image|unidentifiedimage|decoder|image file is truncated")),
        ("zip", re.compile(r"badzipfile|not a zip file|bad magic|crc")),
        ("pdf", re.compile(r"pdfreaderror|pdfsyntax|startxref|pdf header|pdf structure")),
    ],
}

_TITLES = {
    "limit:ratio": "Limit — expansion ratio",
    "limit:depth": "Limit — nesting depth",
    "limit:members": "Limit — too many members",
    "limit:bytes": "Limit — expanded size budget",
    "limit:other": "Limit — other safety limit",
    "encrypted:password": "Encrypted — password required",
    "encrypted:wrong_password": "Encrypted — supplied passwords did not work",
    "encrypted:headers": "Encrypted — archive file list is encrypted",
    "encrypted:other": "Encrypted",
    "unsupported:link": "Unsupported — link not followed",
    "unsupported:special": "Unsupported — special file",
    "unsupported:tool": "Unsupported — external tool missing",
    "unsupported:method": "Unsupported — compression method",
    "unsupported:other": "Unsupported format",
    "unsupported:vendor": "Unsupported — vendor mobile format (export needed)",
    "error:crash": "Error — worker crashed or timed out",
    "error:folder": "Error — folder could not be listed",
    "error:permission": "Error — access denied",
    "error:other": "Error",
    "corrupt:hash_mismatch": "Stored hash mismatch",
    "corrupt:truncated": "Damaged — truncated file",
    "corrupt:picture": "Damaged — picture could not be decoded",
    "corrupt:zip": "Damaged — archive structure",
    "corrupt:pdf": "Damaged — PDF structure",
    "corrupt:other": "Damaged",
}

_EXPLAIN = {
    "limit:ratio": ("The member would expand to far more data than its compressed size (a zip-bomb safeguard), "
                    "so it was recorded but not extracted.",
                    "Highly compressible logs, JSON and databases are usually legitimate. Retry with a higher "
                    "ratio limit or a higher 'ratio applies above' size."),
    "limit:depth": ("The container is nested deeper than the maximum nesting depth, so it was not opened.",
                    "Retry with a higher maximum nesting depth."),
    "limit:members": ("The container has more members than the per-container maximum; the rest were not listed.",
                      "Retry with a higher maximum number of members."),
    "limit:bytes": ("Expanding this top-level file would exceed the expanded-size budget, so the remaining "
                    "members were skipped.",
                    "Retry with a larger expansion budget (make sure the case drive has the space)."),
    "limit:other": ("A safety limit stopped processing of this item.", "Retry with higher limits."),
    "encrypted:password": ("The item is password protected and no password was supplied.",
                           "Obtain the password (suspect, notes, password lists) and retry with it."),
    "encrypted:wrong_password": ("The item is password protected and none of the supplied passwords worked.",
                                 "Retry with the correct password."),
    "encrypted:headers": ("The archive's file list itself is encrypted; even the member names are unknown.",
                          "Retry with the correct password."),
    "encrypted:other": ("The content is encrypted and could not be examined.",
                        "Retry with a password if one is known; otherwise report it as encrypted."),
    "unsupported:link": ("A symbolic link or junction: it is recorded with its target but deliberately not "
                         "followed (it may point outside the evidence).", "Nothing to do; the target is listed."),
    "unsupported:special": ("A device, pipe or socket — not a regular file.", "Nothing to do."),
    "unsupported:tool": ("Opening this format needs an external tool that is not installed on this machine.",
                         "Install the tool named in the detail (see System readiness), then retry."),
    "unsupported:method": ("The archive uses a compression method this build cannot decode.",
                           "Install 7-Zip (System readiness) and retry."),
    "unsupported:other": ("The format is recognised but cannot be examined.", "Examine it with a specialist tool."),
    "unsupported:vendor": ("A mobile forensic tool's own file (MSAB XRY, Magnet AXIOM case, MOBILedit package, "
                           "Samsung Smart Switch, ...) that cannot be read natively.",
                           "Follow the export steps in the detail (docs/MOBILE.md), add the export as evidence, and "
                           "record the vendor tool version and export hashes for the s.63 BSA certificate."),
    "error:crash": ("The worker processing this item crashed or ran out of time.",
                    "Retry; if it fails again, examine the file with a specialist tool."),
    "error:folder": ("The folder could not be read from the evidence source (permissions or a damaged file system).",
                     "Check the source folder and permissions, then add the evidence again."),
    "error:permission": ("The file could not be read because access was denied.",
                         "Check permissions on the source and retry."),
    "error:other": ("Processing this item failed unexpectedly.", "Retry; the detail shows the parser that failed."),
    "corrupt:hash_mismatch": ("The content read from the logical image (AD1/L01) does not match the MD5/SHA-1 hash "
                              "recorded for this file at acquisition: the image was altered or damaged after it was "
                              "made. The item is kept with its content as read.",
                              "Compare with the original acquisition (and its log); re-acquire or obtain a verified "
                              "copy of the image. Report the mismatch."),
    "corrupt:truncated": ("The file ends early (incomplete copy or download).",
                          "Check the original source; re-acquire the file if possible."),
    "corrupt:picture": ("The picture data could not be decoded (damaged, truncated or an unusual variant).",
                        "Open it in the Examiner preview or a specialist viewer; retry after updating."),
    "corrupt:zip": ("The archive structure is damaged; members found before the damage are kept.",
                    "Try repairing a copy of the archive with 7-Zip and add it as new evidence."),
    "corrupt:pdf": ("The PDF structure is damaged; text could not be extracted.",
                    "Open it in a PDF repair tool or examine the raw bytes."),
    "corrupt:other": ("The file is damaged or not what its type suggests.", "Examine it with a specialist tool."),
}

# which settings a retry can use for a bucket ('analyse' = re-run analysis with the same settings)
_RETRY = {
    "limit:ratio": ["max_ratio", "ratio_min_bytes"],
    "limit:depth": ["max_depth"],
    "limit:members": ["max_members"],
    "limit:bytes": ["max_expand_bytes"],
    "limit:other": ["max_ratio", "ratio_min_bytes", "max_depth", "max_members", "max_expand_bytes"],
    "encrypted:password": ["passwords"],
    "encrypted:wrong_password": ["passwords"],
    "encrypted:headers": ["passwords"],
    "encrypted:other": ["passwords"],
    "unsupported:tool": ["analyse"],
    "unsupported:method": ["analyse"],
    "error:crash": ["analyse"],
    "error:other": ["analyse"],
    "error:permission": ["analyse"],
    "corrupt:truncated": ["analyse"],
    "corrupt:picture": ["analyse"],
    "corrupt:zip": ["analyse"],
    "corrupt:pdf": ["analyse"],
    "corrupt:other": ["analyse"],
}

RETRY_STATUSES = ("limit", "encrypted", "error", "corrupt", "unsupported")


def classify(status: str, detail: str | None) -> str:
    """Bucket key for one problem item."""
    d = (detail or "").lower()
    for reason, rx in _RULES.get(status, []):
        if rx.search(d):
            return f"{status}:{reason}"
    if status in ("corrupt", "error"):
        m = _EXC.search(detail or "")
        if m and m.group(1) not in ("Error", "Exception"):
            return f"{status}:exc:{m.group(1)}"
    return f"{status}:other"


def describe(key: str) -> dict:
    """Title, explanation, what to do and retry settings for a bucket key."""
    status, _, reason = key.partition(":")
    base = key if key in _TITLES else (f"{status}:other")
    title = _TITLES.get(base, status)
    if reason.startswith("exc:"):
        exc = reason[4:]
        title = f"{'Damaged' if status == 'corrupt' else 'Error'} — {exc}"
    explain, action = _EXPLAIN.get(base, ("", ""))
    return {"key": key, "status": status, "title": title, "explain": explain, "action": action,
            "retry": _RETRY.get(base, [])}
