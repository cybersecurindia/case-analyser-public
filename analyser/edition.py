"""Product editions, the licensing hook and the central read-only guard.

Editions
--------
* ``full``   - Case Processor + Case Examiner (default).
* ``reader`` - licence-free Case Examiner only (like UFED Reader / Oxygen Viewer): opens any case, portable or
  full; cannot create cases, add evidence or process. Selected by the environment variable
  ``CASE_ANALYSER_EDITION`` or a marker file ``edition.txt`` (containing the word ``reader``) next to the
  application; the installer of the free reader ships that file.

Licensing
---------
``licence_ok()`` is the ONE place where the customer's licensing will plug in. It is consulted only by the Case
Processor entry point and the ingest endpoints. The Examiner never calls it: examination stays licence-free.

Read-only guard
---------------
``ReadOnlyGuard`` (ASGI middleware, installed by analyser.api.app) is default-deny: for a case marked
``case_info.read_only = 1`` every non-GET request under /api/cases/{id}/ is refused with 403 unless its path is
listed in ``READ_ONLY_ALLOWED`` (requests that only read, compute, or write a file outside the case data).
The audit trail and the job log keep being appended - they record access, they are not case content.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3

# ------------------------------------------------------------------------------------------------ policy
#: Reader edition: may the examiner still tag / bookmark / write reports in cases that are NOT read-only?
#: (Viewer tools do allow notes.) Set to False to make the reader edition strictly read-only for every case.
READER_CAN_ANNOTATE = True
#: Reader edition: may it produce a portable case from a case it has open?
READER_CAN_EXPORT_PORTABLE = True

EDITIONS = ("full", "reader")
ENV_VAR = "CASE_ANALYSER_EDITION"
MARKER_FILE = "edition.txt"

READ_ONLY_MESSAGE = ("This is a read-only portable case - it cannot be changed. "
                     "Open the original case to tag, bookmark or report.")
READER_MESSAGE = ("Not available in the free Case Examiner (reader edition): creating cases, adding evidence and "
                  "processing require Case Processor.")
READER_STRICT_MESSAGE = "The free Case Examiner (reader edition) opens cases read-only."
LICENCE_MESSAGE = "Case Processor is not licensed on this computer."

#: Non-GET requests still served for a read-only case; patterns match the path after /api/cases/{id}.
#: Everything else is refused (default-deny, so a new mutating endpoint is blocked without being listed here).
READ_ONLY_ALLOWED: tuple[str, ...] = (
    r"/search",                              # query
    r"/connections(/.*)?",                   # graph queries
    r"/reports/search-terms(\.csv|\.html)?",  # search-term report: computed, nothing stored
    r"/report",                              # legacy HTML summary: returned, nothing stored
    r"/report/save",                         # ... written to a file the user picked outside the case
    r"/items/\d+/save",                      # save a native to a file the user picked
    r"/export",                              # zip export of natives (job + file under exports/)
    r"/verify",                              # integrity verification job
    r"/selfcheck/verify",
    r"/jobs/\d+/cancel",                     # cancel one of the jobs above
    r"/portable",                            # produce (another) portable case
    r"/portable/preview",
    r"/signing/verify",                      # verify a digital signature of a file under exports/ (computes only)
    r"/persons/\d+/export",                  # person profile export (file under exports/, audited)
    r"/colocation/export",                   # co-location export (file under exports/, audited)
    r"/key-evidence/export",                 # key evidence package / report (file under exports/, audited)
    r"/supertimeline/export",                # super timeline CSV / Excel (file under exports/, audited)
    r"/data-export/plan",                    # data export: plan (computes only)
    r"/data-export/start",                   # data export: files written outside the case (job + history + audit)
    r"/data-export/jobs/\d+/(cancel|resume)",  # data export job control
    r"/app-finder/candidates/\d+/preview",   # App Finder: decode rows with an edited mapping (computes only)
    r"/exhibit/export",                      # technical details of exhibits (file under exports/, audited)
)
_ALLOWED_RE = re.compile(r"^(?:" + "|".join(READ_ONLY_ALLOWED) + r")/?$")

#: Reader edition: refused regardless of the case (path relative to /api).
READER_BLOCKED: tuple[str, ...] = (
    r"/cases",                               # create case
    r"/cases/[^/]+/evidence",                # add evidence / ingest
    r"/cases/[^/]+/process/.*",              # processing info / reports
    r"/process/.*",                          # pre-scan, case folder creation
    r"/cases/[^/]+/automation/.*",           # processing rules
    r"/cases/[^/]+/hashsets/match",          # hash-set matching is a processing step
    r"/hashsets/.*",                         # hash-set library management
    r"/watchlists(?:/.*)?",                  # watch-list management / matching (shared intel store)
    r"/carve/signatures(?:/.*)?",            # carving signature library (processing configuration)
    r"/cases/[^/]+/carve/signatures",        # case carving signatures (processing configuration)
    r"/cases/[^/]+/app-finder/run",          # App Finder detection is a processing step
    r"/cases/[^/]+/app-finder/candidates/\d+/accept",   # ... and accepting a candidate writes parsed records
    r"/acquire(?:/.*)?",                     # forensic imaging (analyser/features/acquire.py) - Case Processor only
    r"/cases/[^/]+/oxygen/physical-images/\d+/extract",  # adds the image inside an Oxygen backup as evidence
    r"/threat/(?:settings|rulesets|ioc-lists)(?:/.*)?",   # threat library management (YARA / Sigma / IOC lists)
    r"/cases/[^/]+/threat/run",              # threat scans are a processing step
    r"/plugins(?:/.*)?",                     # plugins are code: install / inspect / uninstall - Case Processor only
    r"/cases/[^/]+/plugins(?:/.*)?",         # ... and enabling / running them, report + action plugins included
)
_READER_RE = re.compile(r"^(?:" + "|".join(READER_BLOCKED) + r")/?$")
#: Reader edition with READER_CAN_ANNOTATE = False (strict): still allowed for cases that are NOT read-only, so a
#: second examiner using the free Case Examiner can record a peer review (QA) - path after /api/cases/{id}.
READER_REVIEW_ALLOWED: tuple[str, ...] = (
    r"/qa/reviews(/\d+(/checklist|/signoff|/findings/\d+)?)?",
)
_REVIEW_RE = re.compile(r"^(?:" + "|".join(READER_REVIEW_ALLOWED) + r")/?$")
_CASE_RE = re.compile(r"^/api/cases/([^/]+)(/.*)$")
_SAFE = {"GET", "HEAD", "OPTIONS"}


# ----------------------------------------------------------------------------------------------- edition
def _marker_dirs() -> list[str]:
    try:
        from analyser import runtime
        return [runtime.app_dir()]
    except Exception:  # noqa: BLE001
        return []


def edition() -> str:
    """'reader' | 'full'. Environment variable wins, then the marker file next to the application."""
    v = (os.environ.get(ENV_VAR) or "").strip().lower()
    if v in EDITIONS:
        return v
    for d in _marker_dirs():
        try:
            with open(os.path.join(d, MARKER_FILE), encoding="utf-8") as f:
                v = f.read(64).strip().lower()
            if v in EDITIONS:
                return v
        except OSError:
            continue
    return "full"


def is_reader() -> bool:
    return edition() == "reader"


def licence_ok() -> bool:
    """LICENSING HOOK - the customer's licence check for Case Processor plugs in here.

    Called only by the Case Processor entry point (analyser/desktop/processor.py) and the ingest endpoints
    (POST /api/cases/{c}/evidence). Must stay cheap and never raise. Returns True until licensing is delivered.
    The Case Examiner / reader edition never calls this."""
    return True


def edition_info() -> dict:
    ed = edition()
    reader = ed == "reader"
    return {"edition": ed, "reader": reader,
            "can_process": (not reader) and licence_ok(),
            "can_create_case": not reader,
            "can_annotate": (not reader) or READER_CAN_ANNOTATE,
            "can_export_portable": (not reader) or READER_CAN_EXPORT_PORTABLE,
            "licence_ok": licence_ok()}


# ------------------------------------------------------------------------------------------ case flags
def _truthy(v) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes")


def case_flags(con: sqlite3.Connection) -> dict:
    """read_only / portable_of / self_contained for a case summary (con: any connection on case.db)."""
    info = {r[0]: r[1] for r in con.execute(
        "SELECT key, value FROM case_info WHERE key IN ('read_only','portable_of','portable_of_id',"
        "'portable_created_at','portable_created_by','self_contained','portable_note')")}
    sc = info.get("self_contained")
    self_contained = True if sc is None else _truthy(sc)
    if self_contained and not _truthy(info.get("read_only")):
        # evidence ingested index-only (also via the CLI, which does not set the flag)
        for (opts,) in con.execute("SELECT options FROM evidence WHERE options LIKE '%store_natives%'"):
            try:
                if json.loads(opts or "{}").get("store_natives") is False:
                    self_contained = False
                    break
            except (ValueError, AttributeError):
                continue
    out = {"read_only": _truthy(info.get("read_only")), "portable_of": info.get("portable_of") or None,
           "self_contained": self_contained}
    if out["portable_of"]:
        out["portable"] = {"source_name": info.get("portable_of"), "source_id": info.get("portable_of_id"),
                           "created_at": info.get("portable_created_at"), "created_by": info.get("portable_created_by"),
                           "note": info.get("portable_note")}
    return out


def is_read_only_path(case_path: str) -> bool:
    db = os.path.join(case_path, "case.db")
    try:
        con = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True, timeout=5)
        try:
            r = con.execute("SELECT value FROM case_info WHERE key='read_only'").fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return bool(r) and _truthy(r[0])


def refusal(method: str, path: str, read_only_lookup) -> str | None:
    """Reason the request must be refused (403), or None. `read_only_lookup(case_id) -> bool`."""
    if method.upper() in _SAFE or not (path == "/api" or path.startswith("/api/")):
        return None
    reader = is_reader()
    rel = path[4:]
    if reader and _READER_RE.match(rel):
        return READER_MESSAGE
    m = _CASE_RE.match(path)
    if not m:
        return None
    cid, rest = m.group(1), m.group(2)
    if cid == "open":
        return None
    allowed = bool(_ALLOWED_RE.match(rest))
    if reader and rest.rstrip("/") in ("/portable", "/portable/preview") and not READER_CAN_EXPORT_PORTABLE:
        return READER_MESSAGE
    if allowed:
        return None
    if reader and not READER_CAN_ANNOTATE and not _REVIEW_RE.match(rest):
        return READER_STRICT_MESSAGE
    if read_only_lookup(cid):
        return READ_ONLY_MESSAGE
    return None


class ReadOnlyGuard:
    """Pure ASGI middleware: refuses changes to read-only cases and reader-edition restrictions with 403."""

    def __init__(self, app, state):
        self.app = app
        self.state = state
        self._ro_paths: set[str] = set()     # read_only never reverts, so positives are cached

    def _lookup(self, cid: str) -> bool:
        try:
            path = self.state.case_path(cid)
        except Exception:  # noqa: BLE001 - unknown case: let the endpoint answer 404
            return False
        if path in self._ro_paths:
            return True
        if is_read_only_path(path):
            self._ro_paths.add(path)
            return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            reason = refusal(scope.get("method", "GET"), scope.get("path") or "", self._lookup)
            if reason:
                body = json.dumps({"detail": reason, "read_only": True}).encode("utf-8")
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)
