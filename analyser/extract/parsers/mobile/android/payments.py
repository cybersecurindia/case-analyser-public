"""Indian UPI / wallet apps on Android -> ``finance.transaction`` / ``finance.account``.

Schema knowledge comes from ALEAPP (MIT) modules phonepe.py, paytm.py and googlePay.py; each of those was built
from ONE contributor test device and synthetic fixtures, so every field here is "as stored" with the mapping noted
in ``basis``. Validated here on synthetic data only.

PhonePe (com.phonepe.app) databases/phonepe_core
  transaction_core  timestamp_created / timestamp_updated (ms), type (SENT_PAYMENT / RECEIVED_PAYMENT /
                    PHONE_RECHARGE / APP / ...), state, transaction_id, payment_reference, tstore_data JSON
                    (amount in PAISE, from / to [{name, vpa | fullVpa, phone, type}], context.message,
                    context.transferMode, globalPaymentId, feedSource.providerName for billers), instruments JSON
                    ([{type, amount, accountNumber | maskCardNumber, vpa, utr}])
  accounts          account_id, account_holder_name, account_no (masked), bank_id, account_ifsc, account_type,
                    vpas JSON;  vpa_v2  account_id, vpa, psp, created_at
  (databases/mdb and a UUID-named DB start "SQLitecrypt.com!" - encrypted, not readable)
Paytm (net.one97.paytm) databases/passbook.db
  UthListingEntity  txnDate (ms), amount (INR as stored), secondPartyInfo JSON {name, identifier}, txnType
                    (1 sent to person, 4 merchant / bill, 3 refund, 9 cashback, 65 received from other UPI app),
                    statusKey (2 completed, 1 not completed), narration, remarks, txnId, searchableStrings (a
                    12-digit token there = UPI ref), mobileNumber, countryCode
Google Pay India (com.google.android.apps.nbu.paisa.user) files/.mfca/sessions/*/conversation/data.db
  conversation_card(card_id, paisa_conversation_card protobuf, card_creation_timestamp ms). Payment card: field
  2.50 (or 2.54 bill payment) -> transaction 1 (id 1, time ms 2, Money 3 {currency 1, units 2, nanos 3},
  state 5.1: 10 completed, 9/6 failed, 14 declined, 2 pending), note 2.1, UPI leg 7.2 (reference 1, payer 4 /
  payee 5 -> account 10000 {vpa 1, masked account 2, holder 4, bank 6, app 8}), direction 13 (1 received, 2 sent)
BHIM (in.org.npci.upiapp): no public schema knowledge - not decoded (its transaction SMS are covered by the SMS
  decoder).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ...socials import protobuf as pb
from ._common import PLATFORM, cols, iso, jload, mk, ms, pick, result, rows, text, to_int, utc_keys


def _num(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _join(vals):
    vals = [str(v) for v in vals if v not in (None, "")]
    return "; ".join(dict.fromkeys(vals)) or None


# ============================================================================ PhonePe
def _match_phonepe(tables: set, conn, ctx) -> bool:
    return "transaction_core" in tables and {"tstore_data", "type", "timestamp_created"} <= cols(conn, "transaction_core")


@sqlite_decoder("phonepe", PLATFORM, _match_phonepe)
def parse_phonepe(conn, tables, limit, ctx):
    app = "PhonePe"
    arts = []
    acc_cols = cols(conn, "accounts") if "accounts" in tables else set()
    accounts = {}
    if {"account_id"} <= acc_cols:
        q = (f"SELECT account_id, {pick(acc_cols, '', 'account_holder_name')}, {pick(acc_cols, '', 'account_no')}, "
             f"{pick(acc_cols, '', 'bank_id')}, {pick(acc_cols, '', 'account_ifsc')}, {pick(acc_cols, '', 'account_type')}, "
             f"{pick(acc_cols, '', 'vpas')}, {pick(acc_cols, '', 'is_primary')} FROM accounts")
        for aid, holder, no, bank, ifsc, atype, vpas, primary in rows(conn, q):
            accounts[str(aid)] = {"holder": text(holder), "account_no": text(no), "bank": text(bank),
                                  "ifsc": text(ifsc), "account_type": text(atype), "primary": primary,
                                  "vpas": [], "vpas_json": vpas}
    if "vpa_v2" in tables and {"account_id", "vpa"} <= cols(conn, "vpa_v2"):
        vc = cols(conn, "vpa_v2")
        for aid, vpa, psp, created in rows(conn, f"SELECT account_id, vpa, {pick(vc, '', 'psp')}, "
                                                 f"{pick(vc, '', 'created_at')} FROM vpa_v2"):
            v = text(vpa) or ""
            full = v if "@" in v else (f"{v}@{psp}" if psp else v)
            if str(aid) in accounts and full:
                accounts[str(aid)]["vpas"].append({"vpa": full, "created": iso(ms(created))})
    for aid, a in accounts.items():
        if not a["vpas"]:
            for e in jload(a["vpas_json"]) or []:
                if isinstance(e, dict) and e.get("vpaPrefix"):
                    for p in e.get("psps") or []:
                        if isinstance(p, dict) and p.get("psp"):
                            a["vpas"].append({"vpa": f"{e['vpaPrefix']}@{p['psp']}", "created": iso(ms(p.get("createdAt")))})
        arts.append(mk("finance.account", None, f"PhonePe linked account {a['bank'] or ''} {a['account_no'] or ''}".strip(),
                       {"account_holder": a["holder"], "account_number_masked": a["account_no"], "bank": a["bank"],
                        "ifsc": a["ifsc"], "account_type": a["account_type"], "primary_raw": a["primary"],
                        "vpas": [v["vpa"] for v in a["vpas"]], "vpa_created": a["vpas"] or None, "account_id": aid,
                        "basis": "PhonePe phonepe_core accounts / vpa_v2 (ALEAPP schema notes)"},
                       app, f"phonepe_core:accounts:{aid}", "phonepe"))
    tc = cols(conn, "transaction_core")
    q = (f"SELECT rowid, timestamp_created, {pick(tc, '', 'timestamp_updated')}, type, {pick(tc, '', 'state')}, "
         f"tstore_data, {pick(tc, '', 'instruments')}, {pick(tc, '', 'transaction_id')}, "
         f"{pick(tc, '', 'payment_reference')} FROM transaction_core ORDER BY timestamp_created")
    n = 0
    for rid, created, updated, ttype, state, tstore, instr, txn_id, ref in rows(conn, q):
        if len(arts) >= limit:
            break
        t = jload(tstore) or {}
        ttype = text(ttype) or ""
        parties = t.get("from") if ttype == "RECEIVED_PAYMENT" else t.get("to") if ttype == "SENT_PAYMENT" else None
        parties = [p for p in parties or [] if isinstance(p, dict)]
        name = _join(p.get("name") or p.get("displayName") for p in parties)
        vpa = _join(p.get("fullVpa") or p.get("vpa") for p in parties)
        phone = _join(p.get("phone") for p in parties)
        if not (name or vpa or phone):
            feed = t.get("feedSource") if isinstance(t.get("feedSource"), dict) else {}
            name = text(feed.get("providerName")) or text(t.get("merchantId"))
        amount_p = _num(t.get("amount"))
        if amount_p is None and ttype == "SENT_PAYMENT":
            am = [_num(p.get("amount")) for p in parties]
            amount_p = sum(am) if am and all(a is not None for a in am) else None
        ins = [i for i in (jload(instr) or []) if isinstance(i, dict)]
        ctxi = t.get("context") if isinstance(t.get("context"), dict) else {}
        ts = ms(created)
        direction = {"SENT_PAYMENT": "debit", "RECEIVED_PAYMENT": "credit"}.get(ttype)
        d = {"direction": direction, "amount": round(amount_p / 100, 2) if amount_p is not None else None,
             "amount_raw": t.get("amount"), "amount_unit_raw": "paise", "currency": "INR",
             "type_raw": ttype, "status": text(state), "counterparty": name, "vpa": vpa, "counterparty_phone": phone,
             "note": text(ctxi.get("message")), "transfer_mode": text(ctxi.get("transferMode")),
             "utr": _join(i.get("utr") for i in ins), "own_instruments": _join(
                 " ".join(str(x) for x in (i.get("type"), i.get("accountNumber") or i.get("maskCardNumber"),
                                            i.get("vpa")) if x) for i in ins),
             "transaction_id": text(txn_id), "payment_reference": text(ref),
             "global_payment_id": text(t.get("globalPaymentId")), "updated": iso(ms(updated)),
             "response_code": text(t.get("responseCode")),
             "basis": "PhonePe transaction_core.tstore_data (amount stored in paise; ALEAPP schema notes)",
             **utc_keys(created, ts)}
        amt = d["amount"]
        title = f"PhonePe {ttype or 'transaction'}" + (f" INR {amt:,.2f}" if amt is not None else "")
        title += f" · {name or vpa}" if (name or vpa) else ""
        arts.append(mk("finance.transaction", ts, title, d, app, f"phonepe_core:transaction:{rid}", "phonepe"))
        n += 1
    return result(arts, [], app, transactions=n, accounts=len(accounts) or None)


# ============================================================================ Paytm
PAYTM_TYPES = {4: ("debit", "merchant or bill payment"), 1: ("debit", "money sent to a person"),
               3: ("credit", "refund received"), 9: ("credit", "cashback received"),
               65: ("credit", "money received from another UPI app")}


def _match_paytm(tables: set, conn, ctx) -> bool:
    return "UthListingEntity" in tables and {"txnDate", "amount"} <= cols(conn, "UthListingEntity")


@sqlite_decoder("paytm", PLATFORM, _match_paytm)
def parse_paytm(conn, tables, limit, ctx):
    app = "Paytm"
    c = cols(conn, "UthListingEntity")
    want = ["docUpdatedDate", "txnActionLabel", "secondPartyInfo", "countryCode", "mobileNumber", "narration",
            "remarks", "errorCode", "statusKey", "txnIndicator", "txnType", "txnCategory", "isSelfTransfer", "txnId",
            "sourceTxnId", "searchableStrings", "streamSource"]
    q = f"SELECT rowid, txnDate, amount, {', '.join(pick(c, '', w) for w in want)} FROM UthListingEntity ORDER BY txnDate"
    arts = []
    for r in rows(conn, q):
        if len(arts) >= limit:
            break
        rid, tdate, amount = r[:3]
        e = dict(zip(want, r[3:]))
        party = jload(e["secondPartyInfo"]) or {}
        tt = to_int(e["txnType"])
        direction, label = PAYTM_TYPES.get(tt, (None, None))
        mobile = text(e["mobileNumber"])
        refs = [x.strip() for x in str(e["searchableStrings"] or "").split(",")]
        mob_digits = "".join(ch for ch in (mobile or "") if ch.isdigit())
        refs = [x for x in refs if len(x) == 12 and x.isdigit() and not mob_digits.endswith(x)]
        ts = ms(tdate)
        amt = _num(amount)
        d = {"direction": direction, "type_label": label, "type_raw": e["txnType"], "amount": amt,
             "amount_raw": amount, "currency": "INR", "label": text(e["txnActionLabel"]),
             "counterparty": text(party.get("name")) if isinstance(party, dict) else None,
             "counterparty_identifier": text(party.get("identifier")) if isinstance(party, dict) else None,
             "counterparty_phone": (f"+{e['countryCode']} {mobile}" if e["countryCode"] and mobile and
                                    not mobile.startswith("+") else mobile),
             "upi_ref": refs[-1] if refs else None, "status": {2: "completed", 1: "not completed"}.get(
                 to_int(e["statusKey"])), "status_raw": e["statusKey"], "narration": text(e["narration"]),
             "remarks": text(e["remarks"]), "error_code": text(e["errorCode"]), "indicator_raw": e["txnIndicator"],
             "category_raw": e["txnCategory"], "self_transfer_raw": e["isSelfTransfer"], "transaction_id": text(e["txnId"]),
             "source_transaction_id": text(e["sourceTxnId"]), "stream": text(e["streamSource"]),
             "updated": iso(ms(e["docUpdatedDate"])),
             "basis": "Paytm passbook.db UthListingEntity (labels from ALEAPP schema notes)", **utc_keys(tdate, ts)}
        who = d["counterparty"] or d["counterparty_identifier"] or ""
        arts.append(mk("finance.transaction", ts, f"Paytm {label or d['label'] or 'transaction'} INR {amt}"
                       + (f" · {who}" if who else ""), d, app, f"passbook:UthListingEntity:{rid}", "paytm"))
    return result(arts, [], app, transactions=len(arts))


# ============================================================================ Google Pay (India)
GPAY_STATES = {10: "completed", 9: "failed", 6: "failed", 14: "declined", 2: "pending"}


def _pm(b):
    if not isinstance(b, (bytes, bytearray)):
        return {}
    try:
        return pb.as_dict(bytes(b))
    except pb.ProtoError:
        return {}


def _sub(m: dict, *path) -> dict:
    for f in path:
        v = m.get(f)
        m = _pm(v[0]) if v else {}
    return m


def _val(m: dict, *path):
    v = _sub(m, *path[:-1]).get(path[-1])
    return v[0] if v else None


def _txt(m: dict, *path):
    v = _val(m, *path)
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8").strip() or None
        except UnicodeDecodeError:
            return None
    return None


def gpay_card(blob: bytes) -> dict | None:
    card = _pm(blob)
    body = _sub(card, 2)
    if 50 in body:
        pay = _sub(body, 50)
        txn = _sub(pay, 6, 1) or _sub(pay, 1)
        leg, direction, note = _sub(pay, 7, 2), _val(pay, 13), _txt(pay, 2, 1)
    elif 54 in body:
        txn, leg, direction, note = _sub(body, 54, 1, 2, 1), _sub(body, 54, 2, 1, 2), 2, None
    else:
        return None
    money = _sub(txn, 3)
    if not money:
        return None
    units, nanos = _val(money, 2) or 0, _val(money, 3) or 0
    if units >= 1 << 63:
        units -= 1 << 64
    if nanos >= 1 << 63:
        nanos -= 1 << 64
    dname = {1: "credit", 2: "debit"}.get(direction)
    payer, payee = _sub(leg, 4, 10000), _sub(leg, 5, 10000)
    own, other = (payer, payee) if dname == "debit" else (payee, payer) if dname == "credit" else ({}, {})
    person = _sub(txn, 9, 8)
    state = _val(txn, 5, 1)
    return {"direction": dname, "direction_raw": direction, "amount": round(units + nanos / 1e9, 2),
            "currency": _txt(money, 1) or "INR", "status": GPAY_STATES.get(state), "status_raw": state,
            "counterparty": _txt(person, 1) or _txt(txn, 9, 10, 1) or _txt(other, 4),
            "vpa": _txt(person, 5, 1) or _txt(other, 1), "counterparty_bank": _txt(other, 6),
            "counterparty_account_masked": _txt(other, 2), "upi_ref": _txt(leg, 1), "note": note,
            "own_vpa": _txt(own, 1), "own_account_masked": _txt(own, 2), "own_bank": _txt(own, 6),
            "transaction_id": str(_val(txn, 1)) if _val(txn, 1) is not None else None, "time_ms": _val(txn, 2)}


def _match_gpay(tables: set, conn, ctx) -> bool:
    return "conversation_card" in tables and {"card_id", "paisa_conversation_card"} <= cols(conn, "conversation_card")


@sqlite_decoder("google_pay", PLATFORM, _match_gpay)
def parse_gpay(conn, tables, limit, ctx):
    app = "Google Pay"
    cc = cols(conn, "conversation_card")
    q = (f"SELECT card_id, paisa_conversation_card, {pick(cc, '', 'card_creation_timestamp')} FROM conversation_card "
         f"ORDER BY 3")
    best: dict = {}
    for cid, blob, created in rows(conn, q):
        d = gpay_card(blob)
        if not d:
            continue
        key = d.get("transaction_id") or cid
        rank = (bool(d.get("upi_ref")), not str(cid).endswith(":original_peer"))
        if key not in best or rank > best[key][0]:
            best[key] = (rank, cid, d, created)
    arts = []
    for _, cid, d, created in sorted(best.values(), key=lambda x: (x[2].get("time_ms") or x[3] or 0)):
        if len(arts) >= limit:
            break
        raw = d.pop("time_ms") or created
        ts = ms(raw)
        d.update(card_id=text(cid), basis="Google Pay conversation_card protobuf (field map from ALEAPP, one "
                                           "contributor's data)", **utc_keys(raw, ts))
        who = d.get("counterparty") or d.get("vpa") or ""
        arts.append(mk("finance.transaction", ts, f"Google Pay {d.get('direction') or ''} {d.get('currency')} "
                                                  f"{d['amount']:,.2f}" + (f" · {who}" if who else ""),
                       d, app, f"data.db:conversation_card:{cid}", "google_pay"))
    return result(arts, [], app, transactions=len(arts))
