"""Person / organisation / place recognition (analyser/extract/names.py): rules, gazetteers, precision."""
from __future__ import annotations

import random
import time
from importlib import resources

from analyser.extract import names as N
from analyser.extract.entities import extract_entities


def got(text, etype):
    return {v for t, v, _d, _c, _r, _n in N.extract_names(text) if t == etype}


def shown(text, etype):
    return {d for t, _v, d, _c, _r, _n in N.extract_names(text) if t == etype}


# ------------------------------------------------------------------ gazetteers
def test_gazetteers_are_bundled_with_licences():
    d = resources.files("analyser.data").joinpath("gazetteers")
    lic = d.joinpath("LICENCES.txt").read_text(encoding="utf-8")
    assert "PUBLIC DOMAIN" in lic and "MIT License" in lic and "razorpay/ifsc" in lic and "natural-earth-vector" in lic
    states = d.joinpath("in_states.csv").read_text(encoding="utf-8").splitlines()
    assert len(states) == 37 and states[0] == "iso_3166_2,name,name_hi,type"
    assert len(d.joinpath("in_places_hi.csv").read_text(encoding="utf-8").splitlines()) == 215
    g = N.gazetteer()
    assert g.single["mumbai"] == ("Mumbai", True) and g.single["bombay"] == ("Mumbai", True)
    assert g.hindi["दिल्ली"] == "Delhi" and g.hindi["महाराष्ट्र"] == "Maharashtra"
    assert {"pune", "tamil nadu", "मुंबई"} <= N.india_places()
    assert "mobile" not in g.single and "reading" not in g.single        # word-like place names are blocked
    assert g.single["salem"][1] is False                                  # ambiguous: needs context


# ------------------------------------------------------------------ persons
def test_person_cues():
    assert got("Shri Ramesh Kumar Yadav appeared before the court.", "person") == {"Ramesh Kumar Yadav"}
    assert got("Smt. Sunita Devi and Dr. A. K. Sharma attended.", "person") == {"Sunita Devi", "A. K. Sharma"}
    assert got("statement of Insp. Vijay Patil, Adv. Meera Joshi", "person") == {"Vijay Patil", "Meera Joshi"}
    assert got("Ramesh Kumar s/o Mohan Lal, aged 34", "person") == {"Ramesh Kumar", "Mohan Lal"}
    assert got("Sunita Devi W/o Shri Ramesh Kumar", "person") == {"Sunita Devi", "Ramesh Kumar"}
    assert got("Rekha, daughter of Suresh Patil, resident of Pune", "person") == {"Rekha", "Suresh Patil"}
    assert got("Accused: Imran Sheikh\nComplainant - Anita Desai\n", "person") == {"Imran Sheikh", "Anita Desai"}
    assert got("Father's Name: Suresh Patil\nAccount Holder Name: KAVITA RAO\n", "person") == {"Suresh Patil",
                                                                                              "Kavita Rao"}
    assert got("see you then.\n\nRegards,\nLaura Finch\nNorthgate", "person") == {"Laura Finch"}
    assert got("From: Ravi Mehta <ravi.mehta@example.in>", "person") == {"Ravi Mehta"}
    assert got("श्री रमेश कुमार ने बताया कि श्रीमती सुनीता देवी को", "person") == {"रमेश कुमार", "सुनीता देवी"}


def test_person_is_conservative():
    for text in ("The Quick Brown Fox met Ramesh Kumar yesterday.",      # no cue: not reported
                 "Mr Please confirm. Dr. The report is ready.", "SP Office and SI Units are closed.",
                 "MS Word and MS Excel files", "Sri Lanka tour", "Regards,\nThe Support Team\n",
                 "Name: Operation Silver Harbour Report\n", "Thanks,\nlaura\n", "Dear Sir, Kindly Note The Following."):
        assert got(text, "person") == set(), text
    assert got("Dr. Reddy's Laboratories Ltd announced", "person") == set()         # an organisation
    assert got("M/s Shri Ganesh Traders", "person") == set()


# ------------------------------------------------------------------ organisations
def test_org_rules():
    assert shown("paid to Acme Logistics Pvt. Ltd. on Monday", "org") == {"Acme Logistics Pvt. Ltd."}
    assert got("paid to Acme Logistics Pvt. Ltd. and ACME LOGISTICS PRIVATE LIMITED; Acme Logistics called", "org") \
        == {"acme logistics"}                                             # one entity for the variants
    assert shown("invoice from M/s Shree Ganesh Traders, Mumbai", "org") == {"Shree Ganesh Traders"}
    assert shown("M/s. Patel & Sons, Surat", "org") == {"Patel & Sons"}
    assert shown("a loan from State Bank of India, Pune", "org") == {"State Bank of India"}
    assert shown("HDFC Bank and Baltic Rotor Components GmbH and Kestrel Pharmachem FZE", "org") == {
        "HDFC Bank", "Baltic Rotor Components GmbH", "Kestrel Pharmachem FZE"}
    assert shown("Account holder,Meridian Spares Trading LLP\n", "org") == {"Meridian Spares Trading LLP"}
    assert shown("ORG:Northgate Freight Ltd\n", "org") == {"Northgate Freight Ltd"}
    assert shown("Ministry of Home Affairs wrote to Larsen and Toubro Limited", "org") == {
        "Ministry of Home Affairs", "Larsen and Toubro Limited"}
    assert shown("Dr. Reddy's Laboratories Ltd", "org") == {"Dr. Reddy's Laboratories Ltd"}


def test_org_is_conservative():
    for text in ("Customer Services will call you.", "Social Media and Stock Exchange news", "The Bank is closed.",
                 "access is limited to staff", "Private Limited edition", "our company and the group",
                 "Financial Services\nTechnical Support Group", "BACS RECEIPT 1234", "Human Capital"):
        assert got(text, "org") == set(), text
    assert shown("Yesterday Acme Traders sent the goods", "org") == {"Acme Traders"}     # lead-in word dropped
    assert shown("done. Northgate Freight will handle it", "org") == {"Northgate Freight"}


# ------------------------------------------------------------------ places
def test_place_rules():
    assert got("shipped from Nhava Sheva to Rotterdam via Dubai", "place") == {"Nhava Sheva", "Rotterdam", "Dubai"}
    assert got("offices in Mumbai, New Delhi and Tamil Nadu", "place") == {"Mumbai", "New Delhi", "Tamil Nadu"}
    assert got("Bombay, Bangalore, Gurugram", "place") == {"Mumbai", "Bengaluru", "Gurgaon"}   # aliases -> one entity
    assert got("ADDRESS: 12 MG ROAD, PUNE 411001, MAHARASHTRA, INDIA", "place") == {"Pune", "Maharashtra", "India"}
    assert got("to the UAE and the UK", "place") == {"United Arab Emirates", "United Kingdom"}
    assert got("दिल्ली से मुंबई, महाराष्ट्र", "place") == {"Delhi", "Mumbai", "Maharashtra"}
    assert got("Jammu and Kashmir, Andaman and Nicobar", "place") == {"Jammu and Kashmir", "Andaman and Nicobar"}
    assert got("he went to Salem district and stayed in Sagar", "place") == {"Salem", "Sagar"}   # with context


def test_place_is_conservative():
    for text in ("Reading the file was Nice. Mobile number? Bath time. Orange juice. Split the bill.",
                 "Salem Khan and Sagar Sharma met Victoria", "Mr Jordan and Chad left", "pune mumbai delhi",
                 "www.Mumbai.example/Delhi and user@Pune.example", "Shri Indore Singh"):
        assert got(text, "place") == set(), text
    assert got("Bank of Baroda, Reserve Bank of India", "place") == set()            # inside organisation names
    assert got("M/s Mumbai Traders", "place") == set()


def test_caps_and_entity_integration():
    text = " ".join(f"Shri Aa{chr(97 + i % 26)}{chr(97 + i // 26)} Kumar" for i in range(300))
    assert len(got(text, "person")) == N.MAX_PER_TYPE                       # capped per item
    ents = extract_entities("Shri Ramesh Kumar of Acme Traders Pvt Ltd, Pune. Shri Ramesh Kumar again.")
    by = {(e["type"], e["value"]): e for e in ents}
    p = by[("person", "Ramesh Kumar")]
    assert p["count"] == 2 and p["confidence"] == 0.85 and p["validation"] == "honorific"
    assert by[("org", "acme traders")]["display"] == "Acme Traders Pvt Ltd"
    assert by[("place", "Pune")]["validation"] == "gazetteer"
    assert not any(e["type"] in ("person", "org", "place") for e in extract_entities(text, want={"phone"}))


# ------------------------------------------------------------------ measured precision / recall
FIRST = "Ramesh Suresh Anita Sunita Imran Kavita Vijay Meera Arjun Priya Rohit Neha Farhan Deepa Manoj Lakshmi".split()
LAST = "Kumar Sharma Patil Desai Sheikh Rao Joshi Nair Mehta Iyer Reddy Singh Verma Gupta Khan Pillai".split()
ORGW = "Acme Kestrel Meridian Shreeji Bluestar Orbit Navkar Zenith Coral Vertex Sahyadri Deccan".split()
ORGS = ["{} Traders", "{} Logistics Pvt Ltd", "{} Exports LLP", "M/s {} Enterprises", "{} Shipping Lines",
        "{} Pharma Private Limited", "{} Industries Ltd", "{} Bank"]
CITIES = ("Mumbai Pune Delhi Kolkata Chennai Hyderabad Ahmedabad Jaipur Lucknow Nagpur Surat Indore Bhopal Patna "
          "Dubai London Singapore Rotterdam Hamburg Karachi Dhaka Colombo").split()
NOISE = ["The Quarterly Review is due on Monday.", "Please Find Attached the Final Report.", "Customer Services will "
         "respond.", "Reading the manifest took time. Nice work.", "Total Amount Payable: Rs. 45,000.",
         "Operating Systems and Social Media policy.", "Subject: Re: Meeting Notes", "Mobile and Internet Banking."]


def synthetic(seed=3, n=150):
    r = random.Random(seed)
    cases = []
    for _ in range(n):
        p1, p2 = (f"{r.choice(FIRST)} {r.choice(LAST)}" for _ in range(2))
        w = r.choice(ORGW)
        org_t = r.choice(ORGS).format(w)
        c1, c2 = r.sample(CITIES, 2)
        person_line, persons = r.choice([
            (f"Shri {p1} appeared today.", {p1}), (f"{p1} s/o {p2} was examined.", {p1, p2}),
            (f"Accused: {p1}", {p1}), (f"Dr. {p1} signed the report.", {p1}),
            (f"From: {p1} <{p1.split()[0].lower()}@example.in>", {p1}), (f"ok.\nRegards,\n{p1}", {p1}),
            (f"we met {p1} at the office", set()),          # no cue -> by design not reported (counted as miss)
        ])
        uncued = {p1} if "we met" in person_line else set()
        org_line = r.choice([f"Payment made to {org_t} last week.", f"Consignee: {org_t}", f"{org_t} confirmed."])
        place_line = r.choice([f"Shipment from {c1} to {c2}.", f"He lives in {c1}; office at {c2}.",
                               f"Branch: {c1}\nDestination: {c2}"])
        lines = [person_line, org_line, place_line, r.choice(NOISE), r.choice(NOISE)]
        gold_org = N.org_key(org_t)
        cases.append(("\n".join(lines), persons, uncued, {gold_org}, {N.gazetteer().single[c1.lower()][0],
                                                                    N.gazetteer().single[c2.lower()][0]}))
    return cases


def test_measured_precision_recall(capsys):
    st = {"person": [0, 0, 0], "org": [0, 0, 0], "place": [0, 0, 0]}
    uncued_total = 0
    for text, persons, uncued, orgs, places in synthetic():
        uncued_total += len(uncued)
        for t, gold in (("person", persons), ("org", orgs), ("place", places)):
            g = got(text, t)
            st[t][0] += len(g & gold)
            st[t][1] += len(g - gold - uncued)
            st[t][2] += len(gold - g)
    with capsys.disabled():
        print()
        for t, (tp, fp, fn) in st.items():
            print(f"[names] {t:7} tp={tp:4} fp={fp:3} fn={fn:3} precision={tp / max(1, tp + fp):.3f} "
                  f"recall={tp / max(1, tp + fn):.3f}")
        print(f"[names] persons mentioned without any cue (not reported by design): {uncued_total}")
    for t, (tp, fp, fn) in st.items():
        assert tp / max(1, tp + fp) >= 0.97, (t, tp, fp, fn)
        assert tp / max(1, tp + fn) >= 0.9, (t, tp, fp, fn)


def test_names_speed():
    r = random.Random(1)
    words = ("the payment was sent to Shri Ramesh Kumar at Pune branch of State Bank regarding invoice from "
             "Acme Traders Pvt Ltd Mumbai please confirm transfer").split()
    text = " ".join(r.choice(words) for _ in range(150_000))
    t0 = time.perf_counter()
    N.extract_names(text)
    assert time.perf_counter() - t0 < 4.0          # ~0.9 MB of dense, cue-heavy text
