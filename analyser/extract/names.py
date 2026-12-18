"""Person / organisation / place recognition: rules + gazetteers, no ML dependencies, offline.

Conservative by design (a forensic tool must not invent names): a PERSON needs an explicit cue (honorific,
"s/o"-style relation, a labelled field, a signature line or an e-mail display name), an ORGANISATION needs a
legal / trade suffix or "M/s", a PLACE must be in the bundled gazetteer (Natural Earth, public domain -
analyser/data/gazetteers/LICENCES.txt) and ambiguous place names additionally need locational context.

extract_names(text) -> [(type, value, display, confidence, rule, count)], type in {'person', 'org', 'place'}
"""
from __future__ import annotations

import bisect
import csv
import re
from functools import lru_cache
from importlib import resources

MAX_SCAN = 2_000_000          # names are looked for in the first 2M characters of an item
MAX_PER_TYPE = 60             # distinct persons / organisations / places kept per item

# ------------------------------------------------------------------ shared vocabulary
# Capitalised words that are not part of a name (sentence starters, field labels, generic nouns).
_STOP = frozenset("""
the a an and or but if of to from in on at by for with as is was are were be been has have had will would shall
should can could may might must do does did not no yes this that these those there here it its he she they we you
i my our your their his her please kindly dear sir madam hi hello hey thanks thank regards sincerely yours best
team support admin office department dept branch manager director officer staff customer client user account
accounts bank date time day today tomorrow yesterday monday tuesday wednesday thursday friday saturday sunday
january february march april may june july august september october november december jan feb mar apr jun jul aug
sep sept oct nov dec mobile phone tel fax email e-mail mail address road street lane nagar colony sector plot flat
floor building tower near opp opposite post police station district dist state city town village country pin code
number no ref reference subject re fw fwd sent received to cc bcc attachment file page total amount rs inr usd
payment invoice bill order receipt statement transfer transaction balance credit debit cash cheque note notes
report case fir section act court order copy original draft final new old first last next all any some each every
also only just now then when where what who why how which while after before since until about above below under
over between into through during again further once more most other such own same so than too very general
financial technical internal legal online internet net banking emergency postal web cloud security social health
public private professional managed shared central national international global local regional head main chief
senior junior assistant deputy joint additional sub signature signed name names id details information info
company firm business services service group society trust foundation limited operation project meeting call
message chat photo image video document documents folder password login username status type size see find
contact visit open close start end begin stop send get let make take give keep put set use go come know think
confidential urgent important private attn attention kind warm many much both either neither another
mr mrs ms miss dr prof shri smt sri kumari hon'ble justice
word excel office windows teams outlook access powerpoint units human stock operating life mechanical computer
civil electrical consumer digital mass print news foreign venture working share market money data management
real fast sea air rail heavy light medical dental eye blood food home car motor used free open stock exchange
systems software media capital finance insurance transport engineering electronics works steel foods hotels
partners solutions technologies holdings logistics trading traders enterprises industries associates agency
university college institute hospital clinic international ministry government
""".split())
# Sentence / field lead-ins that are never the first word of an organisation name.
_ORG_LEAD_DROP = frozenset("""the m/s m/s. messrs to from dear with at in by for our your their contact call visit and of
per via see cc attn re fw fwd yesterday today tomorrow please kindly hi hello thanks this that these those when where
while after before since if but also then now however meanwhile regarding subject date payment invoice paid pay sent
received called met he she they we i it is was has have had will are were not no yes his her my account name
beneficiary payee consignee consignor supplier vendor buyer seller client customer employer company firm
shipper importer exporter agent broker carrier notify party vessel receipt transfer bill order statement report note
bacs chaps neft rtgs imps upi credit debit cash cheque gbp usd eur inr aed rs ref total amount by via""".split())

_W = r"(?:[A-Z][a-z]{1,20}(?:[-'][A-Z]?[a-z]{1,20})?|[A-Z]\.)"            # Title-case word or initial
_WU = r"(?:[A-Z][a-z]{1,20}(?:[-'][A-Z]?[a-z]{1,20})?|[A-Z]{2,20}|[A-Z]\.)"  # ... or ALL-CAPS word
_NAME = rf"{_W}(?:[ \t]+{_W}){{0,3}}"
_NAMEU = rf"{_WU}(?:[ \t]+{_WU}){{0,3}}"

_HON = (r"Shri|Sri|Smt|Sushri|Kumari|Kum|Mr|Mrs|Ms|Miss|Dr|Prof|Adv|Advocate|Insp|Inspector|Sub-Inspector|"
        r"SI|ASI|PSI|PI|Constable|Const|DCP|ACP|DSP|DySP|SP|Supdt|Col|Maj|Capt|Lt|Gen|Brig|Cdr|Justice|Hon'ble|"
        r"SHRI|SMT|MR|MRS")
_REL_RE = re.compile(rf"(?<![A-Za-z0-9])(?:[SDWsdw]/[Oo]\.?|(?:[Ss]on|[Dd]aughter|[Ww]ife|[Ww]idow) of)[ \t]*[:\-]?[ \t]*"
                     rf"(?:(?:{_HON})\.?[ \t]+)?({_NAMEU})")
_BEFORE_REL_RE = re.compile(rf"({_NAMEU})[ \t]*,?[ \t]*(?:\(?(?:aged?|age)[^,\n]{{0,14}}\)?[ \t]*,?[ \t]*)?$")
_ROLE = (r"Full|Customer|Applicant|Account Holder(?:'s)?|Holder(?:'s)?|Beneficiary|Father(?:'s)?|Mother(?:'s)?|"
         r"Husband(?:'s)?|Spouse|Nominee|Accused|Complainant|Witness|Suspect|Victim|Owner|Driver|Passenger|Payee|"
         r"Remitter|Informant|Deponent|Consignee|Consignor|Sender|Receiver|Employee|Guardian")
_HI_HON_RE = re.compile(r"(?<![\u0900-\u097F])(?:श्रीमती|श्रीमान|श्री|सुश्री|कुमारी|डॉ\.?|डा\.)[ \t]+"
                        r"([\u0900-\u097F]+(?:[ \t]+[\u0900-\u097F]+){0,2})")
_HI_STOP = frozenset("ने को का की के से में पर और तथा एवं द्वारा है हैं था थी थे जी व या कि जो यह वह इस उस पुत्र पुत्री पत्नी निवासी नाम".split())
_DEVANAGARI = re.compile(r"[\u0900-\u097F]{2}")

# ------------------------------------------------------------------ organisations
_STRONG = (r"Pvt\.?[ \t]*Ltd\.?|Private[ \t]+Limited|Pte\.?[ \t]*Ltd\.?|Limited|Ltd\.?|LLP|LLC|L\.L\.C\.?|Inc\.?|"
           r"Incorporated|Corp\.?|Corporation|GmbH|S\.A\.|B\.V\.|N\.V\.|PLC|FZE|FZCO|FZ-LLC|FZC|DMCC|"
           r"PVT\.?[ \t]*LTD\.?|PRIVATE[ \t]+LIMITED|LIMITED|LTD\.?|INC\.?|CORPORATION")
_WEAK = ("Bank|Trust|Foundation|Enterprises|Enterprise|Traders|Trading|Industries|Associates|Agencies|Agency|Exports|"
         "Imports|Logistics|Solutions|Services|Technologies|Holdings|Group|Society|Sangh|Samiti|Mandal|University|"
         "College|Institute|Hospital|Clinic|Motors|Jewellers|Constructions|Builders|Developers|Finance|Securities|"
         "Capital|Shipping|Freight|Forwarders|Couriers|Transport|Travels|Pharma|Pharmaceuticals|Chemicals|Textiles|"
         "Steel|Stores|Mart|Hotels|Consultants|Consultancy|Infotech|Software|Systems|Labs|Laboratories|Media|"
         "Studios|Company|Works|Co-operative|Cooperative|Sahakari|Udyog|Airlines|Airways|Insurance|Investments|"
         "Ventures|Partners|International|Brokers|Exchange|Petroleum|Electronics|Electricals|Garments|Fashions|"
         "Marine|Cargo|Carriers|Movers|Packers|Realty|Estates|Properties|Infrastructure|Engineering|Engineers|"
         "Fisheries|Foods|Dairy|Agro|Mills|Metals|Plastics|Polymers|Bullion|Forex|Shipping Line|Shipping Lines|Lines")
_WEAK_UP = "|".join(w.upper() for w in _WEAK.split("|"))
_OF_RE = re.compile(r"[ \t]+(?:of|OF)[ \t]+((?:[A-Z][A-Za-z]+)(?:[ \t]+[A-Z][A-Za-z]+)?)")
_MS_RE = re.compile(r"(?<![A-Za-z0-9])M/[sS]\.?[ \t]+")
_ORG_TOK = re.compile(r"(?:[A-Z][A-Za-z&'.\-]*[0-9]{0,3}|[0-9]{1,3}[A-Z][A-Za-z]*|\([A-Z][A-Za-z.]*\))$")
_CONNECT = frozenset(["&", "and", "of", "for", "the", "de", "AND", "OF"])
_OF_HEADS = frozenset("Bank University Institute College Corporation Company Society Trust".split())


_SUFFIX_WORDS = frozenset(w for alt in (_WEAK + "|" + _WEAK_UP + "|Ltd|Limited|LLP|LLC|Inc|Corp|Corporation|GmbH|PLC|FZE"
                                         "|FZCO|FZC|DMCC|LTD|LIMITED|INC").split("|") for w in alt.split())


_OF_LEFT = _OF_HEADS | frozenset("Board Council Authority Association Federation Chamber Union Department Ministry "
                                 "Government Bureau House Port Institute Academy Centre Center School Commission "
                                 "Directorate Organisation Organization Exchange Registrar BANK INSTITUTE UNIVERSITY "
                                 "CORPORATION BOARD".split())


def _clean(s: str) -> str:
    return " ".join(s.split())


def _strip_name(name: str, strict: bool = False) -> str:
    """Name part of a captured capitalised sequence; '' if nothing usable remains.

    The sequence is cut at the first non-name word ("Ramesh Kumar Please ..." -> "Ramesh Kumar"); with `strict`
    (labelled fields, signature lines) any non-name word rejects the whole candidate."""
    toks = [t[:-2] if t.endswith("'s") else t for t in _clean(name).split(" ")]
    keep = []
    for t in toks:
        if not (len(t) == 2 and t[1] == ".") and t.lower().rstrip(".") in _STOP:
            if strict:
                return ""
            break
        keep.append(t)
    while keep and len(keep[-1]) == 2 and keep[-1][1] == ".":
        keep.pop()                                  # a trailing initial is the start of the next sentence
    if not keep or all(len(t.rstrip(".")) == 1 for t in keep):
        return ""
    out = " ".join(keep)
    if out.isupper():
        out = " ".join(t.capitalize() if len(t) > 2 or not t.endswith(".") else t for t in keep)
    return out if 2 <= len(out) <= 80 else ""


def _org_back(text: str, s: int, e: int, need_proper: bool, generic_ok: bool = False):
    """Walk left from a suffix at [s, e) over capitalised tokens on the same line -> (start, name) or None."""
    ls = max(text.rfind("\n", 0, s) + 1, s - 90)
    seg = text[ls:s]
    if seg and seg[-1] != " ":
        return None
    hard = max(seg.rfind(c) for c in "\t,;:|\"")          # table cells / clauses / 'ORG:' labels end a name
    if hard >= 0:
        ls += hard + 1
        seg = seg[hard + 1:]
    parts = re.split(r"( +)", seg)
    # parts alternates token / whitespace; walk from the right
    i = len(parts) - 1
    offs = len(seg)
    kept = []
    while i >= 0 and len(kept) < 7:
        p = parts[i]
        offs -= len(p)
        i -= 1
        if not p or p.isspace():
            continue
        if p[-1] in ",;:!?" or (p.endswith(".") and len(p) > 4 and "." not in p[:-1]):
            break
        if p in _CONNECT:
            if p in ("and", "AND", "&") and i >= 1 and parts[i - 1].rstrip(".") in _SUFFIX_WORDS:
                break                               # "HDFC Bank and Acme Ltd": the previous organisation ends here
            if p in ("of", "OF", "for") and (i < 1 or parts[i - 1] not in _OF_LEFT):
                break                               # "Ramesh Kumar of Acme Ltd" (but "Bank of Baroda Ltd" is one name)
            kept.append((p, offs))
            continue
        if not _ORG_TOK.match(p):
            break
        kept.append((p, offs))
    # drop leading connectors / lead-in words
    while kept and (kept[-1][0] in _CONNECT or kept[-1][0].lower().rstrip(".") in _ORG_LEAD_DROP):
        kept.pop()
    if not kept:
        return None
    words = [k[0] for k in kept if k[0] not in _CONNECT]
    proper = [w for w in words if w.lower().strip("().") not in _STOP and any(c.isalpha() for c in w)]
    if not proper and not generic_ok:
        return None
    if need_proper and not generic_ok and len(proper) == 1 and len(proper[0].strip("().")) < 3:
        return None
    start = ls + kept[-1][1]
    return start, _clean(text[start:e])


_KEY_SUFFIX = re.compile(r"(?:\s+\(?(?:pvt|pte|ltd|llp|llc|inc|incorporated|corp|corporation|gmbh|plc|fze|fzco|fzc|"
                         r"fz-llc|dmcc|co|sa|bv|nv)\)?)+$")


def org_key(display: str) -> str:
    k = display.lower().replace(".", "").replace(",", "")
    k = re.sub(r"\bprivate\b", "pvt", k)
    k = re.sub(r"\blimited\b", "ltd", k)
    k = _clean(re.sub(r"^(?:m/s\s+|the\s+)", "", k))
    base = _KEY_SUFFIX.sub("", k).strip(" -&")      # "Northgate Freight" and "Northgate Freight Ltd" are one entity
    return base if len(base) >= 3 else k


# ------------------------------------------------------------------ places
_ALIASES = {
    "bombay": "Mumbai", "calcutta": "Kolkata", "madras": "Chennai", "bangalore": "Bengaluru", "gurugram": "Gurgaon",
    "shimla": "Simla", "trivandrum": "Thiruvananthapuram", "cochin": "Kochi", "baroda": "Vadodara",
    "mysore": "Mysuru", "mangalore": "Mangaluru", "pondicherry": "Puducherry", "prayagraj": "Allahabad",
    "banaras": "Varanasi", "benares": "Varanasi", "vizag": "Vishakhapatnam", "visakhapatnam": "Vishakhapatnam",
    "trichy": "Tiruchirappalli", "calicut": "Kozhikode", "hubli": "Hubballi", "belgaum": "Belagavi",
    "gulbarga": "Kalaburagi", "bellary": "Ballari", "tumkur": "Tumakuru", "shimoga": "Shivamogga",
    "bijapur": "Vijayapura", "jalandhar": "Jullundur", "solapur": "Sholapur", "nashik": "Nasik", "howrah": "Haora",
    "dehradun": "Dehra Dun", "rourkela": "Raurkela", "berhampur": "Brahmapur", "burdwan": "Barddhaman",
    "bardhaman": "Barddhaman", "midnapore": "Medinipur", "thoothukudi": "Tuticorin", "hospet": "Hosapete",
    "tirupur": "Tiruppur", "orissa": "Odisha", "uttaranchal": "Uttarakhand", "tamilnadu": "Tamil Nadu",
    "andaman and nicobar islands": "Andaman and Nicobar", "jammu & kashmir": "Jammu and Kashmir",
    "peking": "Beijing", "saigon": "Ho Chi Minh City", "kiev": "Kyiv", "rangoon": "Yangon", "dacca": "Dhaka",
    "chittagong": "Chattogram", "mecca": "Makkah", "copenhagen": "København", "osaka": "Ōsaka", "kobe": "Kōbe",
    "zurich": "Zürich", "washington dc": "Washington, D.C.", "bogotá": "Bogota",
}
# Indian towns / ports absent from Natural Earth's populated places (own compilation, see LICENCES.txt).
_EXTRA_IN = ("Noida|Greater Noida|Thane|Navi Mumbai|Secunderabad|Panvel|Mohali|Panchkula|Margao|Vapi|Mehsana|"
             "Jamnagar|Junagadh|Gandhidham|Kandla|Mundra|Nhava Sheva|Kannur|Thrissur|Palakkad|Ernakulam|Erode|Hosur|"
             "Kadapa|Anantapur|Bokaro|Darbhanga|Haridwar|Rishikesh|Nainital|Roorkee|Haldwani|Jalgaon|Satara|"
             "Ratnagiri|Ulhasnagar|Rewa|Satna|Dewas|Korba|Durg|Kalyan-Dombivli|Vasai|Virar|Bhayandar|Dombivli|"
             "Pimpri|Chinchwad|Lonavala|Nagaon|Kharagpur|Durgapur|Malda|Kottayam|Udupi|Hassan|Ooty|Kodaikanal|"
             "Pondicherry|Karaikal|Bathinda|Firozpur|Rohini|Dwarka|Zirakpur|Ambernath|Ichalkaranji|Ankleshwar|"
             "Bharuch|Morbi|Palanpur|Godhra|Nadiad|Veraval|Dahej|Hazira|Paradip|Ennore|Krishnapatnam").split("|")
# Gazetteer names that are also everyday words or given names: only accepted with locational context.
_AMBIG = frozenset("""adelaide austin florence sydney santiago salvador santos natal mesa phoenix providence norfolk
columbus cleveland lima medina victoria luan cali kano male nice reading bath mobile orange split salem sagar pali
gaya tonk daman along puri kalyan kolar leh georgia chad jordan turkey mali togo guinea niger china anand dwarka
rohini hassan durg rewa korba virar david lincoln jackson madison charlotte regina chelsea kent derby march bar van
man sale bari nancy lucas wa buffalo irvine memphis portland perth mannheim essen porto fez homs ufa ikare saidu
tripoli valencia leon cordoba salta trinidad colonia mercedes dominica grenada monaco palau guam samoa tonga benin dallas raleigh aurora batman bello beni brest
columbia constantine durham elgin franca gary hail hamilton hampton madison naga richmond rochester sanford soledad
springfield stoke toledo tula vladimir windsor wellington kingston newcastle halifax albany arlington angeles
americana armenia mito palma campos trenton everett lowell glendale greenville pasadena stamford hartford syracuse
dayton evanston berkeley covington joliet laredo ogden provo reno boise akron bradford icel orel perm safi jian hami
beira bauru franca gent moshi tanta taraz tarsus tawau varna vinh warri yazd zaria lalitpur cebu jambi palu malang
padang douma duhok hamah irbid irbil kelang kosti medani nazret ninde qena sohag suez tabuk taizz hangu bannu jhang
kohat mardan gujrat""".replace("\n", " ").split(" ")) | \
    {"george town", "san juan", "santa cruz", "marshall islands", "general santos", "gold coast", "east london",
     "spanish town"}
# ... and names that are ordinary words far more often than places: never reported.
_BLOCK = frozenset("mobile nice reading bath male orange split bar van man sale march along bari natal mesa essen porto "
                   "ufa can best puri cologne enterprise mission corona surprise independence bell".split())
_ABBR = {"UAE": "United Arab Emirates", "USA": "United States of America", "UK": "United Kingdom",
         "U.A.E.": "United Arab Emirates", "U.S.A.": "United States of America", "U.K.": "United Kingdom",
         "PRC": "China", "KSA": "Saudi Arabia"}
_PLACE_CTX_BEFORE = re.compile(r"(?:\b(?:in|at|from|to|near|via|towards|reached|leaving|left|visit(?:ed|ing)?|city|town|"
                               r"district|dist\.?|port|airport|arriving|departing|based|located|resident of|r/o|"
                               r"village|taluka|tehsil|p\.?s\.?)[ \t]+(?:the[ \t]+)?)$", re.I)
_PLACE_CTX_AFTER = re.compile(r"[ \t]*(?:,?[ \t]+(?:district|dist\b|city|airport|port|station|branch|road|highway|"
                              r"police|taluka|tehsil|bypass|junction|cantt)|[ \t]*[-–,]?[ \t]*[1-9]\d{2}[ ]?\d{3}\b)", re.I)
_CAP_TOK = re.compile(r"(?<![A-Za-z0-9@./\\_-])[A-Z][A-Za-zÀ-ÿ]{1,24}(?![a-z0-9_@])")
_HI_TOK = re.compile(r"[\u0900-\u097F]+")


def _open(name: str):
    return resources.files("analyser.data").joinpath(name).open("r", encoding="utf-8", newline="")


class _Gaz:
    def __init__(self):
        self.single: dict[str, tuple[str, bool]] = {}          # lower name -> (canonical, strong)
        self.multi: dict[str, list[tuple[str, str, bool]]] = {}  # lower first word -> [(lower full, canonical, strong)]
        self.hindi: dict[str, str] = {}                          # Devanagari name -> canonical
        self.india: set[str] = set()                             # lower names (and Hindi) of Indian places
        self.max_hi = 1

    def add(self, name: str, canonical: str, strong: bool, india: bool = False):
        name = _clean(name.replace(" ,", ","))
        low = name.lower()
        if len(low) < 3 or not low[0].isalpha() or low in _STOP or low in _BLOCK:
            return
        if low in _AMBIG or (len(low) < 4 and not india):
            strong = False
        if india:
            self.india.add(low)
        if " " in low:
            lst = self.multi.setdefault(low.split(" ", 1)[0], [])
            if not any(x[0] == low for x in lst):
                lst.append((low, canonical, strong))
                lst.sort(key=lambda x: -len(x[0]))
        else:
            old = self.single.get(low)
            if old is None or (strong and not old[1]):
                self.single[low] = (canonical, strong)

    def add_hi(self, hi: str, canonical: str):
        hi = _clean(hi)
        if len(hi) >= 2:
            self.hindi[hi] = canonical
            self.india.add(hi)
            self.max_hi = max(self.max_hi, hi.count(" ") + 1)


@lru_cache(maxsize=1)
def gazetteer() -> _Gaz:
    g = _Gaz()
    try:
        with _open("places.csv") as f:
            for r in csv.DictReader(f):
                pop = int(r["population"] or 0)
                ind = r["country_code"] == "IN"
                if ind or pop >= 100_000:
                    g.add(r["name"], _clean(r["name"]), ind or pop >= 300_000, ind)
                c = r["country"]
                if c and "(" not in c and "S.A.R" not in c and c != "Necw Zealand":
                    g.add(c, c, True)
        g.add("Hong Kong", "Hong Kong", True)
        g.add("Macau", "Macau", True)
    except (OSError, KeyError, ValueError, ModuleNotFoundError):
        pass
    try:
        with _open("gazetteers/in_states.csv") as f:
            for r in csv.DictReader(f):
                g.add(r["name"], r["name"], True, True)
                if r["name_hi"]:
                    g.add_hi(r["name_hi"], r["name"])
        with _open("gazetteers/in_places_hi.csv") as f:
            for r in csv.DictReader(f):
                if r["name_hi"]:
                    g.add_hi(r["name_hi"], _clean(r["name"]))
    except (OSError, KeyError, ModuleNotFoundError):
        pass
    for n in _EXTRA_IN:
        g.add(n, n, True, True)
    for alias, canon in _ALIASES.items():
        ind = canon.lower() in g.india
        g.add(alias, canon, True, ind)
    for hi, canon in (("भारत", "India"), ("दिल्ली", "Delhi"), ("मुंबई", "Mumbai"), ("मुम्बई", "Mumbai"),
                      ("बेंगलुरु", "Bengaluru"), ("बंगलौर", "Bengaluru"), ("कोलकाता", "Kolkata"), ("पुणे", "Pune")):
        g.hindi.setdefault(hi, canon)
        g.india.add(hi)
    return g


def india_places() -> set:
    """Lower-cased names (English + Hindi) of Indian states and towns; used for PIN-code context."""
    return gazetteer().india


# ------------------------------------------------------------------ extraction
# Everything capitalised is found in ONE pass (_CAP_TOK); a token is then looked up in _cues() (honorifics,
# organisation suffixes, field labels, sign-offs, gazetteer first words) and only cue tokens cost more work.
_HON_AT = re.compile(rf"(?:{_HON})\.?[ \t]+({_NAMEU})")
_STRONG_AT = re.compile(rf"(?:{_STRONG})(?![A-Za-z0-9])")
_WEAK_SORTED = "|".join(sorted(_WEAK.split("|") + _WEAK_UP.split("|"), key=len, reverse=True))
_WEAK_AT = re.compile(rf"(?:{_WEAK_SORTED})(?![A-Za-z0-9-])")
_INST_AT = re.compile(r"(?:Ministry|Department|Government|High Court|Supreme Court|Directorate|Commissionerate)"
                      r"[ \t]+of[ \t]+([A-Z][A-Za-z]+(?:[ \t]+(?:and[ \t]+)?[A-Z][A-Za-z]+){0,3})")
_SIG_AT = re.compile(rf"[ \t]*(?:(?:Best|Kind|Warm|With|Thanks (?:and|&))[ \t]+)?(?:[Rr]egards|Thanks|Thank you|"
                     rf"Sincerely|Yours (?:sincerely|faithfully|truly)|Cheers|Best|Sd/-)[ \t]*[,.!]?[ \t]*\r?\n[ \t]*"
                     rf"({_W}(?:[ \t]+{_W}){{0,2}})[ \t]*(?=\r?\n|$)")
_LABEL_AT = re.compile(rf"[ \t]*(?i:(?:Name of (?:the )?)?(?:{_ROLE})(?:[ \t]+Name)?|(?:{_ROLE})?[ \t]*Name)"
                       rf"[ \t]*[:\-–=][ \t]*(?:(?:{_HON})\.?[ \t]+)?({_NAMEU})")
_ADDR_RE = re.compile(r"<[^<>\s@]{1,64}@[^<>\s@]{3,255}>")
_DISPLAY_END = re.compile(rf"(?<![A-Za-z0-9.])({_W}(?:[ \t]+{_W}){{1,2}})\"?[ \t]*$")
_FIRST = re.compile(r"[A-Z][A-Za-z]+")
_K_HON, _K_STRONG, _K_WEAK, _K_INST, _K_SIG, _K_LABEL = 1, 2, 4, 8, 16, 32


def _firsts(alternation: str) -> set:
    out = set()
    for alt in alternation.replace("(?:'s)?", "").split("|"):
        m = _FIRST.match(alt.replace("\\", ""))
        if m:
            out.add(m.group(0))
    return out


@lru_cache(maxsize=1)
def _cues():
    """token -> (cue bits, single-word place or None, multi-word place candidates or None)."""
    g = gazetteer()
    cues: dict[str, list] = {}

    def bit(words, b):
        for w in words:
            cues.setdefault(w, [0, None, None])[0] |= b

    bit(_firsts(_HON), _K_HON)
    bit(_firsts(_STRONG), _K_STRONG)
    bit(_firsts(_WEAK) | _firsts(_WEAK_UP), _K_WEAK)
    bit(["Ministry", "Department", "Government", "High", "Supreme", "Directorate", "Commissionerate"], _K_INST)
    bit(["Regards", "Thanks", "Thank", "Sincerely", "Yours", "Cheers", "Best", "Kind", "Warm", "With", "Sd"], _K_SIG)
    roles = _firsts(_ROLE) | {"Name"}
    bit(roles | {r.upper() for r in roles}, _K_LABEL)
    for low, v in g.single.items():
        for form in (low.title(), low.upper(), low.capitalize()):
            cues.setdefault(form, [0, None, None])[1] = v
    for first, lst in g.multi.items():
        for form in (first.title(), first.upper(), first.capitalize()):
            cues.setdefault(form, [0, None, None])[2] = lst
    for ab, canon in _ABBR.items():
        if "." not in ab:
            cues.setdefault(ab, [0, None, None])[1] = (canon, True)
    return {k: tuple(v) for k, v in cues.items()}


def extract_names(text: str, max_per_type: int = MAX_PER_TYPE) -> list[tuple]:
    if not text:
        return []
    if len(text) > MAX_SCAN:
        text = text[:MAX_SCAN]
    out: dict[tuple[str, str], list] = {}
    n = {"person": 0, "org": 0, "place": 0}
    spans: list[tuple[int, int]] = []           # org / person spans: places inside them are not reported

    def covered(pos):
        for a, b in spans:
            if a <= pos < b:
                return True
        return False

    def add(t, value, display, conf, rule):
        key = (t, value)
        cur = out.get(key)
        if cur is None:
            if n[t] >= max_per_type:
                return
            n[t] += 1
            out[key] = [t, value, display, conf, rule, 1]
        else:
            cur[5] += 1
            if conf > cur[3]:
                cur[3], cur[4] = conf, rule

    # ---- pass 1: every capitalised token, cue lookup
    cues = _cues()
    get = cues.get
    orgs, hons, insts, sigs, labels, places = [], [], [], [], [], []
    for m in _CAP_TOK.finditer(text):
        c = get(m.group(0))
        if c is None:
            continue
        bits, sg, multi = c
        s = m.start()
        if bits:
            if bits & _K_STRONG:
                orgs.append((s, True))
            elif bits & _K_WEAK:
                orgs.append((s, False))
            if bits & _K_HON:
                hons.append(s)
            if bits & _K_INST:
                insts.append(s)
            if bits & _K_SIG:
                sigs.append(s)
            if bits & _K_LABEL:
                labels.append(s)
        if multi is not None or sg is not None:
            places.append((s, m.end(), sg, multi))

    # ---- organisations (first: "Dr. Reddy's Laboratories Ltd" is an organisation, not a person)
    def org(start, end, name, conf, rule):
        name = name.strip(" ,;:-")
        if len(name) < 4 or len(name) > 120 or covered(start):
            return
        spans.append((start, end))
        add("org", org_key(name), name, conf, rule)

    if "M/s" in text or "M/S" in text:
        for m in _MS_RE.finditer(text):
            le = text.find("\n", m.end(), m.end() + 100)
            seg = text[m.end(): le if le >= 0 else m.end() + 100]
            toks, used = [], 0
            for part in re.finditer(r"\S+", seg):
                p = part.group(0)
                core = p.rstrip(",;:")
                if core in _CONNECT and toks:
                    toks.append(core)
                elif _ORG_TOK.match(core) and len(toks) < 7:
                    toks.append(core)
                else:
                    break
                used = part.start() + len(core)
                if core != p:
                    break
            while toks and toks[-1] in _CONNECT:
                toks.pop()
                used = seg.rfind(toks[-1], 0, used) + len(toks[-1]) if toks else 0
            if toks and any(t.lower().strip("().") not in _STOP for t in toks if t not in _CONNECT):
                org(m.start(), m.end() + used, _clean(seg[:used]).rstrip("."), 0.9, "M/s")
    for want_strong in (True, False):
        for s, strong in orgs:
            if strong != want_strong or covered(s):
                continue
            m = (_STRONG_AT if strong else _WEAK_AT).match(text, s)
            if not m:
                continue
            e, need, suffix = m.end(), not strong, m.group(0)
            of = _OF_RE.match(text, e) if need and suffix in _OF_HEADS else None
            if of and of.group(1).split()[0].lower() in _STOP:
                of = None
            r = _org_back(text, s, e, need, of is not None)       # "State Bank of India": 'of India' carries it
            if not r:
                if not of:
                    continue
                r = (s, suffix)
            start, name = r
            if need and suffix.isupper() and not name.isupper():
                continue                        # "Acme BANK": an upper-case suffix only counts on an upper-case line
            if of:
                e = of.end()
                name = _clean(text[start:e])
            org(start, e, name, 0.9 if strong else 0.7, "legal suffix" if strong else "trade suffix")
    for s in insts:
        m = _INST_AT.match(text, s)
        if m and not covered(s):
            org(s, m.end(), _clean(m.group(0)), 0.8, "'… of …' institution")

    # ---- persons
    g = gazetteer()

    def person(m, grp, conf, rule, strict=False):
        s, e = m.start(grp), m.end(grp)
        if covered(s):
            return
        raw = m.group(grp)
        name = _strip_name(raw, strict)
        if not name:
            return
        if len(name) < len(raw):
            e = s + len(name) if raw.startswith(name) else e
            raw = name
        if " " not in name and (len(name) < 3 or conf < 0.8):
            return
        low = name.lower()
        if " " not in low and low in g.single and conf < 0.85:
            return
        spans.append((s, e))
        add("person", name, _clean(raw) if not raw.isupper() else name, conf, rule)

    for s in hons:
        if s and text[s - 1] == "/":
            continue
        m = _HON_AT.match(text, s)
        if not m:
            continue
        hon = text[s:m.start(1)].strip().rstrip(".")
        first = m.group(1).split()[0]
        if hon in ("SI", "ASI", "PSI", "PI", "SP", "DSP", "ACP", "DCP") and (first.isupper() or len(first) < 3):
            continue
        if hon == "Sri" and first == "Lanka":
            continue
        person(m, 1, 0.85, "honorific")
    if "/o" in text or "/O" in text or "son of" in text or "ter of" in text or "ife of" in text or "dow of" in text:
        for m in _REL_RE.finditer(text):
            person(m, 1, 0.9, "relation (s/o, d/o, w/o)")
            b = _BEFORE_REL_RE.search(text, max(0, m.start() - 70), m.start())
            if b and "\n" not in b.group(0):
                person(b, 1, 0.8, "relation (s/o, d/o, w/o)")
    last = -1
    for s in labels:
        ls = max(text.rfind("\n", max(0, s - 40), s), text.rfind("\t", max(0, s - 40), s),
                 text.rfind("|", max(0, s - 40), s), text.rfind(";", max(0, s - 40), s)) + 1
        if ls == last or (ls == 0 and s > 40):
            continue
        last = ls
        m = _LABEL_AT.match(text, ls)
        if m:
            person(m, 1, 0.78, "labelled field", True)
    last = -1
    for s in sigs:
        ls = text.rfind("\n", max(0, s - 30), s) + 1
        if ls == last or (ls == 0 and s > 30):
            continue
        last = ls
        m = _SIG_AT.match(text, ls)
        if m:
            person(m, 1, 0.7, "signature line", True)
    if "@" in text and "<" in text:
        for a in _ADDR_RE.finditer(text):
            m = _DISPLAY_END.search(text, max(0, a.start() - 70), a.start())
            if m:
                person(m, 1, 0.8, "e-mail display name")
    has_hi = not text.isascii() and bool(_DEVANAGARI.search(text))
    if has_hi:
        for m in _HI_HON_RE.finditer(text):
            toks = []
            for t in m.group(1).split():
                if t in _HI_STOP:
                    break
                toks.append(t)
            if toks and not covered(m.start(1)):
                nm = " ".join(toks)
                spans.append((m.start(1), m.start(1) + len(nm)))
                add("person", nm, nm, 0.8, "honorific (Devanagari)")

    # ---- places
    spans.sort()
    starts = [s for s, _ in spans]
    skip_to = 0
    for s, tok_end, sg, multi in places:
        if s < skip_to:
            continue
        tok = text[s:tok_end]
        hit = None
        if multi:
            for full, canon, strong in multi:
                e = s + len(full)
                seg = text[s:e]
                if seg.lower() == full and (seg.istitle() or seg.isupper() or " and " in full or " de " in full
                                            or " of " in full or " es " in full) \
                        and not text[e:e + 1].isalnum():
                    hit = (e, canon, strong)
                    break
        if hit is None:
            if sg is None:
                continue
            hit = (tok_end, sg[0], sg[1])
        e, canon, strong = hit
        i = bisect.bisect_right(starts, s) - 1
        if i >= 0 and spans[i][1] > s:
            continue                              # inside a person / organisation name
        if e - s <= 4 and tok.isupper() and tok not in _ABBR:
            strong = False                        # short ALL-CAPS tokens ("GOA" is fine with context)
        if not strong:
            if not (_PLACE_CTX_BEFORE.search(text, max(0, s - 24), s) or _PLACE_CTX_AFTER.match(text, e)):
                continue
        skip_to = e
        add("place", canon, _clean(text[s:e]), 0.85 if strong else 0.7, "gazetteer" if strong else "gazetteer + context")
    if has_hi and g.hindi:
        hi = g.hindi
        toks = [(m.group(0), m.start(), m.end()) for m in _HI_TOK.finditer(text)]
        k, nt = 0, len(toks)
        while k < nt:
            w, s, e = toks[k]
            step = 1
            for width in range(min(g.max_hi, nt - k), 0, -1):
                if width > 1:
                    e2 = toks[k + width - 1][2]
                    if e2 - s > 60:
                        continue
                    cand = _clean(text[s:e2])
                else:
                    cand = w
                canon = hi.get(cand)
                if canon:
                    add("place", canon, cand, 0.8, "gazetteer (Devanagari)")
                    step = width
                    break
            k += step
    return [tuple(v) for v in out.values()]
