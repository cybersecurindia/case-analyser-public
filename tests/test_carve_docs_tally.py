"""Tally (Tally.ERP 9 / TallyPrime) XML exports: parser (analyser/extract/parsers/tally.py) and carving.

All data is invented (companies, ledgers, GSTINs follow the Indian format but are fictitious). The XML follows
the structure Tally writes for XML (Data Interchange) exports: ENVELOPE / HEADER / BODY / IMPORTDATA /
REQUESTDESC / REQUESTDATA / TALLYMESSAGE with LEDGER and VOUCHER objects, UDF-prefixed user fields, ``&#4;``
references before reserved names, and UTF-16 (BOM) or ASCII encoding."""
from __future__ import annotations

import io
import random

import pytest

from analyser.core.categories import ARTIFACT_TYPES
from analyser.extract.model import AnalyseOptions, TypeInfo
from analyser.extract.parsers import tally as T
from analyser.image.carve import carve_ranges

COMPANY = "Shree Ganesh Traders (2024-25)"


def _ledger(name, parent, gstin="", ob="", addr=(), state="", pan="", phone="", email=""):
    return f"""  <TALLYMESSAGE xmlns:UDF="TallyUDF">
   <LEDGER NAME="{name}" RESERVEDNAME="">
    <ADDRESS.LIST TYPE="String">{''.join(f'<ADDRESS>{a}</ADDRESS>' for a in addr)}</ADDRESS.LIST>
    <MAILINGNAME.LIST TYPE="String"><MAILINGNAME>{name}</MAILINGNAME></MAILINGNAME.LIST>
    <PARENT>{parent}</PARENT>
    <PARTYGSTIN>{gstin}</PARTYGSTIN>
    <INCOMETAXNUMBER>{pan}</INCOMETAXNUMBER>
    <LEDSTATENAME>{state}</LEDSTATENAME>
    <LEDGERPHONE>{phone}</LEDGERPHONE>
    <EMAIL>{email}</EMAIL>
    <OPENINGBALANCE>{ob}</OPENINGBALANCE>
    <UDF:VATDEALERNATURE.LIST DESC="`VATDealerNature`" ISLIST="YES" TYPE="String" INDEX="10031">
     <UDF:VATDEALERNATURE DESC="`VATDealerNature`">Regular</UDF:VATDEALERNATURE>
    </UDF:VATDEALERNATURE.LIST>
    <LANGUAGENAME.LIST><NAME.LIST TYPE="String"><NAME>{name}</NAME></NAME.LIST></LANGUAGENAME.LIST>
   </LEDGER>
  </TALLYMESSAGE>
"""


SALES = """  <TALLYMESSAGE xmlns:UDF="TallyUDF">
   <VOUCHER REMOTEID="5f1c-0001" VCHKEY="5f1c:00000008" VCHTYPE="Sales" ACTION="Create" OBJVIEW="Invoice Voucher View">
    <DATE>20240405</DATE>
    <GUID>5f1c-0001</GUID>
    <NARRATION>Being goods sold vide invoice SGT/24-25/001</NARRATION>
    <PARTYGSTIN>29ABCDE1234F1Z5</PARTYGSTIN>
    <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
    <VOUCHERNUMBER>SGT/24-25/001</VOUCHERNUMBER>
    <PARTYLEDGERNAME>Kaveri Textiles Pvt Ltd</PARTYLEDGERNAME>
    <PLACEOFSUPPLY>Karnataka</PLACEOFSUPPLY>
    <ISCANCELLED>No</ISCANCELLED>
    <ISINVOICE>Yes</ISINVOICE>
    <ALLINVENTORYENTRIES.LIST>
     <STOCKITEMNAME>Cotton Fabric 60s</STOCKITEMNAME>
     <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
     <RATE>250.00/Mtr</RATE>
     <AMOUNT>100000.00</AMOUNT>
     <ACTUALQTY> 400 Mtr</ACTUALQTY>
     <BILLEDQTY> 400 Mtr</BILLEDQTY>
     <ACCOUNTINGALLOCATIONS.LIST>
      <LEDGERNAME>Sales @ 18%</LEDGERNAME>
      <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
      <AMOUNT>100000.00</AMOUNT>
     </ACCOUNTINGALLOCATIONS.LIST>
    </ALLINVENTORYENTRIES.LIST>
    <LEDGERENTRIES.LIST>
     <LEDGERNAME>Kaveri Textiles Pvt Ltd</LEDGERNAME>
     <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
     <AMOUNT>-118000.00</AMOUNT>
     <BILLALLOCATIONS.LIST><NAME>SGT/24-25/001</NAME><BILLTYPE>New Ref</BILLTYPE><AMOUNT>-118000.00</AMOUNT>
     </BILLALLOCATIONS.LIST>
    </LEDGERENTRIES.LIST>
    <LEDGERENTRIES.LIST>
     <LEDGERNAME>Output CGST 9%</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>9000.00</AMOUNT>
    </LEDGERENTRIES.LIST>
    <LEDGERENTRIES.LIST>
     <LEDGERNAME>Output SGST 9%</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>9000.00</AMOUNT>
    </LEDGERENTRIES.LIST>
    <UDF:EXPORTINFO.LIST DESC="`ExportInfo`"><UDF:EXPORTINFO DESC="`ExportInfo`">none</UDF:EXPORTINFO>
    </UDF:EXPORTINFO.LIST>
   </VOUCHER>
  </TALLYMESSAGE>
"""


def _receipt(i):
    d = f"202404{10 + i % 18:02d}"
    return f"""  <TALLYMESSAGE xmlns:UDF="TallyUDF">
   <VOUCHER REMOTEID="5f1c-r{i:04d}" VCHTYPE="Receipt" ACTION="Create" OBJVIEW="Accounting Voucher View">
    <DATE>{d}</DATE>
    <NARRATION>Cheque received against SGT/24-25/001 &amp; earlier dues</NARRATION>
    <VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>
    <VOUCHERNUMBER>{i + 1}</VOUCHERNUMBER>
    <PARTYLEDGERNAME>Kaveri Textiles Pvt Ltd</PARTYLEDGERNAME>
    <ALLLEDGERENTRIES.LIST>
     <LEDGERNAME>Kaveri Textiles Pvt Ltd</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
     <AMOUNT>{50000 + i}.00</AMOUNT>
    </ALLLEDGERENTRIES.LIST>
    <ALLLEDGERENTRIES.LIST>
     <LEDGERNAME>HDFC Bank A/c 50100012345678</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
     <AMOUNT>-{50000 + i}.00</AMOUNT>
     <BANKALLOCATIONS.LIST>
      <DATE>{d}</DATE><INSTRUMENTDATE>{d}</INSTRUMENTDATE><TRANSACTIONTYPE>Cheque</TRANSACTIONTYPE>
      <INSTRUMENTNUMBER>{445566 + i}</INSTRUMENTNUMBER><PAYMENTFAVOURING>Shree Ganesh Traders</PAYMENTFAVOURING>
      <AMOUNT>-{50000 + i}.00</AMOUNT>
     </BANKALLOCATIONS.LIST>
    </ALLLEDGERENTRIES.LIST>
   </VOUCHER>
  </TALLYMESSAGE>
"""


def tally_export(n_receipts: int = 3, company_master: bool = False, period: bool = False) -> str:
    sv = f"<SVCURRENTCOMPANY>{COMPANY}</SVCURRENTCOMPANY>"
    if period:
        sv += "<SVFROMDATE>20240401</SVFROMDATE><SVTODATE>20250331</SVTODATE>"
    out = [f"""<ENVELOPE>
 <HEADER>
  <TALLYREQUEST>Import Data</TALLYREQUEST>
 </HEADER>
 <BODY>
  <IMPORTDATA>
   <REQUESTDESC>
    <REPORTNAME>All Masters</REPORTNAME>
    <STATICVARIABLES>{sv}</STATICVARIABLES>
   </REQUESTDESC>
   <REQUESTDATA>
  <TALLYMESSAGE xmlns:UDF="TallyUDF">
   <GROUP NAME="Sundry Debtors" RESERVEDNAME="Sundry Debtors"><PARENT>&#4; Primary</PARENT></GROUP>
  </TALLYMESSAGE>
"""]
    if company_master:
        out.append("""  <TALLYMESSAGE xmlns:UDF="TallyUDF">
   <COMPANY NAME="Shree Ganesh Traders" RESERVEDNAME="">
    <BASICCOMPANYFORMALNAME>Shree Ganesh Traders</BASICCOMPANYFORMALNAME>
    <GSTREGISTRATIONNUMBER>27AAPFS1234M1Z9</GSTREGISTRATIONNUMBER>
    <INCOMETAXNUMBER>AAPFS1234M</INCOMETAXNUMBER><STATENAME>Maharashtra</STATENAME>
    <STARTINGFROM>20240401</STARTINGFROM><BOOKSFROM>20240401</BOOKSFROM>
   </COMPANY>
  </TALLYMESSAGE>
""")
    out.append(_ledger("Kaveri Textiles Pvt Ltd", "Sundry Debtors", "29ABCDE1234F1Z5", "-125000.00",
                       ("No. 14, 2nd Cross, Gandhinagar", "Bengaluru"), "Karnataka", "ABCDE1234F", "+91 80 4000 1234",
                       "accounts@kaveri.example.in"))
    out.append(_ledger("Narmada Steel Suppliers", "Sundry Creditors", "24PQRSX6789K1Z2", "48000.00",
                       ("Plot 7, GIDC Estate", "Vadodara"), "Gujarat"))
    out.append(_ledger("HDFC Bank A/c 50100012345678", "Bank Accounts"))
    out.append(_ledger("Sales @ 18%", "Sales Accounts"))
    out.append(_ledger("Output CGST 9%", "Duties &amp; Taxes"))
    out.append(SALES)
    out += [_receipt(i) for i in range(n_receipts)]
    out.append("   </REQUESTDATA>\n  </IMPORTDATA>\n </BODY>\n</ENVELOPE>\n")
    return "".join(out)


def _enc(x: str, how: str) -> bytes:
    if how == "utf16":
        return b"\xff\xfe" + x.encode("utf-16-le")
    if how == "utf16decl":
        return b"\xff\xfe" + ('<?xml version="1.0" encoding="UTF-16"?>\r\n' + x).encode("utf-16-le")
    if how == "utf8decl":
        return ('<?xml version="1.0" encoding="UTF-8"?>\n' + x).encode()
    return x.encode("ascii")


def _parse(data: bytes, limit: int = 10_000):
    return T.parse_tally_xml(lambda: io.BytesIO(data), "export.xml", len(data), limit)


# ------------------------------------------------------------------------------------------- parser
@pytest.mark.parametrize("how", ["ascii", "utf16", "utf16decl", "utf8decl"])
def test_vouchers_and_ledgers(how):
    data = _enc(tally_export(3), how)
    assert T.is_tally_xml(data[:65536])
    arts, comms, meta = _parse(data)
    assert comms == []
    tm = meta["tally"]
    assert tm["company"] == COMPANY and tm["format"] == "data interchange" and tm["report"] == "All Masters"
    assert tm["vouchers"] == 4 and tm["ledgers"] == 5 and tm["counts"]["GROUP"] == 1 and "error" not in tm
    assert tm["period"] == {"from": "2024-04-05", "to": "2024-04-12", "source": "voucher dates"}
    assert all(a["category"] == "Financial" for a in arts)
    sale = next(a for a in arts if a["type"] == "finance.voucher" and a["data"]["voucher_type"] == "Sales")
    d = sale["data"]
    assert (d["number"], d["date"], d["party"], d["amount"]) == ("SGT/24-25/001", "2024-04-05",
                                                                  "Kaveri Textiles Pvt Ltd", 118000.0)
    assert d["party_gstin"] == "29ABCDE1234F1Z5" and d["balanced"] and d["invoice"] is True and not d["cancelled"]
    les = {e["ledger"]: e for e in d["ledger_entries"]}
    assert les["Kaveri Textiles Pvt Ltd"]["dr_cr"] == "Dr" and les["Kaveri Textiles Pvt Ltd"]["amount_raw"] == "-118000.00"
    assert les["Sales @ 18%"]["dr_cr"] == "Cr" and les["Sales @ 18%"]["via"] == "inventory allocation"
    assert les["Kaveri Textiles Pvt Ltd"]["bills"] == ["SGT/24-25/001"]
    assert d["inventory"][0] == {"item": "Cotton Fabric 60s", "qty": "400 Mtr", "rate": "250.00/Mtr",
                                 "amount": 100000.0}
    assert sale["ts"] == 1712275200.0 and sale["locator"] == "tally:voucher:5f1c-0001"
    rc = next(a for a in arts if a["data"].get("number") == "2")
    bank = next(e for e in rc["data"]["ledger_entries"] if e["ledger"].startswith("HDFC"))
    assert bank["bank"][0] == {"transactiontype": "Cheque", "instrumentnumber": "445567",
                               "instrumentdate": "2024-04-11", "paymentfavouring": "Shree Ganesh Traders"}
    kav = next(a for a in arts if a["type"] == "finance.ledger" and a["data"]["name"].startswith("Kaveri"))["data"]
    assert (kav["group"], kav["gstin"], kav["pan"], kav["opening_balance"], kav["opening_dr_cr"]) == \
        ("Sundry Debtors", "29ABCDE1234F1Z5", "ABCDE1234F", 125000.0, "Dr")
    assert kav["address"] == "No. 14, 2nd Cross, Gandhinagar, Bengaluru" and kav["state"] == "Karnataka"
    nar = next(a for a in arts if a["type"] == "finance.ledger" and a["data"]["name"].startswith("Narmada"))["data"]
    assert nar["opening_dr_cr"] == "Cr" and nar["opening_balance"] == 48000.0
    duties = next(a for a in arts if a["data"].get("name") == "Output CGST 9%")["data"]
    assert duties["group"] == "Duties & Taxes"


def test_company_master_and_export_period():
    arts, _, meta = _parse(_enc(tally_export(1, company_master=True, period=True), "ascii"))
    tm = meta["tally"]
    assert tm["company_details"]["gstin"] == "27AAPFS1234M1Z9" and tm["company_details"]["pan"] == "AAPFS1234M"
    assert tm["company"] == "Shree Ganesh Traders"
    assert tm["period"] == {"from": "2024-04-01", "to": "2025-03-31", "source": "export variables"}


def test_limit_and_streaming_large_export():
    data = _enc(tally_export(3000), "utf16")                 # > 1 MiB: several decoder chunks
    assert len(data) > 3 * (1 << 20)
    arts, _, meta = _parse(data, limit=10_000)
    assert meta["tally"]["vouchers"] == 3001 and len({a["locator"] for a in arts}) == len(arts)
    arts, _, meta = _parse(data, limit=100)
    assert len(arts) == 100 and meta["tally"]["truncated_at"] == 100


def test_truncated_export_keeps_complete_objects():
    data = _enc(tally_export(10), "ascii")
    cut = data.find(b"<VOUCHER REMOTEID=\"5f1c-r0005\"") + 40
    arts, _, meta = _parse(data[:cut])
    assert meta["tally"]["vouchers"] == 6 and "error" in meta["tally"]


def test_report_format_day_book():
    x = ("<ENVELOPE>\r\n"
         + "".join(f"<DSPVCHDATE>{d}</DSPVCHDATE><DSPVCHLEDACCOUNT>{p}</DSPVCHLEDACCOUNT><DSPVCHTYPE>{t}</DSPVCHTYPE>"
                   f"<DSPVCHDRAMT>{dr}</DSPVCHDRAMT><DSPVCHCRAMT>{cr}</DSPVCHCRAMT>\r\n"
                   for d, p, t, dr, cr in (("5-Apr-2024", "Kaveri Textiles Pvt Ltd", "Sales", "-118000.00", ""),
                                           ("10-Apr-2024", "Cash", "Receipt", "", "50000.00"),
                                           ("not a date", "x", "y", "", "")))
         + "</ENVELOPE>\r\n")
    data = _enc(x, "utf16")
    assert T.is_tally_xml(data)
    arts, _, meta = _parse(data)
    assert meta["tally"]["format"] == "report" and [a["data"]["date"] for a in arts] == ["2024-04-05", "2024-04-10"]
    assert arts[0]["data"]["amount"] == 118000.0 and arts[0]["data"]["dr_cr"] == "Dr"
    assert arts[1]["data"]["dr_cr"] == "Cr" and arts[1]["type"] == "finance.voucher"


def test_helpers_and_detection():
    assert T.amount("-1,18,000.00") == -118000.0 and T.amount("9000") == 9000.0
    assert T.amount("-$100.00 @ \u20b9 83.00/$ = -\u20b9 8300.00") == -8300.0 and T.amount("") is None
    assert T.tally_date("20240405") == "2024-04-05" and T.tally_date("5-Apr-24") == "2024-04-05"
    assert not T.is_tally_xml(b'<?xml version="1.0"?><orders><order/></orders>')
    assert not T.is_tally_xml(b"<ENVELOPE><X/></ENVELOPE>")
    assert ARTIFACT_TYPES["finance.voucher"] == ARTIFACT_TYPES["finance.ledger"] == "Financial"


def test_pipeline_hook_run():
    data = _enc(tally_export(2), "utf16")
    opts = AnalyseOptions()
    r = T.run(lambda: io.BytesIO(data), "Daybook.xml", len(data), TypeInfo(ext="xml", category="Data File"), opts)
    assert r and len(r["artifacts"]) == 8 and r["meta"]["support_level"] == "full"
    assert "29ABCDE1234F1Z5" in r["text"] and "445566" in r["text"] and "ABCDE1234F" in r["text"]
    assert r["doc_time"] == 1712275200.0
    assert T.run(lambda: io.BytesIO(b"<a/>"), "x.xml", 4, TypeInfo(ext="xml"), opts) is None
    assert T.run(lambda: io.BytesIO(data), "x.pdf", len(data), TypeInfo(ext="pdf"), opts) is None


# ------------------------------------------------------------------------------------------- carving
@pytest.mark.parametrize("how", ["ascii", "utf16", "utf16decl", "utf8decl"])
def test_deleted_tally_export_carved_and_parsed(how):
    data = _enc(tally_export(5), how)
    rnd = random.Random(5)
    buf = rnd.randbytes(16384) + data + rnd.randbytes(9000)
    rep = carve_ranges(lambda o, n: buf[o:o + n], len(buf), [(0, len(buf))], {"types": ["tally", "xml"]})
    f = next(x for x in rep["files"] if x["offset"] == 16384)
    assert f["type"] == "tally" and f["validation"] == "valid" and f["length"] == len(data)
    carved = buf[f["offset"]:f["offset"] + f["length"]]
    arts, _, meta = _parse(carved)
    assert meta["tally"]["vouchers"] == 6 and meta["tally"]["ledgers"] == 5


def test_overwritten_tally_export_partial():
    data = _enc(tally_export(20), "utf16")
    cut = (len(data) // 2) & ~1
    buf = bytes(4096) + data[:cut] + bytes(8192)
    rep = carve_ranges(lambda o, n: buf[o:o + n], len(buf), [(0, len(buf))], {"types": ["tally"]})
    f = next(x for x in rep["files"] if x["offset"] == 4096)
    assert f["validation"] == "partial" and f["type"] == "tally" and f["length"] <= cut + 2
    arts, _, meta = _parse(buf[4096:4096 + f["length"]])
    assert meta["tally"]["ledgers"] == 5 and meta["tally"]["vouchers"] >= 5


def test_binary_tally_files_recognised_by_name_only():
    assert T.tally_binary_kind("D:/Tally/Data/10000/Company.900") == "company data (ERP 9 / TallyPrime < 3)"
    assert T.tally_binary_kind(r"C:\TallyPrime\data\10001\TranMgr.1800") == "company data (TallyPrime 3+)"
    assert T.tally_binary_kind("LinkMgr.900") and T.tally_binary_kind("CmpSave.1800")
    assert T.tally_binary_kind("TBK900.001") == "backup (ERP 9)"
    assert T.tally_binary_kind("TBK1800_10000.001") == "backup (TallyPrime)"
    assert T.tally_binary_kind("TDBK1800_10000.001") == "backup (TallyPrime)"
    assert T.tally_binary_kind("report.900.pdf") is None and T.tally_binary_kind("Company.txt") is None
