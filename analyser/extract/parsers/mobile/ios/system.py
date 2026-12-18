"""iOS system databases: Screen Time, installed applications, per-process network usage, accounts.

RMAdminStore-Local.sqlite / RMAdminStore-Cloud.sqlite (/private/var/mobile/Library/Application Support/
com.apple.remotemanagementd/) - Screen Time
  ZUSAGEBLOCK        ZSTARTDATE (Cocoa, hour block), ZUSAGE, ZSCREENTIMEINSECONDS, ZFIRSTPICKUPDATE, ZLASTEVENTDATE
  ZUSAGECATEGORY     ZBLOCK, ZIDENTIFIER (category), ZTOTALTIMEINSECONDS
  ZUSAGETIMEDITEM    ZCATEGORY, ZBUNDLEIDENTIFIER, ZDOMAIN, ZTOTALTIMEINSECONDS      -> app.usage (screen_time)
  ZUSAGECOUNTEDITEM  ZBLOCK, ZBUNDLEIDENTIFIER, ZNUMBEROFPICKUPS, ZNUMBEROFNOTIFICATIONS -> app.usage (screen_time_counts)
  ZUSAGE -> ZCOREUSER (ZGIVENNAME, ZFAMILYNAME, ZAPPLEID) / ZCOREDEVICE (ZNAME): whose usage it is (family members
  share the store; the user / device is reported on every row)
applicationState.db (/private/var/mobile/Library/FrontBoard/)
  application_identifier_tab (id, application_identifier), key_tab (id, key), kvs (application_identifier, key,
  value = binary plist / NSKeyedArchiver); compatibilityInfo -> bundleIdentifier, bundlePath, sandboxPath
                                                                                     -> phone.app
DataUsage.sqlite (/private/var/wireless/Library/Databases/)
  ZPROCESS (ZBUNDLENAME, ZPROCNAME, ZFIRSTTIMESTAMP, ZTIMESTAMP), ZLIVEUSAGE (ZHASPROCESS, ZTIMESTAMP, ZWIFIIN,
  ZWIFIOUT, ZWWANIN, ZWWANOUT, ZKIND; rows with ZKIND 257 skipped as in iLEAPP)  -> app.usage (network)
Accounts3.sqlite (/private/var/mobile/Library/Accounts/)
  ZACCOUNT (ZDATE, ZUSERNAME, ZACCOUNTDESCRIPTION, ZIDENTIFIER, ZOWNINGBUNDLEID, ZACCOUNTTYPE, ZACTIVE,
  ZAUTHENTICATED) + ZACCOUNTTYPE (ZACCOUNTTYPEDESCRIPTION, ZIDENTIFIER)              -> phone.account

Schema reference: iLEAPP screenTimeStore.py, applicationStateDB.py, DataUsage.py, accountData.py (MIT).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import bplist, cocoa, cols, mk, pick, result, text, utc_keys


# ------------------------------------------------------------------ Screen Time
def _is_screentime(tables: set, conn, ctx) -> bool:
    return {"ZUSAGEBLOCK", "ZUSAGECATEGORY"} <= tables and "ZSTARTDATE" in cols(conn, "ZUSAGEBLOCK") and (
        "ZUSAGETIMEDITEM" in tables or "ZUSAGECOUNTEDITEM" in tables)


@sqlite_decoder("ios.screentime", "ios", _is_screentime)
def parse_screentime(conn, tables: set, limit: int, ctx):
    bc = cols(conn, "ZUSAGEBLOCK")
    who: dict = {}
    if "ZUSAGE" in tables:
        uc = cols(conn, "ZUSAGE")
        j = ""
        if "ZCOREUSER" in tables and "ZUSER" in uc:
            cu = cols(conn, "ZCOREUSER")
            j += " LEFT JOIN ZCOREUSER cu ON cu.Z_PK = u.ZUSER"
            sel = f"{pick(cu, 'cu', 'ZGIVENNAME')}, {pick(cu, 'cu', 'ZFAMILYNAME')}, {pick(cu, 'cu', 'ZAPPLEID')}"
        else:
            sel = "NULL, NULL, NULL"
        if "ZCOREDEVICE" in tables and "ZDEVICE" in uc:
            cd = cols(conn, "ZCOREDEVICE")
            j += " LEFT JOIN ZCOREDEVICE cd ON cd.Z_PK = u.ZDEVICE"
            sel += f", {pick(cd, 'cd', 'ZNAME')}"
        else:
            sel += ", NULL"
        for pk, gn, fn, aid, dev in conn.execute(f"SELECT u.Z_PK, {sel} FROM ZUSAGE u{j}"):
            who[pk] = {"user": " ".join(x for x in (text(gn), text(fn)) if x) or None, "apple_id": text(aid),
                       "device_name": text(dev)}
    usage = pick(bc, "b", "ZUSAGE")
    arts = []
    if "ZUSAGETIMEDITEM" in tables and "ZCATEGORY" in cols(conn, "ZUSAGETIMEDITEM") and \
            {"ZBLOCK", "ZIDENTIFIER"} <= cols(conn, "ZUSAGECATEGORY"):
        tc = cols(conn, "ZUSAGETIMEDITEM")
        q = (f"SELECT t.Z_PK, b.ZSTARTDATE, {usage}, {pick(tc, 't', 'ZBUNDLEIDENTIFIER')}, {pick(tc, 't', 'ZDOMAIN')}, "
             f"{pick(tc, 't', 'ZTOTALTIMEINSECONDS')}, c.ZIDENTIFIER, {pick(tc, 't', 'ZUSAGETRUSTED')} "
             "FROM ZUSAGETIMEDITEM t JOIN ZUSAGECATEGORY c ON c.Z_PK = t.ZCATEGORY "
             "JOIN ZUSAGEBLOCK b ON b.Z_PK = c.ZBLOCK ORDER BY b.ZSTARTDATE, t.Z_PK")
        for pk, start, u, bundle, dom, secs, cat, trusted in conn.execute(q):
            if len(arts) >= limit:
                break
            ts = cocoa(start)
            data = {"usage_kind": "screen_time", "bundle_id": text(bundle), "domain": text(dom), "duration_s": secs,
                    "category": text(cat), "usage_trusted": trusted, "block_start_ts": ts, **(who.get(u) or {}),
                    "note": "Screen Time total for the usage block (hour) starting at ts", **utc_keys(start, ts)}
            name = text(bundle) or text(dom) or "(unknown)"
            arts.append(mk("app.usage", ts, f"Screen Time: {name} {int(secs or 0)} s", data, "Screen Time",
                           f"table=ZUSAGETIMEDITEM;pk={pk}", slug="screentime"))
    if "ZUSAGECOUNTEDITEM" in tables and "ZBLOCK" in cols(conn, "ZUSAGECOUNTEDITEM"):
        cc = cols(conn, "ZUSAGECOUNTEDITEM")
        q = (f"SELECT t.Z_PK, b.ZSTARTDATE, {usage}, {pick(cc, 't', 'ZBUNDLEIDENTIFIER')}, "
             f"{pick(cc, 't', 'ZNUMBEROFPICKUPS')}, {pick(cc, 't', 'ZNUMBEROFNOTIFICATIONS')} "
             "FROM ZUSAGECOUNTEDITEM t JOIN ZUSAGEBLOCK b ON b.Z_PK = t.ZBLOCK ORDER BY b.ZSTARTDATE, t.Z_PK")
        for pk, start, u, bundle, picks, notes in conn.execute(q):
            if len(arts) >= limit:
                break
            ts = cocoa(start)
            data = {"usage_kind": "screen_time_counts", "bundle_id": text(bundle), "pickups": picks,
                    "notifications": notes, "block_start_ts": ts, **(who.get(u) or {}), **utc_keys(start, ts)}
            arts.append(mk("app.usage", ts, f"Screen Time: {text(bundle) or '(unknown)'} · {picks or 0} pickups, "
                           f"{notes or 0} notifications", data, "Screen Time", f"table=ZUSAGECOUNTEDITEM;pk={pk}",
                           slug="screentime"))
    return result(arts, [], "Screen Time (iOS RMAdminStore)", users=[w for w in who.values() if w.get("user")] or None)


# ------------------------------------------------------------------ applicationState.db
def _is_appstate(tables: set, conn, ctx) -> bool:
    return {"application_identifier_tab", "key_tab", "kvs"} <= tables


@sqlite_decoder("ios.applicationstate", "ios", _is_appstate)
def parse_appstate(conn, tables: set, limit: int, ctx):
    apps: dict = {}
    q = ("SELECT a.id, a.application_identifier, k.key, kv.value FROM kvs kv "
         "LEFT JOIN application_identifier_tab a ON a.id = kv.application_identifier "
         "LEFT JOIN key_tab k ON k.id = kv.key ORDER BY a.id")
    for aid, ident, key, val in conn.execute(q):
        if ident is None:
            continue
        a = apps.setdefault(aid, {"bundle_id": text(ident), "keys": []})
        key = text(key) or ""
        a["keys"].append(key)
        if key == "compatibilityInfo":
            p = bplist(val)
            if isinstance(p, dict):
                a["bundle_id"] = text(p.get("bundleIdentifier")) or a["bundle_id"]
                a["bundle_path"] = text(p.get("bundlePath"))
                a["sandbox_path"] = text(p.get("sandboxPath"))
                a["bundle_container_path"] = text(p.get("bundleContainerPath"))
    arts = []
    for aid, a in apps.items():
        if len(arts) >= limit:
            break
        a["keys"] = sorted(set(a["keys"]))
        a["installed"] = True if a.get("bundle_path") else None
        a["system_app"] = True if (a.get("bundle_path") or "").startswith("/Applications/") else None
        arts.append(mk("phone.app", None, f"App: {a['bundle_id']}", a, "applicationState",
                       f"table=application_identifier_tab;id={aid}", slug="applicationstate"))
    return result(arts, [], "Installed applications (iOS applicationState.db)", apps=len(arts))


# ------------------------------------------------------------------ DataUsage.sqlite
def _is_datausage(tables: set, conn, ctx) -> bool:
    return {"ZPROCESS", "ZLIVEUSAGE"} <= tables


@sqlite_decoder("ios.datausage", "ios", _is_datausage)
def parse_datausage(conn, tables: set, limit: int, ctx):
    lc, pc = cols(conn, "ZLIVEUSAGE"), cols(conn, "ZPROCESS")
    kind = pick(lc, "l", "ZKIND")
    q = (f"SELECT l.Z_PK, {pick(lc, 'l', 'ZTIMESTAMP')}, {pick(pc, 'p', 'ZBUNDLENAME')}, {pick(pc, 'p', 'ZPROCNAME')}, "
         f"{pick(pc, 'p', 'ZFIRSTTIMESTAMP')}, {pick(pc, 'p', 'ZTIMESTAMP')}, {pick(lc, 'l', 'ZWIFIIN')}, "
         f"{pick(lc, 'l', 'ZWIFIOUT')}, {pick(lc, 'l', 'ZWWANIN')}, {pick(lc, 'l', 'ZWWANOUT')}, {kind} "
         f"FROM ZLIVEUSAGE l LEFT JOIN ZPROCESS p ON p.Z_PK = {pick(lc, 'l', 'ZHASPROCESS')} "
         f"WHERE {kind} IS NULL OR {kind} != 257 ORDER BY 2, l.Z_PK")
    arts = []
    for pk, tsr, bundle, proc, first, last, wi, wo, ci, co, k in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(tsr)
        data = {"usage_kind": "network", "bundle_id": text(bundle), "process": text(proc),
                "process_first_seen_ts": cocoa(first), "process_last_seen_ts": cocoa(last),
                "wifi_in_bytes": wi, "wifi_out_bytes": wo, "cellular_in_bytes": ci, "cellular_out_bytes": co,
                "kind_raw": k, **utc_keys(tsr, ts)}
        tot = sum(int(x or 0) for x in (wi, wo, ci, co))
        arts.append(mk("app.usage", ts, f"Network usage: {text(bundle) or text(proc) or '(unknown)'} {tot} bytes",
                       data, "DataUsage", f"table=ZLIVEUSAGE;pk={pk}", slug="datausage"))
    return result(arts, [], "Network data usage (iOS DataUsage.sqlite)", rows=len(arts))


# ------------------------------------------------------------------ Accounts3.sqlite
def _is_accounts(tables: set, conn, ctx) -> bool:
    return {"ZACCOUNT", "ZACCOUNTTYPE"} <= tables and "ZACCOUNTTYPEDESCRIPTION" in cols(conn, "ZACCOUNTTYPE")


@sqlite_decoder("ios.accounts", "ios", _is_accounts)
def parse_accounts(conn, tables: set, limit: int, ctx):
    ac, tc = cols(conn, "ZACCOUNT"), cols(conn, "ZACCOUNTTYPE")
    q = (f"SELECT a.Z_PK, {pick(ac, 'a', 'ZDATE')}, {pick(ac, 'a', 'ZUSERNAME')}, {pick(ac, 'a', 'ZACCOUNTDESCRIPTION')}, "
         f"{pick(ac, 'a', 'ZIDENTIFIER')}, {pick(ac, 'a', 'ZOWNINGBUNDLEID')}, {pick(ac, 'a', 'ZACTIVE')}, "
         f"{pick(ac, 'a', 'ZAUTHENTICATED')}, {pick(tc, 't', 'ZACCOUNTTYPEDESCRIPTION')}, {pick(tc, 't', 'ZIDENTIFIER')} "
         f"FROM ZACCOUNT a LEFT JOIN ZACCOUNTTYPE t ON t.Z_PK = {pick(ac, 'a', 'ZACCOUNTTYPE')} ORDER BY 2")
    arts = []
    for pk, d, user, desc, ident, owner, active, auth, tdesc, tident in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(d)
        data = {"username": text(user), "description": text(desc), "account_type": text(tdesc),
                "account_type_id": text(tident), "identifier": text(ident), "owning_bundle_id": text(owner),
                "active": active, "authenticated": auth, "created_ts": ts, **utc_keys(d, ts)}
        arts.append(mk("phone.account", ts, f"{text(tdesc) or text(tident) or 'Account'}: {text(user) or text(desc) or ''}",
                       data, "Accounts", f"table=ZACCOUNT;pk={pk}", slug="accounts"))
    return result(arts, [], "Accounts (iOS Accounts3.sqlite)", accounts=len(arts))
