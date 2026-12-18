"""Bank / UPI transaction alerts in SMS text -> ``finance.transaction`` (India).

Structure-based, deliberately conservative (precision over recall). A message yields a transaction only when ALL hold:
  1. the sender is an alphanumeric SMS header (DLT style ``VM-HDFCBK`` / ``AD-SBIUPI-S`` or bare ``HDFCBK``) - alerts
     from a plain phone number are counted but not decoded (forwarded or fraudulent copies are common);
  2. the text holds a debit / credit verb (debited, credited, spent, sent, received, withdrawn, paid, deposited,
     transferred) in the past tense;
  3. the text holds a transaction amount: ``Rs`` / ``INR`` / ``₹`` + number, or the SBI form ``debited by 20.0``;
     amounts that follow ``Bal`` / ``Balance`` / ``Lmt`` / ``Limit`` are balances, never the transaction amount;
  4. the text names an account / card / VPA / UPI reference (``A/c XX1234``, ``Card XX9876``, ``abc@okicici``,
     ``UPI Ref 407212345678`` ...);
  5. it does not look like an OTP, a reminder (``will be debited``, ``is due``), a collect request or a promotion
     (``offer``, ``up to``, ``loan``, ``pre-approved``).
Fields decoded where present: direction (debit / credit), amount (INR), account / card last digits, VPA,
counterparty (VPA, ``UPI/P2M/<ref>/<name>`` segment, ``at <merchant>``, ICICI ``; <name> credited``), UPI ref / RRN
(12 digits), UTR, available balance, mode (UPI / IMPS / NEFT / RTGS / ATM / card / NACH), bank (from the header).
The transaction date written in the SMS text is kept as text (``date_text``); ``ts`` is the time the phone
received the SMS. Every field is derived by pattern from the message text (``basis``); the message is linked by
``message_ref`` (its locator) so the examiner can always read the original.
"""
from __future__ import annotations

import re
from typing import Optional

_HEADER = re.compile(r"^(?:[A-Z]{2}-)?[A-Z0-9]{4,9}(?:-[A-Z])?$", re.I)
_HAS_ALPHA = re.compile(r"[A-Za-z]")
_NUM = r"(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
_CUR = r"(?:Rs\.?|INR|₹|Rupees)"
_AMOUNT = re.compile(_CUR + r"\s*" + _NUM, re.I)
_SBI_AMOUNT = re.compile(r"\b(?:debited|credited)\s+(?:by|with|for)\s+" + _NUM + r"(?!\s*%)", re.I)
_BAL_CTX = re.compile(r"(?:\bbal(?:ance)?|\blmt|\blimit|\bavl|\bavbl|\bavailable)\W{0,4}(?:is\W{0,3})?(?:\w{0,6}\W{0,3})?$",
                      re.I)
_BALANCE = re.compile(r"(?:Avl\.?|Avbl\.?|Available|Aval\.?|Clr\.?|Closing|Total)?\s*(?:Bal(?:ance)?|Lmt|Limit)\b"
                      r"[\s:.\-]*(?:is\s*)?(?:" + _CUR + r")?\s*[:.]?\s*" + _NUM, re.I)
_DEBIT = re.compile(r"\b(debited|spent|withdrawn|sent|paid|transferred|deducted|purchase(?:d)?)\b", re.I)
_CREDIT = re.compile(r"\b(credited|received|deposited|refunded)\b", re.I)
_ACCOUNT = re.compile(r"\b(?:A/?C|Acct|Account|AC)\b\.?\s*(?:no\.?|number)?\s*(?:ending\s*(?:with|in)?)?[\s:]*"
                      r"[Xx*.]*\s*(\d{3,6})\b", re.I)
_CARD = re.compile(r"\bCard\b\s*(?:no\.?)?\s*(?:ending\s*(?:with|in)?)?[\s:]*[Xx*.]*\s*(\d{4})\b", re.I)
_VPA = re.compile(r"(?<![\w.@-])([a-zA-Z0-9][a-zA-Z0-9._-]{1,63}@[a-zA-Z][a-zA-Z0-9]{1,24})(?![\w@.-]*\.[a-z]{2,})")
_UPI_SEG = re.compile(r"\bUPI/(?:P2[AM]|CR|DR|MOB)?/?(\d{12})/([^/\n]{1,40})", re.I)
_REF = re.compile(r"\b(?:UPI\s*Ref(?:erence)?|Ref(?:erence)?|RRN|Refno|UPI\s*txn|UPI)\b\.?\s*(?:no\.?|number|id)?"
                  r"[\s:#.\-]*(\d{12})\b", re.I)
_UTR = re.compile(r"\bUTR\b\s*(?:no\.?|number)?[\s:#.\-]*([A-Z0-9]{12,22})\b", re.I)
_AT = re.compile(r"\bat\s+([A-Z0-9][A-Za-z0-9 &.'*_-]{1,40}?)(?=\s+on\b|\s*[.,;]|\s+Avl|\s+Ref|\s*$)")
_ICICI_CR = re.compile(r";\s*([A-Za-z][A-Za-z .'&-]{1,40}?)\s+credited\b", re.I)
_TO_FROM = re.compile(r"\b(?:trf to|transfer(?:red)? to|paid to|sent to|to|from|by)\s+(?:VPA\s+)?"
                      r"([A-Z][A-Z0-9 &.'-]{2,40}?)(?=\s+(?:on|Ref|UPI|via|Avl|thru|through)\b|\s*[.,;]|\s*$)")
_DATE_TEXT = re.compile(r"\b(\d{1,2}[-/ ](?:\d{1,2}|[A-Za-z]{3})[-/ ]\d{2,4}(?:[ ,]+\d{1,2}:\d{2}(?::\d{2})?)?|"
                        r"\d{1,2}[A-Za-z]{3}\d{2,4})\b")
_MODE = [("UPI", re.compile(r"\bUPI\b|@[a-z]{2,}\b", re.I)), ("IMPS", re.compile(r"\bIMPS\b", re.I)),
         ("NEFT", re.compile(r"\bNEFT\b", re.I)), ("RTGS", re.compile(r"\bRTGS\b", re.I)),
         ("ATM", re.compile(r"\bATM\b|\bwithdrawn\b", re.I)), ("NACH", re.compile(r"\b(?:NACH|ECS|e-?mandate)\b", re.I)),
         ("card", re.compile(r"\bcard\b|\bPOS\b", re.I))]
_EXCLUDE = re.compile(r"\bOTP\b|one[\s-]?time[\s-]?password|verification code|do not share|never share|"
                      r"\bwill be (?:debited|credited|deducted)|\bis due\b|\bdue (?:on|date|by)\b|minimum (?:amount|amt)|"
                      r"\bmin\.? amt\b|\brequested\b|collect request|\brequest(?:ing)? (?:for )?(?:money|payment)\b|"
                      r"\boffer\b|\bup ?to\b|\bloan\b|pre-?approved|\bapply\b|\bwin\b|\bcongratulations\b|"
                      r"\bauto-?debit (?:is )?scheduled|\bset up\b|\bmandate (?:created|registered)", re.I)
_FAILED = re.compile(r"\bfailed\b|\bdeclined\b|\bunsuccessful\b", re.I)
_REVERSAL = re.compile(r"\brevers(?:ed|al)\b|\brefund(?:ed)?\b", re.I)

BANKS = {"HDFCBK": "HDFC Bank", "HDFCBN": "HDFC Bank", "SBIINB": "SBI", "SBIUPI": "SBI", "SBIPSG": "SBI",
         "ATMSBI": "SBI", "CBSSBI": "SBI", "SBICRD": "SBI Card", "ICICIB": "ICICI Bank", "ICICIT": "ICICI Bank",
         "AXISBK": "Axis Bank", "AXISBN": "Axis Bank", "KOTAKB": "Kotak Mahindra Bank", "PNBSMS": "Punjab National Bank",
         "BOIIND": "Bank of India", "BOBTXN": "Bank of Baroda", "BOBSMS": "Bank of Baroda", "CANBNK": "Canara Bank",
         "UNIONB": "Union Bank of India", "YESBNK": "Yes Bank", "IDFCFB": "IDFC First Bank", "INDUSB": "IndusInd Bank",
         "PAYTMB": "Paytm Payments Bank", "AIRBNK": "Airtel Payments Bank", "FEDBNK": "Federal Bank",
         "IOBCHN": "Indian Overseas Bank", "CENTBK": "Central Bank of India", "IDBIBK": "IDBI Bank",
         "UCOBNK": "UCO Bank", "INDBNK": "Indian Bank", "RBLBNK": "RBL Bank", "AUBANK": "AU Small Finance Bank",
         "JKBANK": "J&K Bank", "PHONPE": "PhonePe", "GPAY": "Google Pay", "PAYTM": "Paytm", "BHIMUP": "BHIM"}
_TEXT_BANKS = [("HDFC Bank", "HDFC Bank"), ("ICICI Bank", "ICICI Bank"), ("Axis Bank", "Axis Bank"),
               ("Kotak", "Kotak Mahindra Bank"), ("-SBI", "SBI"), ("SBI ", "SBI"), ("PNB", "Punjab National Bank"),
               ("Bank of Baroda", "Bank of Baroda"), ("Canara Bank", "Canara Bank"), ("Yes Bank", "Yes Bank"),
               ("IDFC FIRST", "IDFC First Bank"), ("IndusInd", "IndusInd Bank"), ("Union Bank", "Union Bank of India")]


def is_alpha_header(sender: str) -> bool:
    s = (sender or "").strip()
    return bool(s) and bool(_HAS_ALPHA.search(s)) and bool(_HEADER.match(s))


def _num(s: str) -> Optional[float]:
    try:
        return round(float(s.replace(",", "")), 2)
    except (TypeError, ValueError):
        return None


def _bank(sender: str, body: str) -> Optional[str]:
    core = (sender or "").upper().split("-")
    for part in core:
        if part in BANKS:
            return BANKS[part]
        for k, v in BANKS.items():
            if part.startswith(k):
                return v
    for needle, name in _TEXT_BANKS:
        if needle in body:
            return name
    return None


def _txn_amount(body: str) -> tuple[Optional[float], Optional[str]]:
    for m in _AMOUNT.finditer(body):
        if _BAL_CTX.search(body[max(0, m.start() - 24):m.start()]):
            continue
        v = _num(m.group(1))
        if v:
            return v, m.group(0)
    m = _SBI_AMOUNT.search(body)
    if m:
        v = _num(m.group(1))
        if v:
            return v, m.group(0)
    return None, None


def _direction(body: str) -> Optional[str]:
    d, c = _DEBIT.search(body), _CREDIT.search(body)
    if d and c:
        return "debit" if d.start() < c.start() else "credit"
    if d:
        return "debit"
    if c:
        return "credit"
    return None


def parse_sms(body: str, sender: str) -> Optional[dict]:
    """Transaction fields from one SMS, or None (see module docstring for the rules)."""
    if not body or len(body) > 1200 or not is_alpha_header(sender):
        return None
    text = " ".join(body.split())
    if _EXCLUDE.search(text):
        return None
    direction = _direction(text)
    if not direction:
        return None
    amount, amount_text = _txn_amount(text)
    if amount is None:
        return None
    acct, card, vpa = _ACCOUNT.search(text), _CARD.search(text), _VPA.search(text)
    seg, ref, utr = _UPI_SEG.search(body), _REF.search(text), _UTR.search(text)
    if not (acct or card or vpa or seg or ref or utr):
        return None
    d = {"direction": direction, "amount": amount, "currency": "INR", "amount_text": amount_text,
         "account_last_digits": acct.group(1) if acct else None, "card_last_digits": card.group(1) if card else None,
         "vpa": vpa.group(1).lower() if vpa else None, "upi_ref": (seg.group(1) if seg else (ref.group(1) if ref else None)),
         "utr": utr.group(1) if utr else None, "bank": _bank(sender, text), "sender": sender.strip()}
    bal = _BALANCE.search(text)
    if bal:
        d["balance"] = _num(bal.group(1))
    cp, basis = None, None
    if seg:
        cp, basis = seg.group(2).strip(), "UPI/<type>/<ref>/<name> segment"
    elif d["vpa"]:
        cp, basis = d["vpa"], "VPA in the text"
    else:
        m = _ICICI_CR.search(text) if direction == "debit" else None
        if m:
            cp, basis = m.group(1).strip(), "'; <name> credited'"
        else:
            m = _AT.search(text)
            if m:
                cp, basis = m.group(1).strip(), "'at <merchant>'"
            else:
                m = _TO_FROM.search(text)
                if m and not re.match(r"(?i)(your|a/?c|acct|account|card)\b", m.group(1)):
                    cp, basis = m.group(1).strip(), "'to / from / by <name>'"
    d["counterparty"], d["counterparty_basis"] = cp, basis
    for name, rx in _MODE:
        if rx.search(text):
            d["mode"] = name
            break
    dt = _DATE_TEXT.search(text)
    if dt:
        d["date_text"] = dt.group(1)
    if _FAILED.search(text):
        d["status"] = "failed"
    elif _REVERSAL.search(text):
        d["status"] = "reversal / refund"
    d["basis"] = "pattern match over the SMS text (bank / UPI alert); verify against the message"
    return {k: v for k, v in d.items() if v not in (None, "")}


def title_of(d: dict) -> str:
    who = d.get("counterparty") or d.get("vpa") or ""
    acct = d.get("account_last_digits") or d.get("card_last_digits")
    return (f"{'Debit' if d.get('direction') == 'debit' else 'Credit'} INR {d.get('amount'):,.2f}"
            + (f" · A/c ..{acct}" if acct else "") + (f" · {'to' if d.get('direction') == 'debit' else 'from'} {who}"
                                                       if who else "") + (f" · {d['bank']}" if d.get("bank") else ""))


def from_messages(arts: list, limit: int, mk_fn, app: str, slug: str) -> tuple[list, int]:
    """finance.transaction artifacts for the incoming SMS chat.message artifacts in ``arts``.
    Returns (new artifacts, number of alerts skipped because the sender is a plain number)."""
    out, skipped = [], 0
    for a in arts:
        if len(arts) + len(out) >= limit:
            break
        if a.get("type") != "chat.message":
            continue
        d = a.get("data") or {}
        if d.get("direction") != "in":
            continue
        body, sender = d.get("text") or "", d.get("sender") or ""
        if not is_alpha_header(sender):
            if _DEBIT.search(body or "") and _AMOUNT.search(body or "") and _ACCOUNT.search(body or ""):
                skipped += 1
            continue
        f = parse_sms(body, sender)
        if not f:
            continue
        f.update(message_ref=a.get("locator"), message_text=body[:1000],
                 **{k: d[k] for k in ("ts_raw", "time_basis") if k in d})
        tail = (a.get("locator") or "").split(":", 3)[-1]
        out.append(mk_fn("finance.transaction", a.get("ts"), title_of(f), f, app, f"{tail}:txn", slug))
    return out, skipped
