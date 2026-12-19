"""Case overview statistics and auto-generated insights."""
from __future__ import annotations

import sqlite3

from analyser.core.categories import GROUP_OF

from .util import human_size, iso, jloads

LEVEL_ORDER = {"alert": 0, "warn": 1, "info": 2}
ENTITY_LABEL = {"card": "Payment card numbers", "iban": "IBANs", "btc": "Bitcoin addresses",
                "eth": "Ethereum addresses", "phone": "Phone numbers", "email": "Email addresses",
                "ip": "IP addresses", "url": "URLs", "domain": "Domains", "person": "Person names"}


def _search(filters: dict, q: str | None = None) -> dict:
    params: dict = {"filters": filters}
    if q:
        params["q"] = q
    return {"view": "search", "params": params}


def overview(con) -> dict:
    t = con.execute(
        "SELECT COALESCE(SUM(is_dir=0),0), COALESCE(SUM(is_dir=0 AND is_container=0),0), "
        "COALESCE(SUM(is_container=1 AND is_dir=0),0), COALESCE(SUM(is_dir=1),0), "
        "COALESCE(SUM(CASE WHEN is_dir=0 AND archive_depth=0 THEN size END),0), COALESCE(SUM(is_duplicate=1),0), "
        "COUNT(DISTINCT near_dup_group) FROM items").fetchone()
    totals = {"items": t[0], "files": t[1], "containers": t[2], "folders": t[3], "bytes": t[4],
              "emails": con.execute("SELECT COUNT(*) FROM emails").fetchone()[0],
              "artifacts": con.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0],
              "entities": con.execute("SELECT COUNT(*) FROM entities").fetchone()[0],
              "duplicates": t[5], "near_dup_groups": t[6],
              "tagged": con.execute("SELECT COUNT(DISTINCT item_id) FROM item_tags").fetchone()[0]}
    by_cat = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT category, COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0 GROUP BY category")}
    by_category = [{"category": c, "group": GROUP_OF.get(c, "Other"), "count": n, "bytes": b}
                   for c, (n, b) in sorted(by_cat.items(), key=lambda x: -x[1][0]) if c]
    by_status = [{"value": r[0], "count": r[1]} for r in con.execute(
        "SELECT status, COUNT(*) FROM items WHERE is_dir=0 GROUP BY status ORDER BY 2 DESC")]
    by_custodian = [{"value": r[0], "count": r[1]} for r in con.execute(
        "SELECT c.name, COUNT(*) FROM items i JOIN custodians c ON c.id=i.custodian_id WHERE i.is_dir=0 "
        "GROUP BY c.id ORDER BY 2 DESC")]
    by_year = [{"year": int(r[0]), "count": r[1]} for r in con.execute(
        "SELECT strftime('%Y', COALESCE(doc_time, mtime), 'unixepoch') y, COUNT(*) FROM items "
        "WHERE is_dir=0 AND COALESCE(doc_time, mtime) IS NOT NULL GROUP BY y ORDER BY y") if r[0]]
    top_ext = [{"value": r[0], "label": "." + r[0] if r[0] else "(none)", "count": r[1]} for r in con.execute(
        "SELECT COALESCE(ext,''), COUNT(*) FROM items WHERE is_dir=0 GROUP BY 1 ORDER BY 2 DESC LIMIT 15")]
    top_senders = _top_senders(con)
    top_entities = [{"id": r[0], "type": r[1], "value": r[2], "display": r[3] or r[2], "items": r[4]}
                    for r in con.execute(
        "SELECT e.id, e.type, e.value, e.display, x.n FROM (SELECT entity_id, COUNT(*) n FROM entity_hits "
        "GROUP BY entity_id ORDER BY n DESC LIMIT 15) x JOIN entities e ON e.id=x.entity_id ORDER BY x.n DESC")]
    ov = {"totals": totals, "by_category": by_category, "by_status": by_status, "by_custodian": by_custodian,
          "by_year": by_year, "top_ext": top_ext, "top_senders": top_senders, "top_entities": top_entities}
    try:   # counts by signature status / deleted-file status (analyser/features/recovery.py)
        from analyser.features.recovery import recovery_overview
        ov["recovery"] = recovery_overview(con)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        ov["recovery"] = None
    ov["insights"] = insights(con, totals, by_cat)
    return ov


def insights(con, totals: dict, by_cat: dict) -> list[dict]:
    out: list[dict] = []
    files = max(1, totals["items"])

    def add(level, title, detail, action=None):
        d = {"level": level, "title": title, "detail": detail}
        if action:
            d["action"] = action
        out.append(d)

    _hash_insights(con, add, files)          # most significant first (stable sort keeps the order within a level)
    _automation_insights(con, add)
    try:   # case integrity flags: broken audit hash chain, CAS / manifest mismatch (analyser/features/court.py)
        from analyser.features.court import court_insights
        court_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass
    try:   # disk images: verification mismatch / not re-verified (analyser/features/images.py)
        from analyser.features.images import image_insights
        image_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass
    try:   # identifiers seen in other cases, watch-list hits (analyser/features/intel.py)
        from analyser.features.intel import intel_insights
        intel_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass
    try:   # signature analysis / deleted-file status / metadata carving (analyser/features/recovery.py)
        from analyser.features.recovery import recovery_insights
        recovery_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass
    try:   # remote-access sessions / file transfers / fraud leads (analyser/features/remote_access.py)
        from analyser.features.remote_access import remote_access_insights
        remote_access_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass
    try:   # YARA / Sigma / IOC / entropy hits (analyser/features/threat.py)
        from analyser.features.threat import threat_insights
        threat_insights(con, add)
    except Exception:  # noqa: BLE001 - an optional feature must not break the overview
        pass

    st = {r[0]: r[1] for r in con.execute("SELECT status, COUNT(*) FROM items WHERE is_dir=0 GROUP BY status")}
    if st.get("encrypted"):
        ex = con.execute("SELECT ext, COUNT(*) FROM items WHERE status='encrypted' AND is_dir=0 GROUP BY ext "
                         "ORDER BY 2 DESC LIMIT 3").fetchall()
        kinds = ", ".join(f"{n} .{e or '?'}" for e, n in ex)
        add("alert", f"{st['encrypted']} encrypted item{'s' if st['encrypted'] != 1 else ''} could not be examined",
            f"Password-protected content ({kinds}). Supply passwords and re-ingest, or review manually.",
            _search({"status": ["encrypted"]}))
    bad = st.get("corrupt", 0) + st.get("error", 0)
    if bad:
        add("warn", f"{bad} item{'s are' if bad != 1 else ' is'} damaged or failed to parse",
            "Corrupt or unreadable files are kept and listed but their content could not be indexed.",
            _search({"status": [s for s in ("corrupt", "error") if st.get(s)]}))
    if st.get("limit"):
        add("warn", f"{st['limit']} container{'s' if st['limit'] != 1 else ''} hit a safety limit",
            "Expansion stopped (depth, member count, size or compression-ratio guard; possible zip bomb).",
            _search({"status": ["limit"]}))

    mm = con.execute("SELECT ext, category, COUNT(*) FROM items WHERE ext_mismatch=1 AND is_dir=0 "
                     "GROUP BY ext, category ORDER BY 3 DESC").fetchall()
    n_mm = sum(r[2] for r in mm)
    if n_mm:
        top = mm[0]
        add("warn" if n_mm < 50 else "alert",
            f"{n_mm} file{'s have' if n_mm != 1 else ' has'} an extension that does not match content",
            f"Most common: {top[2]} '.{top[0] or '(none)'}' file{'s' if top[2] != 1 else ''} that are actually "
            f"{top[1]}. Renamed files are a classic concealment technique.",
            _search({"ext_mismatch": True}))

    exe_nested = con.execute("SELECT COUNT(*) FROM items WHERE category='Executable' AND archive_depth>0").fetchone()[0]
    if exe_nested:
        add("alert", f"{exe_nested} executable{'s' if exe_nested != 1 else ''} hidden inside archives or emails",
            "Executables delivered as attachments or packed in archives deserve a closer look.",
            _search({"category": ["Executable"], "in_archive": True}))

    for etype in ("card", "iban", "btc", "eth"):
        r = con.execute("SELECT COUNT(DISTINCT h.item_id), COUNT(DISTINCT e.id) FROM entities e "
                        "JOIN entity_hits h ON h.entity_id=e.id WHERE e.type=?", (etype,)).fetchone()
        if r and r[0]:
            add("alert" if etype in ("card", "btc", "eth") else "warn",
                f"{ENTITY_LABEL[etype]} found in {r[0]} item{'s' if r[0] != 1 else ''}",
                f"{r[1]} distinct value{'s' if r[1] != 1 else ''} detected. Financial identifiers can link "
                f"suspects to accounts and wallets.",
                {"view": "entities", "params": {"type": etype}})

    _pii_insights(con, add)

    for r in con.execute("SELECT kl.id, kl.name, COUNT(DISTINCT kh.item_id) n FROM keyword_lists kl "
                         "JOIN keywords k ON k.list_id=kl.id JOIN keyword_hits kh ON kh.keyword_id=k.id "
                         "GROUP BY kl.id ORDER BY n DESC LIMIT 5").fetchall():
        cats = con.execute("SELECT i.category, COUNT(DISTINCT i.id) FROM keyword_hits kh "
                           "JOIN keywords k ON k.id=kh.keyword_id JOIN items i ON i.id=kh.item_id "
                           "WHERE k.list_id=? GROUP BY i.category ORDER BY 2 DESC LIMIT 2", (r[0],)).fetchall()
        top_term = con.execute("SELECT k.term, COUNT(*) FROM keyword_hits kh JOIN keywords k ON k.id=kh.keyword_id "
                               "WHERE k.list_id=? GROUP BY k.id ORDER BY 2 DESC LIMIT 1", (r[0],)).fetchone()
        mostly = f", mostly {cats[0][0]} ({cats[0][1]})" if cats else ""
        add("alert" if r[2] >= 10 else "warn", f"Keyword list '{r[1]}' hit {r[2]} item{'s' if r[2] != 1 else ''}{mostly}",
            f"Top term: “{top_term[0]}” in {top_term[1]} items." if top_term else "",
            _search({"keyword_list": [r[0]]}))

    from .identity import identities
    from .routes.analytics import comm_edges
    idt = identities(con)
    _, edges = comm_edges(con, idt)
    if edges:
        e = max(edges.values(), key=lambda e: (e["weight"], e["source"]))
        if e["weight"] > 1:
            la, lb = idt.labels.get(e["source"], e["source"]), idt.labels.get(e["target"], e["target"])
            span = ""
            if e["first"] and e["last"]:
                span = f" between {iso(e['first'])[:10]} and {iso(e['last'])[:10]}"
            via = ", ".join(sorted(e["channels"]))
            add("info", f"Most active pair: {la} ↔ {lb} ({e['weight']} messages)",
                f"Communication via {via}{span}. Open the graph to see their wider network.",
                {"view": "graph", "params": {"focus": e["source"]}})

    late = con.execute("SELECT COUNT(*), SUM(CAST(strftime('%H', ts, 'unixepoch') AS INTEGER) < 5) FROM comms "
                       "WHERE ts IS NOT NULL").fetchone()
    if late and late[0] and late[1] and late[1] >= 5 and late[1] / late[0] >= 0.08:
        add("info", f"{late[1]} messages sent between 00:00 and 05:00 UTC ({100 * late[1] // late[0]}%)",
            "Unusual-hours communication can indicate covert coordination.",
            {"view": "timeline", "params": {"category": "Chat" if by_cat.get("Chat") else "Email"}})

    peak = con.execute(
        "SELECT d, n FROM (SELECT strftime('%Y-%m-%d', ts, 'unixepoch') d, COUNT(*) n FROM ("
        "SELECT COALESCE(doc_time, mtime) ts FROM items WHERE is_dir=0 UNION ALL SELECT ts FROM artifacts) "
        "WHERE ts IS NOT NULL AND ts > 315532800 GROUP BY d) ORDER BY n DESC LIMIT 1").fetchone()
    if peak and peak[1] >= 5:
        add("info", f"Activity peaks on {peak[0]} with {peak[1]} events",
            "The busiest day across files, emails and parsed artifacts.",
            {"view": "timeline", "params": {"date_from": peak[0], "date_to": peak[0], "bucket": "hour"}})

    nested = con.execute("SELECT COUNT(*), MAX(archive_depth) FROM items WHERE archive_depth>0 AND is_dir=0").fetchone()
    if nested and nested[0]:
        deep = con.execute("SELECT vpath FROM items WHERE archive_depth=? LIMIT 1", (nested[1],)).fetchone()
        add("info", f"{nested[0]} items were extracted from inside containers (up to {nested[1]} levels deep)",
            f"Deepest: {deep[0] if deep else ''}", _search({"in_archive": True}))

    if totals["duplicates"]:
        dup_bytes = con.execute("SELECT COALESCE(SUM(size),0) FROM items WHERE is_duplicate=1 AND is_dir=0").fetchone()[0]
        pct = 100 * totals["duplicates"] // files
        add("info", f"{totals['duplicates']} exact duplicates ({human_size(dup_bytes)}) — hide them to cut review by {pct}%",
            "Duplicates share the SHA-256 of an earlier item; the first occurrence is kept visible.",
            _search({"hide_duplicates": True}))
    if totals["near_dup_groups"]:
        big = con.execute("SELECT near_dup_group, COUNT(*) FROM items WHERE near_dup_group IS NOT NULL "
                          "GROUP BY near_dup_group ORDER BY 2 DESC LIMIT 1").fetchone()
        add("info", f"{totals['near_dup_groups']} groups of near-duplicate documents",
            f"Documents with almost identical text (drafts, versions, forwarded copies). Largest group: "
            f"{big[1]} documents.", _search({"near_dup_group": big[0]}))

    gps = con.execute("SELECT COUNT(*) FROM artifacts WHERE type='media.gps'").fetchone()[0]
    if gps:
        add("info", f"{gps} picture{'s' if gps != 1 else ''} carry GPS coordinates",
            "Location metadata can place a device at a scene.", {"view": "artifacts", "params": {"type": "media.gps"}})
    ws = con.execute("SELECT COUNT(*) FROM artifacts WHERE type='web.search'").fetchone()[0]
    if ws:
        add("info", f"{ws} web search{'es' if ws != 1 else ''} recovered from browser history",
            "Search terms reveal intent.", {"view": "artifacts", "params": {"type": "web.search"}})
    ocrd = con.execute("SELECT COUNT(*), COALESCE(SUM(json_extract(meta, '$.ocr.pages_ocr')),0) FROM items "
                       "WHERE is_dir=0 AND json_extract(meta, '$.ocr.pages_ocr') > 0").fetchone()
    if ocrd and ocrd[0]:
        add("info", f"{ocrd[0]} scanned document{'s were' if ocrd[0] != 1 else ' was'} OCR'd "
                    f"({ocrd[1]} page{'s' if ocrd[1] != 1 else ''})",
            "Text recognised in scanned pages/images is now keyword-searchable. OCR can misread words — "
            "verify hits against the native.", _search({}, "has:ocr"))
    no_ocr = con.execute("SELECT COUNT(*) FROM items WHERE is_dir=0 AND json_extract(meta, '$.ocr_unavailable')"
                         ).fetchone()[0]
    if no_ocr:
        add("warn", f"{no_ocr} scanned document{'s have' if no_ocr != 1 else ' has'} no text — OCR engine not installed",
            "Install Tesseract (or `pip install rapidocr onnxruntime`) and re-ingest to make them searchable.",
            _search({}, "is:needs_ocr"))
    scans = con.execute("SELECT COUNT(*) FROM items WHERE category='PDF' AND text_len=0 AND status='ok' "
                        "AND json_extract(meta, '$.ocr_unavailable') IS NULL").fetchone()[0]
    if scans:
        add("warn" if scans >= 10 else "info", f"{scans} PDF{'s' if scans != 1 else ''} have no extractable text",
            "Likely scanned images that OCR could not read (or OCR was disabled) — keyword search cannot see inside them.",
            _search({"category": ["PDF"], "has_text": False}))
    if not totals["tagged"] and totals["items"]:
        add("info", "Nothing tagged yet", "Tag relevant items while reviewing; tags drive reports and exports.")
    out.sort(key=lambda d: LEVEL_ORDER[d["level"]])
    return out[:20]


# Indian identifiers (analyser/extract/pii_in.py): (entity type, level, label, why it matters)
PII_INSIGHTS = [
    ("aadhaar", "alert", "Aadhaar numbers", "Checksum-valid (Verhoeff) Aadhaar numbers; shown masked. Handle under "
                                            "the Aadhaar Act - disclose only on a need-to-know basis."),
    ("pan", "warn", "PAN numbers", "Income-tax PANs tie people and companies to bank accounts, GST registrations "
                                   "and filings."),
    ("bank_account", "warn", "Bank account numbers", "Account numbers found next to an account keyword or an IFSC "
                                                     "code - follow the money."),
    ("upi", "warn", "UPI IDs", "UPI virtual payment addresses identify payers and payees of instant transfers."),
    ("gstin", "info", "GSTINs", "Checksum-valid GST registrations (each embeds the holder's PAN)."),
    ("passport", "warn", "Passport numbers", "Passport numbers detected with supporting context."),
    ("driving_licence", "info", "Driving licence numbers", "State / RTO / year-structured licence numbers."),
    ("voter_id", "info", "Voter ID (EPIC) numbers", "EPIC numbers detected with supporting context."),
    ("vehicle", "info", "Vehicle registration numbers", "Registration marks can be checked against VAHAN records."),
    ("imei", "info", "IMEI numbers", "Luhn-valid IMEIs identify handsets across SIM changes."),
]


def _pii_insights(con, add):
    """'Aadhaar numbers found in N items' etc.; each opens the entity list filtered to that type."""
    types = [t for t, *_ in PII_INSIGHTS]
    rows = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT e.type, COUNT(DISTINCT h.item_id), COUNT(DISTINCT e.id) FROM entities e "
        "JOIN entity_hits h ON h.entity_id=e.id WHERE e.type IN (%s) GROUP BY e.type" % ",".join("?" * len(types)),
        types)}
    shown = 0
    for etype, level, label, why in PII_INSIGHTS:
        if etype not in rows or shown >= 5:          # keep room for the other insights (20 in total)
            continue
        items, distinct = rows[etype]
        shown += 1
        add(level, f"{label} found in {_plural(items, 'item')}",
            f"{_plural(distinct, 'distinct value')} detected (derived from extracted text; validated). {why}",
            {"view": "entities", "params": {"type": etype}})


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _hash_insights(con, add, files: int):
    """Hash-set hits (docs/FEATURES_B1.md §3): known-bad / alert / custom matches and the known-good share."""
    try:
        rows = con.execute("SELECT category, set_uid, MAX(set_name), COUNT(DISTINCT item_id) FROM hash_hits "
                           "GROUP BY category, set_uid").fetchall()
    except sqlite3.OperationalError:       # case database without the v2 tables
        return
    by_cat: dict[str, list] = {}
    for cat, _uid, name, n in rows:
        by_cat.setdefault(cat, []).append((name, n))
    for cat, level, word in (("known_bad", "alert", "known-bad"), ("alert", "alert", "alert"),
                             ("custom", "info", "custom")):
        sets = sorted(by_cat.get(cat, []), key=lambda x: (-x[1], str(x[0]).lower()))
        if not sets:
            continue
        n = con.execute("SELECT COUNT(DISTINCT item_id) FROM hash_hits WHERE category=?", (cat,)).fetchone()[0]
        verb = "matches" if n == 1 else "match"
        if len(sets) == 1:
            title = f"{_plural(n, 'item')} {verb} {word} set '{sets[0][0]}'"
        else:
            title = f"{_plural(n, 'item')} {verb} {len(sets)} {word} hash sets"
        listed = ", ".join(f"'{name}' ({k})" for name, k in sets[:5]) + (" …" if len(sets) > 5 else "")
        add(level, title, f"Exact hash matches (SHA-256 / SHA-1 / MD5) against {listed}. A hash match identifies "
                          f"content, not who created or viewed it - review every hit.",
            _search({"hash_category": [cat]}))
    if by_cat.get("known_good"):
        hidden = con.execute("SELECT COUNT(*) FROM (SELECT item_id FROM hash_hits WHERE category='known_good' "
                             "EXCEPT SELECT item_id FROM hash_hits WHERE category<>'known_good')").fetchone()[0]
        if hidden:
            names = ", ".join(f"'{nm}'" for nm, _ in sorted(by_cat["known_good"], key=lambda x: -x[1])[:3])
            add("info", f"{_plural(hidden, 'item')} ({100 * hidden // max(1, files)}%) "
                        f"{'is known-good - hide it' if hidden == 1 else 'are known-good - hide them'} "
                        f"to focus the review",
                f"Matched known-good reference set(s) {names} (e.g. NSRL operating-system and application files). "
                f"Items that also match any other set are never hidden.", _search({"hide_known_good": True}))


def _automation_insights(con, add):
    """Automation rules with an 'alert' action (docs/FEATURES_B1.md §4): latest run of each enabled rule."""
    try:
        rows = con.execute(
            "SELECT r.id, r.name, r.condition, r.action, ar.at, ar.matched, ar.trigger FROM automation_rules r "
            "JOIN automation_runs ar ON ar.id = (SELECT MAX(id) FROM automation_runs WHERE rule_id = r.id) "
            "WHERE r.enabled = 1 ORDER BY r.id").fetchall()
    except sqlite3.OperationalError:
        return
    for rid, name, cond, action, at, matched, trigger in rows:
        act = jloads(action, {}) or {}
        if act.get("type") != "alert" or not matched:
            continue
        level = act.get("level") if act.get("level") in LEVEL_ORDER else "warn"
        msg = str(act.get("message") or name).replace("{count}", str(matched))
        target = None
        try:
            from analyser.features.automation import condition_request
            req = condition_request(jloads(cond, {}) or {})
            target = _search(req.get("filters") or {}, req.get("q"))
        except Exception:  # noqa: BLE001 - an unreadable rule must not break the overview
            target = None
        add(level, msg, f"Automation rule '{name}' matched {_plural(matched, 'item')} "
                        f"(last run {iso(at)}, {'after processing' if trigger == 'after_ingest' else 'on demand'}).",
            target)


def _top_senders(con) -> list[dict]:
    """Top 10 email senders, with addresses of the same person merged (identity resolution)."""
    from .identity import identities
    idt = identities(con)
    agg: dict[str, dict] = {}
    for addr, name, n in con.execute(
            "SELECT from_addr, MAX(from_name), COUNT(*) FROM emails WHERE from_addr IS NOT NULL AND from_addr <> '' "
            "GROUP BY from_addr"):
        cid = idt.resolve(addr)
        d = agg.setdefault(cid, {"address": addr, "name": None, "count": 0, "_best": -1, "aliases": set()})
        d["count"] += n
        d["aliases"].add(addr)
        if n > d["_best"]:
            d["address"], d["_best"] = addr, n
        label = idt.labels.get(cid)
        d["name"] = label if label and label != cid and "@" not in label else (name or d["name"])
    out = sorted(agg.values(), key=lambda d: (-d["count"], d["address"]))[:10]
    return [{"address": d["address"], "name": d["name"], "count": d["count"],
             "aliases": sorted(d["aliases"] - {d["address"]})} for d in out]
