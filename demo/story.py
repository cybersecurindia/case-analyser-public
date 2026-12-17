"""Operation Silver Harbour - ENTIRELY FICTIONAL demo story data.

Every person, company, vessel, account, phone number and e-mail address in
this module is invented.  E-mail domains are reserved (.test / .example),
phone numbers come from reserved drama ranges, IBANs use invented bank
codes, card numbers are public test numbers, crypto addresses are derived
from hashes of fictional seed strings (nobody holds their keys).
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

# ---------------------------------------------------------------- helpers


def tz_for(dt: datetime) -> timezone:
    """UK local offset (GMT / BST 2024) without needing tzdata."""
    naive = dt.replace(tzinfo=None)
    if datetime(2024, 3, 31, 1) <= naive < datetime(2024, 10, 27, 1) or \
       datetime(2023, 3, 26, 1) <= naive < datetime(2023, 10, 29, 1) or \
       datetime(2022, 3, 27, 1) <= naive < datetime(2022, 10, 30, 1):
        return timezone(timedelta(hours=1))
    return timezone.utc


def local(s: str) -> datetime:
    """'2024-03-14 06:12' -> aware datetime in UK local time."""
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    dt = datetime.strptime(s, fmt)
    return dt.replace(tzinfo=tz_for(dt))


def iban(country: str, bban: str) -> str:
    """Build a checksum-valid IBAN (ISO 13616 mod-97) for an invented BBAN."""
    rearranged = bban + country + "00"
    digits = "".join(str(int(ch, 36)) for ch in rearranged)
    check = 98 - int(digits) % 97
    return f"{country}{check:02d}{bban}"


def iban_valid(value: str) -> bool:
    v = value.replace(" ", "").upper()
    r = v[4:] + v[:4]
    return int("".join(str(int(ch, 36)) for ch in r)) % 97 == 1


def iban_spaced(value: str) -> str:
    return " ".join(value[i:i + 4] for i in range(0, len(value), 4))


_ISO6346 = {}
_v = 10
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _v % 11 == 0:
        _v += 1
    _ISO6346[_c] = _v
    _v += 1


def container(owner: str, serial: str) -> str:
    """ISO 6346 container number with a correct check digit (owner+'U')."""
    code = owner + serial
    total = sum((_ISO6346[ch] if ch.isalpha() else int(ch)) * (2 ** i) for i, ch in enumerate(code))
    return f"{code}{total % 11 % 10}"


def luhn_ok(num: str) -> bool:
    d = [int(c) for c in num if c.isdigit()]
    s = 0
    for i, x in enumerate(reversed(d)):
        if i % 2:
            x *= 2
            if x > 9:
                x -= 9
        s += x
    return s % 10 == 0


_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def _b58check(payload: bytes) -> str:
    chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    raw = payload + chk
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _B58[r] + out
    pad = len(raw) - len(raw.lstrip(b"\0"))
    return "1" * pad + out


def fake_btc(seed: str) -> str:
    """Valid-format P2PKH address from the hash of a FICTIONAL seed string.
    No private key exists for it (hash160 of nothing)."""
    h160 = hashlib.new("sha256", ("DEMO-NOT-A-REAL-WALLET:" + seed).encode()).digest()[:20]
    return _b58check(b"\x00" + h160)


def fake_eth(seed: str) -> str:
    return "0x" + hashlib.sha256(("DEMO-NOT-A-REAL-WALLET:" + seed).encode()).hexdigest()[:40]


# ---------------------------------------------------------------- cast

PEOPLE = {
    "ravi":   dict(name="Ravi Mehta", email="ravi.mehta@meridianspares.test", phone="+44 7700 900311",
                   phone2="+91 99999 01234", org="Meridian Spares Trading LLP", title="Managing Director"),
    "laura":  dict(name="Laura Finch", email="laura.finch@northgatefreight.test", phone="+44 7700 900482",
                   org="Northgate Freight Ltd", title="Finance Controller"),
    "sam":    dict(name="Sam Okoro", email="sam.okoro@harbourline.test", phone="+44 7700 900517",
                   org="Harbourline Clearing Agents", title="Senior Clearance Agent"),
    "viktor": dict(name="Viktor Lang", email="v.lang@kestrelpharmachem.test", phone="+1 555-0147",
                   org="Kestrel Pharmachem FZE", title="Commercial Director"),
    "priya":  dict(name="Priya Nair", email="priya.nair@ledgerwise.test", phone="+91 99999 05678",
                   org="LedgerWise Accountants", title="Chartered Accountant"),
    "daniel": dict(name="Daniel Hart", email="daniel.hart@harthold.example", phone="+44 7700 900634",
                   org="Hart Holdings", title="Partner"),
    "tom":    dict(name="Tom Reyes", email="tom.reyes@northgatefreight.test", phone="+44 7700 900702",
                   org="Northgate Freight Ltd", title="Operations Coordinator"),
    "marco":  dict(name="Marco Bellini", email="marco.bellini@aurelialine.test", phone="+1 555-0163",
                   org="Aurelia Shipping Line", title="Port Agent"),
    "ana":    dict(name="Ana Kowalczyk", email="accounts@balticrotor.test", phone="+1 555-0188",
                   org="Baltic Rotor Components GmbH", title="Accounts"),
    "otc":    dict(name="CoinHarbour OTC Desk", email="desk@coinharbour.test", phone="+1 555-0199",
                   org="CoinHarbour OTC", title="OTC Desk"),
    "raju":   dict(name="Raju Yadav", email="", phone="+91 99999 07788", org="", title="Driver"),
    "gate":   dict(name="G", email="", phone="+44 7700 900999", org="", title=""),
    "helen":  dict(name="Helen Price", email="helen.price@northgatefreight.test", phone="+44 7700 900745",
                   org="Northgate Freight Ltd", title="Office Manager"),
}


def addr(key: str) -> str:
    p = PEOPLE[key]
    return f'{p["name"]} <{p["email"]}>'


# ---------------------------------------------------------------- money & things

IBAN_MERIDIAN = iban("GB", "TEST" + "400512" + "31926819")      # Meridian Spares (Thamesgate Commercial Bank)
IBAN_NORTHGATE = iban("GB", "TEST" + "401177" + "55019283")     # Northgate Freight
IBAN_BALTIC = iban("DE", "99988877" + "0123456789")             # Baltic Rotor Components GmbH (shell) - KEY
IBAN_KESTREL = iban("AE", "999" + "0001234567890123")           # Kestrel Pharmachem FZE
IBAN_HARBOURLINE = iban("GB", "TEST" + "402266" + "77310045")   # Sam's company
IBAN_SAM_PERSONAL = iban("GB", "TEST" + "403390" + "12004587")  # Sam personal

CARD_RAVI = "4111 1111 1111 1111"
CARD_LAURA = "5555 5555 5555 4444"
CARD_SAM = "4000 0566 5566 5556"

BTC_RAVI = fake_btc("ravi-cold-wallet")
BTC_DOCTOR = fake_btc("doctor-settlement")
BTC_OTC = fake_btc("otc-desk-hot")
ETH_RAVI = fake_eth("ravi-eth")
ETH_DOCTOR = fake_eth("doctor-eth")

IP_RAVI_HOME = "203.0.113.45"
IP_VPN = "198.51.100.23"
IP_OFFICE = "192.0.2.17"
IP_DUBAI = "203.0.113.200"

VESSEL = "MV Coral Duchess"
VESSEL2 = "MV Amber Tern"

C_TRIAL = container("KPCU", "300981")    # Jan trial
C_FEB = container("AULU", "402117")      # Feb
C_KEY = container("AULU", "518830")      # 13/14 March - inspection & release (spike)
C_KEY2 = container("AULU", "518847")     # second box same vessel
C_APR = container("NGFU", "220614")
C_MAY = container("AULU", "770412")      # 20 May - held at gate
C_LEGIT = [container("AULU", s) for s in ("100233", "100456", "113902", "120087", "131145", "145510",
                                          "150992", "161204", "176633", "188120")]

INV_BRC = ["BRC-2024-011", "BRC-2024-014", "BRC-2024-019", "BRC-2024-023"]
INV_MST = ["MST-INV-2024-0031", "MST-INV-2024-0047", "MST-INV-2024-0058"]
BOL_KEY = "AURL2403117"
BOL_MAY = "AURL2405208"

# Port / place coordinates (public places)
GPS = {
    "felixstowe_port": (51.9536, 1.3086, "Port of Felixstowe"),
    "felixstowe_gate": (51.9622, 1.3062, "Felixstowe dock gate"),
    "warehouse":       (51.9802, 1.2953, "Industrial estate near Felixstowe (Unit 7)"),
    "jebel_ali":       (25.0112, 55.0617, "Jebel Ali port"),
    "heathrow":        (51.4700, -0.4543, "Heathrow Airport"),
    "dubai_airport":   (25.2532, 55.3657, "Dubai International Airport"),
    "mumbai_gateway":  (18.9220, 72.8347, "Gateway of India, Mumbai"),
    "tilbury":         (51.4560, 0.3560, "Port of Tilbury"),
    "london_bridge":   (51.5079, -0.0877, "London Bridge"),
}

# ---------------------------------------------------------------- e-mail story
# Each thread: subject, list of messages.  message = dict(
#   at, frm, to, cc, body, att=[attachment keys], subject (optional override e.g. Fwd))
# Messages in a thread reply to the previous message unless "reply" index given.

SIG = {
    "ravi": "\n\nRegards,\nRavi Mehta\nManaging Director | Meridian Spares Trading LLP\n"
            "Unit 4, Orwell Business Park, Ipswich | +44 7700 900311\nwww.meridianspares.test",
    "laura": "\n\nKind regards,\nLaura Finch\nFinance Controller\nNorthgate Freight Ltd | +44 7700 900482",
    "sam": "\n\nSam Okoro\nSenior Clearance Agent | Harbourline Clearing Agents\nM: +44 7700 900517",
    "viktor": "\n\nV. Lang\nKestrel Pharmachem FZE | Jebel Ali Free Zone\nTel +1 555-0147",
    "marco": "\n\nMarco Bellini\nPort Agent - Aurelia Shipping Line\n+1 555-0163 | ops.aurelialine.test",
    "priya": "\n\nPriya Nair, CA\nLedgerWise Accountants | +91 99999 05678",
    "daniel": "\n\nDaniel Hart\nHart Holdings",
    "tom": "\n\nTom Reyes\nOperations | Northgate Freight Ltd",
    "ana": "\n\nAccounts Department\nBaltic Rotor Components GmbH",
    "otc": "\n\nCoinHarbour OTC Desk\nThis message is confidential.",
    "helen": "\n\nHelen Price\nOffice Manager, Northgate Freight Ltd",
}

STORY_THREADS = [
    dict(subject="Silver Harbour - first trial run", msgs=[
        dict(at="2024-01-08 10:14", frm="ravi", to=["viktor"], body=(
            "Viktor,\n\nGood to meet you in Jebel Ali. As discussed I propose we start the Silver Harbour "
            "route with a small trial run next week. Your spare parts packed inside the pump housings, 40 "
            "cartons max, declared as machine parts under HS 8413.91.\n\nNorthgate Freight will handle the "
            "forwarding and my contact at Harbourline will look after customs at Felixstowe. Payment as agreed: "
            "50% on loading, 50% after release, through the German company so nothing touches Meridian directly.")),
        dict(at="2024-01-09 07:42", frm="viktor", to=["ravi"], body=(
            "Ravi,\n\nAgreed. The doctor's quality is same as the last batch, blue gaskets 200 mg, sealed in "
            "foil, inside the housings. Container {C_TRIAL} is booked for loading Friday.\n\n"
            "Invoices will come from Baltic Rotor Components, account {IBAN_BALTIC_S}. Do not reference "
            "Kestrel anywhere in writing.")),
        dict(at="2024-01-09 09:05", frm="ravi", to=["viktor"], body=(
            "Understood. From now on we call the product spare parts only. Trial run reference SH-01.")),
    ]),
    dict(subject="New client onboarding - Meridian Spares Trading LLP", msgs=[
        dict(at="2024-01-15 11:20", frm="ravi", to=["laura"], body=(
            "Dear Laura,\n\nFurther to our call, please set Meridian Spares Trading LLP up as a client for "
            "regular sea freight from Jebel Ali to Felixstowe. Expected volume 2-3 x 40ft per month, "
            "industrial pump housings and spare parts.\n\nOur bank details: Thamesgate Commercial Bank, "
            "IBAN {IBAN_MERIDIAN_S}.")),
        dict(at="2024-01-15 15:02", frm="laura", to=["ravi"], cc=["tom"], att=["rate_card"], body=(
            "Dear Ravi,\n\nThank you - welcome aboard. Our 2024 rate card is attached. Tom Reyes will be your "
            "day-to-day operations contact. Invoices are payable to Northgate Freight Ltd, IBAN "
            "{IBAN_NORTHGATE_S}.")),
    ]),
    dict(subject="Clearance for {C_TRIAL} - machine parts", msgs=[
        dict(at="2024-01-22 08:31", frm="ravi", to=["sam", "laura"], body=(
            "Sam, Laura,\n\nTrial shipment SH-01 (the doctor's spare parts inside the housings), container {C_TRIAL}, arrives Felixstowe on the 24th. "
            "Commercial invoice and packing list to follow. Please make sure this one goes through green "
            "channel - it is important for the relationship with the supplier.")),
        dict(at="2024-01-22 10:12", frm="sam", to=["ravi"], cc=["laura"], body=(
            "Ravi,\n\nCustoms docs look OK. HS code 8413.91 (parts of pumps) is fine. I will lodge the "
            "entry myself. If anything is flagged I will speak to our friend at the gate.")),
        dict(at="2024-01-26 17:45", frm="ravi", to=["sam"], cc=["laura"], body=(
            "Thanks Sam - SH-01 released and collected. Smooth. Let's do the next one in February.")),
    ]),
    dict(subject="Invoice {INV0}", msgs=[
        dict(at="2024-02-02 06:58", frm="ana", to=["ravi"], att=["inv_brc_011"], body=(
            "Dear Customer,\n\nPlease find attached invoice {INV0} for rotor assemblies (lot 7). "
            "Payment to Baltic Rotor Components GmbH, IBAN {IBAN_BALTIC_S}, within 7 days.")),
        dict(at="2024-02-02 09:17", frm="ravi", to=["laura"], subject="Fwd: Invoice {INV0}", fwd=True,
             att=["inv_brc_011"], body=(
                 "Laura - please pay this from the usual account and book it as rotor assemblies for "
                 "the Silver Harbour project. Do not split it this time.")),
        dict(at="2024-02-02 12:40", frm="laura", to=["ravi"], subject="RE: Fwd: Invoice {INV0}", body=(
            "Paid today, EUR 48,600 to the DE account. Booked against SH-02 / {C_FEB}.")),
    ]),
    dict(subject="Investor update - Q1 2024 deck", msgs=[
        dict(at="2024-02-12 19:03", frm="ravi", to=["daniel"], att=["deck"], body=(
            "Daniel,\n\nAs promised, our Q1 investor deck is attached. Headline: revenue up 3x on the "
            "Jebel Ali corridor, gross margin far above the industry average.")),
        dict(at="2024-02-13 08:22", frm="daniel", to=["ravi"], body=(
            "Ravi, impressive numbers. Honestly a bit too impressive for pump parts - how is the margin "
            "on slide 6 possible? My accountant will ask.")),
        dict(at="2024-02-13 09:10", frm="ravi", to=["daniel"], body=(
            "The Silver Harbour corridor is where the real margin is. I can't put the detail in writing, "
            "let's discuss over dinner. Cash returns are guaranteed, that's all you need to know.")),
    ]),
    dict(subject="Audit pack Q4 2023", msgs=[
        dict(at="2024-02-26 14:11", frm="laura", to=["ravi"], att=["audit_zip"], body=(
            "Ravi,\n\nZipped audit pack for Q4 attached (notes + trial balance) as requested for your "
            "accountant. Please keep it internal.")),
        dict(at="2024-02-26 16:30", frm="ravi", to=["priya"], subject="Fwd: Audit pack Q4 2023", fwd=True,
             att=["audit_zip"], body="Priya ji, please see attached. हिसाब इसी के हिसाब से बनाना।"),
    ]),
    dict(subject="Supply Agreement - Meridian / Baltic Rotor (draft v2)", msgs=[
        dict(at="2024-02-19 10:02", frm="ravi", to=["laura"], att=["contract_v2"], body=(
            "Laura, draft v2 of the supply agreement attached. Please check the payment clause - "
            "we need the beneficiary to be the German entity.")),
        dict(at="2024-02-19 13:47", frm="laura", to=["ravi"], body=(
            "Clause 5 still shows the Meridian account and 30-day terms. If the money goes to Baltic Rotor "
            "it should say so, otherwise the bank will ask questions.")),
        dict(at="2024-02-20 09:15", frm="ravi", to=["laura"], att=["contract_v3"], body=(
            "Fixed in v3 - beneficiary is now Baltic Rotor {IBAN_BALTIC_S}, 7-day terms. Final.")),
    ]),
    dict(subject="{VESSEL} - ETA Felixstowe 13 March / B/L {BOL_KEY}", msgs=[
        dict(at="2024-03-04 12:00", frm="marco", to=["ravi", "laura"], att=["bol_key"], body=(
            "Dear all,\n\n{VESSEL} voyage 0324W departed Jebel Ali. ETA Felixstowe 13 March 2024 04:00. "
            "Bill of lading {BOL_KEY} attached covering containers {C_KEY} and {C_KEY2}.")),
        dict(at="2024-03-04 12:31", frm="ravi", to=["marco"], cc=["laura"], body="Received, thank you Marco."),
    ]),
    dict(subject="Container {C_KEY} - manifest", msgs=[
        dict(at="2024-03-11 09:12", frm="ravi", to=["laura", "sam"], att=["manifest_key"], body=(
            "Laura, Sam,\n\nManifest for {C_KEY} attached. Declared: 312 pump housings, 18,450 kg.\n"
            "Sam, please make sure the gate is handled - the doctor's spare parts are in rows 14-22, "
            "do not let them open those pallets. This is the big one (SH-04), 1.2 million units.")),
        dict(at="2024-03-11 11:48", frm="sam", to=["ravi"], cc=["laura"], body=(
            "Noted. Tea money for our friend as before, 4,000 cash. I'll collect it from Laura on Tuesday.")),
        dict(at="2024-03-11 12:05", frm="laura", to=["sam"], cc=["ravi"], body=(
            "Sam - cash will be ready Tuesday after 3pm, envelope in the usual place.")),
    ]),
    dict(subject="URGENT - {C_KEY} selected for inspection", msgs=[
        dict(at="2024-03-13 05:52", frm="sam", to=["ravi", "laura"], body=(
            "Ravi,\n\n{C_KEY} has been selected for a physical examination - scanner flagged density "
            "in the rear section. I'm at the port now.")),
        dict(at="2024-03-13 05:58", frm="ravi", to=["sam"], cc=["laura"], body="Call me now. Not on email."),
        dict(at="2024-03-13 07:20", frm="laura", to=["ravi"], body=(
            "Ravi, shall I hold the payment to Baltic Rotor ({INV2}) until this is sorted?")),
        dict(at="2024-03-13 07:24", frm="ravi", to=["laura"], body="Hold. Do not pay until cleared."),
        dict(at="2024-03-13 22:40", frm="sam", to=["ravi"], body=(
            "Spoke to G. Exam moved to the morning shift, he will do it himself. Need extra 2,000 cash.")),
    ]),
    dict(subject="RE: {C_KEY} - released", msgs=[
        dict(at="2024-03-14 06:18", frm="sam", to=["ravi"], cc=["laura"], att=["photo_container"], body=(
            "Released 06:10. Seals intact, exam signed off as 'machine parts - no discrepancy'. "
            "Truck leaving for Unit 7 now. Photo attached.")),
        dict(at="2024-03-14 06:40", frm="ravi", to=["sam"], cc=["laura"], body=(
            "Well done Sam. Bonus coming. Laura - pay Baltic Rotor today and pay Sam's consulting fee.")),
    ]),
    dict(subject="Payment run 15 March", msgs=[
        dict(at="2024-03-15 10:30", frm="laura", to=["ravi"], att=["inv_brc_019", "payrun_csv"], body=(
            "Ravi,\n\nPayment run done:\n - {INV2} EUR 212,400 to Baltic Rotor {IBAN_BALTIC_S}\n"
            " - Harbourline 'consulting' GBP 6,000 to {IBAN_HARBOURLINE_S}\n - Cash withdrawn GBP 9,500 x 2\n"
            "\nDetails in the attached CSV.")),
        dict(at="2024-03-15 10:52", frm="ravi", to=["laura"], body="Perfect. Silver Harbour is officially profitable."),
    ]),
    dict(subject="हिसाब - March", msgs=[
        dict(at="2024-03-18 20:15", frm="ravi", to=["priya"], body=(
            "Priya ji,\n\nमार्च का हिसाब भेज रहा हूँ। नकद (cash) लगभग 38,000 पाउंड है, इसे अलग खाते में मत "
            "दिखाना। Machine parts sales के रूप में बुक करना।\n\nShipment SH-04 पूरा हो गया।")),
        dict(at="2024-03-19 08:02", frm="priya", to=["ravi"], body=(
            "रवि जी,\n\nठीक है, मैं इसे trade receivables में डाल दूँगी। लेकिन इतना cash बार-बार जमा करना "
            "जोखिम भरा है - bank compliance सवाल पूछेगा। कृपया अगली बार invoice ज़रूर भेजें।")),
    ]),
    dict(subject="OTC purchase - 2.5 BTC settlement", msgs=[
        dict(at="2024-03-25 14:00", frm="ravi", to=["otc"], body=(
            "Hi,\n\nI'd like to buy 2.5 BTC against GBP cash, settlement to {BTC_RAVI}. "
            "Can you meet in London this week?")),
        dict(at="2024-03-25 16:21", frm="otc", to=["ravi"], body=(
            "Confirmed. 2.5 BTC at spot +4%, cash in person, Thursday. Coins will be sent to {BTC_RAVI} "
            "after count. Ref OTC-77812.")),
        dict(at="2024-03-28 18:05", frm="ravi", to=["otc"], body=(
            "Received, thanks. Please send the next 1.0 BTC directly to {BTC_DOCTOR} - that is my "
            "supplier's wallet. ETH leg to {ETH_DOCTOR}.")),
    ]),
    dict(subject="Bank queries - Thamesgate compliance", msgs=[
        dict(at="2024-04-05 11:12", frm="laura", to=["ravi"], body=(
            "Ravi, Thamesgate's compliance team called about the cash deposits (19 deposits of GBP 9,500 "
            "since January). They want to know the source of funds.")),
        dict(at="2024-04-05 11:30", frm="ravi", to=["laura"], body=(
            "Tell them it is trade receipts from walk-in customers for spare parts. Keep future deposits "
            "under 10k and spread across branches. Use the corporate card {CARD_RAVI} for expenses.")),
    ]),
    dict(subject="Next run - SH-05 on {VESSEL}", msgs=[
        dict(at="2024-04-22 09:40", frm="ravi", to=["laura", "sam"], body=(
            "Team,\n\nNext run SH-05: container {C_MAY} on {VESSEL}, ETA 20 May. Same arrangement. "
            "The doctor wants 30% upfront this time via BTC.")),
        dict(at="2024-04-22 10:02", frm="sam", to=["ravi"], cc=["laura"], body=(
            "OK. G is on leave mid-May though, I'll try the night shift.")),
    ]),
    dict(subject="Problem at the gate", msgs=[
        dict(at="2024-05-20 06:47", frm="sam", to=["ravi"], body=(
            "Ravi - {C_MAY} is held. Not our friend on duty. They brought dogs. I'm leaving.")),
        dict(at="2024-05-20 07:01", frm="ravi", to=["sam"], body=(
            "Delete the WhatsApp group now. Use Telegram only from here. Do not contact Laura by phone.")),
        dict(at="2024-05-21 08:15", frm="ravi", to=["laura"], subject="Fwd: Problem at the gate", fwd=True, body=(
            "Laura - see below. Archive the ledger in the encrypted file, password as discussed "
            "(the harbour one with the year). Remove all copies from the shared drive and the USB.")),
        dict(at="2024-05-21 16:52", frm="laura", to=["ravi"], subject="RE: Fwd: Problem at the gate", body=(
            "Done. Secure ledger saved in Finance/Private. The old backup archive uses the old password "
            "and honestly I don't remember it any more. The USB I could not find - is it at your house?")),
    ]),
    dict(subject="Withdrawal of investment", msgs=[
        dict(at="2024-06-03 09:00", frm="daniel", to=["ravi"], body=(
            "Ravi,\n\nGiven what I'm hearing about the port, I'm withdrawing. Please return my GBP 250,000 "
            "to Hart Holdings by the end of the month.")),
    ]),
]

# Messages that end up nested 4 levels deep (archive.zip -> backup.7z -> old_mail.zip -> .eml)
OLD_MAIL = [
    dict(at="2023-11-20 10:00", frm="viktor", to=["ravi"], subject="Samples - spare parts", att=["price_list"], body=(
        "Ravi,\n\nAs promised the price list for spare parts (blue gaskets). Samples will travel with the next "
        "pump consignment. The doctor guarantees 98% look-alike packaging.")),
    dict(at="2023-11-21 08:12", frm="ravi", to=["viktor"], subject="RE: Samples - spare parts", body=(
        "Samples received. Quality is good. Let's name the route Silver Harbour.")),
    dict(at="2023-12-04 15:30", frm="ravi", to=["sam"], subject="Coffee next week?", body=(
        "Sam, good to reconnect. I may have a regular clearance job for you - well paid, cash.")),
]

# ---------------------------------------------------------------- chats (Sam's phone)
# (datetime string, speaker key or name, text)

WA_RAVI = [
    ("2024-01-21 21:04", "ravi", "Sam bhai, trial box lands Wednesday. KPCU... number on email"),
    ("2024-01-21 21:06", "sam", "Saw it. HS 8413 fine"),
    ("2024-01-24 07:15", "sam", "Landed. Green channel 👍"),
    ("2024-01-24 07:16", "ravi", "Superb"),
    ("2024-01-26 18:02", "ravi", "Tea money with Laura. Collect Friday"),
    ("2024-02-14 12:30", "ravi", "Next spare parts shipment on AULU box, Feb 28"),
    ("2024-02-28 08:44", "sam", "Feb one cleared. No issues"),
    ("2024-03-10 20:11", "ravi", "Big one coming Wednesday. Coral Duchess"),
    ("2024-03-10 20:12", "ravi", f"Container {C_KEY}\nRows 14-22 are the doctor's\nDO NOT let them open those pallets"),
    ("2024-03-10 20:20", "sam", "Understood. Will need extra for G this time"),
    ("2024-03-11 12:30", "sam", "Need 4k for G. cash only"),
    ("2024-03-11 12:31", "ravi", "Laura will give"),
    ("2024-03-13 05:49", "sam", "Problem. Selected for exam"),
    ("2024-03-13 05:50", "ravi", "WHAT"),
    ("2024-03-13 05:50", "ravi", "Call me"),
    ("2024-03-13 05:51", "sam", "Missed voice call"),
    ("2024-03-13 06:10", "sam", "Scanner flagged density rear section. Rows 18-22"),
    ("2024-03-13 06:11", "ravi", "Talk to G. Whatever it costs"),
    ("2024-03-13 09:32", "sam", "G says he can move exam to morning shift tomorrow. He will do it himself"),
    ("2024-03-13 09:33", "ravi", "How much"),
    ("2024-03-13 09:35", "sam", "2 more. total 6"),
    ("2024-03-13 09:35", "ravi", "Done"),
    ("2024-03-13 14:02", "ravi", "Any news??"),
    ("2024-03-13 14:30", "sam", "Waiting. Box in the exam bay"),
    ("2024-03-13 19:44", "ravi", "Laura is panicking. Told her hold the payment"),
    ("2024-03-13 22:38", "sam", "Confirmed for 0530 tomorrow"),
    ("2024-03-14 05:31", "sam", "At the bay now"),
    ("2024-03-14 06:10", "sam", "RELEASED ✅"),
    ("2024-03-14 06:10", "sam", "Seals intact. Signed off machine parts no discrepancy"),
    ("2024-03-14 06:11", "ravi", "🙏🙏🙏 legend"),
    ("2024-03-14 06:15", "sam", "IMG-20240314-WA0003.jpg (file attached)"),
    ("2024-03-14 06:16", "sam", "Truck going to Unit 7. Raju driving"),
    ("2024-03-14 07:52", "sam", "At Unit 7. Unloading the spare parts first"),
    ("2024-03-14 08:30", "ravi", "Bonus coming. Laura pays your consulting today"),
    ("2024-03-15 11:02", "sam", f"Got the 6k. Next time pay to my personal {iban_spaced(IBAN_SAM_PERSONAL)}"),
    ("2024-04-22 09:50", "ravi", f"SH-05 {C_MAY} 20 May. Same plan"),
    ("2024-04-22 09:51", "sam", "G on leave mid May. Risky"),
    ("2024-04-22 09:55", "ravi", "Doctor won't wait. Make it work"),
    ("2024-05-20 06:41", "sam", "Held. Dogs. Not G"),
    ("2024-05-20 06:42", "ravi", "Leave now"),
    ("2024-05-20 06:58", "ravi", "Delete this chat and the group. Telegram only"),
    ("2024-05-20 07:00", "sam", "<Media omitted>"),
]

WA_LAURA = [
    ("2024-03-12 15:05", "laura", "Envelope ready, usual place. 4"),
    ("2024-03-12 16:40", "sam", "Collected thanks"),
    ("2024-03-14 07:10", "laura", "Ravi says pay you today. Which account?"),
    ("2024-03-14 07:12", "sam", f"Company one please {iban_spaced(IBAN_HARBOURLINE)}\nRef: consulting"),
    ("2024-03-14 07:30", "laura", f"Ravi says your bonus goes via the German company this time, they will send from {iban_spaced(IBAN_BALTIC)} ref 'technical services'. Don't ask 🙄"),
    ("2024-03-14 07:31", "sam", "Fine by me"),
    ("2024-03-14 07:40", "laura", f"And use this prepaid card for G's expenses, not your own: {CARD_SAM} exp 08/26"),
    ("2024-04-05 18:20", "laura", "Bank is asking about the cash. Keep it under 10k each time pls"),
    ("2024-05-20 08:05", "laura", "What happened?? Ravi not answering"),
    ("2024-05-20 08:30", "sam", "Can't talk. Check Telegram"),
]

WA_RAJU = [
    ("2024-03-13 21:00", "sam", "Raju bhai kal subah 6 baje gate pe gaadi ready rakhna"),
    ("2024-03-13 21:02", "raju", "ठीक है भाई, गाड़ी 6 बजे गेट पर होगी"),
    ("2024-03-13 21:03", "raju", "माल कितना है? पूरा कंटेनर?"),
    ("2024-03-13 21:05", "sam", "Pura container. Unit 7 jaana hai. Kisi ko kuch mat batana"),
    ("2024-03-14 06:12", "sam", "Release ho gaya. Aa jao"),
    ("2024-03-14 06:13", "raju", "आ रहा हूँ। 10 मिनट"),
    ("2024-03-14 08:01", "raju", "माल उतार दिया। स्पेयर पार्ट्स वाले डिब्बे अलग रखे हैं"),
    ("2024-03-14 08:02", "sam", "Shabash. Paisa Laura madam se milega"),
    ("2024-03-14 08:04", "raju", "पैसा नकद चाहिए भाई, बैंक में नहीं"),
    ("2024-05-20 07:10", "sam", "Aaj mat aana. Gaadi wapas le jao"),
    ("2024-05-20 07:11", "raju", "क्या हुआ? कस्टम वाले?"),
    ("2024-05-20 07:12", "sam", "Haan. Phone band rakho"),
]

# iOS group chat (exported _chat.txt)
WA_GROUP = [
    ("2024-02-01 09:00:12", "ravi", "Welcome to Harbour Team 🚢"),
    ("2024-02-01 09:01:40", "viktor", "Hello all. The doctor sends regards"),
    ("2024-02-01 09:03:05", "laura", "Hi everyone"),
    ("2024-02-28 08:45:30", "sam", f"{C_FEB} cleared ✅"),
    ("2024-03-04 12:05:00", "ravi", f"Coral Duchess left Jebel Ali. Our boxes: {C_KEY} + {C_KEY2}"),
    ("2024-03-04 12:06:22", "viktor", "Spare parts loaded rows 14-22. 1.2M units\nPacked in foil inside housings\nSame as SH-02"),
    ("2024-03-11 09:20:00", "ravi", "Manifest sent by email. Sam handles the gate"),
    ("2024-03-13 06:00:01", "sam", "Exam selected. Stay calm, working on it"),
    ("2024-03-13 06:02:47", "viktor", "If the spare parts are found we never spoke"),
    ("2024-03-13 07:22:15", "laura", "Holding Baltic payment"),
    ("2024-03-14 06:11:03", "sam", "RELEASED"),
    ("2024-03-14 06:15:40", "sam", "<attached: 00000021-PHOTO-2024-03-14-06-15-12.jpg>"),
    ("2024-03-14 06:20:09", "viktor", f"Excellent. Pay balance to the German account {iban_spaced(IBAN_BALTIC)}"),
    ("2024-03-14 06:22:30", "laura", "Will do today"),
    ("2024-03-14 09:00:00", "ravi", "Drinks on me. Silver Harbour works 🥂"),
    ("2024-04-22 09:45:10", "ravi", f"SH-05 → {C_MAY}, ETA 20 May"),
    ("2024-04-22 10:10:44", "viktor", f"30% upfront in BTC please: {BTC_DOCTOR}"),
    ("2024-05-20 06:59:59", "ravi", "Everyone leave this group and delete it. Telegram."),
]

TELEGRAM_DOC = [
    ("2024-05-20 07:30:00", "viktor", "Saw the news. Is the box lost?"),
    ("2024-05-20 07:31:12", "sam", "Held. Dogs. I left before they opened"),
    ("2024-05-20 07:33:40", "viktor", "The doctor is not happy. Who talked?"),
    ("2024-05-20 07:35:02", "sam", "Nobody. G was on leave"),
    ("2024-05-21 10:00:00", "viktor", f"Your share for March: 0.35 BTC sent from {BTC_DOCTOR} to your wallet. Confirm"),
    ("2024-05-21 10:12:30", "sam", "Confirmed. Thanks"),
    ("2024-05-22 22:15:00", "viktor", "Silver Harbour is paused. Next route goes via Tilbury in July. Same code words"),
    ("2024-05-22 22:16:31", "sam", "Understood. Deleting everything"),
    ("2024-05-30 13:40:00", "viktor", f"For July, Ravi pays ETH to {ETH_DOCTOR}. You get cash from Laura"),
    ("2024-06-01 09:00:00", "sam", "Ok"),
]
