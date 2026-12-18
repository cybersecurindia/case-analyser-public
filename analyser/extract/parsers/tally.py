"""Tally (Tally.ERP 9 / TallyPrime) XML exports -> ``finance.voucher`` and ``finance.ledger`` artifacts.

Tally writes XML in two shapes, both with an ``<ENVELOPE>`` root:

* data interchange (Export > XML (Data Interchange), Tally ODBC/XML server responses, import files)::

      <ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER>
       <BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME>
         <STATICVARIABLES><SVCURRENTCOMPANY>..</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>
        <REQUESTDATA><TALLYMESSAGE>
          <VOUCHER VCHTYPE="Sales" ...><DATE>20240405</DATE><VOUCHERNUMBER>..</VOUCHERNUMBER>
            <PARTYLEDGERNAME>..</PARTYLEDGERNAME><NARRATION>..</NARRATION>
            <ALLLEDGERENTRIES.LIST><LEDGERNAME>..</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
              <AMOUNT>-11800.00</AMOUNT></ALLLEDGERENTRIES.LIST> ...</VOUCHER>
          <LEDGER NAME=".."><PARENT>Sundry Debtors</PARENT><PARTYGSTIN>..</PARTYGSTIN>
            <OPENINGBALANCE>-5000.00</OPENINGBALANCE> ...</LEDGER>
        </TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>

* report format (a displayed report such as Day Book exported as XML): flat ``DSP*`` tags under ENVELOPE
  (DSPVCHDATE, DSPVCHLEDACCOUNT, DSPVCHTYPE, DSPVCHDRAMT, DSPVCHCRAMT ...). Day Book rows are read best-effort;
  other reports are only counted (meta).

Sign convention (Tally XML): debit amounts are negative, credit amounts positive; ``ISDEEMEDPOSITIVE=Yes`` marks a
debit entry. Artifacts store the absolute amount with ``dr_cr`` ('Dr'/'Cr') and keep Tally's raw string.
Exports can be UTF-16 (BOM) or ASCII/UTF-8; numeric references that XML forbids (Tally writes ``&#4;`` before
reserved names such as "&#4; Primary") are removed before parsing; namespace prefixes (``UDF:``) are flattened.
Dates (YYYYMMDD) carry no time zone: ``ts`` is 00:00 UTC of the voucher date and ``data.date`` the plain date.

Binary Tally company data (Company.900/.1800, Manager, TranMgr, LinkMgr, CmpSave) and backups (TBK900.001,
TBK1800_<n>.001) are proprietary and undocumented: they are recognised by name only, never parsed here.
"""
from __future__ import annotations

import codecs
import datetime as _dt
import re
import xml.etree.ElementTree as ET
from typing import Optional

from . import art

ENVELOPE_MARKERS = (b"TALLYMESSAGE", b"TALLYREQUEST", b"REQUESTDESC", b"IMPORTDATA")
_BAD_REF = re.compile(r"&#(?:x([0-9A-Fa-f]{1,6})|([0-9]{1,7}));")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_PREFIX = re.compile(r"(</?)([A-Za-z_][\w.\-]*):(?=[A-Za-z_])")
_DECL = re.compile(r"^\s*<\?xml[^>]*\?>")
_NUM = re.compile(r"-?\d+(?:\.\d+)?")
CHUNK = 1 << 20
MAX_LINES = 50          # ledger / inventory entries kept per voucher


# ------------------------------------------------------------------------------------------- detection
def _head_text(head: bytes) -> str:
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return head[2:len(head) & ~1].decode("utf-16-le" if head[:2] == b"\xff\xfe" else "utf-16-be", "replace")
    if len(head) > 4 and head[1:2] == b"\x00" and head[3:4] == b"\x00":
        return head[:len(head) & ~1].decode("utf-16-le", "replace")
    return head.decode("utf-8", "replace")


def is_tally_xml(head: bytes) -> bool:
    """True when the first bytes (64 KiB is plenty) are a Tally XML export (ENVELOPE + Tally markers)."""
    t = _head_text(head[:65536]).lstrip("\ufeff \t\r\n")
    t = _DECL.sub("", t, count=1).lstrip()
    if not t.startswith("<ENVELOPE"):
        return False
    tb = t[:65536].encode("utf-8", "replace")
    return any(m in tb for m in ENVELOPE_MARKERS) or len(re.findall(rb"<DSP[A-Z]+", tb)) >= 3


_TALLY_DATA = re.compile(r"^(company|cmpsave|manager|tranmgr|transmgr|linkmgr|lnkmgr|cmpinfo|sync\w*|"
                         r"tr\d{5})\.(900|1800)$", re.I)
_TALLY_BACKUP = re.compile(r"^(tbk900|t?dbk?1800(_\d{1,6})?|tbk1800(_\d{1,6})?)\.\d{3}$", re.I)


def tally_binary_kind(name: str) -> Optional[str]:
    """Name-only recognition of Tally binary files (their content format is proprietary / undocumented):
    'company data (ERP 9 / TallyPrime < 3)', 'company data (TallyPrime 3+)', 'backup (ERP 9)',
    'backup (TallyPrime)' or None. Company data lives in a numbered company folder (e.g. 10000/Company.900)."""
    base = re.split(r"[\\/]", name or "")[-1]
    m = _TALLY_DATA.match(base)
    if m:
        return "company data (ERP 9 / TallyPrime < 3)" if m.group(2) == "900" else "company data (TallyPrime 3+)"
    if _TALLY_BACKUP.match(base):
        return "backup (ERP 9)" if base.lower().startswith("tbk900") else "backup (TallyPrime)"
    return None


# ------------------------------------------------------------------------------------------- value helpers
def _txt(el, tag: str) -> str:
    if el is None:
        return ""
    c = el.find(tag)
    return (c.text or "").strip() if c is not None and c.text else ""


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\x04", "")).strip()


def amount(s: str) -> Optional[float]:
    """Tally amount string -> float (sign kept). Handles '-11800.00', '1,180.00', forex '-$10 @ ... = -₹ 830.00'."""
    if not s:
        return None
    s = s.strip()
    if "=" in s:
        s = s.split("=")[-1]
    neg = s.lstrip().startswith("-") or s.lstrip().startswith("(")
    m = _NUM.search(s.replace(",", ""))
    if not m:
        return None
    v = abs(float(m.group()))
    return -v if neg else v


def tally_date(s: str) -> Optional[str]:
    s = (s or "").strip()
    for fmt in ("%Y%m%d", "%d-%b-%Y", "%d-%b-%y", "%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _ts(iso: Optional[str]) -> Optional[float]:
    if not iso:
        return None
    d = _dt.date.fromisoformat(iso)
    return _dt.datetime(d.year, d.month, d.day, tzinfo=_dt.timezone.utc).timestamp()


def _yes(s: str) -> Optional[bool]:
    s = (s or "").strip().lower()
    return True if s == "yes" else (False if s == "no" else None)


def _list_texts(el, path: str) -> list[str]:
    return [_clean(x.text) for x in el.findall(path) if x.text and _clean(x.text)]


# ------------------------------------------------------------------------------------------- masters
def _ledger_entry(le, via: str = "") -> dict:
    raw = _txt(le, "AMOUNT")
    a = amount(raw)
    deemed = _yes(_txt(le, "ISDEEMEDPOSITIVE"))
    drcr = "Dr" if deemed else ("Cr" if deemed is False else ("Dr" if (a or 0) < 0 else "Cr"))
    d = {"ledger": _clean(_txt(le, "LEDGERNAME")), "amount": abs(a) if a is not None else None, "dr_cr": drcr,
         "amount_raw": raw}
    bills = [_clean(_txt(b, "NAME")) for b in le.findall("BILLALLOCATIONS.LIST") if _txt(b, "NAME")]
    if bills:
        d["bills"] = bills[:10]
    banks = []
    for b in le.findall("BANKALLOCATIONS.LIST"):
        bk = {k.lower(): _clean(_txt(b, k)) for k in ("TRANSACTIONTYPE", "INSTRUMENTNUMBER", "INSTRUMENTDATE",
                                                       "PAYMENTFAVOURING", "BANKNAME", "IFSCODE", "ACCOUNTNUMBER",
                                                       "UNIQUEREFERENCENUMBER", "BANKERSDATE") if _txt(b, k)}
        if bk.get("instrumentdate"):
            bk["instrumentdate"] = tally_date(bk["instrumentdate"]) or bk["instrumentdate"]
        if bk:
            banks.append(bk)
    if banks:
        d["bank"] = banks[:5]
    if via:
        d["via"] = via
    return d


def voucher_data(v, company: str = "") -> dict:
    date = tally_date(_txt(v, "DATE"))
    vtype = _clean(_txt(v, "VOUCHERTYPENAME") or v.get("VCHTYPE") or "")
    entries = []
    for tag in ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST"):
        for le in v.findall(tag):
            entries.append(_ledger_entry(le))
    inv = []
    for tag in ("ALLINVENTORYENTRIES.LIST", "INVENTORYENTRIES.LIST"):
        for ie in v.findall(tag):
            a = amount(_txt(ie, "AMOUNT"))
            inv.append({"item": _clean(_txt(ie, "STOCKITEMNAME")), "qty": _clean(_txt(ie, "BILLEDQTY")
                                                                              or _txt(ie, "ACTUALQTY")),
                        "rate": _clean(_txt(ie, "RATE")), "amount": abs(a) if a is not None else None})
            for aa in ie.findall("ACCOUNTINGALLOCATIONS.LIST"):
                entries.append(_ledger_entry(aa, via="inventory allocation"))
    party = _clean(_txt(v, "PARTYLEDGERNAME") or _txt(v, "PARTYNAME"))
    dr = sum(e["amount"] or 0 for e in entries if e["dr_cr"] == "Dr")
    cr = sum(e["amount"] or 0 for e in entries if e["dr_cr"] == "Cr")
    total = round(dr or cr, 2)
    party_amt = next((e["amount"] for e in entries if party and e["ledger"] == party and e["amount"] is not None),
                     None)
    d = {"voucher_type": vtype, "number": _clean(_txt(v, "VOUCHERNUMBER")), "date": date,
         "party": party, "party_gstin": _clean(_txt(v, "PARTYGSTIN")), "amount": party_amt if party_amt else total,
         "total_debit": round(dr, 2), "total_credit": round(cr, 2), "balanced": abs(dr - cr) < 0.005,
         "narration": _clean(_txt(v, "NARRATION")), "reference": _clean(_txt(v, "REFERENCE")),
         "ledger_entries": entries[:MAX_LINES], "currency": "INR", "source": "Tally XML export",
         "company": company}
    for k, tag in (("cancelled", "ISCANCELLED"), ("optional", "ISOPTIONAL"), ("invoice", "ISINVOICE")):
        y = _yes(_txt(v, tag))
        if y is not None:
            d[k] = y
    for k, tag in (("guid", "GUID"), ("place_of_supply", "PLACEOFSUPPLY"), ("state", "STATENAME"),
                   ("buyer", "BASICBUYERNAME"), ("effective_date", "EFFECTIVEDATE"),
                   ("reference_date", "REFERENCEDATE"), ("alter_id", "ALTERID"), ("master_id", "MASTERID"),
                   ("entered_by", "ENTEREDBY")):
        t = _clean(_txt(v, tag))
        if t:
            d[k] = tally_date(t) if k.endswith("date") and tally_date(t) else t
    if v.get("REMOTEID"):
        d["remote_id"] = v.get("REMOTEID")
    if v.get("ACTION"):
        d["action"] = v.get("ACTION")
    if inv:
        d["inventory"] = inv[:MAX_LINES]
    if len(entries) > MAX_LINES:
        d["ledger_entries_total"] = len(entries)
    return {k: v for k, v in d.items() if v not in ("", None, [])}


def _ledger_name(el) -> str:
    n = el.get("NAME") or _txt(el, "NAME")
    if not n:
        names = _list_texts(el, "LANGUAGENAME.LIST/NAME.LIST/NAME") or _list_texts(el, "NAME.LIST/NAME")
        n = names[0] if names else ""
    return _clean(n)


def ledger_data(el, company: str = "") -> dict:
    ob_raw = _txt(el, "OPENINGBALANCE")
    ob = amount(ob_raw)
    gstins = [x for x in (_txt(el, "PARTYGSTIN"), _txt(el, "GSTIN")) if x]
    for reg in el.findall("LEDGSTREGDETAILS.LIST"):
        if _txt(reg, "GSTIN"):
            gstins.append(_txt(reg, "GSTIN"))
    addr = _list_texts(el, "ADDRESS.LIST/ADDRESS")
    state = _txt(el, "LEDSTATENAME") or _txt(el, "STATENAME")
    pincode = _txt(el, "PINCODE")
    mailing = _list_texts(el, "MAILINGNAME.LIST/MAILINGNAME")
    for md in el.findall("LEDMAILINGDETAILS.LIST"):             # TallyPrime 3+: dated mailing details
        addr = addr or _list_texts(md, "ADDRESS.LIST/ADDRESS")
        state = state or _txt(md, "STATE")
        pincode = pincode or _txt(md, "PINCODE")
        mailing = mailing or ([_clean(_txt(md, "MAILINGNAME"))] if _txt(md, "MAILINGNAME") else [])
    d = {"name": _ledger_name(el), "group": _clean(_txt(el, "PARENT")),
         "gstin": _clean(gstins[-1]) if gstins else "", "pan": _clean(_txt(el, "INCOMETAXNUMBER")),
         "opening_balance": abs(ob) if ob is not None else None,
         "opening_dr_cr": ("Dr" if ob < 0 else "Cr") if ob else None, "opening_balance_raw": ob_raw,
         "address": ", ".join(addr), "state": _clean(state), "pincode": _clean(pincode),
         "country": _clean(_txt(el, "COUNTRYNAME") or _txt(el, "COUNTRYOFRESIDENCE")),
         "mailing_name": mailing[0] if mailing else "",
         "gst_registration_type": _clean(_txt(el, "GSTREGISTRATIONTYPE")),
         "phone": _clean(_txt(el, "LEDGERPHONE")), "mobile": _clean(_txt(el, "LEDGERMOBILE")),
         "contact": _clean(_txt(el, "LEDGERCONTACT")), "email": _clean(_txt(el, "EMAIL")),
         "bank_account": _clean(_txt(el, "BANKDETAILS") or _txt(el, "ACCOUNTNUMBER")),
         "ifsc": _clean(_txt(el, "IFSCODE") or _txt(el, "IFSCCODE")),
         "bank_account_holder": _clean(_txt(el, "BANKACCHOLDERNAME")),
         "guid": _clean(_txt(el, "GUID")), "currency": "INR", "source": "Tally XML export", "company": company}
    return {k: v for k, v in d.items() if v not in ("", None, [])}


def company_data(el) -> dict:
    d = {"name": _clean(el.get("NAME") or _txt(el, "NAME") or _txt(el, "BASICCOMPANYFORMALNAME")),
         "formal_name": _clean(_txt(el, "BASICCOMPANYFORMALNAME")),
         "gstin": _clean(_txt(el, "GSTREGISTRATIONNUMBER") or _txt(el, "GSTIN") or _txt(el, "PARTYGSTIN")),
         "pan": _clean(_txt(el, "INCOMETAXNUMBER")), "state": _clean(_txt(el, "STATENAME")),
         "address": ", ".join(_list_texts(el, "ADDRESS.LIST/ADDRESS")), "email": _clean(_txt(el, "EMAIL")),
         "books_from": tally_date(_txt(el, "BOOKSFROM")), "starting_from": tally_date(_txt(el, "STARTINGFROM"))}
    return {k: v for k, v in d.items() if v}


# ------------------------------------------------------------------------------------------- streaming reader
def _encoding(head: bytes) -> str:
    if head[:2] == b"\xff\xfe":
        return "utf-16-le"
    if head[:2] == b"\xfe\xff":
        return "utf-16-be"
    if head[:3] == b"\xef\xbb\xbf":
        return "utf-8-sig"
    if len(head) > 4 and head[1:2] == b"\x00" and head[3:4] == b"\x00":
        return "utf-16-le"
    try:
        head[:CHUNK].decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as e:
        return "utf-8" if e.start >= len(head[:CHUNK]) - 4 else "cp1252"


def _sanitize(t: str) -> str:
    def rep(m):
        try:
            cp = int(m.group(1), 16) if m.group(1) else int(m.group(2))
        except ValueError:
            return ""
        ok = cp in (9, 10, 13) or 0x20 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD or 0x10000 <= cp <= 0x10FFFF
        return m.group() if ok else ""
    t = _BAD_REF.sub(rep, t)
    t = _CTRL.sub("", t)
    return _PREFIX.sub(r"\1\2_", t)


def _chunks(opener):
    """Decoded, sanitised text chunks of the export (XML declaration removed; split points safe)."""
    with opener() as f:
        head = f.read(CHUNK)
        enc = _encoding(head)
        dec = codecs.getincrementaldecoder(enc)(errors="replace")
        carry = ""
        first = True
        data = head
        while True:
            t = carry + dec.decode(data, final=not data)
            if first:
                t = _DECL.sub("", t.lstrip("\ufeff"), count=1)
                first = False
            if not data:
                if t:
                    yield _sanitize(t)
                return
            lo = max(0, len(t) - 64)           # keep a possibly split "&#..;" / "<PREFIX:" for the next round
            cut = max(t.rfind("<", lo), t.rfind("&", lo))
            if cut >= 0:
                carry, t = t[cut:], t[:cut]
            else:
                carry = ""
            if t:
                yield _sanitize(t)
            data = f.read(CHUNK)


# ------------------------------------------------------------------------------------------- parser
def parse_tally_xml(opener, name: str, size: int, limit: int = 200_000) -> tuple[list, list, dict]:
    """(artifacts, comms, meta) for a Tally XML export. ``comms`` is always empty (ledger postings are not
    communications); meta holds the company, period, report name, counts and errors."""
    arts: list = []
    meta: dict = {"tally": {"format": None, "report": None, "company": None, "counts": {}}}
    tm = meta["tally"]
    counts: dict = {}
    static: dict = {}
    company: dict = {}
    dsp_row: dict = {}
    dsp_rows = 0
    dates: list = []
    truncated = False
    parser = ET.XMLPullParser(events=("start", "end"))
    stack: list = []

    def add(a):
        nonlocal truncated
        if len(arts) >= limit:
            truncated = True
            return
        arts.append(a)

    def cname():
        return company.get("name") or static.get("SVCURRENTCOMPANY", "")

    def flush_dsp():
        nonlocal dsp_rows
        if not dsp_row:
            return
        date = tally_date(dsp_row.get("DSPVCHDATE", ""))
        if date:
            dr = amount(dsp_row.get("DSPVCHDRAMT", ""))
            cr = amount(dsp_row.get("DSPVCHCRAMT", ""))
            amt = abs(dr) if dr else (abs(cr) if cr else None)
            led = _clean(dsp_row.get("DSPVCHLEDACCOUNT") or dsp_row.get("DSPVCHITEMACCOUNT") or "")
            d = {"voucher_type": _clean(dsp_row.get("DSPVCHTYPE", "")), "date": date, "party": led,
                 "number": _clean(dsp_row.get("DSPVCHNUMBER", "") or dsp_row.get("DSPVCHVOUCHERNUMBER", "")),
                 "amount": amt, "dr_cr": "Dr" if dr else ("Cr" if cr else None), "currency": "INR",
                 "source": "Tally XML export (report format)", "company": cname()}
            d = {k: v for k, v in d.items() if v not in ("", None)}
            dates.append(date)
            dsp_rows += 1
            add(art("finance.voucher", _ts(date), _vtitle(d), d, f"tally:report-row:{dsp_rows}"))
        dsp_row.clear()

    errors = None
    try:
        for chunk in _chunks(opener):
            parser.feed(chunk)
            for ev, el in parser.read_events():
                if ev == "start":
                    stack.append(el.tag)
                    continue
                stack.pop()
                tag = el.tag
                depth = len(stack)
                parent = stack[-1] if stack else ""
                if tag in ("SVCURRENTCOMPANY", "SVFROMDATE", "SVTODATE") and el.text:
                    static[tag] = _clean(el.text)
                elif tag == "REPORTNAME" and el.text:
                    tm["report"] = _clean(el.text)
                elif tag == "TALLYREQUEST" and el.text:
                    tm["request"] = _clean(el.text)
                elif parent == "TALLYMESSAGE":
                    counts[tag] = counts.get(tag, 0) + 1
                    tm["format"] = "data interchange"
                    if tag == "VOUCHER":
                        d = voucher_data(el, cname())
                        if d.get("date"):
                            dates.append(d["date"])
                        loc = f"tally:voucher:{d.get('remote_id') or d.get('guid') or counts['VOUCHER']}"
                        add(art("finance.voucher", _ts(d.get("date")), _vtitle(d), d, loc))
                    elif tag == "LEDGER":
                        d = ledger_data(el, cname())
                        add(art("finance.ledger", None, _ltitle(d), d, f"tally:ledger:{d.get('name', '')}"))
                    elif tag == "COMPANY":
                        company.update(company_data(el))
                    el.clear()
                elif tag == "TALLYMESSAGE":
                    el.clear()
                elif depth == 1 and tag.startswith("DSP"):
                    tm["format"] = tm["format"] or "report"
                    if tag == "DSPVCHDATE":
                        flush_dsp()
                    dsp_row[tag] = (el.text or "").strip()
                    counts["DSP rows"] = counts.get("DSP rows", 0) + (1 if tag == "DSPVCHDATE" else 0)
                    el.clear()
                elif depth == 1 and tag in ("DSPACCNAME", "DSPACCINFO", "DSPVCHDETAILS"):
                    el.clear()
        flush_dsp()
        parser.close()
    except ET.ParseError as e:
        errors = f"XML error: {str(e)[:200]}"
    tm["company"] = cname() or None
    if company:
        tm["company_details"] = company
    tm["counts"] = counts
    pf = tally_date(static.get("SVFROMDATE", "")) or (min(dates) if dates else None)
    pt = tally_date(static.get("SVTODATE", "")) or (max(dates) if dates else None)
    if pf or pt:
        tm["period"] = {"from": pf, "to": pt, "source": "export variables" if static.get("SVFROMDATE")
                        else "voucher dates"}
    tm["vouchers"] = sum(1 for a in arts if a["type"] == "finance.voucher")
    tm["ledgers"] = sum(1 for a in arts if a["type"] == "finance.ledger")
    if truncated:
        tm["truncated_at"] = limit
    if errors:
        tm["error"] = errors
    return arts, [], meta


def _money(v) -> str:
    return f"\u20b9{v:,.2f}" if isinstance(v, (int, float)) else ""


def _vtitle(d: dict) -> str:
    bits = [d.get("voucher_type") or "Voucher", d.get("number") and f"#{d['number']}", d.get("date"),
            d.get("party"), _money(d.get("amount"))]
    return " ".join(b for b in bits if b)


def _ltitle(d: dict) -> str:
    bits = [d.get("name") or "Ledger", d.get("group") and f"({d['group']})", d.get("gstin") and f"GSTIN {d['gstin']}"]
    return " ".join(b for b in bits if b)


def summary_text(arts: list, meta: dict, max_chars: int = 5_000_000) -> str:
    """Searchable text: one line per voucher / ledger (GSTIN, PAN, phones ... feed entity extraction)."""
    tm = meta.get("tally", {})
    out = [f"Tally XML export - company: {tm.get('company') or 'unknown'}; report: {tm.get('report') or '-'}; "
           f"{tm.get('vouchers', 0)} vouchers, {tm.get('ledgers', 0)} ledgers"]
    if tm.get("period"):
        out.append(f"Period: {tm['period'].get('from')} to {tm['period'].get('to')}")
    cd = tm.get("company_details") or {}
    if cd:
        out.append("Company: " + "; ".join(f"{k}: {v}" for k, v in cd.items()))
    n = sum(len(x) for x in out)
    for a in arts:
        d = a["data"]
        if a["type"] == "finance.voucher":
            line = a["title"]
            if d.get("narration"):
                line += f" | {d['narration']}"
            if d.get("party_gstin"):
                line += f" | GSTIN {d['party_gstin']}"
            les = "; ".join(f"{e.get('ledger')} {e.get('dr_cr')} {_money(e.get('amount'))}"
                            for e in d.get("ledger_entries", [])[:8])
            if les:
                line += f" | {les}"
            for e in d.get("ledger_entries", []):
                for b in e.get("bank", []):
                    line += " | " + " ".join(f"{k} {v}" for k, v in b.items())
        else:
            line = "Ledger: " + "; ".join(f"{k}: {v}" for k, v in d.items()
                                          if k not in ("source", "company", "currency", "guid"))
        n += len(line) + 1
        if n > max_chars:
            out.append("[text truncated]")
            break
        out.append(line)
    return "\n".join(out)


# ------------------------------------------------------------------------------------------- pipeline hook
def run(opener, name: str, size: int, ti, opts) -> Optional[dict]:
    """Analysis hook: {"artifacts", "comms", "meta", "text"} for a Tally XML export, else None."""
    if (getattr(ti, "ext", "") or "") not in ("xml", "txt", "") and getattr(ti, "category", "") != "Financial":
        return None
    with opener() as f:
        head = f.read(65536)
    if not is_tally_xml(head):
        return None
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    arts, comms, meta = parse_tally_xml(opener, name, size, limit)
    tm = meta["tally"]
    meta["support_level"] = "full" if not tm.get("error") else "partial"
    meta["support_note"] = ("Tally XML export parsed: vouchers and ledgers stored as finance.voucher / "
                            "finance.ledger artifacts (amounts absolute with Dr/Cr; dates are plain dates).")
    text = summary_text(arts, meta, int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000))
    r = {"artifacts": arts, "comms": comms, "meta": meta, "text": text}
    if tm.get("period", {}).get("from"):
        r["doc_time"] = _ts(tm["period"]["from"])
    return r
