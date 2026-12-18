"""Devices & apps: a per-device / per-app summary of MOBILE extractions (read-only; nothing is written).

Sources (all existing artifacts; every number below is a SQL aggregate over the ``artifacts`` table):
  * device details   ``device.info`` artifacts (container / platform detection: model, OS, version, serial, IMEI,
                     extraction type and tool) and ``phone.device`` artifacts (Cellebrite UFDR report header).
                     An evidence that holds decoded mobile app records but no device record gets a DERIVED card
                     (platform from the record locators) so its apps are still reachable.
  * apps             artifacts whose locator starts with ``mobile:<platform>:<app>:`` (app decoders). Grouped by
                     evidence + locator prefix (the app key) and artifact type: counts, first / last timestamp,
                     records recovered from WAL / journal / freelist (``data.recovered`` set).
  * installed apps   package / application-state lists (``app.installed``, ``phone.app`` and similar types; grouped
                     by bundle id / package name).
  * usage            ``app.usage`` / ``device.state`` and similar records, bucketed per day or month.
  * finance          ``finance.transaction`` records (UPI / bank SMS): direction, amount, counterparty, UPI ref.

  GET /api/cases/{c}/devices/summary                       device cards with extraction provenance + counts
  GET /api/cases/{c}/devices/apps?evidence_id=&q=&page=&page_size=&sort=     per-app summary (paginated)
  GET /api/cases/{c}/devices/installed?evidence_id=&q=&page=&page_size=      installed-app list (paginated)
  GET /api/cases/{c}/devices/usage?evidence_id=            usage per day / month + top apps
  GET /api/cases/{c}/devices/finance?evidence_id=&q=&direction=&counterparty=&page=&page_size=&sort=&dir=
  GET /api/cases/{c}/devices/finance.csv?<same filters>    all matching rows (audit ``devices.finance_export``)

Field names written by decoders vary, so each value is read from a short list of aliases (see the *_KEYS tuples).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso

router = APIRouter()

MAX_PAGE = 500
SANE_MIN = 315532800          # 1980-01-01: earlier timestamps are bogus defaults
DEVICE_TYPES = ("device.info", "phone.device")
MOBILE = "a.locator LIKE 'mobile:%'"
INSTALLED_TYPES = ("app.installed", "app.install", "installed.app", "app.package", "app.info", "mobile.app",
                   "android.package", "ios.app", "phone.app")
INSTALLED_W = (f"(a.type IN ({','.join(repr(t) for t in INSTALLED_TYPES)}) OR a.type LIKE 'app.install%' "
               f"OR a.type LIKE 'app.package%')")
USAGE_TYPES = ("app.usage", "app.usage.event", "app.event", "app.focus", "device.state", "device.usage",
               "screen.state", "usage.event")
USAGE_W = (f"(a.type IN ({','.join(repr(t) for t in USAGE_TYPES)}) OR a.type LIKE 'app.usage%' "
           f"OR a.type LIKE 'device.state%')")
FIN_TYPE = "finance.transaction"
EMPTY_HINT = ("Add a mobile extraction: CLBX, UFDR, UFD/UFDX, Oxygen OFB, iTunes backup, ADB backup, Huawei HiSuite/KoBackup backup, or a full-file-system zip/tar. "
              "Devices, apps, usage and financial transactions decoded from it appear here.")
DERIVED_NOTE = ("DERIVED: no device record was found in this evidence; the platform comes from the locators of the "
                "decoded app records. Device identifiers must be taken from the extraction report.")

# locator 'mobile:<platform>:<app>:...' -> 'mobile:<platform>:<app>:' (the app key; also the Artifacts filter)
_I1 = "instr(substr(a.locator, 8), ':')"
_I2 = f"instr(substr(a.locator, 8 + {_I1}), ':')"
PFX = f"(CASE WHEN {_I1} = 0 OR {_I2} = 0 THEN a.locator ELSE substr(a.locator, 1, 7 + {_I1} + {_I2}) END)"
REC_VAL = ("COALESCE(json_extract(a.data, '$.recovered_from'), json_extract(a.data, '$.recovery_source'), "
           "json_extract(a.data, '$.recovered'))")
REC = ("(CASE WHEN a.data LIKE '%\"recovered\"%' AND COALESCE(json_extract(a.data, '$.recovered'), 0) "
       "NOT IN (0, '', 'false', 'no') THEN 1 ELSE 0 END)")


def _j(*keys: str) -> str:
    """SQL: first non-empty data field among the aliases."""
    parts = [f"NULLIF(json_extract(a.data, '$.{k}'), '')" for k in keys]
    return parts[0] if len(parts) == 1 else "COALESCE(" + ", ".join(parts) + ")"


# aliases (decoders written by different agents / tools)
APP_ID_KEYS = ("bundle_id", "package", "package_name", "identifier", "app_id", "bundle", "name", "app_name")
APP_NAME_KEYS = ("name", "label", "app_name", "display_name", "title")
USAGE_APP_KEYS = ("package", "bundle_id", "target_app", "app_name", "package_name", "app")
FIN_KEYS = {
    "direction": ("direction", "txn_type", "dr_cr", "kind"),
    "amount": ("amount", "amount_inr", "value"),
    "currency": ("currency",),
    "counterparty": ("counterparty_vpa", "vpa", "payee_vpa", "payer_vpa", "counterparty", "payee", "payer",
                     "merchant", "counterparty_account", "beneficiary"),
    "counterparty_name": ("counterparty_name", "payee_name", "payer_name", "merchant_name", "name"),
    "account": ("account", "account_masked", "account_no", "own_account", "card", "account_last_digits",
                "card_last_digits", "account_number_masked", "own_account_masked"),
    "upi_ref": ("upi_ref", "utr", "rrn", "ref", "reference", "txn_id"),
    "bank": ("bank", "bank_name", "sender", "sms_sender"),
    "balance": ("balance", "available_balance"),
    "channel": ("channel", "mode", "method"),
    "source_artifact_id": ("source_artifact_id", "sms_artifact_id", "source_artifact"),
    "source_text": ("sms_text", "source_text", "text", "body", "message_text"),
}
DEBIT = ("debit", "dr", "debited", "sent", "paid", "withdrawal", "withdrawn", "out", "outgoing", "spent", "purchase")
CREDIT = ("credit", "cr", "credited", "received", "deposit", "deposited", "in", "incoming", "refund")
DIR_SQL = (f"(CASE WHEN lower({_j(*FIN_KEYS['direction'])}) IN ({','.join(repr(x) for x in DEBIT)}) THEN 'debit' "
           f"WHEN lower({_j(*FIN_KEYS['direction'])}) IN ({','.join(repr(x) for x in CREDIT)}) THEN 'credit' "
           f"ELSE 'unknown' END)")
AMT_SQL = f"CAST({_j(*FIN_KEYS['amount'])} AS REAL)"
CP_SQL = f"COALESCE({_j(*FIN_KEYS['counterparty'])}, '(not recorded)')"


def _d(s) -> dict:
    try:
        v = json.loads(s) if s else {}
    except (ValueError, TypeError):
        return {}
    return v if isinstance(v, dict) else {}


def _first(d: dict, *keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return None


def _list(v) -> list:
    if v in (None, "", []):
        return []
    return [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]


def _page(page: int, page_size: int, default: int = 100) -> tuple[int, int]:
    return max(1, page or 1), min(MAX_PAGE, max(1, page_size or default))


def _ev(evidence_id: int | None, col: str = "i.evidence_id") -> tuple[str, list]:
    return (f" AND {col} = ?", [evidence_id]) if evidence_id is not None else ("", [])


def _ts(v):
    """Epoch seconds (number or numeric string) -> ISO, else the value as recorded."""
    if v in (None, ""):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    if f > 1e12:              # milliseconds
        f /= 1000.0
    return iso(f) if f >= SANE_MIN else None


def _platform_of(d: dict, fallback: str | None = None) -> str | None:
    p = str(_first(d, "platform", "os", "os_name") or "").lower()
    if "android" in p:
        return "android"
    if any(x in p for x in ("ios", "iphone", "ipad", "apple")):
        return "ios"
    return fallback


def _device(aid: int, iid: int, typ: str, ts, title: str, data: str, ev: int, item_name: str, vpath: str) -> dict:
    d = _d(data)
    ext_types = _first(d, "extraction_type", "extraction_types", "acquisition", "extraction")
    return {
        "key": f"{ev}:{aid}", "evidence_id": ev, "artifact_id": aid, "item_id": iid, "item_name": item_name,
        "vpath": vpath, "source": typ, "derived": False, "title": title,
        "make": _first(d, "make", "manufacturer", "brand"),
        "model": _first(d, "model", "model_name", "product", "device_name", "hardware"),
        "device_name": _first(d, "device_name", "name"),
        "os": _first(d, "os", "os_name", "platform"),
        "os_version": _first(d, "os_version", "version", "product_version", "build_version"),
        "build": _first(d, "build", "build_id", "build_fingerprint"),
        "platform": _platform_of(d),
        "serial": _first(d, "serial", "serial_number", "android_id", "udid"),
        "imei": _list(_first(d, "imei", "imeis")), "imsi": _list(_first(d, "imsi")),
        "iccid": _list(_first(d, "iccid")), "phone_numbers": _list(_first(d, "phone_numbers", "msisdn", "phone")),
        "extraction_type": ", ".join(_list(ext_types)) or None,
        "tool": _first(d, "tool", "extraction_tool", "acquired_by", "source_format", "container", "format"),
        "tool_version": _first(d, "tool_version", "version_tool", "analyzer_version"),
        "container": _first(d, "container", "container_format", "source_format", "format"),
        "extraction_start": _ts(_first(d, "extraction_start", "acquired", "acquisition_time", "backup_date",
                                       "created")) or iso(ts),
        "extraction_end": _ts(_first(d, "extraction_end")),
        "examiner": _first(d, "examiner"),
        "time_zone": _first(d, "time_zone", "timezone"),
        "owner": _first(d, "owner", "owner_name", "account", "apple_id", "owner_identifier"),
        "encrypted": _first(d, "encrypted", "is_encrypted"),
        "counts": {},
    }


def _summary(con) -> dict:
    labels = {r[0]: r[1] for r in con.execute("SELECT id, label FROM evidence")}
    devs: list[dict] = []
    for r in con.execute(
            f"SELECT a.id, a.item_id, a.type, a.ts, a.title, a.data, i.evidence_id, i.name, i.vpath FROM artifacts a "
            f"JOIN items i ON i.id = a.item_id WHERE a.type IN ({','.join('?' * len(DEVICE_TYPES))}) "
            f"ORDER BY i.evidence_id, a.type = 'phone.device', a.id LIMIT 500", DEVICE_TYPES):
        devs.append(_device(*r))
    # per-evidence aggregates
    per: dict[int, dict] = {}

    def bump(ev, k, n):
        per.setdefault(ev, {})[k] = per.get(ev, {}).get(k, 0) + (n or 0)
    plat: dict[int, dict] = {}
    for ev, pfx, n, rec in con.execute(
            f"SELECT i.evidence_id, {PFX}, COUNT(*), SUM({REC}) FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {MOBILE} GROUP BY 1, 2"):
        bump(ev, "records", n)
        bump(ev, "recovered", rec)
        bump(ev, "apps", 1)
        p = (pfx.split(":") + ["", ""])[1]
        plat.setdefault(ev, {})[p] = plat.get(ev, {}).get(p, 0) + n
    for ev, n in con.execute(f"SELECT i.evidence_id, COUNT(DISTINCT {_j(*APP_ID_KEYS)}) FROM artifacts a "
                             f"JOIN items i ON i.id = a.item_id WHERE {INSTALLED_W} GROUP BY 1"):
        bump(ev, "installed", n)
    for ev, n in con.execute(f"SELECT i.evidence_id, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id "
                             f"WHERE {USAGE_W} GROUP BY 1"):
        bump(ev, "usage", n)
    for ev, n in con.execute("SELECT i.evidence_id, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id "
                             "WHERE a.type = ? GROUP BY 1", (FIN_TYPE,)):
        bump(ev, "finance", n)
    with_dev = {d["evidence_id"] for d in devs}
    for ev in sorted(e for e in per if e not in with_dev and per[e].get("records")):
        p = max(plat.get(ev, {"": 0}).items(), key=lambda x: x[1])[0] or None
        devs.append({"key": f"{ev}:-", "evidence_id": ev, "artifact_id": None, "item_id": None, "item_name": None,
                     "vpath": None, "source": "derived", "derived": True, "derived_note": DERIVED_NOTE,
                     "title": f"{'Android' if p == 'android' else 'iOS' if p == 'ios' else 'Mobile'} device",
                     "platform": p, "imei": [], "imsi": [], "iccid": [], "phone_numbers": [], "counts": {}})
    for d in devs:
        d["evidence_label"] = labels.get(d["evidence_id"])
        if not d.get("platform"):
            pl = plat.get(d["evidence_id"])
            d["platform"] = max(pl.items(), key=lambda x: x[1])[0] if pl else None
        d["counts"] = {k: per.get(d["evidence_id"], {}).get(k, 0)
                       for k in ("records", "apps", "recovered", "installed", "usage", "finance")}
    totals = {k: sum(v.get(k, 0) for v in per.values())
              for k in ("records", "apps", "recovered", "installed", "usage", "finance")}
    return {"devices": devs, "totals": totals, "empty_hint": EMPTY_HINT,
            "note": "Apps, usage and transactions are grouped per evidence; a device card covers the records of its "
                    "evidence."}


@router.get("/cases/{c}/devices/summary")
def summary(c: str, request: Request):
    with state_of(request).ro(c) as case:
        return _summary(case.db)


# ------------------------------------------------------------------------------------------------ apps
def _apps(con, evidence_id: int | None) -> list[dict]:
    w, p = _ev(evidence_id)
    apps: dict[tuple, dict] = {}
    samples: dict[int, tuple] = {}
    for ev, pfx, typ, n, t1, t2, rec, sample in con.execute(
            f"SELECT i.evidence_id, {PFX}, a.type, COUNT(*), MIN(CASE WHEN a.ts >= {SANE_MIN} THEN a.ts END), "
            f"MAX(a.ts), SUM({REC}), MIN(a.id) FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {MOBILE}{w} GROUP BY 1, 2, 3", p):
        k = (ev, pfx)
        a = apps.get(k)
        if a is None:
            parts = pfx.split(":")
            a = apps[k] = {"key": f"{ev}|{pfx}", "evidence_id": ev, "locator_prefix": pfx,
                           "platform": parts[1] if len(parts) > 1 else None,
                           "app": parts[2] if len(parts) > 2 and parts[2] else pfx, "app_id": None,
                           "records": 0, "recovered": 0, "by_type": {}, "recovered_by": {}, "first": None,
                           "last": None, "items": 0}
            samples[sample] = k
        a["records"] += n
        a["recovered"] += rec or 0
        a["by_type"][typ] = n
        if t1 is not None and (a["first"] is None or t1 < a["first"]):
            a["first"] = t1
        if t2 is not None and t2 >= SANE_MIN and (a["last"] is None or t2 > a["last"]):
            a["last"] = t2
    if not apps:
        return []
    # display names from one sample record per app (decoders set data.app / data.platform)
    ids = list(samples)
    for i in range(0, len(ids), 900):
        part = ids[i:i + 900]
        for aid, data in con.execute(f"SELECT id, data FROM artifacts WHERE id IN ({','.join('?' * len(part))})",
                                     part):
            d = _d(data)
            a = apps[samples[aid]]
            a["app"] = str(d.get("app") or a["app"])
            a["platform"] = str(d.get("platform") or a["platform"] or "") or None
            a["app_id"] = _first(d, "app_package", "app_bundle_id", "app_id")
    for ev, pfx, how, n in con.execute(
            f"SELECT i.evidence_id, {PFX}, {REC_VAL}, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {MOBILE} AND {REC} = 1{w} GROUP BY 1, 2, 3", p):
        a = apps.get((ev, pfx))
        if a is not None:
            label = how if isinstance(how, str) and how.lower() not in ("true", "yes", "1") else "recovered"
            a["recovered_by"][label] = a["recovered_by"].get(label, 0) + n
    for (ev, pfx), n in [((r[0], r[1]), r[2]) for r in con.execute(
            f"SELECT i.evidence_id, {PFX}, COUNT(DISTINCT a.item_id) FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {MOBILE}{w} GROUP BY 1, 2", p)]:
        if (ev, pfx) in apps:
            apps[(ev, pfx)]["items"] = n
    out = list(apps.values())
    for a in out:
        a["first"], a["last"] = iso(a["first"]), iso(a["last"])
    return out


@router.get("/cases/{c}/devices/apps")
def apps(c: str, request: Request, evidence_id: int | None = None, q: str | None = None, page: int = 1,
         page_size: int = 100, sort: str = "records"):
    page, page_size = _page(page, page_size)
    with state_of(request).ro(c) as case:
        rows = _apps(case.db, evidence_id)
    if q and q.strip():
        n = q.strip().lower()
        rows = [a for a in rows if n in a["app"].lower() or n in (a["app_id"] or "").lower()
                or n in a["locator_prefix"].lower()]
    if sort == "name":
        rows.sort(key=lambda a: (a["app"].lower(), a["evidence_id"]))
    elif sort == "last":
        rows.sort(key=lambda a: a["last"] or "", reverse=True)
    elif sort == "recovered":
        rows.sort(key=lambda a: (-a["recovered"], -a["records"]))
    else:
        rows.sort(key=lambda a: (-a["records"], a["app"].lower()))
    platforms: dict[str, int] = {}
    for a in rows:
        platforms[a["platform"] or "?"] = platforms.get(a["platform"] or "?", 0) + 1
    return {"total": len(rows), "page": page, "page_size": page_size, "platforms": platforms,
            "records": sum(a["records"] for a in rows), "recovered": sum(a["recovered"] for a in rows),
            "items": rows[(page - 1) * page_size: page * page_size]}


# ------------------------------------------------------------------------------------------------ installed apps
@router.get("/cases/{c}/devices/installed")
def installed(c: str, request: Request, evidence_id: int | None = None, q: str | None = None, page: int = 1,
              page_size: int = 100):
    page, page_size = _page(page, page_size)
    w, p = _ev(evidence_id)
    app_id = _j(*APP_ID_KEYS)
    having, hp = "", []
    if q and q.strip():
        having, hp = " HAVING lower(x_app) LIKE ? OR lower(x_name) LIKE ?", [f"%{q.strip().lower()}%"] * 2
    base = (f"SELECT i.evidence_id AS ev, COALESCE({app_id}, a.title) AS x_app, MAX({_j(*APP_NAME_KEYS)}) AS x_name, "
            f"MAX({_j('version', 'version_name', 'short_version', 'bundle_version')}) AS version, "
            f"MIN(CASE WHEN a.ts >= {SANE_MIN} THEN a.ts END) AS first_ts, "
            f"MAX({_j('last_launched', 'last_used', 'last_time_used')}) AS last_used, "
            f"MAX(CASE WHEN {_j('deleted', 'uninstalled', 'removed')} IN (1, 'true', 'yes') THEN 1 ELSE 0 END) "
            f"AS removed, MAX({_j('installer', 'installer_package', 'source', 'store')}) AS installer, "
            f"MAX({_j('platform')}) AS platform, COUNT(*) AS n, GROUP_CONCAT(DISTINCT a.type) AS types, "
            f"MIN(a.id) AS aid, MIN(a.item_id) AS iid FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE {INSTALLED_W}{w} GROUP BY 1, 2{having}")
    with state_of(request).ro(c) as case:
        con = case.db
        total = con.execute(f"SELECT COUNT(*) FROM ({base})", p + hp).fetchone()[0]
        rows = con.execute(f"{base} ORDER BY lower(COALESCE(x_name, x_app)) LIMIT ? OFFSET ?",
                           p + hp + [page_size, (page - 1) * page_size]).fetchall()
    return {"total": total, "page": page, "page_size": page_size, "items": [
        {"evidence_id": r[0], "app_id": r[1], "name": r[2], "version": r[3], "first": iso(r[4]), "last_used": _ts(r[5]),
         "removed": bool(r[6]), "installer": r[7], "platform": r[8], "records": r[9],
         "types": sorted((r[10] or "").split(",")), "artifact_id": r[11], "item_id": r[12]} for r in rows]}


# ------------------------------------------------------------------------------------------------ usage
@router.get("/cases/{c}/devices/usage")
def usage(c: str, request: Request, evidence_id: int | None = None):
    w, p = _ev(evidence_id)
    with state_of(request).ro(c) as case:
        con = case.db
        types = [{"type": t, "count": n} for t, n in con.execute(
            f"SELECT a.type, COUNT(*) FROM artifacts a JOIN items i ON i.id = a.item_id WHERE {USAGE_W}{w} "
            f"GROUP BY 1 ORDER BY 2 DESC", p)]
        total = sum(t["count"] for t in types)
        if not total:
            return {"total": 0, "types": [], "bucket": "day", "series": [], "top_apps": [], "first": None,
                    "last": None, "hint": "No app-usage or device-state records were decoded. They come from Android "
                    "usagestats / Digital Wellbeing and iOS KnowledgeC / Biome / Screen Time in a full-file-system "
                    "extraction."}
        lo, hi = con.execute(f"SELECT MIN(a.ts), MAX(a.ts) FROM artifacts a JOIN items i ON i.id = a.item_id "
                             f"WHERE {USAGE_W} AND a.ts >= {SANE_MIN}{w}", p).fetchone()
        bucket = "month" if lo is not None and (hi - lo) > 120 * 86400 else "day"
        fmt = "%Y-%m" if bucket == "month" else "%Y-%m-%d"
        series: dict[str, dict] = {}
        for k, t, n in con.execute(
                f"SELECT strftime('{fmt}', a.ts, 'unixepoch'), a.type, COUNT(*) FROM artifacts a "
                f"JOIN items i ON i.id = a.item_id WHERE {USAGE_W} AND a.ts >= {SANE_MIN}{w} GROUP BY 1, 2 ORDER BY 1",
                p):
            s = series.setdefault(k, {"key": k, "total": 0, "by_type": {}})
            s["total"] += n
            s["by_type"][t] = n
        dur = (f"COALESCE(CAST({_j('duration_s', 'duration', 'seconds', 'foreground_s')} AS REAL), "
               f"CAST({_j('duration_ms', 'foreground_ms', 'total_time_ms')} AS REAL) / 1000.0)")
        top = [{"app": a, "events": n, "duration_s": round(dsum or 0, 1), "first": iso(t1), "last": iso(t2)}
               for a, n, dsum, t1, t2 in con.execute(
                f"SELECT COALESCE({_j(*USAGE_APP_KEYS)}, '(device)'), COUNT(*), SUM({dur}), "
                f"MIN(CASE WHEN a.ts >= {SANE_MIN} THEN a.ts END), MAX(a.ts) FROM artifacts a "
                f"JOIN items i ON i.id = a.item_id WHERE {USAGE_W} AND a.type NOT LIKE 'device.%' "
                f"AND a.type NOT LIKE 'screen.%'{w} GROUP BY 1 ORDER BY 3 DESC, 2 DESC LIMIT 25", p)]
    return {"total": total, "types": types, "bucket": bucket, "series": list(series.values())[-400:],
            "top_apps": top, "first": iso(lo), "last": iso(hi)}


# ------------------------------------------------------------------------------------------------ finance
FIN_SORT = {"ts": "a.ts", "amount": AMT_SQL, "counterparty": f"lower({CP_SQL})"}


def _fin_where(evidence_id, q, direction, counterparty) -> tuple[str, list]:
    w, p = ["a.type = ?"], [FIN_TYPE]
    if evidence_id is not None:
        w.append("i.evidence_id = ?")
        p.append(evidence_id)
    if direction in ("debit", "credit", "unknown"):
        w.append(f"{DIR_SQL} = ?")
        p.append(direction)
    if counterparty:
        w.append(f"{CP_SQL} = ?")
        p.append(counterparty)
    if q and q.strip():
        w.append("(a.title LIKE ? OR a.data LIKE ?)")
        p += [f"%{q.strip()}%"] * 2
    return " WHERE " + " AND ".join(w), p


def _fin_row(aid, iid, item_name, ts, title, data, direction) -> dict:
    d = _d(data)
    out = {"artifact_id": aid, "item_id": iid, "item_name": item_name, "ts": iso(ts), "title": title,
           "direction": direction}
    for k, keys in FIN_KEYS.items():
        if k != "direction":
            out[k] = _first(d, *keys)
    try:
        out["amount"] = float(out["amount"]) if out["amount"] is not None else None
    except (TypeError, ValueError):
        out["amount"] = None
    out["currency"] = out["currency"] or "INR"
    out["direction_raw"] = _first(d, *FIN_KEYS["direction"])
    out["app"] = d.get("app")
    out["ts_raw"] = d.get("ts_raw")
    out["_message_ref"] = d.get("message_ref")
    return out


def _fin_rows(con, wsql, p, order="a.ts", d="ASC", limit=None, offset=0):
    lim = f" LIMIT {int(limit)} OFFSET {int(offset)}" if limit else ""
    rows = [_fin_row(*r) for r in con.execute(
        f"SELECT a.id, a.item_id, i.name, a.ts, a.title, a.data, {DIR_SQL} FROM artifacts a "
        f"JOIN items i ON i.id = a.item_id{wsql} ORDER BY {order} IS NULL, {order} {d}, a.id{lim}", p)]
    # source SMS: the record the transaction was parsed from (when the decoder kept its id)
    # decoders cannot know database ids: an SMS-derived row may instead carry the source record's locator
    # (data.message_ref, same item) - resolved here
    for r in rows:
        ref = r.pop("_message_ref", None)
        if not isinstance(r.get("source_artifact_id"), int) and ref:
            hit = con.execute("SELECT id FROM artifacts WHERE item_id = ? AND locator = ? LIMIT 1",
                              (r["item_id"], ref)).fetchone()
            if hit:
                r["source_artifact_id"] = hit[0]
    src = [r["source_artifact_id"] for r in rows if isinstance(r.get("source_artifact_id"), int)]
    if src:
        found = {}
        for i in range(0, len(src), 900):
            part = src[i:i + 900]
            for aid, iid, ty, t in con.execute(f"SELECT id, item_id, type, title FROM artifacts "
                                               f"WHERE id IN ({','.join('?' * len(part))})", part):
                found[aid] = {"artifact_id": aid, "item_id": iid, "type": ty, "title": t}
        for r in rows:
            r["source"] = found.get(r.get("source_artifact_id"))
    return rows


@router.get("/cases/{c}/devices/finance")
def finance(c: str, request: Request, evidence_id: int | None = None, q: str | None = None,
            direction: str | None = None, counterparty: str | None = None, page: int = 1, page_size: int = 100,
            sort: str = "ts", dir: str = "desc"):
    page, page_size = _page(page, page_size)
    wsql, p = _fin_where(evidence_id, q, direction, counterparty)
    order = FIN_SORT.get(sort, "a.ts")
    d = "ASC" if dir.lower() == "asc" else "DESC"
    with state_of(request).ro(c) as case:
        con = case.db
        tot = con.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN {DIR_SQL} = 'debit' THEN {AMT_SQL} END), "
            f"SUM(CASE WHEN {DIR_SQL} = 'credit' THEN {AMT_SQL} END), COUNT(DISTINCT {CP_SQL}), "
            f"MIN(a.ts), MAX(a.ts) FROM artifacts a JOIN items i ON i.id = a.item_id{wsql}", p).fetchone()
        by_cp = [{"counterparty": cp, "name": nm, "count": n, "debit": round(db or 0, 2), "credit": round(cr or 0, 2),
                  "first": iso(t1), "last": iso(t2)} for cp, nm, n, db, cr, t1, t2 in con.execute(
            f"SELECT {CP_SQL}, MAX({_j(*FIN_KEYS['counterparty_name'])}), COUNT(*), "
            f"SUM(CASE WHEN {DIR_SQL} = 'debit' THEN {AMT_SQL} END), "
            f"SUM(CASE WHEN {DIR_SQL} = 'credit' THEN {AMT_SQL} END), MIN(a.ts), MAX(a.ts) "
            f"FROM artifacts a JOIN items i ON i.id = a.item_id{wsql} GROUP BY 1 "
            f"ORDER BY COALESCE(SUM({AMT_SQL}), 0) DESC, 3 DESC LIMIT 50", p)]
        rows = _fin_rows(con, wsql, p, order, d, page_size, (page - 1) * page_size)
    return {"total": tot[0], "page": page, "page_size": page_size,
            "totals": {"count": tot[0], "debit": round(tot[1] or 0, 2), "credit": round(tot[2] or 0, 2),
                       "counterparties": tot[3], "first": iso(tot[4]), "last": iso(tot[5]), "currency": "INR"},
            "by_counterparty": by_cp, "items": rows,
            "basis": "Parsed from bank / UPI SMS and app records; amounts as written in the message. Totals are "
                     "DERIVED sums of the listed records — reconcile with the bank statement before relying on them."}


FIN_CSV = ["artifact_id", "timestamp_utc", "direction", "amount", "currency", "counterparty", "counterparty_name",
           "account", "upi_ref", "bank", "balance", "channel", "app", "source_item_id", "source_item_name",
           "source_artifact_id", "source_text", "title"]


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (list, dict)):
        v = json.dumps(v, ensure_ascii=False)
    s = str(v)
    return "'" + s if isinstance(v, str) and s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@router.get("/cases/{c}/devices/finance.csv")
def finance_csv(c: str, request: Request, evidence_id: int | None = None, q: str | None = None,
                direction: str | None = None, counterparty: str | None = None):
    wsql, p = _fin_where(evidence_id, q, direction, counterparty)
    st = state_of(request)
    with st.ro(c) as case:
        rows = _fin_rows(case.db, wsql, p)
        path = case.path
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(FIN_CSV)
    for r in rows:
        w.writerow([_cell(x) for x in (
            r["artifact_id"], r["ts"], r["direction"], r["amount"], r["currency"], r["counterparty"],
            r["counterparty_name"], r["account"], r["upi_ref"], r["bank"], r["balance"], r["channel"], r["app"],
            r["item_id"], r["item_name"], r.get("source_artifact_id"), r["source_text"], r["title"])])
    body = ("\ufeff" + buf.getvalue()).encode("utf-8")
    sha = hashlib.sha256(body).hexdigest()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    st.audit(path, "devices.finance_export", actor_of(request), None,
             {"rows": len(rows), "sha256": sha, "filters": {"evidence_id": evidence_id, "q": q,
                                                            "direction": direction, "counterparty": counterparty}})
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="transactions-{c}-{stamp}.csv"',
                             "X-Content-SHA256": sha})
