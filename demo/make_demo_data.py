"""Generate the ENTIRELY FICTIONAL "Operation Silver Harbour" demo dataset.

Usage:
    python -m analyser demo-data --out ./demo_data [--scale N]
    python -m demo.make_demo_data --out ./demo_data [--scale N]

Produces four evidence folders as they would be handed over after a seizure
(logical exports only) plus README_DEMO.txt.  Deterministic (fixed seed).
--scale N (N > 1) adds ~2,000 filler files per extra unit, dated 2022-2023,
so the 2024 story / timeline is unchanged.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import random
import re
import shutil
import tarfile
import time
from datetime import datetime, timedelta

from . import builders as B
from . import story as S
from .story import PEOPLE, local, iban_spaced

SEED = 20240314
TOP = ["Custodian_A_Ravi_Mehta", "Custodian_B_Laura_Finch", "Phone_Extraction_Sam_Okoro", "Seized_USB_Drive"]

FMT = dict(
    C_TRIAL=S.C_TRIAL, C_FEB=S.C_FEB, C_KEY=S.C_KEY, C_KEY2=S.C_KEY2, C_APR=S.C_APR, C_MAY=S.C_MAY,
    IBAN_BALTIC_S=iban_spaced(S.IBAN_BALTIC), IBAN_MERIDIAN_S=iban_spaced(S.IBAN_MERIDIAN),
    IBAN_NORTHGATE_S=iban_spaced(S.IBAN_NORTHGATE), IBAN_HARBOURLINE_S=iban_spaced(S.IBAN_HARBOURLINE),
    INV0=S.INV_BRC[0], INV2=S.INV_BRC[2], VESSEL=S.VESSEL, BOL_KEY=S.BOL_KEY,
    BTC_RAVI=S.BTC_RAVI, BTC_DOCTOR=S.BTC_DOCTOR, ETH_DOCTOR=S.ETH_DOCTOR, CARD_RAVI=S.CARD_RAVI,
)

MIME = {
    ".pdf": "application/pdf", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".jpg": "image/jpeg", ".zip": "application/zip", ".csv": "text/csv", ".txt": "text/plain",
}


def f(s: str) -> str:
    return s.format_map(FMT)


def safe_name(s: str, n: int = 80) -> str:
    s = re.sub(r'[\\/:*?"<>|]', "-", s)
    return s[:n].strip()


class Gen:
    def __init__(self, out: str, scale: int):
        self.out = out
        self.scale = max(1, int(scale))
        self.rng = random.Random(SEED)
        self.att: dict[str, tuple[str, bytes, datetime]] = {}
        self.photos: dict[str, bytes] = {}
        self.ravi_eml: dict[str, bytes] = {}      # relative path -> bytes
        self.laura_msgs: list[tuple[bytes, str, datetime]] = []
        self.story_eml: dict[str, tuple[str, bytes]] = {}  # tag -> (filename, bytes)

    # ------------------------------------------------------------ paths
    def p(self, *parts) -> str:
        return os.path.join(self.out, *parts)

    def put(self, rel: str, data: bytes, when: datetime | None = None):
        return B.write(self.p(*rel.split("/")), data, when)

    # ------------------------------------------------------------ attachments / documents
    def build_documents(self):
        ravi, laura, viktor = PEOPLE["ravi"]["name"], PEOPLE["laura"]["name"], PEOPLE["viktor"]["name"]

        def invoice_pdf(no, when, items, title="INVOICE"):
            rows = [(d, q, f"{p:,.2f}", f"{q * p:,.2f}") for d, q, p in items]
            total = sum(q * p for _, q, p in items)
            return B.pdf_document(
                f"{title} {no}", PEOPLE["ana"]["name"], when, [
                    ("kv", [("Seller", "Baltic Rotor Components GmbH, Industriestrasse 14, 20457 Hamburg (fictional)"),
                            ("Buyer", "Meridian Spares Trading LLP, Unit 4, Orwell Business Park, Ipswich"),
                            ("Invoice no.", no), ("Invoice date", when.strftime("%d.%m.%Y")),
                            ("Project ref", "Silver Harbour / pump overhaul programme")]),
                    ("table", ["Description", "Qty", "Unit EUR", "Amount EUR"], rows, [95, 20, 35, 40]),
                    ("kv", [("TOTAL EUR", f"{total:,.2f}"), ("Payment terms", "7 days net"),
                            ("Bank", "Hansekontor Privatbank (fictional)"), ("IBAN", iban_spaced(S.IBAN_BALTIC)),
                            ("BIC", "HKPBDETEST")]),
                    ("p", "VAT reverse charge - intra-community supply. Goods: rotor assemblies and spare parts "
                          "for industrial pumps. Thank you for your business."),
                ], creator="InvoiceDesk 2.1")

        A = self.att
        A["inv_brc_011"] = (f"{S.INV_BRC[0]}.pdf", invoice_pdf(S.INV_BRC[0], local("2024-02-01 16:00"),
                            [("Rotor assembly RA-150 (lot 7)", 120, 310.0), ("Spare parts kit SPK-2", 60, 190.0)]),
                            local("2024-02-02 06:58"))
        A["inv_brc_014"] = (f"{S.INV_BRC[1]}.pdf", invoice_pdf(S.INV_BRC[1], local("2024-02-27 10:00"),
                            [("Rotor assembly RA-150 (lot 9)", 140, 310.0), ("Spare parts kit SPK-2", 90, 190.0)]),
                            local("2024-02-27 10:00"))
        A["inv_brc_019"] = (f"{S.INV_BRC[2]}.pdf", invoice_pdf(S.INV_BRC[2], local("2024-03-12 09:00"),
                            [("Rotor assembly RA-200 (lot 12)", 400, 360.0), ("Spare parts kit SPK-4", 300, 228.0)]),
                            local("2024-03-15 10:30"))
        A["inv_brc_023"] = (f"{S.INV_BRC[3]}.pdf", invoice_pdf(S.INV_BRC[3], local("2024-04-24 09:00"),
                            [("Rotor assembly RA-200 (lot 15)", 220, 360.0)]), local("2024-04-24 09:00"))

        A["bol_key"] = (f"BL_{S.BOL_KEY}.pdf", B.pdf_document(
            f"BILL OF LADING {S.BOL_KEY}", PEOPLE["marco"]["name"], local("2024-03-03 18:00"), [
                ("kv", [("Carrier", "Aurelia Shipping Line (fictional)"), ("Vessel / Voyage", f"{S.VESSEL} / 0324W"),
                        ("Shipper", "Kestrel Pharmachem FZE, Jebel Ali Free Zone"),
                        ("Consignee", "Meridian Spares Trading LLP, Ipswich, UK"),
                        ("Notify party", "Northgate Freight Ltd, Felixstowe"),
                        ("Port of loading", "Jebel Ali, AE"), ("Port of discharge", "Felixstowe, GB"),
                        ("Freight", "Prepaid"), ("Date of issue", "03 March 2024")]),
                ("table", ["Container", "Seal", "Packages", "Description", "Gross kg"],
                 [(S.C_KEY, "AL772031", "312 cases", "PUMP HOUSINGS AND SPARE PARTS", "18,450"),
                  (S.C_KEY2, "AL772032", "290 cases", "PUMP HOUSINGS", "17,960")], [40, 25, 25, 65, 25]),
                ("p", "HS code 8413.91 - parts of pumps. Shipper's load, stow and count. Said to contain."),
            ], creator="AureliaDocs"), local("2024-03-04 12:00"))

        A["bol_may"] = (f"BL_{S.BOL_MAY}.pdf", B.pdf_document(
            f"BILL OF LADING {S.BOL_MAY}", PEOPLE["marco"]["name"], local("2024-05-02 11:00"), [
                ("kv", [("Vessel / Voyage", f"{S.VESSEL} / 0524W"), ("Shipper", "Kestrel Pharmachem FZE, Jebel Ali Free Zone"),
                        ("Consignee", "Meridian Spares Trading LLP"), ("Port of discharge", "Felixstowe, GB")]),
                ("table", ["Container", "Seal", "Packages", "Description", "Gross kg"],
                 [(S.C_MAY, "AL790118", "280 cases", "PUMP HOUSINGS AND SPARE PARTS", "16,880")], [40, 25, 25, 65, 25]),
                ("p", "Shipper's load, stow and count. Original to be surrendered at destination."),
            ], creator="AureliaDocs"), local("2024-05-02 11:00"))

        A["price_list"] = ("Kestrel_price_list_Q4-2023.pdf", B.pdf_document(
            "Price list - spare parts (confidential)", viktor, local("2023-11-19 12:00"), [
                ("p", "For R.M. only. Prices per 1,000 units ex Jebel Ali. Packed in foil inside pump housings."),
                ("table", ["Item", "Code", "Per 1,000 (USD)", "MOQ"],
                 [("Blue gaskets 200", "BG-200", "95", "100k"), ("Blue gaskets 100", "BG-100", "70", "100k"),
                  ("White seals 50", "WS-50", "60", "250k"), ("Spare parts - mixed", "SP-MIX", "80", "500k")],
                 [60, 30, 45, 30]),
                ("p", "The doctor guarantees look-alike packaging and blister foil. Payment 50/50 via Baltic Rotor."),
            ], creator="Kestrel ERP"), local("2023-11-20 10:00"))

        self.att["rate_card"] = ("Northgate_Rate_Card_2024.xlsx", B.xlsx_document(laura, local("2024-01-10 09:00"), [
            ("Sea freight", ["Lane", "Container", "Rate GBP", "Transit days", "Valid to"],
             [["Jebel Ali - Felixstowe", "40HC", 2450, 21, "2024-06-30"], ["Jebel Ali - Felixstowe", "20GP", 1650, 21, "2024-06-30"],
              ["Nhava Sheva - Felixstowe", "40HC", 2600, 24, "2024-06-30"], ["Jebel Ali - Tilbury", "40HC", 2550, 22, "2024-06-30"]]),
            ("Customs & handling", ["Service", "Rate GBP"],
             [["Customs entry", 85], ["Physical exam attendance", 180], ["Haulage Felixstowe - Ipswich", 395], ["Storage per day", 35]]),
        ], title="Northgate Freight rate card 2024"), local("2024-01-15 15:02"))

        deck = B.pptx_document(ravi, local("2024-02-10 22:15"), "Meridian Spares - Growth Plan 2024", [
            ("Who we are", ["Industrial pump spares importer, est. 2019", "Warehouse: Unit 7, Felixstowe",
                            "Key corridor: Jebel Ali - Felixstowe"], ""),
            ("2023 results", ["Revenue GBP 1.9m", "Gross margin 22%", "12 active B2B customers"], ""),
            ("2024 plan", ["Revenue target GBP 6.5m", "2-3 containers per month", "New supplier partnership (UAE)"],
             "Silver Harbour corridor carries most of the upside - do not show details."),
            ("Margin bridge", ["Standard parts: 22%", "Silver Harbour corridor: 640%", "Blended: 210%"],
             "Daniel will ask about slide 6. Say premium OEM-equivalent parts."),
            ("Investment ask", ["GBP 250,000 working capital", "Quarterly cash returns", "Exit 2026"], ""),
            ("Contacts", ["Ravi Mehta - ravi.mehta@meridianspares.test - +44 7700 900311"], ""),
        ])
        self.att["deck"] = ("Meridian_Investor_Deck_Q1_2024.pptx", deck, local("2024-02-12 19:03"))

        base = [
            "# 1. Parties",
            "This Supply Agreement is made between Baltic Rotor Components GmbH, Hamburg (the Supplier) and "
            "Meridian Spares Trading LLP, Ipswich (the Buyer).",
            "# 2. Products",
            "The Supplier shall supply rotor assemblies, pump housings and associated spare parts as specified in "
            "purchase orders issued by the Buyer from time to time.",
            "# 3. Delivery",
            "Delivery CFR Felixstowe. Goods shall be shipped from Jebel Ali in 40ft containers. Risk passes on loading.",
            "# 4. Quality",
            "Products shall conform to the specifications agreed in writing. The Buyer may inspect goods at the "
            "Supplier's nominated warehouse prior to shipment.",
            "# 5. Price and payment",
            "PAYMENT_CLAUSE",
            "# 6. Confidentiality",
            "Each party shall keep the terms of this Agreement and all information relating to the project known as "
            "Silver Harbour strictly confidential.",
            "# 7. Term and termination",
            "This Agreement shall commence on the date of signature and continue for an initial period of twenty-four "
            "months. Either party may terminate this Agreement by giving not less than ninety days written notice to "
            "the other party. Either party may terminate immediately if the other party commits a material breach "
            "which is not remedied within thirty days of written notice, or becomes insolvent.",
            "# 8. Liability",
            "Neither party shall be liable for any indirect or consequential loss. The Supplier's total liability under "
            "this Agreement shall not exceed the price paid for the products giving rise to the claim. Nothing in this "
            "Agreement limits liability for death or personal injury caused by negligence or for fraud.",
            "# 9. Force majeure",
            "Neither party shall be in breach of this Agreement if delay or failure in performance results from events "
            "beyond its reasonable control, including port congestion, strikes, embargoes, acts of authorities, "
            "epidemics, war, fire or flood, provided that the affected party notifies the other party promptly.",
            "# 10. Notices",
            "Notices shall be in writing and delivered by hand, by courier or by e-mail to the addresses set out above "
            "or to such other address as a party may notify. E-mail notices are deemed received on the next business day.",
            "# 11. Entire agreement",
            "This Agreement constitutes the entire agreement between the parties and supersedes all previous "
            "agreements, understandings and arrangements relating to its subject matter. No variation shall be "
            "effective unless in writing and signed by both parties.",
            "# 12. Governing law",
            "This Agreement is governed by the laws of England and Wales.",
            "Signed for the Supplier: A. Kowalczyk          Signed for the Buyer: R. Mehta",
            "# Schedule 1 - Product specifications",
        ]
        srng = random.Random(SEED + 7)
        for i in range(1, 61):
            base.append(f"Item {i:02d}: {srng.choice(['Rotor assembly', 'Pump housing', 'Impeller', 'Shaft sleeve', 'Wear ring', 'Bearing housing'])} "
                        f"type {srng.choice(['RA', 'PH', 'IM', 'SS', 'WR', 'BH'])}-{srng.randint(100, 400)}, material "
                        f"{srng.choice(['cast iron GG25', 'stainless 316', 'bronze CuSn10', 'duplex 1.4462'])}, nominal size "
                        f"{srng.randint(40, 300)} mm, tolerance class {srng.choice(['IT6', 'IT7', 'IT8'])}, packed "
                        f"{srng.choice(['in wooden crates', 'on pallets', 'in cartons'])} of {srng.randint(4, 40)} units.")
        base += ["# Schedule 2 - Quality procedure",
                 "Each consignment shall be accompanied by a certificate of conformity, a packing list and a commercial "
                 "invoice. The Buyer shall inspect the goods within ten business days of delivery to its warehouse and "
                 "notify the Supplier of any visible defect. Latent defects shall be notified within six months. "
                 "Rejected goods shall be held at the Supplier's risk pending collection or credit."]
        clauses = {
            1: f"Prices as per the price list. Payment within 30 days to the Buyer's nominated account "
               f"IBAN {iban_spaced(S.IBAN_MERIDIAN)}.",
            2: f"Prices as per the price list. Payment within 30 days to Meridian Spares Trading LLP, "
               f"IBAN {iban_spaced(S.IBAN_MERIDIAN)}. 50% on loading, 50% after customs release.",
            3: f"Prices as per the price list. Payment within 7 days to the Supplier, Baltic Rotor Components GmbH, "
               f"IBAN {iban_spaced(S.IBAN_BALTIC)}. 50% on loading, 50% after customs release at Felixstowe. "
               f"No payment shall reference any third party.",
        }
        for v, when in ((1, "2024-02-14 17:20"), (2, "2024-02-19 09:50"), (3, "2024-02-20 09:05")):
            paras = [clauses[v] if x == "PAYMENT_CLAUSE" else x for x in base]
            if v >= 2:
                paras.insert(9, "Packaging: spare parts shall be packed inside pump housings, sealed, and shall not be "
                                "listed separately on the packing list.")
            self.att[f"contract_v{v}"] = (f"Supply_Agreement_Meridian_BalticRotor_v{v}.docx",
                                          B.docx_document(f"Supply Agreement (draft v{v})", ravi, local("2024-02-14 17:00"), paras,
                                                          last_modified_by=ravi if v != 2 else laura, modified=local(when)),
                                          local(when))

        mrows = []
        for i in range(1, 31):
            row = 14 + (i - 1) // 4 if i > 4 else i
            desc = "Pump housing PH-200" if not (14 <= row <= 22) else "Pump housing PH-200 (SP)"
            mrows.append([i, S.C_KEY, row, desc, 10 if i % 3 else 12, round(590 + self.rng.random() * 40, 1), "8413.91"])
        self.att["manifest_key"] = (f"Manifest_{S.C_KEY}.xlsx", B.xlsx_document(ravi, local("2024-03-10 21:30"), [
            ("Manifest", ["Line", "Container", "Row", "Description", "Cases", "Gross kg", "HS code"], mrows),
            ("Summary", ["Field", "Value"], [["Vessel", S.VESSEL], ["B/L", S.BOL_KEY], ["Declared value GBP", 148200],
                                            ["Total cases", 312], ["Note", "rows 14-22 do not open"]]),
        ], title=f"Manifest {S.C_KEY}"), local("2024-03-11 09:12"))

        notes = B.docx_document("Audit notes Q4 2023", laura, local("2024-02-23 11:00"), [
            "Cash receipts in Q4 2023 total GBP 212,000, of which GBP 171,000 were cash deposits under GBP 10,000.",
            "Supplier Baltic Rotor Components has no website and no VAT registration on file - to be obtained.",
            "Recommend documenting the Silver Harbour project margins separately.",
        ])
        tb = B.xlsx_document(laura, local("2024-02-23 11:30"), [("Trial balance", ["Account", "Debit", "Credit"],
                             [["Sales - parts", "", 1904000], ["Purchases - Baltic Rotor", 611000, ""], ["Cash at bank", 402000, ""],
                              ["Director loan - R. Mehta", "", 120000], ["Consulting - Harbourline", 41000, ""]])])
        self.att["audit_zip"] = ("Audit_Pack_Q4_2023.zip", B.zip_bytes([("Audit_Notes_Q4_2023.docx", notes),
                                                                       ("Trial_Balance_Q4_2023.xlsx", tb)]),
                                 local("2024-02-26 14:11"))

        payrun = io.StringIO()
        w = csv.writer(payrun)
        w.writerow(["Date", "Beneficiary", "IBAN", "Currency", "Amount", "Reference"])
        w.writerow(["2024-03-15", "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "EUR", "212400.00", S.INV_BRC[2]])
        w.writerow(["2024-03-15", "Harbourline Clearing Agents", S.IBAN_HARBOURLINE, "GBP", "6000.00", "Consulting March"])
        w.writerow(["2024-03-15", "CASH", "", "GBP", "9500.00", "Petty cash - branch 0412"])
        w.writerow(["2024-03-15", "CASH", "", "GBP", "9500.00", "Petty cash - branch 0377"])
        self.att["payrun_csv"] = ("Payment_Run_15Mar2024.csv", payrun.getvalue().encode(), local("2024-03-15 10:20"))

        # Photos (phone camera) ------------------------------------------------
        self.att["photo_container"] = ("IMG_20240314_061512.jpg", self.photo("container", S.C_KEY, "2024-03-14 06:15:12",
                                       "felixstowe_gate", "sam"), local("2024-03-14 06:15:12"))

    def photo(self, kind, label, when, place, owner, w=3264, h=2448):
        make, model = {"sam": ("Nexum", "NX-12 Pro"), "ravi": ("Orbis", "Orbis S9 Ultra")}[owner]
        lat, lon, _ = S.GPS[place] if place else (None, None, None)
        # small, deterministic jitter so GPS looks like a phone fix
        jit = (self.rng.random() - 0.5) * 0.0008
        img = B.scene_image(self.rng, kind, w, h, label)
        return B.jpeg_with_exif(img, local(when), make, model, (lat + jit, lon - jit) if place else None,
                                software=f"{model} camera 4.1")

    # ------------------------------------------------------------ e-mail
    def msgid(self, tag: str, frm_key: str) -> str:
        dom = PEOPLE[frm_key]["email"].split("@")[1]
        h = hashlib.sha1(f"{SEED}:{tag}".encode()).hexdigest()
        return f"<{h[:16].upper()}.{h[16:24]}@{dom}>"

    def mailer(self, k):
        return {"ravi": "Microsoft Outlook 16.0", "laura": "Microsoft Outlook 16.0", "sam": "Nexum Mail 7.2",
                "viktor": "Roundcube Webmail/1.6", "otc": "Proton-like Mailer 3", "priya": "Microsoft Outlook 16.0"}.get(
            k, "Microsoft Outlook 16.0")

    def emit(self, tag: str, frm: str, to: list[str], cc: list[str], subject: str, body: str, when: datetime,
             in_reply_to=None, refs=None, att_keys=(), frm_addr=None, to_addrs=None):
        """Build one message and place it in custodians' mailboxes."""
        frm_key = frm
        mid = self.msgid(tag, frm_key) if frm in PEOPLE else f"<{hashlib.sha1(tag.encode()).hexdigest()[:20]}@{frm_addr.split('@')[1].rstrip('>')}>"
        atts = [(self.att[k][0], self.att[k][1], MIME[os.path.splitext(self.att[k][0])[1].lower()]) for k in att_keys]
        sig = S.SIG.get(frm, "")
        data = B.build_email(
            msg_id=mid, frm=frm_addr or S.addr(frm), to=to_addrs or [S.addr(t) for t in to],
            cc=[S.addr(c) for c in cc], subject=subject, body=body + sig, when=when,
            in_reply_to=in_reply_to, references=refs, attachments=atts, mailer=self.mailer(frm))
        parties = {frm, *to, *cc}
        stamp = when.strftime("%Y-%m-%d %H%M")
        if "ravi" in parties:
            folder = "Sent Items" if frm == "ravi" else "Inbox"
            rel = f"{folder}/{stamp} - {safe_name(subject)}.eml"
            n = 2
            while rel in self.ravi_eml:
                rel = f"{folder}/{stamp} - {safe_name(subject)} ({n}).eml"
                n += 1
            self.ravi_eml[rel] = (data, when)
        if "laura" in parties:
            self.laura_msgs.append((data, frm_addr or PEOPLE[frm]["email"], when))
        self.story_eml[tag] = (f"{stamp} - {safe_name(subject)}.eml", data, when)
        return mid, body + sig

    def build_story_mail(self):
        for ti, th in enumerate(S.STORY_THREADS):
            refs: list[str] = []
            prev = None
            subj = f(th["subject"])
            for mi, m in enumerate(th["msgs"]):
                when = local(m["at"])
                body = f(m["body"])
                if "subject" in m:
                    subject = f(m["subject"])
                elif mi == 0:
                    subject = subj
                else:
                    subject = subj if subj.upper().startswith("RE:") else "RE: " + subj
                if prev:
                    p_from, p_to, p_when, p_subj, p_body = prev
                    hdr = "---------- Forwarded message ---------" if m.get("fwd") else "-----Original Message-----"
                    body += (f"\n\n{hdr}\nFrom: {p_from}\nSent: {p_when:%A, %d %B %Y %H:%M}\nTo: {p_to}\n"
                             f"Subject: {p_subj}\n\n{p_body}")
                mid, full = self.emit(f"s{ti}.{mi}", m["frm"], m["to"], m.get("cc", []), subject, body, when,
                                      in_reply_to=refs[-1] if refs else None, refs=list(refs) or None,
                                      att_keys=m.get("att", []))
                refs.append(mid)
                prev = (S.addr(m["frm"]), "; ".join(S.addr(t) for t in m["to"]), when, subject, full)

    def build_noise_mail(self):
        rng = self.rng
        customers = [("Fiona Walsh", "fiona.walsh@orwellbearings.test"), ("Greg Sutton", "g.sutton@eastangliavalves.test"),
                     ("Mei Ling Tan", "meiling.tan@pacificseals.test"), ("Omar Haddad", "omar.haddad@gulfmachinery.test"),
                     ("Lucy Grant", "lucy.grant@ipswichengineering.test"), ("Peter Novak", "p.novak@novakpumps.test"),
                     ("Hannah Cole", "hannah.cole@coastalwater.example"), ("Arjun Rao", "arjun.rao@deccanfluid.test")]
        parts = ["centrifugal pump impeller 150mm", "mechanical seal kit type 21", "deep groove ball bearing 6309-2RS",
                 "gland packing 10mm PTFE", "pump shaft sleeve 45mm", "volute casing gasket set",
                 "coupling element N-48", "wear ring set 200mm", "bearing housing BH-60", "motor adaptor flange F165"]
        staff = [("Sophie Turner", "sophie.turner@meridianspares.test"), ("Jack Morgan", "jack.morgan@meridianspares.test")]
        start = datetime(2024, 1, 2)

        def rand_day():
            while True:
                d = start + timedelta(days=rng.randint(0, 164), hours=rng.randint(8, 17), minutes=rng.randint(0, 59))
                if d.weekday() < 5:
                    return local(d.strftime("%Y-%m-%d %H:%M"))

        inv_no = 31
        # customer RFQ threads (Ravi)
        for i in range(26):
            name, em = customers[i % len(customers)]
            part = rng.choice(parts)
            qty = rng.choice([10, 20, 25, 40, 50, 100, 120])
            when = rand_day()
            rfq = f"RFQ-{2400 + i * 7}"
            subj = f"{rfq}: {qty} x {part}"
            refs = []
            body = (f"Hello Ravi,\n\nCould you quote {qty} x {part}, delivered to our site? "
                    f"Lead time is important - we have a planned shutdown in {rng.choice(['April', 'May', 'June'])}.\n\n"
                    f"Thanks,\n{name}")
            mid, _ = self.emit(f"n{i}.0", "x", ["ravi"], [], subj, body, when, frm_addr=f"{name} <{em}>")
            refs.append(mid)
            when2 = when + timedelta(hours=rng.randint(2, 30))
            price = rng.randint(18, 420)
            body2 = (f"Hi {name.split()[0]},\n\nThanks for the enquiry. Our price is GBP {price:.2f} each, "
                     f"lead time {rng.randint(2, 6)} weeks ex Felixstowe. Quote ref Q-{2400 + i * 7} valid 30 days.")
            mid2, _ = self.emit(f"n{i}.1", "ravi", [], [], "RE: " + subj, body2, when2, in_reply_to=mid, refs=refs,
                                to_addrs=[f"{name} <{em}>"])
            refs.append(mid2)
            if i % 3 == 0:
                when3 = when2 + timedelta(days=rng.randint(1, 5))
                inv = f"MST-INV-2024-{inv_no:04d}"
                inv_no += 1
                key = f"mst_{inv}"
                self.att[key] = (f"{inv}.pdf", B.pdf_document(f"INVOICE {inv}", PEOPLE["ravi"]["name"], when3, [
                    ("kv", [("Seller", "Meridian Spares Trading LLP, Ipswich"), ("Customer", name + " (" + em.split("@")[1] + ")"),
                            ("Invoice date", when3.strftime("%d/%m/%Y"))]),
                    ("table", ["Description", "Qty", "Unit GBP", "Amount GBP"], [(part, qty, f"{price:.2f}", f"{qty * price:,.2f}")],
                     [95, 20, 35, 40]),
                    ("kv", [("Pay to", f"Meridian Spares Trading LLP, IBAN {iban_spaced(S.IBAN_MERIDIAN)}")]),
                ]), when3)
                self.emit(f"n{i}.2", "ravi", [], [], f"Invoice {inv} - {rfq}", f"Hi {name.split()[0]},\n\nInvoice attached. "
                          "Goods dispatched today.", when3, in_reply_to=mid2, refs=refs, att_keys=[key],
                          to_addrs=[f"{name} <{em}>"])

        # newsletters (weekly) to Ravi and Laura
        news = ["Felixstowe berth congestion eases", "New customs declaration system milestone",
                "Freight rates on Gulf - North Europe soften", "Port strike ballot announced in northern Europe",
                "Container scanning capacity expanded at major UK ports", "Bunker surcharge update",
                "Red Sea diversions add 10 days to transit", "Warehouse rents rise in East Anglia"]
        d = local("2024-01-08 07:00")
        for wk in range(24):
            when = d + timedelta(days=7 * wk)
            for who in ("ravi", "laura"):
                if wk % (4 if who == "laura" else 2):
                    continue
                headlines = rng.sample(news, 3)
                body = (f"HARBOUR LOGISTICS DIGEST - week {when.isocalendar()[1]}\n\n" +
                        "\n".join(f"* {h}" for h in headlines) +
                        "\n\nRead more at https://news.harbourlogistics.example/digest\n"
                        "You receive this because you subscribed. Unsubscribe: https://news.harbourlogistics.example/u")
                self.emit(f"nl{wk}{who}", "x", [who], [], f"Harbour Logistics Digest - week {when.isocalendar()[1]}",
                          body, when, frm_addr="Harbour Logistics Digest <digest@harbourlogistics.example>")

        # bank alerts
        for mth in range(1, 7):
            when = local(f"2024-{mth:02d}-02 06:30")
            for who, acct in (("ravi", S.IBAN_MERIDIAN), ("laura", S.IBAN_MERIDIAN)):
                self.emit(f"bank{mth}{who}", "x", [who], [], "Your Thamesgate statement is ready",
                          f"Dear customer,\n\nYour statement for account ending {acct[-4:]} is now available in online "
                          "banking at https://online.thamesgate-bank.test.\n\nThamesgate Commercial Bank will never ask "
                          "for your password by email.", when,
                          frm_addr="Thamesgate Commercial Bank <alerts@thamesgate-bank.test>")
        # internal staff
        topics = [("Stock count Friday", "Reminder: full stock count at Unit 7 on Friday from 8am."),
                  ("Van MOT due", "The Transit van MOT is due next week, I've booked it in for Tuesday."),
                  ("Bank holiday opening", "Warehouse closed Monday. Deliveries rebooked to Tuesday."),
                  ("Timesheets", "Please approve the March timesheets before payroll on the 25th."),
                  ("Unit 7 alarm code", "Alarm code changed. Ask me in person, not on email."),
                  ("Customer complaint - Coastal Water", "Wrong gasket size shipped. Replacement going out today."),
                  ("Forklift service", "Service engineer visiting Thursday."),
                  ("Sample request", "Ipswich Engineering want samples of the wear rings.")]
        for i in range(14):
            name, em = staff[i % 2]
            t, b = topics[i % len(topics)]
            self.emit(f"st{i}", "x", ["ravi"], [], t, f"Hi Ravi,\n\n{b}\n\n{name.split()[0]}", rand_day(),
                      frm_addr=f"{name} <{em}>")
        for i in range(3):
            self.emit(f"it{i}", "x", ["ravi"], [], "Password expiry notice",
                      "Your Meridian mailbox password expires in 5 days. Change it at https://mail.meridianspares.test/reset",
                      local(f"2024-0{2 * i + 1}-15 08:00"), frm_addr="IT Helpdesk <helpdesk@meridianspares.test>")
        # Northgate bookings (Tom -> Ravi, cc Laura sometimes)
        for i, c in enumerate(S.C_LEGIT):
            cc = ["laura"] if i % 3 == 0 else []
            self.emit(f"bk{i}", "tom", ["ravi"], cc, f"Booking confirmation NG-24-{310 + i} / {c}",
                      f"Hi Ravi,\n\nBooking confirmed for container {c}, {S.VESSEL2 if i % 2 else S.VESSEL}, "
                      f"Jebel Ali to Felixstowe. Customer: {customers[i % 8][0]}. Cut-off as per schedule.",
                      rand_day())
        # Laura internal
        for wk in range(20):
            when = local("2024-01-12 16:30") + timedelta(days=7 * wk)
            self.emit(f"ops{wk}", "tom", ["laura"], ["helen"], f"Weekly ops report - week {when.isocalendar()[1]}",
                      f"Laura,\n\nContainers handled: {rng.randint(31, 58)}. Exams attended: {rng.randint(0, 4)}. "
                      f"Late payments: {rng.randint(0, 6)}. Fuel surcharge unchanged.", when)
        for i, (t, b) in enumerate([("Holiday rota", "Please add your summer leave to the shared rota by Friday."),
                                    ("Office printer", "New printer installed on first floor."),
                                    ("Fire drill", "Fire drill on Wednesday at 11:00."),
                                    ("Expense claims", "Use the new expense form from April."),
                                    ("Christmas party deposit", "Venue needs the deposit by end of June.")]):
            self.emit(f"hp{i}", "helen", ["laura"], [], t, f"Hi Laura,\n\n{b}", rand_day())

    def write_mail(self):
        base = "Custodian_A_Ravi_Mehta/Mailbox_Export_ravi.mehta@meridianspares.test"
        for rel, (data, when) in self.ravi_eml.items():
            self.put(f"{base}/{rel}", data, when)
        # Laura mbox
        import mailbox
        mpath = self.p("Custodian_B_Laura_Finch", "Mail", "laura.finch_export.mbox")
        os.makedirs(os.path.dirname(mpath), exist_ok=True)
        if os.path.exists(mpath):
            os.remove(mpath)
        mb = mailbox.mbox(mpath, create=True)
        mb.lock()
        for data, frm, when in sorted(self.laura_msgs, key=lambda x: x[2]):
            m = mailbox.mboxMessage(data)
            em = re.search(r"[\w.+-]+@[\w.-]+", frm).group(0)
            m.set_from(em, time.gmtime(when.timestamp()))
            mb.add(m)
        mb.flush()
        mb.unlock()
        mb.close()
        B.touch_time(mpath, local("2024-05-28 17:10"))
        # loose duplicate .eml (exact bytes of Ravi's copies)
        for tag in ("s8.0", "s11.0", "s16.3"):
            name, data, when = self.story_eml[tag]
            self.put(f"Custodian_B_Laura_Finch/Mail/Loose_Emails/{name}", data, when)
        name, data, when = self.story_eml["s9.0"]
        self.put(f"Seized_USB_Drive/SILVER_HARBOUR/saved_mail/{name}", data, when)

    # ------------------------------------------------------------ custodian A
    def custodian_a(self):
        A = "Custodian_A_Ravi_Mehta"
        for k in ("contract_v1", "contract_v2", "contract_v3"):
            n, d, w = self.att[k]
            self.put(f"{A}/Documents/Contracts/{n}", d, w)
        n, d, w = self.att["deck"]
        self.put(f"{A}/Documents/Investor/{n}", d, w)
        for k in ("inv_brc_011", "inv_brc_014", "inv_brc_019", "inv_brc_023"):
            n, d, w = self.att[k]
            self.put(f"{A}/Documents/Invoices/Supplier/{n}", d, w)
        for k, (n, d, w) in self.att.items():
            if k.startswith("mst_"):
                self.put(f"{A}/Documents/Invoices/Sales/{n}", d, w)
        notes = f"""NOTES - MARCH 2024  (private)

SH-04  {S.C_KEY} / {S.VESSEL} / B/L {S.BOL_KEY}
- 1.2M units spare parts (blue gaskets 200) rows 14-22
- the doctor 40% / me 35% / L 10% / S 8% / G tea money 6k cash
- Baltic Rotor {iban_spaced(S.IBAN_BALTIC)} - pay balance after release

cash: ~38k -> deposit 9.5k x4 different branches (0412, 0377, 0519, 0203)
BTC cold wallet: {S.BTC_RAVI}
doctor BTC: {S.BTC_DOCTOR}
doctor ETH: {S.ETH_DOCTOR}

Priya को हिसाब भेजना है - machine parts sales के रूप में।
माल अगले महीने फिर आएगा। Laura को cash देना है।

TODO
- new SIM for Telegram
- Daniel dinner - don't mention the corridor
- ask Sam about G's leave dates in May
"""
        self.put(f"{A}/Documents/Notes/notes_march_2024.txt", notes.encode("utf-8"), local("2024-03-16 23:12"))
        hisaab = (
            "मार्च 2024 का हिसाब (निजी)\n\n"
            "शिपमेंट SH-04 का माल सुरक्षित पहुँच गया। कस्टम में जाँच हुई लेकिन हमारे आदमी ने संभाल लिया।\n"
            "डॉक्टर का हिस्सा चालीस प्रतिशत है, बाकी पैसा नकद में आया है।\n"
            "नकद पैसा अलग-अलग शाखाओं में दस हज़ार से कम जमा करना है ताकि बैंक को शक न हो।\n"
            "प्रिया जी को कहना है कि इसे मशीन पार्ट्स की बिक्री के रूप में दिखाएँ।\n"
            "अगला माल मई में आएगा। सैम और लॉरा को उनका हिस्सा समय पर देना है।\n"
            "जर्मन कंपनी के खाते में बाकी भुगतान भेजना है: " + iban_spaced(S.IBAN_BALTIC) + "\n")
        self.put(f"{A}/Documents/Notes/हिसाब_मार्च_2024.txt", hisaab.encode("utf-8"), local("2024-03-18 21:05"))
        todo = ("To do - April\n1. renew Unit 7 lease\n2. Coral Duchess May booking ({})\n3. ask OTC desk for better rate\n"
                "4. card {} expires 09/26 - renew\n5. call Viktor re: Tilbury option\n").format(S.C_MAY, S.CARD_RAVI)
        self.put(f"{A}/Documents/Notes/todo_april.txt", todo.encode(), local("2024-04-02 08:30"))
        self.put(f"{A}/Documents/Company_Profile_Meridian.rtf", B.rtf_document(
            "Meridian Spares Trading LLP - Company Profile", PEOPLE["ravi"]["name"], local("2023-09-04 10:00"), [
                "Meridian Spares Trading LLP supplies OEM-equivalent spare parts for industrial pumps to UK water, "
                "chemical and food processing customers.",
                "Registered office: Unit 4, Orwell Business Park, Ipswich (fictional). Warehouse: Unit 7, Felixstowe.",
                f"Bank: Thamesgate Commercial Bank, IBAN {iban_spaced(S.IBAN_MERIDIAN)}.",
                "Directors: Ravi Mehta (Managing Director). Contact: ravi.mehta@meridianspares.test, +44 7700 900311.",
                "मेरिडियन स्पेयर्स - भरोसेमंद पार्ट्स, समय पर डिलीवरी।",
            ]), local("2023-09-04 10:00"))
        # Downloads
        n, d, w = self.att["bol_key"]
        self.put(f"{A}/Downloads/{n}", d, local("2024-03-04 12:40"))
        self.put(f"{A}/Downloads/WalletSync_setup.exe", self.mz_stub(), local("2024-03-24 21:02"))
        self.put(f"{A}/Downloads/How customs selects containers for inspection - FreightAnswers.html",
                 self.html_customs(), local("2024-03-12 23:40"))
        self.put(f"{A}/Downloads/CoinHarbour OTC - Buy Bitcoin with cash.html", self.html_otc(), local("2024-03-24 20:51"))
        # Pictures (Ravi's phone sync)
        for fn, kind, label, when, place in [
            ("IMG_20240206_113015.jpg", "port", "", "2024-02-06 11:30:15", "jebel_ali"),
            ("IMG_20240206_150244.jpg", "boxes", "SAMPLE - SPARE PARTS", "2024-02-06 15:02:44", "jebel_ali"),
            ("IMG_20240208_224510.jpg", "airport", "", "2024-02-08 22:45:10", "dubai_airport"),
            ("IMG_20240316_181200.jpg", "city", "", "2024-03-16 18:12:00", "london_bridge"),
            ("IMG_20231225_120501.jpg", "city", "", "2023-12-25 12:05:01", "mumbai_gateway"),
        ]:
            data = self.photo(kind, label, when, place, "ravi")
            self.photos[fn] = data
            self.put(f"{A}/Pictures/Phone_Sync/{fn}", data, local(when))
        # Chrome history
        self.chrome(f"{A}/AppData/Local/Google/Chrome/User Data/Default/History")

    def chrome(self, rel):
        v = []
        rng = self.rng
        T = local
        for d in range(0, 150, 2):
            w = T("2024-01-05 08:40") + timedelta(days=d, minutes=rng.randint(0, 300))
            v.append((w, "https://mail.meridianspares.test/owa/#path=/mail/inbox", "Mail - Ravi Mehta - Outlook", 1))
        for d in range(0, 150, 5):
            w = T("2024-01-06 20:10") + timedelta(days=d, minutes=rng.randint(0, 90))
            v.append((w, "https://news.harbourlogistics.example/digest", "Harbour Logistics Digest", 0))
        for day in ("2024-03-10", "2024-03-11", "2024-03-12", "2024-03-13", "2024-03-13", "2024-03-13", "2024-03-14"):
            w = T(day + " 05:30") + timedelta(minutes=rng.randint(0, 900))
            v.append((w, "https://www.vesseltracker.example/vessel/coral-duchess-9876543", f"{S.VESSEL} - position & ETA", 0))
            v.append((w + timedelta(minutes=2), f"https://track.aurelialine.test/container?no={S.C_KEY}",
                      f"Track container {S.C_KEY} - Aurelia Shipping Line", 0))
        for w, u, t in [
            ("2024-03-24 20:45", "https://www.coinharbour.test/", "CoinHarbour - OTC crypto desk"),
            ("2024-03-24 20:50", "https://www.coinharbour.test/otc/cash", "CoinHarbour OTC - Buy Bitcoin with cash"),
            ("2024-03-28 18:01", f"https://explorer.blockchain.example/address/{S.BTC_RAVI}", "Address " + S.BTC_RAVI),
            ("2024-03-28 18:03", f"https://explorer.blockchain.example/address/{S.BTC_DOCTOR}", "Address " + S.BTC_DOCTOR),
            ("2024-04-05 11:35", "https://online.thamesgate-bank.test/business/accounts", "Thamesgate Business Online"),
            ("2024-05-20 06:50", f"https://track.aurelialine.test/container?no={S.C_MAY}", f"Track container {S.C_MAY}"),
            ("2024-05-20 07:05", "https://web.telegram.example/", "Telegram Web"),
            ("2024-05-21 01:58", "https://erp.meridianspares.test/ledger?filter=SH-", "Meridian ERP - Ledger"),
        ]:
            v.append((T(w), u, t, 0))
        searches = [
            ("2024-01-04 22:10", "how to clear shipping container customs"),
            ("2024-01-04 22:14", "HS code 8413.91 pump parts duty"),
            ("2024-01-18 23:01", "customs inspection selection criteria felixstowe"),
            ("2024-02-21 21:40", "pill press machine price"),
            ("2024-03-12 23:35", "how do customs select containers for inspection"),
            ("2024-03-13 06:05", "what happens when container is selected for physical examination"),
            ("2024-03-13 06:20", "container scanner density rear section meaning"),
            ("2024-03-24 20:40", "how to buy bitcoin with cash uk"),
            ("2024-03-24 20:42", "otc bitcoin desk no kyc london"),
            ("2024-04-05 11:40", "cash deposit 10000 reporting threshold uk bank"),
            ("2024-05-20 06:55", "how long does border force keep seized container"),
            ("2024-05-20 07:02", "delete whatsapp group permanently all members"),
            ("2024-05-20 07:04", "telegram secret chat self destruct"),
            ("2024-05-21 02:05", "how to permanently delete rows erp audit log"),
        ]
        downloads = [
            (T("2024-03-04 12:40"), f"https://mail.meridianspares.test/owa/attachment/BL_{S.BOL_KEY}.pdf",
             f"C:\\Users\\ravi.mehta\\Downloads\\BL_{S.BOL_KEY}.pdf", len(self.att["bol_key"][1]), "application/pdf"),
            (T("2024-03-24 21:02"), "https://download.walletsync.test/release/WalletSync_setup.exe",
             "C:\\Users\\ravi.mehta\\Downloads\\WalletSync_setup.exe", 4096, "application/x-msdownload"),
            (T("2024-03-12 23:40"), "https://www.freightanswers.example/customs-inspection-selection",
             "C:\\Users\\ravi.mehta\\Downloads\\How customs selects containers for inspection - FreightAnswers.html",
             len(self.html_customs()), "text/html"),
        ]
        path = self.p(*rel.split("/"))
        B.chrome_history(path, v, [(T(w), t) for w, t in searches], downloads)
        B.touch_time(path, T("2024-05-21 02:07"))

    def mz_stub(self) -> bytes:
        """Harmless 4 KiB file that merely LOOKS like a Windows executable (MZ header, no code)."""
        b = bytearray(4096)
        b[0:2] = b"MZ"
        b[0x3C:0x40] = (0x80).to_bytes(4, "little")
        msg = b"This program cannot be run in DOS mode.\r\r\n$"
        b[0x4E:0x4E + len(msg)] = msg
        b[0x80:0x84] = b"PE\0\0"
        tag = b"WalletSync Setup 2.3 - DEMO STUB, contains no executable code (Case Analyser synthetic data)"
        b[0x200:0x200 + len(tag)] = tag
        return bytes(b)

    def html_customs(self) -> bytes:
        return ("""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>How customs selects containers for inspection - FreightAnswers</title>
<meta name="author" content="FreightAnswers editorial team"><!-- saved from url=(0062)https://www.freightanswers.example/customs-inspection-selection --></head>
<body><header><h1>FreightAnswers</h1><nav><a href="https://www.freightanswers.example/">Home</a></nav></header>
<article><h2>How customs selects containers for inspection</h2>
<p class="meta">Posted 2 February 2024 by Alex Morgan</p>
<p>Most containers clear without a physical examination. Selection usually combines risk profiling of the declaration
(HS code, shipper history, route), intelligence and random selection. X-ray scanning may flag unexpected density
differences, after which officers can order a full devanning.</p>
<p>Tip: make sure your commercial invoice, packing list and bill of lading are consistent. Spare parts shipments with
vague descriptions attract more attention.</p>
<h3>Comments (3)</h3>
<div class="comment"><b>rm_trader</b>: what if the scanner flags the rear section only? can the exam be moved to another shift?</div>
<div class="comment"><b>FreightAnswers</b>: Exam timing is set by the authority; talk to your clearance agent.</div>
</article><footer>&copy; 2024 FreightAnswers (fictional site)</footer></body></html>""").encode()

    def html_otc(self) -> bytes:
        return (f"""<!DOCTYPE html><html><head><meta charset="utf-8"><title>CoinHarbour OTC - Buy Bitcoin with cash</title></head>
<body><h1>CoinHarbour OTC</h1><p>Large volume trades from GBP 20,000. Cash settlement in person in London.
Discreet service. Coins delivered to your own wallet after count.</p>
<p>Contact our desk: desk@coinharbour.test | +1 555-0199</p>
<p>Example deposit address format: {S.BTC_OTC}</p>
<form><input name="amount" placeholder="Amount GBP"><button>Request quote</button></form>
<small>Fictional website generated for Case Analyser demo data.</small></body></html>""").encode()

    # ------------------------------------------------------------ custodian B
    def custodian_b(self):
        Bf = "Custodian_B_Laura_Finch"
        rng = self.rng
        ledger_rows = [
            ["2024-01-24", "SH-01", "Aurelia feeder", S.C_TRIAL, "AURL2401044", "Pump housings", "8413.91", 21400, 2450, "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "Closed", ""],
            ["2024-02-28", "SH-02", S.VESSEL2, S.C_FEB, "AURL2402088", "Rotor assemblies & spare parts", "8413.91", 48600, 2450, "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "Closed", ""],
            ["2024-03-13", "SH-04", S.VESSEL, S.C_KEY, S.BOL_KEY, "Pump housings & spare parts", "8413.91", 148200, 2450, "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "Closed", "exam 13/3 - released 14/3"],
            ["2024-03-13", "SH-04b", S.VESSEL, S.C_KEY2, S.BOL_KEY, "Pump housings", "8413.91", 96500, 2450, "Kestrel Pharmachem FZE", S.IBAN_KESTREL, "Closed", ""],
            ["2024-04-26", "SH-03R", S.VESSEL2, S.C_APR, "AURL2404131", "Rotor assemblies", "8413.91", 79200, 2450, "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "Closed", ""],
            ["2024-05-20", "SH-05", S.VESSEL, S.C_MAY, S.BOL_MAY, "Pump housings & spare parts", "8413.91", 131000, 2450, "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "HELD", "held at gate"],
        ]
        cust = ["Orwell Bearings", "East Anglia Valves", "Pacific Seals", "Gulf Machinery", "Ipswich Engineering"]
        for i, c in enumerate(S.C_LEGIT):
            d = datetime(2024, 1, 10) + timedelta(days=i * 14 + rng.randint(0, 5))
            ledger_rows.append([d.strftime("%Y-%m-%d"), f"NG-24-{310 + i}", S.VESSEL2 if i % 2 else S.VESSEL, c,
                                f"AURL24{d.month:02d}{100 + i}", "Industrial valves", "8481.80", rng.randint(9000, 60000),
                                2450, cust[i % 5], S.IBAN_NORTHGATE, "Closed", ""])
        ledger_rows.sort(key=lambda r: r[0])
        payments = [["2024-02-02", S.INV_BRC[0], "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "EUR", 48600],
                    ["2024-02-28", S.INV_BRC[1], "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "EUR", 60300],
                    ["2024-03-15", S.INV_BRC[2], "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "EUR", 212400],
                    ["2024-03-15", "Consulting March", "Harbourline Clearing Agents", S.IBAN_HARBOURLINE, "GBP", 6000],
                    ["2024-04-26", S.INV_BRC[3], "Baltic Rotor Components GmbH", S.IBAN_BALTIC, "EUR", 79200],
                    ["2024-01-31", "Freight Jan", "Northgate Freight Ltd", S.IBAN_NORTHGATE, "GBP", 4900]]
        ledger = B.xlsx_document(PEOPLE["laura"]["name"], local("2024-05-20 18:00"), [
            ("Shipments", ["Date", "Ref", "Vessel", "Container", "B/L", "Declared goods", "HS code", "Declared value GBP",
                           "Freight GBP", "Paid to", "Beneficiary IBAN", "Status", "Notes"], ledger_rows),
            ("Payments", ["Date", "Reference", "Beneficiary", "IBAN", "Currency", "Amount"], payments),
        ], title="Shipment ledger 2024")
        self.att["ledger"] = ("Shipment_Ledger_2024.xlsx", ledger, local("2024-05-20 18:00"))
        self.put(f"{Bf}/Finance/Shipment_Ledger_2024.xlsx", ledger, local("2024-05-20 18:00"))
        n, d, w = self.att["payrun_csv"]
        self.put(f"{Bf}/Finance/Payment_Runs/{n}", d, w)
        n, d, w = self.att["contract_v2"]
        self.put(f"{Bf}/Documents/Meridian/{n}", d, w)
        n, d, w = self.att["rate_card"]
        self.put(f"{Bf}/Documents/Northgate/{n}", d, w)

        # bank statements (Meridian client account managed by Laura) - structuring deposits
        bal = 18250.00
        cash_days = sorted(rng.sample(range(5, 120), 19))
        events = []
        for cd in cash_days:
            dd = datetime(2024, 1, 1) + timedelta(days=cd)
            events.append((dd, f"CASH DEPOSIT BRANCH {rng.choice(['0412', '0377', '0519', '0203'])}", "", 0, 9500.0, ""))
        for p in payments:
            if p[2] != "Northgate Freight Ltd":
                amt = p[5] * (0.86 if p[4] == "EUR" else 1)
                events.append((datetime.strptime(p[0], "%Y-%m-%d"), f"FASTER PAYMENT {p[2].upper()}", p[1], round(amt, 2), 0, p[3]))
        for i in range(40):
            dd = datetime(2024, 1, 2) + timedelta(days=rng.randint(0, 150))
            c = rng.choice(cust)
            events.append((dd, f"BACS RECEIPT {c.upper()}", f"MST-INV-2024-{rng.randint(1, 60):04d}", 0,
                           float(rng.randint(400, 9000)), ""))
        events.append((datetime(2024, 3, 15), "CASH WITHDRAWAL BRANCH 0412", "", 9500.0, 0, ""))
        events.append((datetime(2024, 3, 15), "CASH WITHDRAWAL BRANCH 0377", "", 9500.0, 0, ""))
        events.append((datetime(2024, 3, 2), "CARD PAYMENT 4111********1111 HOTEL HARBOUR VIEW", "", 412.5, 0, ""))
        events.sort(key=lambda e: e[0])
        by_month: dict[int, list] = {}
        for e in events:
            by_month.setdefault(e[0].month, []).append(e)
        for mth, evs in sorted(by_month.items()):
            out = io.StringIO()
            wr = csv.writer(out)
            wr.writerow(["Account holder", "Meridian Spares Trading LLP"])
            wr.writerow(["IBAN", S.IBAN_MERIDIAN])
            wr.writerow([])
            wr.writerow(["Date", "Description", "Reference", "Debit", "Credit", "Balance", "Counterparty IBAN"])
            for dd, desc, ref, deb, cre, cp in evs:
                bal += cre - deb
                wr.writerow([dd.strftime("%d/%m/%Y"), desc, ref, f"{deb:.2f}" if deb else "", f"{cre:.2f}" if cre else "",
                             f"{bal:.2f}", cp])
            self.put(f"{Bf}/Finance/Bank_Statements/Thamesgate_Meridian_2024-{mth:02d}.csv", out.getvalue().encode(),
                     local(f"2024-{mth:02d}-28 17:00"))

        # encrypted secure ledger (password known: Harbour2024!)
        true_ledger = B.xlsx_document(PEOPLE["laura"]["name"], local("2024-05-21 16:30"), [
            ("TRUE LEDGER", ["Ref", "Container", "SP units", "Cost USD", "Street value GBP", "Doctor share", "Tea money GBP",
                             "BTC paid", "Wallet", "Beneficiary IBAN"],
             [["SH-01", S.C_TRIAL, 120000, 11400, 240000, "40%", 2000, 0, "", S.IBAN_BALTIC],
              ["SH-02", S.C_FEB, 400000, 38000, 800000, "40%", 4000, 0.5, S.BTC_DOCTOR, S.IBAN_BALTIC],
              ["SH-04", S.C_KEY, 1200000, 114000, 2400000, "40%", 6000, 1.0, S.BTC_DOCTOR, S.IBAN_BALTIC],
              ["SH-03R", S.C_APR, 600000, 57000, 1200000, "40%", 4000, 0, "", S.IBAN_BALTIC],
              ["SH-05", S.C_MAY, 1000000, 95000, 0, "40%", 0, 0.75, S.BTC_DOCTOR, S.IBAN_BALTIC]]),
            ("Splits", ["Name", "Share", "Paid via"],
             [["the doctor (V.L.)", "40%", f"BTC {S.BTC_DOCTOR} / ETH {S.ETH_DOCTOR}"], ["R.M.", "35%", f"BTC {S.BTC_RAVI}"],
              ["L.F.", "10%", "cash"], ["S.O.", "8%", f"{S.IBAN_HARBOURLINE} + cash"], ["G (gate)", "tea money", "cash only"]]),
        ], title="TRUE LEDGER - do not share")
        doc_pay = io.StringIO()
        wr = csv.writer(doc_pay)
        wr.writerow(["date", "method", "amount", "to", "note"])
        wr.writerow(["2024-02-29", "BTC", "0.50", S.BTC_DOCTOR, "SH-02 upfront"])
        wr.writerow(["2024-03-28", "BTC", "1.00", S.BTC_DOCTOR, "SH-04 balance (OTC-77812)"])
        wr.writerow(["2024-04-23", "ETH", "12.0", S.ETH_DOCTOR, "SH-05 30% upfront"])
        wr.writerow(["2024-03-15", "SEPA", "212400 EUR", S.IBAN_BALTIC, S.INV_BRC[2]])
        secure = B.sevenzip_bytes([
            ("true_ledger_2024.xlsx", true_ledger),
            ("doctor_payments.csv", doc_pay.getvalue().encode()),
            ("readme_dont_share.txt", "Silver Harbour - real numbers. Password = the harbour one with the year + !\n".encode()),
        ], password="Harbour2024!", header_encryption=False)
        self.put(f"{Bf}/Finance/Private/secure_ledger.7z", secure, local("2024-05-21 16:45"))
        unknown = B.sevenzip_bytes([
            ("ledger_2023_backup.xlsx", B.xlsx_document("Laura Finch", local("2023-12-30 10:00"),
                                                        [("2023", ["Ref", "Amount"], [["SH-00", 9000]])])),
            ("contacts_old.txt", b"old contacts list\n"),
        ], password="q7!Vr#2mLx9@unknown-" + hashlib.sha1(b"x").hexdigest()[:6], header_encryption=True)
        self.put(f"{Bf}/Finance/Archive/old_backup_2023.7z", unknown, local("2023-12-31 11:00"))

        # Logs
        tar_buf = io.BytesIO()
        logs = self.erp_logs()
        gz = gzip.GzipFile(fileobj=tar_buf, mode="wb", mtime=int(local("2024-05-22 03:00").timestamp()), filename="")
        with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf:
            for name, text, when in logs:
                ti = tarfile.TarInfo(f"erp_logs_2024/{name}")
                data = text.encode()
                ti.size = len(data)
                ti.mtime = int(when.timestamp())
                ti.mode = 0o644
                ti.uname = "erp"
                tf.addfile(ti, io.BytesIO(data))
        gz.close()
        self.put(f"{Bf}/IT/Logs/erp_logs_2024.tar.gz", tar_buf.getvalue(), local("2024-05-22 03:00"))
        access = self.access_log()
        self.put(f"{Bf}/IT/Logs/access_2024-05.log.gz", gzip.compress(access.encode(), mtime=int(local("2024-05-31 23:59").timestamp())),
                 local("2024-05-31 23:59"))
        # corrupt zip (truncated transfer)
        z = B.zip_bytes([("Shipment_Ledger_2024.xlsx", ledger), (f"BL_{S.BOL_MAY}.pdf", self.att["bol_may"][1]),
                         ("transfer_note.txt", b"batch 0521 - copy to USB then wipe shared drive\n")])
        self.put(f"{Bf}/IT/Transfers/transfer_batch_0521.zip", z[: int(len(z) * 0.55)], local("2024-05-21 17:30"))
        # Firefox
        self.firefox(f"{Bf}/AppData/Roaming/Mozilla/Firefox/Profiles/k3x9q2lm.default-release/places.sqlite")
        # work note (TXT)
        self.put(f"{Bf}/Documents/Northgate/handover_notes.txt", (
            "Handover notes - L. Finch\n\nMeridian account: Ravi wants all Baltic Rotor payments booked as rotor assemblies.\n"
            "Cash envelopes for Harbourline (Sam) - keep under 5k each.\n"
            f"Corporate card for Meridian expenses: {S.CARD_LAURA} (exp 11/25).\n"
            "If the bank calls about deposits: trade receipts, walk-in customers.\n").encode(), local("2024-04-06 09:15"))

    def erp_logs(self):
        rng = self.rng
        auth, vpn, audit = [], [], []
        d = local("2024-05-01 07:50")
        for i in range(400):
            t = d + timedelta(minutes=i * 47 + rng.randint(0, 20))
            user = rng.choice(["laura.finch", "tom.reyes", "helen.price", "ravi.mehta"])
            ip = S.IP_OFFICE if user != "ravi.mehta" else rng.choice([S.IP_OFFICE, S.IP_VPN])
            auth.append(f"{t:%b %d %H:%M:%S} erp01 sshd[{2000 + i}]: Accepted password for {user} from {ip} port {50000 + i} ssh2")
            if i % 5 == 0:
                vpn.append(f"{t:%Y-%m-%d %H:%M:%S} VPN session start user={user} src={S.IP_RAVI_HOME if user == 'ravi.mehta' else ip} "
                           f"assigned=10.8.0.{10 + i % 200}")
            audit.append(f"{t:%Y-%m-%dT%H:%M:%S} user={user} action=VIEW table=ledger rows={rng.randint(1, 40)}")
        t = local("2024-05-21 02:01:13")
        vpn.append(f"{t:%Y-%m-%d %H:%M:%S} VPN session start user=ravi.mehta src={S.IP_RAVI_HOME} assigned=10.8.0.77")
        for j, ref in enumerate(["SH-01", "SH-02", "SH-03R", "SH-04", "SH-04b", "SH-05"]):
            audit.append(f"{t + timedelta(seconds=30 + j * 11):%Y-%m-%dT%H:%M:%S} user=ravi.mehta action=DELETE table=ledger "
                         f"filter=\"ref='{ref}'\" src={S.IP_RAVI_HOME}")
        audit.append(f"{t + timedelta(minutes=3):%Y-%m-%dT%H:%M:%S} user=ravi.mehta action=PURGE table=audit_archive "
                     f"result=DENIED src={S.IP_RAVI_HOME}")
        vpn.append(f"{t + timedelta(minutes=4):%Y-%m-%d %H:%M:%S} VPN session end user=ravi.mehta bytes=88213")
        audit.sort()
        end = local("2024-05-22 03:00")
        return [("auth.log", "\n".join(auth) + "\n", end), ("vpn.log", "\n".join(vpn) + "\n", end),
                ("erp_audit.log", "\n".join(audit) + "\n", end)]

    def access_log(self):
        rng = self.rng
        lines = []
        pages = ["/", "/products", "/products/impellers", "/contact", "/about", "/products/seals", "/quote"]
        ips = [f"198.51.100.{i}" for i in range(2, 60)] + [f"203.0.113.{i}" for i in range(2, 40)]
        t = local("2024-05-01 00:03")
        for i in range(2500):
            t += timedelta(seconds=rng.randint(30, 1100))
            ip = rng.choice(ips)
            pg = rng.choice(pages)
            lines.append(f'{ip} - - [{t:%d/%b/%Y:%H:%M:%S %z}] "GET {pg} HTTP/1.1" 200 {rng.randint(900, 22000)} '
                         f'"https://www.meridianspares.test/" "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"')
            if t > local("2024-05-31 23:00"):
                break
        lines.insert(900, f'{S.IP_DUBAI} - - [12/May/2024:03:12:44 +0100] "GET /admin/export?table=customers HTTP/1.1" 403 512 "-" "curl/8.4"')
        return "\n".join(lines) + "\n"

    def firefox(self, rel):
        T = local
        v = []
        for d in range(0, 150, 3):
            w = T("2024-01-03 09:10") + timedelta(days=d, minutes=self.rng.randint(0, 200))
            v.append((w, "https://online.thamesgate-bank.test/business/accounts", "Thamesgate Business Online - Accounts"))
            v.append((w + timedelta(minutes=5), "https://intranet.northgatefreight.test/ops", "Northgate Intranet - Operations"))
        for w, q in [("2024-04-05 18:30", "cash deposit limit without reporting uk"),
                     ("2024-04-05 18:33", "what happens if bank files suspicious activity report"),
                     ("2024-05-21 15:40", "how to password protect 7z file"),
                     ("2024-05-21 15:52", "delete files permanently usb drive"),
                     ("2024-05-21 15:55", "can deleted excel files be recovered")]:
            from urllib.parse import quote_plus
            v.append((T(w), "https://www.google.com/search?q=" + quote_plus(q), f"{q} - Google Search"))
        v.append((T("2024-05-21 15:44"), "https://www.7-zip.org/download.html", "Download 7-Zip"))
        v.append((T("2024-03-14 07:25"), f"https://track.aurelialine.test/container?no={S.C_KEY}", f"Track container {S.C_KEY}"))
        bm = [(T("2023-09-01 10:00"), "https://online.thamesgate-bank.test/business/accounts", "Thamesgate Business Online"),
              (T("2023-09-01 10:01"), "https://intranet.northgatefreight.test/ops", "Northgate Intranet"),
              (T("2024-03-25 19:00"), "https://www.coinharbour.test/otc/cash", "CoinHarbour OTC")]
        path = self.p(*rel.split("/"))
        B.firefox_places(path, v, bm)
        B.touch_time(path, T("2024-05-21 15:56"))

    # ------------------------------------------------------------ phone extraction
    def phone(self):
        P = "Phone_Extraction_Sam_Okoro"
        nm = {k: v["name"] for k, v in PEOPLE.items()}
        nm["viktor"] = "Viktor (Doc)"
        nm["raju"] = "Raju Driver"

        def android(lines):
            out = ["01/01/2024, 00:00 - Messages and calls are end-to-end encrypted. No one outside of this chat, "
                   "not even WhatsApp, can read or listen to them. Tap to learn more."]
            for at, who, text in lines:
                dt = datetime.strptime(at, "%Y-%m-%d %H:%M")
                out.append(f"{dt:%d/%m/%Y, %H:%M} - {nm.get(who, who)}: {text}")
            return ("\n".join(out) + "\n").encode("utf-8")

        self.put(f"{P}/WhatsApp/Chats/WhatsApp Chat with Ravi Mehta.txt", android(S.WA_RAVI), local("2024-05-20 06:59"))
        self.put(f"{P}/WhatsApp/Chats/WhatsApp Chat with Laura Finch.txt", android(S.WA_LAURA), local("2024-05-20 08:31"))
        self.put(f"{P}/WhatsApp/Chats/WhatsApp Chat with Raju Driver.txt", android(S.WA_RAJU), local("2024-05-20 07:13"))
        out = []
        for at, who, text in S.WA_GROUP:
            dt = datetime.strptime(at, "%Y-%m-%d %H:%M:%S")
            pre = "\u200e" if text.startswith("<attached") else ""
            out.append(f"{pre}[{dt:%d/%m/%y, %H:%M:%S}] {nm.get(who, who)}: {text}")
        self.put(f"{P}/Shared_Exports/WhatsApp Chat - Harbour Team/_chat.txt", ("\n".join(out) + "\n").encode("utf-8"),
                 local("2024-05-20 07:00"))
        # media: WhatsApp-recompressed photo (EXIF stripped) of the release photo
        from PIL import Image
        im = Image.open(io.BytesIO(self.att["photo_container"][1]))
        small = im.resize((1600, 1200))
        buf = io.BytesIO()
        small.save(buf, "JPEG", quality=70)
        self.put(f"{P}/WhatsApp/Media/WhatsApp Images/IMG-20240314-WA0003.jpg", buf.getvalue(), local("2024-03-14 06:15"))
        self.put(f"{P}/Shared_Exports/WhatsApp Chat - Harbour Team/00000021-PHOTO-2024-03-14-06-15-12.jpg", buf.getvalue(),
                 local("2024-03-14 06:15"))

        # Telegram Desktop export (single chat)
        msgs = []
        for i, (at, who, text) in enumerate(S.TELEGRAM_DOC, 1):
            dt = local(at)
            m = {"id": 1000 + i, "type": "message", "date": dt.strftime("%Y-%m-%dT%H:%M:%S"),
                 "date_unixtime": str(int(dt.timestamp())), "from": "Doc" if who == "viktor" else "Sam O",
                 "from_id": "user7700147" if who == "viktor" else "user7700517", "text": text,
                 "text_entities": [{"type": "plain", "text": text}]}
            msgs.append(m)
        msgs.insert(0, {"id": 1000, "type": "service", "date": "2024-05-20T07:29:00", "date_unixtime": str(int(local("2024-05-20 07:29").timestamp())),
                        "actor": "Sam O", "actor_id": "user7700517", "action": "create_secret_chat", "text": "", "text_entities": []})
        tg = {"name": "Doc", "type": "personal_chat", "id": 7700147, "messages": msgs}
        self.put(f"{P}/Telegram/ChatExport_2024-06-02/result.json", json.dumps(tg, ensure_ascii=False, indent=1).encode("utf-8"),
                 local("2024-06-02 10:00"))

        # contacts
        vc = []
        contacts = [("ravi", "Ravi M (Boss)"), ("laura", "Laura Finch"), ("viktor", "Doc"), ("raju", "Raju Driver"),
                    ("gate", "G"), ("priya", "Priya Accounts"), ("marco", "Marco Aurelia Line"), ("tom", "Tom Northgate")]
        extra = [("Mum", "+44 7700 900801"), ("Dele Okoro", "+44 7700 900802"), ("Five-a-side Pete", "+44 7700 900803"),
                 ("Dentist", "+44 7700 900804"), ("Harbourline Office", "+44 7700 900805"), ("Grace", "+44 7700 900806"),
                 ("Taxi Felixstowe", "+44 7700 900807"), ("Landlord", "+44 7700 900808"), ("Gym", "+44 7700 900809"),
                 ("Chinedu", "+44 7700 900810"), ("Uncle Femi", "+44 7700 900811"), ("Plumber Dave", "+44 7700 900812")]
        for k, label in contacts:
            p = PEOPLE[k]
            card = ["BEGIN:VCARD", "VERSION:3.0", f"FN:{label}", f"N:{label};;;;", f"TEL;TYPE=CELL:{p['phone']}"]
            if p.get("phone2"):
                card.append(f"TEL;TYPE=WORK:{p['phone2']}")
            if p["email"]:
                card.append(f"EMAIL;TYPE=INTERNET:{p['email']}")
            if p["org"]:
                card.append(f"ORG:{p['org']}")
            if k == "gate":
                card.append("NOTE:gate - cash only - never text names")
            card.append("END:VCARD")
            vc.append("\r\n".join(card))
        for label, ph in extra:
            vc.append("\r\n".join(["BEGIN:VCARD", "VERSION:3.0", f"FN:{label}", f"N:{label};;;;", f"TEL;TYPE=CELL:{ph}", "END:VCARD"]))
        self.put(f"{P}/Contacts/contacts.vcf", ("\r\n".join(vc) + "\r\n").encode("utf-8"), local("2024-06-01 12:00"))

        # calendar
        ev = [("2024-02-06 10:00", "2024-02-08 18:00", "Jebel Ali trip - meet V (the doctor's man)", "Jebel Ali, Dubai"),
              ("2024-03-12 15:00", "2024-03-12 15:30", "Collect envelope - Laura (4)", "Northgate Freight, Felixstowe"),
              ("2024-03-13 04:00", "2024-03-13 05:00", f"{S.VESSEL} ETA - {S.C_KEY}", "Port of Felixstowe"),
              ("2024-03-14 05:30", "2024-03-14 06:30", "Exam - G morning shift", "Felixstowe exam bay"),
              ("2024-03-14 07:30", "2024-03-14 09:00", "Unit 7 unload - Raju", "Unit 7, Felixstowe"),
              ("2024-04-13 14:00", "2024-04-13 16:00", "Five-a-side", "Leisure centre"),
              ("2024-04-18 09:00", "2024-04-18 09:30", "Dentist", "High Street"),
              ("2024-05-20 04:00", "2024-05-20 05:00", f"SH-05 arrival {S.C_MAY}", "Port of Felixstowe"),
              ("2024-06-15 12:00", "2024-06-15 16:00", "Grace birthday lunch", "London")]
        ics = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Nexum//Calendar 5.1//EN"]
        for i, (a, b_, sm, loc) in enumerate(ev):
            da, db = local(a), local(b_)
            ics += ["BEGIN:VEVENT", f"UID:demo-evt-{i:03d}@nexum.test",
                    f"DTSTAMP:{da.strftime('%Y%m%dT%H%M%S')}",
                    f"DTSTART:{da.strftime('%Y%m%dT%H%M%S')}", f"DTEND:{db.strftime('%Y%m%dT%H%M%S')}",
                    f"SUMMARY:{sm}", f"LOCATION:{loc}", "END:VEVENT"]
        ics.append("END:VCALENDAR")
        self.put(f"{P}/Calendar/calendar.ics", ("\r\n".join(ics) + "\r\n").encode("utf-8"), local("2024-06-01 12:00"))

        # photos
        n, d, w = self.att["photo_container"]
        self.put(f"{P}/DCIM/Camera/{n}", d, w)
        for fn, kind, label, when, place in [
            ("IMG_20240124_071022.jpg", "port", "", "2024-01-24 07:10:22", "felixstowe_port"),
            ("IMG_20240228_084011.jpg", "container", S.C_FEB, "2024-02-28 08:40:11", "felixstowe_port"),
            ("IMG_20240313_060412.jpg", "container", S.C_KEY, "2024-03-13 06:04:12", "felixstowe_port"),
            ("IMG_20240314_075530.jpg", "warehouse", "UNIT 7", "2024-03-14 07:55:30", "warehouse"),
            ("IMG_20240314_080244.jpg", "boxes", "PH-200 (SP) row 14", "2024-03-14 08:02:44", "warehouse"),
            ("IMG_20240314_080301.jpg", "boxes", "PH-200 (SP) row 19", "2024-03-14 08:03:01", "warehouse"),
            ("IMG_20240520_064012.jpg", "container", S.C_MAY, "2024-05-20 06:40:12", "felixstowe_port"),
            ("IMG_20240601_141500.jpg", "airport", "", "2024-06-01 14:15:00", "heathrow"),
            ("IMG_20240413_151020.jpg", "city", "", "2024-04-13 15:10:20", "london_bridge"),
            ("IMG_20240210_120000.jpg", "port", "", "2024-02-10 12:00:00", "tilbury"),
        ]:
            self.put(f"{P}/DCIM/Camera/{fn}", self.photo(kind, label, when, place, "sam"), local(when))
        # screenshots (PNG, no EXIF)
        self.put(f"{P}/Pictures/Screenshots/Screenshot_20240315-110412.png", B.png_screenshot([
            "## Payment received", "From: BALTIC ROTOR COMPONENTS", f"IBAN {iban_spaced(S.IBAN_BALTIC)}",
            "Amount: GBP 2,000.00", "Ref: technical services", "To: Sam Okoro", f"{iban_spaced(S.IBAN_SAM_PERSONAL)}",
            "15 Mar 2024 11:04"]), local("2024-03-15 11:04"))
        self.put(f"{P}/Pictures/Screenshots/Screenshot_20240521-101502.png", B.png_screenshot([
            "## Wallet", "Balance 0.35000000 BTC", "Received from", S.BTC_DOCTOR[:20], S.BTC_DOCTOR[20:],
            "21 May 2024 10:12", "Confirmations: 6"], dark=True), local("2024-05-21 10:15"))
        self.put(f"{P}/Extraction_Summary.txt", (
            "LOGICAL EXTRACTION SUMMARY (synthetic demo)\n"
            "Device: Nexum NX-12 Pro (fictional)\nOwner: Sam Okoro\nMSISDN: +44 7700 900517\n"
            "IMEI: 000000000000000 (masked)\nExtraction type: Logical (app exports)\n"
            "Extraction date: 2024-06-02 10:00\nExaminer: DC J. Ashworth (fictional)\n"
            "Contents: WhatsApp chat exports, Telegram export, contacts, calendar, camera roll, screenshots.\n").encode(),
            local("2024-06-02 10:30"))

    # ------------------------------------------------------------ USB + nesting
    def usb(self):
        U = "Seized_USB_Drive"
        n, d, w = self.att["ledger"]
        self.put(f"{U}/SILVER_HARBOUR/{n}", d, w)
        n, d, w = self.att["contract_v3"]
        self.put(f"{U}/SILVER_HARBOUR/{n}", d, w)
        n, d, w = self.att["price_list"]
        self.put(f"{U}/SILVER_HARBOUR/{n}", d, w)
        n, d, w = self.att["deck"]
        self.put(f"{U}/SILVER_HARBOUR/Investor/{n}", d, w)
        # PDF disguised as JPG (extension mismatch) - the only copy of the May B/L
        self.put(f"{U}/SILVER_HARBOUR/scan_0042.jpg", self.att["bol_may"][1], local("2024-05-03 09:00"))
        self.put(f"{U}/SILVER_HARBOUR/wallet_backup.txt", (
            "wallets - keep offline\n"
            f"BTC cold: {S.BTC_RAVI}\nBTC doctor: {S.BTC_DOCTOR}\nETH: {S.ETH_RAVI}\nETH doctor: {S.ETH_DOCTOR}\n"
            "seed words: on paper in the safe at Unit 7 (NOT here)\n"
            f"card for OTC fees: {S.CARD_RAVI}\n").encode(), local("2024-03-28 18:30"))
        out = io.StringIO()
        wr = csv.writer(out)
        wr.writerow(["ref", "container", "vessel", "eta", "rows", "status"])
        for r in [("SH-01", S.C_TRIAL, "feeder", "2024-01-24", "all", "done"), ("SH-02", S.C_FEB, S.VESSEL2, "2024-02-28", "8-12", "done"),
                  ("SH-04", S.C_KEY, S.VESSEL, "2024-03-13", "14-22", "done (exam!)"), ("SH-04b", S.C_KEY2, S.VESSEL, "2024-03-13", "-", "clean"),
                  ("SH-03R", S.C_APR, S.VESSEL2, "2024-04-26", "10-15", "done"), ("SH-05", S.C_MAY, S.VESSEL, "2024-05-20", "12-20", "")]:
            wr.writerow(r)
        self.put(f"{U}/SILVER_HARBOUR/containers.csv", out.getvalue().encode(), local("2024-04-23 22:00"))
        self.put(f"{U}/Tools/WalletSync_setup.exe", self.mz_stub(), local("2024-03-24 21:05"))
        for fn in ("IMG_20240206_113015.jpg", "IMG_20240206_150244.jpg"):
            self.put(f"{U}/DCIM_backup/{fn}", self.photos[fn], local("2024-02-06 18:00"))

        # 4-level nesting: archive.zip -> backup.7z -> old_mail.zip -> .eml (+ PDF attachment)
        emls = []
        refs = []
        for i, m in enumerate(S.OLD_MAIL):
            when = local(m["at"])
            mid = self.msgid(f"old{i}", m["frm"])
            atts = [(self.att[k][0], self.att[k][1], "application/pdf") for k in m.get("att", [])]
            irt = refs[-1] if (i == 1) else None
            data = B.build_email(msg_id=mid, frm=S.addr(m["frm"]), to=[S.addr(t) for t in m["to"]], cc=[],
                                 subject=m["subject"], body=m["body"] + S.SIG.get(m["frm"], ""), when=when,
                                 in_reply_to=irt, references=[refs[-1]] if irt else None, attachments=atts,
                                 mailer=self.mailer(m["frm"]))
            refs.append(mid)
            emls.append((f"old_mail/{when:%Y-%m-%d %H%M} - {safe_name(m['subject'])}.eml", data))
        old_zip = B.zip_bytes(emls, when=(2023, 12, 31, 22, 0, 0))
        backup7z = B.sevenzip_bytes([("old_mail.zip", old_zip),
                                     ("notes_2023.txt", ("Silver Harbour - started Nov 2023. Doctor = V.L. (Kestrel). "
                                                         "Code: spare parts / blue gaskets. Gate: G via Sam.\n").encode())])
        archive = B.zip_bytes([("backup.7z", backup7z),
                               ("README.txt", b"backup of old laptop - Dec 2023\n")], when=(2024, 1, 2, 9, 0, 0))
        self.put(f"{U}/Backups/archive.zip", archive, local("2024-01-02 09:00"))

    # ------------------------------------------------------------ scanned documents (need OCR)
    def scans(self):
        """Image-only documents: only searchable once OCR has run."""
        U, Bf, P = "Seized_USB_Drive", "Custodian_B_Laura_Finch", "Phone_Extraction_Sam_Okoro"
        # 1. scanned surrendered B/L for the key container (USB) - with release stamp
        bl = B.scan_image([
            ("h", f"BILL OF LADING {S.BOL_KEY}"),
            "SURRENDERED ORIGINAL - TELEX RELEASE",
            "Carrier: Aurelia Shipping Line (fictional)",
            f"Vessel / Voyage: {S.VESSEL} / 0324W",
            "Shipper: Kestrel Pharmachem FZE, Jebel Ali Free Zone",
            "Consignee: Meridian Spares Trading LLP, Ipswich",
            ("", ""),
            f"Container: {S.C_KEY}   Seal: AL772031",
            "312 cases PUMP HOUSINGS AND SPARE PARTS",
            "Gross weight 18,450 kg",
            ("", ""),
            "Released at gate 14 March 2024 06:10",
            "Release code RLS88412",
            ("big", "exam done on G shift - ok to collect"),
        ], "bl_key", rotate=0.7, stamp="RELEASED")
        self.put(f"{U}/Scans/BL_{S.BOL_KEY}_surrendered_scan.pdf",
                 B.scanned_pdf([bl], "scan0001", local("2024-03-14 09:12")), local("2024-03-14 09:12"))
        # 2. "handwritten" note (plain font on ruled paper)
        note = B.scan_image([
            ("big", "R -"),
            ("big", "exam moved to my shift Thursday 06:00."),
            ("big", "Box will be opened at the back only."),
            ("big", "Tea money same as before, cash, no bank."),
            ("big", "Dont call the old number."),
            ("big", "Use the new one +44 7700 900999"),
            ("big", "- G"),
        ], "note_g", rotate=-1.1, ruled=True, paper=244)
        self.put(f"{U}/Scans/scan_note_0313.pdf",
                 B.scanned_pdf([note], "scan0002", local("2024-03-13 21:40")), local("2024-03-13 21:40"))
        # 3. scanned page in Hindi (Ravi's handwritten accounts, typed in a Devanagari font)
        if B.devanagari_font_path():
            hi = B.scan_image([
                ("h", "मई 2024 का हिसाब"),
                "शिपमेंट SH-05 का कंटेनर बंदरगाह के गेट पर रोक लिया गया।",
                "कुत्तों ने माल पकड़ लिया। अब पुराना फोन बंद करना है।",
                "सारे चैट मिटा देने हैं और टेलीग्राम पर बात करनी है।",
                "डॉक्टर को बाकी पैसा बिटकॉइन में भेजना है।",
                "लॉरा को खाता बही को पासवर्ड से बंद करने को कहा।",
                "गोदाम का किराया जून तक नकद में देना है।",
            ], "hindi_may", rotate=0.4, devanagari=True)
            self.put(f"{U}/Scans/hisaab_mai_2024_scan.pdf",
                     B.scanned_pdf([hi], "scan0003", local("2024-05-21 23:30")), local("2024-05-21 23:30"))
        else:
            print("  ! no Devanagari font found - Hindi scan skipped (install fonts-noto-core / Nirmala UI)")
        # 4. MIXED PDF: born-digital approval form (page 1) + scanned signed page (page 2)
        signed = B.scan_image([
            ("h", f"PAYMENT APPROVAL - {S.INV_BRC[2]}"),
            "Supplier: Baltic Rotor Components GmbH",
            f"IBAN {iban_spaced(S.IBAN_BALTIC)}",
            "Amount: EUR 212,400.00",
            ("", ""),
            ("big", "Approved - pay via the German account."),
            ("big", "Split in two transfers under the review limit."),
            ("big", "L. Finch  15/03/2024"),
        ], "approval_019", rotate=-0.5, stamp="APPROVED")
        mixed = B.scanned_pdf([signed], f"Payment approval {S.INV_BRC[2]}", local("2024-03-15 10:20"),
                              creator="Northgate Freight AP workflow",
                              text_pages={0: [("h", f"Payment approval request {S.INV_BRC[2]}"),
                                              ("kv", [("Requested by", "Tom Reyes (fictional)"),
                                                      ("Supplier", "Baltic Rotor Components GmbH"),
                                                      ("Invoice", S.INV_BRC[2]), ("Amount", "EUR 212,400.00"),
                                                      ("Cost centre", "Silver Harbour / pump overhaul")]),
                                              ("p", "Page 2 is the signed approval (scanned).")]})
        self.put(f"{Bf}/Finance/Scans/Payment_approval_{S.INV_BRC[2]}_signed.pdf", mixed, local("2024-03-15 10:25"))
        # 5. multipage TIFF: cash deposit slips (structuring under GBP 10k)
        slips = []
        for i, (br, day) in enumerate([("0412", "18"), ("0377", "19"), ("0519", "20")]):
            slips.append(B.scan_image([
                ("h", "THAMESGATE COMMERCIAL BANK (fictional)"),
                "CASH DEPOSIT SLIP",
                f"Branch sort code {br}",
                f"Date: {day} March 2024",
                "Account: Meridian Spares Trading LLP",
                f"IBAN {iban_spaced(S.IBAN_MERIDIAN)}",
                "Notes deposited: GBP 9,500.00",
                "Depositor signature: L. Finch",
            ], f"slip{i}", width=1240, height=1754, rotate=0.9 - i * 0.6))
        self.put(f"{Bf}/Finance/Scans/cash_deposit_slips_2024-03.tif", B.multipage_tiff(slips),
                 local("2024-03-21 17:05"))
        # 6. phone screenshot of a chat with G (text only in pixels)
        self.put(f"{P}/Pictures/Screenshots/Screenshot_20240314-061602.png", B.chat_screenshot("G gate", [
            (False, "its out. released 06:10", "06:11"),
            (True, "good man. Unit 7 by 8", "06:12"),
            (False, "tea money tonight same place", "06:14"),
            (True, "ok. delete this", "06:15"),
        ]), local("2024-03-14 06:16"))

    # ------------------------------------------------------------ mail containers & nesting chains
    def mail_containers(self):
        import mailbox
        ravi_p = "ravi.m.private@mailbox.example"
        mk = lambda i, frm, to, subj, body, at: B.build_email(  # noqa: E731
            msg_id=f"<tb{i}.{hashlib.md5(subj.encode()).hexdigest()[:10]}@mailbox.example>", frm=frm, to=[to], cc=[],
            subject=subj, body=body, when=local(at), mailer="Mozilla Thunderbird 115.8")
        otc = f'{PEOPLE["otc"]["name"]} <{PEOPLE["otc"]["email"]}>'
        me = f"Ravi M <{ravi_p}>"
        tb = [
            mk(1, otc, me, "OTC trade confirmation 2024-03-19",
               f"Trade confirmed: GBP 38,000 cash -> 0.71 BTC. Settled to {S.BTC_RAVI}.\nFee charged to card ending 1111.", "2024-03-19 16:02"),
            mk(2, f'{PEOPLE["viktor"]["name"]} <v.lang.private@mailbox.example>', me, "spare parts - next lot",
               "R, the doctor has the next blue gaskets ready. Same route, Silver Harbour. Send 50% first.", "2024-04-02 09:15"),
            mk(3, me, f'{PEOPLE["viktor"]["name"]} <v.lang.private@mailbox.example>', "Re: spare parts - next lot",
               "Agreed. Booking on Coral Duchess for May. Payment via Baltic Rotor as usual.", "2024-04-02 11:40"),
            mk(4, "Unit 7 Storage <lettings@unit7storage.example>", me, "Unit 7 lease renewal",
               "Dear Mr Mehta, your lease for Unit 7 renews on 1 June. Cash payments are no longer accepted.", "2024-05-02 10:00"),
            mk(5, otc, me, "Account closed",
               "Following our compliance review your account has been closed. Remaining balance returned.", "2024-05-24 12:00"),
        ]
        # Thunderbird local folder: mbox WITHOUT extension + .msf index
        tbdir = self.p("Custodian_A_Ravi_Mehta", "AppData", "Thunderbird", "Profiles", "k3x9q2ty.default-release",
                       "Mail", "Local Folders")
        os.makedirs(tbdir, exist_ok=True)
        ib = os.path.join(tbdir, "Inbox")
        if os.path.exists(ib):
            os.remove(ib)
        mb = mailbox.mbox(ib, create=True)
        for i, data in enumerate(tb):
            m = mailbox.mboxMessage(data)
            m.set_from("-", time.gmtime(1710800000 + i * 1300000))  # Thunderbird style "From - <date>"
            mb.add(m)
        mb.flush()
        mb.close()
        B.touch_time(ib, local("2024-05-24 12:05"))
        self.put("Custodian_A_Ravi_Mehta/AppData/Thunderbird/Profiles/k3x9q2ty.default-release/Mail/Local Folders/Inbox.msf",
                 b"// <!-- <mdb:mork:z v=\"1.4\"/> -->\n< <(a=c)> // (f=iso-8859-1)\n  (B8=subject)(B9=sender)>\n"
                 b"<(80=ns:msg:db:row:scope:msgs:all)>\n{1:^80 {(k^BC:c)(s=9)} }\n", local("2024-05-24 12:05"))
        self.put("Custodian_A_Ravi_Mehta/AppData/Thunderbird/Profiles/k3x9q2ty.default-release/Mail/Local Folders/Trash",
                 b"", local("2024-05-21 01:00"))

        # mboxrd with '>From ' escaping (Laura's private archive)
        def rd_escape(raw: bytes) -> bytes:
            out = []
            for ln in raw.split(b"\n"):
                if ln.lstrip(b">").startswith(b"From "):
                    ln = b">" + ln
                out.append(ln)
            return b"\n".join(out)
        laura_p = "Laura F <laura.f.home@mailbox.example>"
        rd_msgs = [
            B.build_email(msg_id="<rd1.lf@mailbox.example>", frm=me, to=[laura_p], cc=[],
                          subject="your bonus", body="Laura,\n\nFrom now on your bonus goes via the German company.\n"
                          ">From the April lot onwards it is 10%.\nDelete after reading.\n", when=local("2024-03-20 22:10"),
                          mailer="Mozilla Thunderbird 115.8"),
            B.build_email(msg_id="<rd2.lf@mailbox.example>", frm=laura_p, to=[me], cc=[],
                          subject="Re: your bonus", body="From my side all fine. Deposits done at 0412, 0377, 0519.\n"
                          "Each one under 10k as agreed.\n", when=local("2024-03-21 07:45"), in_reply_to="<rd1.lf@mailbox.example>",
                          references=["<rd1.lf@mailbox.example>"], mailer="Apple Mail (2.3774)"),
        ]
        rd = b""
        for i, data in enumerate(rd_msgs):
            data = data.replace(b"\r\n", b"\n")
            rd += b"From laura.f.home@mailbox.example Thu Mar 21 0%d:00:00 2024\n" % i + rd_escape(data).rstrip(b"\n") + b"\n\n"
        self.put("Custodian_B_Laura_Finch/Mail/Private/laura_home.mboxrd", rd, local("2024-05-21 01:30"))

        def mbox_bytes(msgs: list[bytes]) -> bytes:
            out = b""
            for i, data in enumerate(msgs):
                data = data.replace(b"\r\n", b"\n")
                out += b"From MAILER-DAEMON Mon Apr 01 10:%02d:00 2024\n" % i + rd_escape(data).rstrip(b"\n") + b"\n\n"
            return out
        tom = f'{PEOPLE["tom"]["name"]} <{PEOPLE["tom"]["email"]}>'
        sam = f'{PEOPLE["sam"]["name"]} <{PEOPLE["sam"]["email"]}>'
        lau = f'{PEOPLE["laura"]["name"]} <{PEOPLE["laura"]["email"]}>'
        shared = mbox_bytes([
            B.build_email(msg_id="<zip1.ops@northgatefreight.test>", frm=tom, to=[lau], cc=[],
                          subject=f"Booking {S.C_APR} confirmed", body=f"Laura, {S.C_APR} booked for 26 April. Usual 'spare parts' paperwork.",
                          when=local("2024-04-10 09:00")),
            B.build_email(msg_id="<zip2.ops@northgatefreight.test>", frm=lau, to=[tom], cc=[],
                          subject=f"Re: Booking {S.C_APR} confirmed", body="Thanks Tom. Invoice to Baltic Rotor as before.",
                          when=local("2024-04-10 09:30"), in_reply_to="<zip1.ops@northgatefreight.test>",
                          references=["<zip1.ops@northgatefreight.test>"]),
        ])
        # ZIP -> mbox (Laura)
        self.put("Custodian_B_Laura_Finch/Mail/Archive/mail_backup_2024-04.zip",
                 B.zip_bytes([("ops_shared.mbox", shared)], when=(2024, 4, 30, 18, 0, 0)), local("2024-04-30 18:00"))
        # 7z -> zip -> mbox (USB)
        gate = mbox_bytes([
            B.build_email(msg_id="<n1.ops@harbourline.test>", frm=sam, to=[f"Ravi M <{ravi_p}>"], cc=[],
                          subject="gate rota May", body="G is on nights 18-22 May. SH-05 must land in that window. Tea money as usual.",
                          when=local("2024-05-06 20:00")),
            B.build_email(msg_id="<n2.ops@harbourline.test>", frm=f"Ravi M <{ravi_p}>", to=[sam], cc=[],
                          subject="Re: gate rota May", body=f"Booked {S.C_MAY} on {S.VESSEL}, ETA 20 May.",
                          when=local("2024-05-06 21:10"), in_reply_to="<n1.ops@harbourline.test>",
                          references=["<n1.ops@harbourline.test>"]),
        ])
        inner_zip = B.zip_bytes([("mailboxes/ops_private.mbox", gate)], when=(2024, 5, 7, 8, 0, 0))
        self.put("Seized_USB_Drive/Backups/mail_export.7z", B.sevenzip_bytes([("mail_export.zip", inner_zip)]),
                 local("2024-05-07 08:00"))

    # ------------------------------------------------------------ scale filler
    def filler(self, unit: int):
        rng = random.Random(SEED + unit)
        tag = f"{unit:02d}"
        words = ("order delivery invoice pallet warehouse quote supplier customer valve bearing seal impeller "
                 "schedule meeting report freight haulage booking stock audit payroll training safety forklift "
                 "inspection maintenance contract renewal budget forecast").split()
        names = ["Alice Brennan", "Ben Okafor", "Chloe Hughes", "Dev Patel", "Emma Wilson", "Femi Adeyemi", "Gina Rossi",
                 "Harry Lowe", "Isla Murray", "Jonah Price", "Kiran Shah", "Leah Collins"]

        def sentence(n=12):
            return " ".join(rng.choice(words) for _ in range(n)).capitalize() + "."

        def when():
            d = datetime(2022, 1, 3) + timedelta(days=rng.randint(0, 720), hours=rng.randint(7, 18), minutes=rng.randint(0, 59))
            return local(d.strftime("%Y-%m-%d %H:%M"))

        A = f"Custodian_A_Ravi_Mehta/Mailbox_Export_ravi.mehta@meridianspares.test/Archive_{2022 + unit % 2}_part{tag}"
        for i in range(800):
            w = when()
            a, b = rng.sample(names, 2)
            ea = a.lower().replace(" ", ".") + "@meridianspares.test"
            eb = b.lower().replace(" ", ".") + "@" + rng.choice(["orwellbearings.test", "eastangliavalves.test", "example.com"])
            body = "\n\n".join(" ".join(sentence() for _ in range(3)) for _ in range(rng.randint(1, 4)))
            data = B.build_email(msg_id=f"<f{unit}.{i}.{rng.getrandbits(32):08x}@meridianspares.test>", frm=f"{a} <{ea}>",
                                 to=[f"{b} <{eb}>"], cc=[], subject=f"{rng.choice(words).capitalize()} {rng.choice(words)} {rng.randint(100, 999)}",
                                 body=body, when=w)
            self.put(f"{A}/{w:%Y-%m}/{w:%Y-%m-%d %H%M} - filler {i:04d}.eml", data, w)
        Bd = f"Custodian_B_Laura_Finch/Shared_Drive/Operations_part{tag}"
        for i in range(500):
            w = when()
            if i % 2:
                txt = "\n".join(sentence(rng.randint(6, 18)) for _ in range(rng.randint(3, 30)))
                self.put(f"{Bd}/notes/{w:%Y}/note_{i:04d}.txt", txt.encode(), w)
            else:
                rows = "\n".join(f"{w:%Y-%m-%d},{rng.choice(words)},{rng.randint(1, 500)},{rng.random() * 1000:.2f}" for _ in range(rng.randint(5, 60)))
                self.put(f"{Bd}/exports/{w:%Y}/export_{i:04d}.csv", ("date,item,qty,value\n" + rows + "\n").encode(), w)
        for i in range(300):
            w = when()
            if i % 2:
                d = B.docx_document(f"{rng.choice(words).capitalize()} memo {i}", rng.choice(names), w,
                                    [" ".join(sentence() for _ in range(4)) for _ in range(rng.randint(2, 8))])
                self.put(f"{Bd}/docs/{w:%Y}/memo_{i:04d}.docx", d, w)
            else:
                d = B.xlsx_document(rng.choice(names), w, [("Data", ["Date", "Item", "Qty", "Value"],
                                    [[f"{w:%Y-%m-%d}", rng.choice(words), rng.randint(1, 99), rng.randint(10, 9999)] for _ in range(rng.randint(5, 40))])])
                self.put(f"{Bd}/sheets/{w:%Y}/sheet_{i:04d}.xlsx", d, w)
        for i in range(200):
            w = when()
            d = B.pdf_document(f"Delivery note DN-{unit}{i:04d}", rng.choice(names), w,
                               [("p", " ".join(sentence() for _ in range(rng.randint(3, 12))))], creator="Meridian ERP 4.1")
            self.put(f"{Bd}/pdf/{w:%Y}/DN-{unit}{i:04d}.pdf", d, w)
        from PIL import Image
        for i in range(200):
            w = when()
            img = Image.new("RGB", (320, 240), (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255)))
            img = Image.blend(img, Image.effect_noise((320, 240), 40).convert("RGB"), 0.3)
            data = B.jpeg_with_exif(img, w, "Orbis", "Orbis S7", None, quality=75)
            self.put(f"Seized_USB_Drive/Old_Photos_part{tag}/{w:%Y}/IMG_{w:%Y%m%d_%H%M%S}_{i:03d}.jpg", data, w)

    # ------------------------------------------------------------ main
    def run(self):
        os.makedirs(self.out, exist_ok=True)
        for t in TOP + ["README_DEMO.txt"]:
            pth = self.p(t)
            if os.path.isdir(pth):
                shutil.rmtree(pth)
            elif os.path.exists(pth):
                os.remove(pth)
        random.seed(SEED)
        self.build_documents()
        self.build_story_mail()
        self.build_noise_mail()
        self.custodian_b()       # builds ledger used by USB
        self.custodian_a()
        self.write_mail()
        self.phone()
        self.usb()
        self.scans()
        self.mail_containers()
        for unit in range(1, self.scale):
            self.filler(unit)
        self.put("README_DEMO.txt", README.encode("utf-8"))


README = """CASE ANALYSER - DEMO DATASET "OPERATION SILVER HARBOUR"
=========================================================

THIS DATA IS ENTIRELY SYNTHETIC.

Every person, company, vessel, bank, website, e-mail address, phone number,
account number and event in these folders is invented for software
demonstration purposes. Any resemblance to real persons or organisations is
coincidental.

* E-mail addresses use reserved domains (.test / .example).
* Phone numbers come from reserved drama/test ranges (+44 7700 900xxx,
  +1 555-01xx, +91 99999 0xxxx).
* IBANs are checksum-valid but use invented bank codes (e.g. "TEST").
* Card numbers are public payment-industry TEST numbers.
* Crypto addresses are derived from hashes of fictional seed strings;
  nobody holds keys for them.
* IP addresses are from documentation ranges (192.0.2.0/24, 198.51.100.0/24,
  203.0.113.0/24).
* GPS coordinates point at public places (ports, airports, landmarks).
* "WalletSync_setup.exe" is a 4 KiB stub with an MZ header and NO code.

Evidence folders (add each one as separate evidence with its custodian):
  Custodian_A_Ravi_Mehta/       mailbox export (.eml), documents, Chrome history
  Custodian_B_Laura_Finch/      mbox export, finance, encrypted 7z, logs, Firefox
  Phone_Extraction_Sam_Okoro/   logical phone extraction (WhatsApp, Telegram, ...)
  Seized_USB_Drive/             USB stick contents incl. nested archives

Password for Custodian_B_Laura_Finch/Finance/Private/secure_ledger.7z:
    Harbour2024!
(Finance/Archive/old_backup_2023.7z has an unknown password on purpose.)

Scanned (image-only) documents that need OCR: Seized_USB_Drive/Scans/,
Custodian_B_Laura_Finch/Finance/Scans/ (mixed PDF, multipage TIFF) and one
chat screenshot in the phone extraction. Mail stores: Thunderbird "Inbox"
(mbox without extension), an .mboxrd, a zip -> mbox and a 7z -> zip -> mbox.

See demo/DEMO_SCRIPT.md in the Case Analyser source for the walkthrough.
"""


def generate(out_dir: str, scale: int = 1) -> dict:
    t0 = time.time()
    g = Gen(os.path.abspath(out_dir), scale)
    g.run()
    stats: dict[str, int] = {}
    total = 0
    nfiles = 0
    for root, _, files in os.walk(g.out):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower() or "(none)"
            if fn == "History":
                ext = "(sqlite History)"
            stats[ext] = stats.get(ext, 0) + 1
            total += os.path.getsize(os.path.join(root, fn))
            nfiles += 1
    dt = time.time() - t0
    print(f"Demo data written to {g.out}")
    print(f"  {nfiles} files, {total / 1e6:.1f} MB, {dt:.1f} s (scale={scale})")
    for ext, n in sorted(stats.items(), key=lambda x: -x[1]):
        print(f"    {ext:18s} {n}")
    print("  Password for encrypted archive: Harbour2024!")
    return {"files": nfiles, "bytes": total, "seconds": dt, "by_ext": stats}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="./demo_data")
    ap.add_argument("--scale", type=int, default=1)
    a = ap.parse_args()
    generate(a.out, a.scale)
