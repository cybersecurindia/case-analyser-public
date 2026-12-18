"""Indian PII detection (analyser/extract/pii_in.py), phone reconciliation, the /pii feature API and re-scan job.

All identifiers below are SYNTHETIC: generated at random with a valid checksum / structure. No real person's
number is used anywhere in this file.
"""
from __future__ import annotations

import json
import random
import string
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.core.categories import ENTITY_TYPES
from analyser.extract import pii_in as P
from analyser.extract.entities import extract_entities, norm_phone

U = string.ascii_uppercase


# ------------------------------------------------------------------ synthetic generators
def g_aadhaar(r):
    body = r.choice("23456789") + "".join(r.choice(string.digits) for _ in range(10))
    return body + P.verhoeff_check_digit(body)


def g_vid(r):
    body = r.choice("23456789") + "".join(r.choice(string.digits) for _ in range(14))
    return body + P.verhoeff_check_digit(body)


def g_pan(r, holder=None):
    return ("".join(r.choice(U) for _ in range(3)) + (holder or r.choice("ABCFGHJLPT")) + r.choice(U)
            + f"{r.randint(1, 9999):04d}" + r.choice(U))


def g_gstin(r):
    body = f"{r.randint(1, 38):02d}" + g_pan(r) + r.choice("123456789") + "Z"
    return body + P.gstin_check_char(body)


def g_luhn(r, n, prefix=""):
    body = prefix + "".join(r.choice(string.digits) for _ in range(n - 1 - len(prefix)))
    for c in string.digits:
        if P.luhn_valid(body + c):
            return body + c


def g_ifsc(r):
    return r.choice(["HDFC", "SBIN", "ICIC", "PUNB", "UTIB", "YESB"]) + "0" + f"{r.randint(1, 999999):06d}"


def g_vehicle(r):
    return (r.choice(["MH", "KA", "DL", "TN", "GJ", "UP"]) + f"{r.randint(1, 60):02d}"
            + "".join(r.choice("ABCDEFGHJKLMNPRSTUVWXYZ") for _ in range(2)) + f"{r.randint(1, 9999):04d}")


def g_dl(r):
    return r.choice(["MH", "KA", "DL", "TN"]) + f"{r.randint(1, 60):02d}" + str(r.randint(1990, 2024)) \
        + f"{r.randint(1, 9999999):07d}"


def g_mobile(r):
    return r.choice("6789") + "".join(r.choice(string.digits) for _ in range(9))


def bad_check(v):
    return v[:-1] + ("0" if v[-1] != "0" else "1")


def found(text, etype=None):
    out = {}
    for e in extract_entities(text):
        out.setdefault(e["type"], set()).add(e["value"])
    return out if etype is None else out.get(etype, set())


def ent(text, etype):
    return [e for e in extract_entities(text) if e["type"] == etype]


# ------------------------------------------------------------------ checksums
def test_checksum_primitives():
    assert P.verhoeff_valid("2363") and not P.verhoeff_valid("2364")          # textbook Verhoeff vector
    assert P.verhoeff_check_digit("236") == "3"
    assert P.gstin_check_char("27AAPFU0939F1Z") == "V"                         # published GSTN sample format
    assert P.luhn_valid("490154203237518") and not P.luhn_valid("490154203237519")   # GSMA sample IMEI
    r = random.Random(1)
    for _ in range(200):
        a = g_aadhaar(r)
        assert P.verhoeff_valid(a)
        # Verhoeff detects every single-digit error and every adjacent transposition
        i = r.randrange(12)
        assert not P.verhoeff_valid(a[:i] + str((int(a[i]) + 1 + r.randrange(9)) % 10) + a[i + 1:])
        if a[i - 1] != a[i] and i:
            assert not P.verhoeff_valid(a[:i - 1] + a[i] + a[i - 1] + a[i + 1:])


def test_entity_types_registered():
    for t in list(P.TYPES) + ["org", "place"]:
        assert t in ENTITY_TYPES


# ------------------------------------------------------------------ detectors: valid / invalid vectors
def test_aadhaar():
    r = random.Random(2)
    a = g_aadhaar(r)
    spaced = f"{a[:4]} {a[4:8]} {a[8:]}"
    e = ent(f"Aadhaar No: {spaced}", "aadhaar")[0]
    assert e["value"] == a and e["display"] == "XXXX XXXX " + a[8:] and a[:8] not in e["display"]
    assert e["sensitive"] is True and e["confidence"] >= 0.95 and "Verhoeff" in e["validation"]
    assert found(f"his number is {a[:4]}-{a[4:8]}-{a[8:]} ok", "aadhaar") == {a}       # grouping, no context
    assert found(f"UIDAI enrolment {a}", "aadhaar") == {a}                             # contiguous + context
    assert found(f"आधार संख्या {a}", "aadhaar") == {a}
    assert found(f"txn ref {a} settled", "aadhaar") == set()        # bare 12 digits, no context: not reported
    bad = bad_check(a)
    assert found(f"Aadhaar No: {bad[:4]} {bad[4:8]} {bad[8:]}", "aadhaar") == set()    # checksum fails
    for first in "01":
        body = first + a[1:11]
        z = body + P.verhoeff_check_digit(body)
        assert found(f"Aadhaar {z[:4]} {z[4:8]} {z[8:]}", "aadhaar") == set()          # cannot start with 0 / 1
    assert found(f"Aadhaar {spaced} 1234", "aadhaar") == set()                          # part of a longer number
    # an Aadhaar is never also reported as a phone or card
    got = found(f"Aadhaar: {a}")
    assert "phone" not in got and "card" not in got


def test_aadhaar_vid():
    r = random.Random(3)
    v = g_vid(r)
    sp = " ".join(v[i:i + 4] for i in range(0, 16, 4))
    e = ent(f"Virtual ID (VID): {sp}", "aadhaar_vid")[0]
    assert e["value"] == v and e["display"] == "XXXX XXXX XXXX " + v[12:]
    assert found(f"card {sp}", "aadhaar_vid") == set()                                  # no VID context
    b = bad_check(v)
    assert found("VID: " + " ".join(b[i:i + 4] for i in range(0, 16, 4)), "aadhaar_vid") == set()


def test_pan_gstin_tan_cin():
    r = random.Random(4)
    pan = g_pan(r, "P")
    assert found(f"PAN: {pan}", "pan") == {pan}
    assert ent(f"PAN: {pan}", "pan")[0]["confidence"] >= 0.9
    assert found(f"code {pan} noted", "pan") == {pan}                                   # structure alone (0.7)
    assert ent(f"code {pan} noted", "pan")[0]["confidence"] < 0.9
    for bad4 in "DEIKMNOQRSUVWXYZ":
        assert found(f"PAN: {pan[:3]}{bad4}{pan[4:]}", "pan") == set()                  # invalid holder type
    assert found(f"PAN: {pan.lower()}", "pan") == set()
    assert found(f"X{pan}", "pan") == set() and found(f"{pan}9", "pan") == set()

    g = g_gstin(r)
    got = found(f"GSTIN {g}")
    assert got["gstin"] == {g} and got["pan"] == {g[2:12]}                              # embedded PAN linked
    assert found(f"GSTIN {bad_check(g) if g[-1].isdigit() else g[:-1] + '0'}", "gstin") == set()
    body = "45" + g[2:14]
    assert found(f"GSTIN {body}{P.gstin_check_char(body)}", "gstin") == set()           # no such state code

    assert found("TAN: PNEA12345B", "tan") == {"PNEA12345B"}
    assert found("part PNEA12345B", "tan") == set()                                     # context required

    assert found("CIN U74999MH2015PTC123456", "cin") == {"U74999MH2015PTC123456"}
    for bad in ("U74999XX2015PTC123456", "U74999MH2095PTC123456", "U74999MH2015XYZ123456", "X74999MH2015PTC123456"):
        assert found(f"CIN {bad}", "cin") == set()


def test_ifsc_upi_bank_account():
    r = random.Random(5)
    assert len(P.ifsc_banks()) > 1000 and P.ifsc_banks()["SBIN"] == "State Bank of India"
    i = g_ifsc(r)
    assert found(f"IFSC: {i}", "ifsc") == {i}
    assert found(f"send to {i} today", "ifsc") == {i}                                   # known bank code
    assert found("serial QQQQ0123456 ok", "ifsc") == set()                              # unknown code, no context
    assert found(f"IFSC: {i[:4]}1{i[5:]}", "ifsc") == set()                             # 5th character must be 0

    assert "okhdfcbank" in P.upi_handles()
    assert found("pay ramesh.k@okhdfcbank", "upi") == {"ramesh.k@okhdfcbank"}
    assert found("UPI ID: shop99@newpsp", "upi") == {"shop99@newpsp"}                   # unknown handle + context
    assert found("write to someone@newpsp", "upi") == set()
    got = found("mail ravi@paytm.com or ravi.mehta@example.in")
    assert "upi" not in got and {"ravi@paytm.com", "ravi.mehta@example.in"} <= got["email"]

    acct = "50100" + "".join(r.choice(string.digits) for _ in range(9))
    for txt in (f"A/c No. {acct}", f"Account Number: {acct}", f"खाता संख्या {acct}", f"acct no {acct}"):
        assert found(txt, "bank_account") == {acct}, txt
    e = ent(f"A/c {acct} IFSC {i}", "bank_account")[0]
    assert e["confidence"] >= 0.9 and "IFSC" in e["validation"]
    assert found(f"{i}, {acct}, Savings", "bank_account") == {acct}                     # table row next to an IFSC
    assert found(f"order {acct} shipped", "bank_account") == set()
    m = g_mobile(r)
    got = found(f"account {m} please call")                                             # phone, not an account
    assert "bank_account" not in got and got["phone"] == {"+91" + m}
    assert "phone" not in found(f"A/c No. {m[1:]}0{m}")                                 # account digits never a phone


def test_passport_voter_dl_vehicle():
    r = random.Random(6)
    assert found("Passport No. K1234567", "passport") == {"K1234567"}
    assert found("पासपोर्ट K1234567", "passport") == {"K1234567"}
    assert found("part K1234567 in stock", "passport") == set()
    assert found("Passport No. Q1234567", "passport") == set()                          # Q/X/Z are not issued
    assert found("Voter ID: ABC1234567", "voter_id") == {"ABC1234567"}
    assert found("EPIC No ABC1234567", "voter_id") == {"ABC1234567"}
    assert found("SKU ABC1234567", "voter_id") == set()

    d = g_dl(r)
    for txt in (f"DL No {d}", f"Driving Licence: {d[:4]} {d[4:]}", f"{d[:2]}-{d[2:4]}-{d[4:8]}-{d[8:]}",
                f"{d[:2]}-{d[2:]}"):
        assert found(txt, "driving_licence") == {d}, txt
    assert found(f"DL No XX{d[2:]}", "driving_licence") == set()                        # no such state
    assert found(f"DL No {d[:4]}2099{d[8:]}", "driving_licence") == set()               # year in the future
    got = found(f"DL No {d[:4]} {d[4:]}")
    assert "phone" not in got and "bank_account" not in got

    v = g_vehicle(r)
    for txt in (v, f"{v[:2]} {v[2:4]} {v[4:6]} {v[6:]}", f"{v[:2]}-{v[2:4]}-{v[4:6]}-{v[6:]}", f"{v[:6]} {v[6:]}"):
        assert found(f"seen {txt} at gate", "vehicle") == {v}, txt
    assert found(f"vehicle no. {v[:2]} {v[2:4]} {v[4:6]}{v[6:]}", "vehicle") == {v}     # odd spacing + context
    for bad in ("XX12AB1234", "MH12AB0000", "UP 12 MAY 2024", "MH 12 AB1234", "mh12ab1234"):
        assert found(f"seen {bad} at gate", "vehicle") == set(), bad
    assert found("new 22BH1234AA plate", "vehicle") == {"22BH1234AA"}
    assert found("new 22 BH 1234 AA plate", "vehicle") == {"22BH1234AA"}
    assert found("ref 19BH1234AA", "vehicle") == set()                                  # BH series began in 2021


def test_pincode_imei():
    assert found("Pune 411001", "pincode") == {"411001"}
    assert found("Tamil Nadu - 600 001", "pincode") == {"600001"}
    assert found("PIN Code: 560001", "pincode") == {"560001"}
    assert found("मुंबई 400001", "pincode") == {"400001"}
    for txt in ("ref 411001 closed", "Pune 001234", "Pune 291001", "amount 411001.50", "Pune 4110011"):
        assert found(txt, "pincode") == set(), txt
    r = random.Random(7)
    im = g_luhn(r, 15, "35")
    assert found(f"IMEI: {im}", "imei") == {im}
    assert found(f"IMEI\tModel\n{im}\tNX-12", "imei") == {im}                           # table: header context
    assert found(f"IMEI: {bad_check(im)}", "imei") == set()
    assert found(f"tracking {im}", "imei") == set()
    got = found(f"IMEI: {im}")
    assert "card" not in got and "phone" not in got


# ------------------------------------------------------------------ phones: one number = one entity
def test_indian_mobile_is_one_entity():
    m = "9876501234"
    text = (f"call {m}, +91 {m[:5]} {m[5:]}, +91-{m}, 0{m}, 91{m}, {m[:5]} {m[5:]}, 0091 {m[:5]} {m[5:]}, "
            f"(+91) {m}")
    e = ent(text, "phone")
    assert [x["value"] for x in e] == ["+91" + m] and e[0]["count"] >= 7
    assert norm_phone(m) == "+91" + m and norm_phone("0" + m) == "+91" + m
    assert norm_phone("07700900123") == "07700900123"          # UK mobile keeps its national form
    # 07... / 08... with trunk zero: Indian only when the document is otherwise Indian
    assert found("ph 08876501234", "phone") == {"08876501234"}
    assert found("ph 08876501234, office +91 22 4000 1234", "phone") >= {"+918876501234"}
    assert found("ph 07700900123, office +44 20 7946 0958 and +91 9876501234", "phone") >= {"07700900123"}
    assert norm_phone("5876501234") is None                    # Indian mobiles start 6-9
    assert found("+44 7700 900123 and (212) 555-0147", "phone") == {"+447700900123", "2125550147"}


def test_mask_helper():
    assert P.mask("aadhaar", "234567890124") == "XXXX XXXX 0124"
    assert P.mask("aadhaar_vid", "9123456789012346") == "XXXX XXXX XXXX 2346"
    assert P.mask("pan", "ABCPK1234F") == "ABCPK1234F"


# ------------------------------------------------------------------ measured precision / recall
FILLER = ["Invoice dated 2024-03-15 for Rs. 1,23,456.00 was raised.", "Order 100234567 shipped on 15/03/2024 12:30.",
          "Ref TXN8837261945 cleared; batch B-2024-00017.", "Total 45,000.00 INR, qty 1200, HS code 8413.91.",
          "Meeting at 10:30 on 2024-04-01 in room 4021.", "Tracking 1Z999AA10123456784 delivered.",
          "Serial SN-00998877 and model NX-12 Pro.", "Version 10.2.33.1 build 20240315.", "UTR 412345678901 received."]


def synthetic_cases(seed=11, n=60):
    """[(text, {(type, value)} expected)] - positives in varied formats and hard negatives, one per document."""
    r = random.Random(seed)
    out = []

    def doc(fragment, expected=()):
        lines = [r.choice(FILLER) for _ in range(r.randint(1, 3))]
        lines.insert(r.randint(0, len(lines)), fragment)
        out.append(("\n".join(lines), set(expected)))

    for _ in range(n):
        a = g_aadhaar(r)
        sp = f"{a[:4]} {a[4:8]} {a[8:]}"
        doc(r.choice([f"Aadhaar No: {sp}", f"Aadhaar: {a}", f"UID {a[:4]}-{a[4:8]}-{a[8:]}", f"ID proof {sp} attached",
                      f"आधार {sp}"]), [("aadhaar", a)])
        b = bad_check(a)
        doc(r.choice([f"Aadhaar No: {b[:4]} {b[4:8]} {b[8:]}", f"ref {a} posted", f"batch {b[:4]} {b[4:8]} {b[8:]}"]))
        v = g_vid(r)
        doc("VID: " + " ".join(v[i:i + 4] for i in range(0, 16, 4)), [("aadhaar_vid", v)])
        pan = g_pan(r)
        doc(r.choice([f"PAN: {pan}", f"PAN No. {pan}", f"Permanent Account Number {pan}", f"holder {pan} verified"]),
            [("pan", pan)])
        doc(r.choice([f"PAN: {pan[:3]}{r.choice('DEKMNQ')}{pan[4:]}", f"code {pan.lower()}", f"lot {pan}7"]))
        g = g_gstin(r)
        doc(r.choice([f"GSTIN: {g}", f"GST No {g}", f"supplier {g}"]), [("gstin", g), ("pan", g[2:12])])
        doc(f"GSTIN: {g[:-1]}{'0' if g[-1] != '0' else '1'}")
        i = g_ifsc(r)
        acct = str(r.randint(1, 9)) + "".join(r.choice(string.digits) for _ in range(r.randint(8, 15)))
        doc(r.choice([f"A/c No. {acct} IFSC {i}", f"Account Number: {acct}, IFSC Code: {i}",
                      f"Beneficiary a/c {acct} ({i})"]), [("bank_account", acct), ("ifsc", i)])
        doc(r.choice([f"order no {acct} dispatched", f"serial QQQQ0{r.randint(100000, 999999)}",
                      f"IFSC: {i[:4]}7{i[5:]}"]))
        u = "".join(r.choice(string.ascii_lowercase) for _ in range(r.randint(4, 9))) + r.choice(["", ".k", "99"])
        h = r.choice(["okaxis", "okhdfcbank", "ybl", "paytm", "oksbi", "upi", "ibl", "axl"])
        doc(r.choice([f"pay to {u}@{h}", f"UPI: {u}@{h}", f"received from {u}@{h} Rs 500"]), [("upi", f"{u}@{h}")])
        doc(r.choice([f"email {u}@gmail.com", f"login {u}@corp", f"write {u}@paytm.com"]))
        pp = r.choice("ABCDEFGHJKLMNPRSTUVWY") + str(r.randint(1, 9)) + f"{r.randint(0, 999999):06d}"
        doc(r.choice([f"Passport No. {pp}", f"Passport: {pp}", f"holder of passport {pp}"]), [("passport", pp)])
        doc(f"item {pp} restocked")
        ep = "".join(r.choice(U) for _ in range(3)) + f"{r.randint(0, 9999999):07d}"
        doc(r.choice([f"Voter ID: {ep}", f"EPIC No. {ep}"]), [("voter_id", ep)])
        doc(f"SKU {ep} x 4")
        d = g_dl(r)
        doc(r.choice([f"DL No. {d}", f"Driving Licence {d[:4]} {d[4:]}", f"licence {d[:2]}-{d[2:4]}-{d[4:8]}-{d[8:]}",
                      f"holds {d}"]), [("driving_licence", d)])
        doc(r.choice([f"DL No. ZZ{d[2:]}", f"DL No. {d[:4]}2091{d[8:]}"]))
        veh = g_vehicle(r)
        doc(r.choice([f"vehicle {veh}", f"car no. {veh[:2]} {veh[2:4]} {veh[4:6]} {veh[6:]}", f"truck {veh[:2]}-"
                      f"{veh[2:4]}-{veh[4:6]}-{veh[6:]}", f"spotted {veh} near gate"]), [("vehicle", veh)])
        doc(r.choice([f"part QX{veh[2:]}", f"due UP 12 MAY 2024", f"flight {veh[:2]}{veh[6:]}"]))
        m = g_mobile(r)
        doc(r.choice([f"Mobile: {m}", f"call +91 {m[:5]} {m[5:]}", f"ph 0{m} / +91 {m[:5]} {m[5:]}", f"WhatsApp +91-{m}", f"contact 91{m}"]),
            [("phone", "+91" + m)])
        pin = r.choice(["411001", "560001", "110001", "400001", "600001", "700001", "382010"])
        doc(r.choice([f"Pune {pin}", f"PIN Code: {pin}", f"Maharashtra - {pin}", f"Bengaluru, {pin}"]),
            [("pincode", pin)])
        doc(r.choice([f"token {pin} expires", f"amount {pin}.00"]))
        im = g_luhn(r, 15, r.choice(["35", "86", "49"]))
        doc(r.choice([f"IMEI: {im}", f"IMEI 1 {im}", f"handset imei {im}"]), [("imei", im)])
        doc(r.choice([f"IMEI: {bad_check(im)}", f"parcel {im} scanned"]))
        tan = "".join(r.choice(U) for _ in range(4)) + f"{r.randint(0, 99999):05d}" + r.choice(U)
        doc(f"TAN: {tan}", [("tan", tan)])
        cin = (r.choice("LU") + f"{r.randint(10000, 99999)}" + r.choice(["MH", "DL", "KA", "GJ"]) + str(r.randint(1950, 2024))
               + r.choice(["PTC", "PLC", "OPC"]) + f"{r.randint(0, 999999):06d}")
        doc(f"CIN {cin}", [("cin", cin)])
    return out


def evaluate(cases):
    """Per-type and overall (tp, fp, fn) over the identifier types (names are evaluated in test_names.py)."""
    types = set(P.TYPES) | {"phone"}
    stats = {}
    for text, expected in cases:
        got = {(e["type"], e["value"]) for e in extract_entities(text) if e["type"] in types}
        for t, _v in got & expected:
            stats.setdefault(t, [0, 0, 0])[0] += 1
        for t, _v in got - expected:
            stats.setdefault(t, [0, 0, 0])[1] += 1
        for t, _v in expected - got:
            stats.setdefault(t, [0, 0, 0])[2] += 1
    return stats


def test_measured_precision_recall(capsys):
    stats = evaluate(synthetic_cases())
    tp, fp, fn = (sum(v[i] for v in stats.values()) for i in range(3))
    with capsys.disabled():
        print(f"\n[pii] synthetic set: tp={tp} fp={fp} fn={fn} precision={tp / (tp + fp):.4f} recall={tp / (tp + fn):.4f}")
        for t, (a, b, c) in sorted(stats.items()):
            print(f"[pii]   {t:16} tp={a:4} fp={b:3} fn={c:3}")
    assert tp > 900
    assert tp / (tp + fp) >= 0.99, stats
    assert tp / (tp + fn) >= 0.97, stats
    for t, (a, b, c) in stats.items():
        assert a / max(1, a + b) >= 0.95, (t, a, b, c)


def test_no_false_positives_on_plain_business_text():
    text = "\n".join(FILLER * 5) + "\nThe quarterly report covers ports, vessels and customs clearance in detail."
    got = found(text)
    assert not (set(got) & set(P.TYPES)), got


def test_detection_is_fast_enough():
    r = random.Random(5)
    words = "the payment was sent to account holder at Pune branch regarding invoice from Mumbai please confirm".split()
    text = " ".join(r.choice(words) if r.random() > 0.05 else str(r.randint(10 ** 5, 10 ** 12)) for _ in range(200_000))
    t0 = time.perf_counter()
    P.detect(text)
    assert time.perf_counter() - t0 < 3.0          # ~1.2 MB of text; typically well under 0.3 s


# ------------------------------------------------------------------ feature API + re-scan
T0 = 1710000000.0


@pytest.fixture()
def pii_case(tmp_path):
    """A case whose stored text (fts_items) holds identifiers but whose entity tables are still empty/stale -
    exactly what an existing case looks like before the re-scan."""
    r = random.Random(21)
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "PII Test", examiner="DC Test")
    db = case.db
    ravi, sam = case.custodian_id("Ravi Mehta"), case.custodian_id("Sam Okoro")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) "
               "VALUES (1,'ev1','/x',?,?,'done')", (ravi, T0))
    a1, a2, pan, mob = g_aadhaar(r), g_aadhaar(r), g_pan(r, "P"), g_mobile(r)
    texts = {
        1: (ravi, "kyc.txt", f"KYC form\nName: Ramesh Kumar Yadav\nAadhaar No: {a1[:4]} {a1[4:8]} {a1[8:]}\nPAN: {pan}\n"
                             f"Mobile: {mob}\nAddress: 12 MG Road, Pune 411001"),
        2: (ravi, "pay.txt", f"Paid M/s Shree Ganesh Traders via UPI ramesh.k@okhdfcbank, A/c No. 50100123456789 "
                             f"IFSC HDFC0001234. Call +91 {mob[:5]} {mob[5:]}"),
        3: (sam, "note.txt", f"Aadhaar {a2} and again Aadhaar {a1}. Vehicle MH12AB1234."),
        4: (sam, "plain.txt", "Nothing of interest here, see invoice 2024-03-15."),
        5: (None, "empty.bin", ""),
    }
    for iid, (cust, name, text) in texts.items():
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, category, sha256, text_len) "
                   "VALUES (?,?,?,?,?,?,?,?,?)", (iid, 1, cust, f"ev1:/{name}", name, name.rsplit(".", 1)[-1], "Text",
                                                  f"{iid:064x}", len(text)))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (iid, name, text))
    # stale rows from an older extractor: a bare 10-digit phone, and a person that only exists in e-mail headers
    db.executemany("INSERT INTO entities(id, type, value, display) VALUES (?,?,?,?)",
                   [(1, "phone", mob, mob), (2, "person", "Header Only", "Header Only"),
                    (3, "email", "x@example.in", "x@example.in")])
    db.executemany("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)", [(1, 1, 1), (2, 4, 1), (3, 4, 2)])
    db.commit()
    case.close()
    return str(ws), case.id, {"a1": a1, "a2": a2, "pan": pan, "mob": mob}


def _wait(cl, cid, job_id):
    for _ in range(600):
        j = cl.get(f"/api/cases/{cid}/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _snapshot(ws, cid):
    import glob
    import os
    import sqlite3
    path = glob.glob(os.path.join(ws, "*.case", "case.db"))[0]
    con = sqlite3.connect(path)
    try:
        ents = con.execute("SELECT e.type, e.value, e.display, h.item_id, h.count FROM entity_hits h "
                           "JOIN entities e ON e.id = h.entity_id ORDER BY 1, 2, 4").fetchall()
        items = con.execute("SELECT id, vpath, name, sha256, text_len, meta FROM items ORDER BY id").fetchall()
        fts = con.execute("SELECT rowid, content FROM fts_items ORDER BY rowid").fetchall()
        audit = con.execute("SELECT action, actor, detail FROM audit ORDER BY id").fetchall()
        orphans = con.execute("SELECT type, value FROM entities WHERE id NOT IN (SELECT entity_id FROM entity_hits)"
                              ).fetchall()
    finally:
        con.close()
    return ents, items, fts, audit, orphans


def test_pii_api_and_rescan(pii_case):
    ws, cid, v = pii_case
    _e0, items0, fts0, _a0, _o0 = _snapshot(ws, cid)
    with TestClient(create_app(ws)) as cl:
        s = cl.get(f"/api/cases/{cid}/pii/summary").json()
        assert s["items_with_pii"] == 0 and s["types"] == [] and s["last_rescan"] is None and s["derived"] is True
        assert {t["type"] for t in s["all_types"]} >= {"aadhaar", "pan", "upi", "card", "iban"}

        r = cl.post(f"/api/cases/{cid}/pii/rescan", headers={"X-Examiner": "DC Test"})
        assert r.status_code == 200, r.text
        j = _wait(cl, cid, r.json()["job_id"])
        assert j["status"] == "done", j
        res = j["result"] if isinstance(j["result"], dict) else json.loads(j["result"])
        assert res["items"] == 5 and res["items_with_text"] == 4
        assert res["types"]["aadhaar"] == {"entities_before": 0, "hits_before": 0, "entities": 2, "hits": 3}

        s = cl.get(f"/api/cases/{cid}/pii/summary").json()
        by = {t["type"]: t for t in s["types"]}
        assert s["items_with_pii"] == 3 and s["last_rescan"]["actor"] == "DC Test"
        assert by["aadhaar"]["entities"] == 2 and by["aadhaar"]["items"] == 2 and by["aadhaar"]["sensitive"] is True
        assert "Verhoeff" in by["aadhaar"]["validation"]
        assert {"pan", "upi", "bank_account", "ifsc", "vehicle", "pincode"} <= set(by)
        cust = {c["custodian"]: c for c in s["by_custodian"]}
        assert cust["Ravi Mehta"]["items"] == 2 and cust["Sam Okoro"]["items"] == 1
        assert cust["Sam Okoro"]["types"] == {"aadhaar": 1, "vehicle": 1}

        p = cl.get(f"/api/cases/{cid}/pii/items", params={"type": "aadhaar"}).json()
        assert p["total"] == 2 and [x["item_id"] for x in p["items"]] == [3, 1]          # most identifiers first
        first = p["items"][0]
        assert first["vpath"] == "ev1:/note.txt" and first["sha256"] == f"{3:064x}" and first["custodian"] == "Sam Okoro"
        shown = json.dumps(p)
        assert v["a1"] not in shown and v["a2"] not in shown                              # masked everywhere
        assert {x["display"] for x in first["pii"]} == {"XXXX XXXX " + v["a1"][8:], "XXXX XXXX " + v["a2"][8:]}
        allp = cl.get(f"/api/cases/{cid}/pii/items", params={"custodian": "Ravi Mehta", "page_size": 1}).json()
        assert allp["total"] == 2 and len(allp["items"]) == 1
        assert cl.get(f"/api/cases/{cid}/pii/items", params={"type": "nope"}).status_code == 400

        # generic entity API serves the masked display and the new types
        ents = cl.get(f"/api/cases/{cid}/entities", params={"type": "aadhaar"}).json()
        assert ents["total"] == 2 and all(e["display"].startswith("XXXX XXXX ") for e in ents["items"])

        # insights
        ov = cl.get(f"/api/cases/{cid}/overview").json()
        titles = {i["title"]: i for i in ov["insights"]}
        assert titles["Aadhaar numbers found in 2 items"]["level"] == "alert"
        assert titles["Aadhaar numbers found in 2 items"]["action"] == {"view": "entities", "params": {"type": "aadhaar"}}
        assert "PAN numbers found in 1 item" in titles and "UPI IDs found in 1 item" in titles

        ents1, items1, fts1, audit1, orphans1 = _snapshot(ws, cid)
        assert items1 == items0 and fts1 == fts0                                          # evidence untouched
        got = {(t, val) for t, val, _d, _i, _c in ents1}
        assert ("phone", "+91" + v["mob"]) in got and ("phone", v["mob"]) not in got      # one number = one entity
        assert orphans1 == []                                                             # stale phone entity removed
        assert ("person", "Header Only") in got and ("email", "x@example.in") in got      # other sources kept
        assert ("person", "Ramesh Kumar Yadav") in got and ("org", "shree ganesh traders") in got
        assert ("place", "Pune") in got
        assert [a for a in audit1 if a[0] == "pii.rescan"][0][1] == "DC Test"

        # idempotent: a second run changes nothing but the audit trail
        j2 = _wait(cl, cid, cl.post(f"/api/cases/{cid}/pii/rescan").json()["job_id"])
        assert j2["status"] == "done"
        ents2, items2, fts2, audit2, orphans2 = _snapshot(ws, cid)
        assert ents2 == ents1 and items2 == items1 and fts2 == fts1 and orphans2 == orphans1
        assert len([a for a in audit2 if a[0] == "pii.rescan"]) == 2


def test_rescan_keeps_entities_referenced_elsewhere_and_refuses_during_ingest(pii_case):
    ws, cid, v = pii_case
    import glob
    import os
    import sqlite3
    path = glob.glob(os.path.join(ws, "*.case", "case.db"))[0]
    con = sqlite3.connect(path)
    with TestClient(create_app(ws)) as cl:
        con.execute("INSERT INTO jobs(kind, status) VALUES ('ingest', 'running')")
        con.commit()
        assert cl.post(f"/api/cases/{cid}/pii/rescan").status_code == 409
        con.execute("UPDATE jobs SET status = 'done'")
        con.commit()
        j = _wait(cl, cid, cl.post(f"/api/cases/{cid}/pii/rescan").json()["job_id"])
        assert j["status"] == "done"
    left = con.execute("SELECT COUNT(*) FROM entities WHERE type = 'phone' AND value = ?", (v["mob"],)).fetchone()[0]
    con.close()
    assert left == 0                                   # the stale, unreferenced phone entity was removed


def test_ingest_pipeline_carries_pii(tmp_path):
    """analyse() output (what ingest stores) includes the identifiers with confidence metadata."""
    from analyser.extract import AnalyseOptions, analyse, sniff
    r = random.Random(9)
    a = g_aadhaar(r)
    data = f"Shri Ramesh Kumar, Aadhaar No: {a[:4]} {a[4:8]} {a[8:]}, PAN ABCPK1234F, Mumbai 400001".encode()
    import io
    ti = sniff(data[:65536], "kyc.txt", lambda: io.BytesIO(data))
    an = analyse(lambda: io.BytesIO(data), "kyc.txt", len(data), ti, AnalyseOptions())
    by = {(e["type"], e["value"]): e for e in an.entities}
    assert by[("aadhaar", a)]["display"] == "XXXX XXXX " + a[8:]
    assert ("pan", "ABCPK1234F") in by and ("person", "Ramesh Kumar") in by and ("place", "Mumbai") in by
    assert ("pincode", "400001") in by
    json.dumps(an.entities)                            # picklable / JSON-able for the worker -> parent hand-over
