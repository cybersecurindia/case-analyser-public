"""False-positive review of the bundled case-template keyword packs (docs/validation/templates.md).

Each template's packs and patterns are run, with the same matcher keyword lists use, over
  * a synthetic BENIGN corpus of everyday Indian messages / bank SMS / office e-mail with deliberate hard negatives
    (tests/fixtures/templates/benign_corpus.py),
  * the demo story (demo/story.py, a fictional UK case) and the text files of the format corpus (tests/corpus),
and the hit rates are reported (printed with -s, and written as JSON + Markdown to the pytest tmp dir).

'Strong' packs drive automation rules, so their hits on benign text must stay rare and every one must be a known,
accepted residual (listed below with the reason). 'Context' packs are expected to be noisy and are only reported.
A small POSITIVE set checks that tuning did not remove the terms that matter.
"""
from __future__ import annotations

import importlib.util
import json
import os

import pytest

from analyser.features import templates_eval as E
from analyser.features import templates_store as S

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("benign_corpus", os.path.join(ROOT, "tests", "fixtures", "templates",
                                                                             "benign_corpus.py"))
BC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(BC)

# strong-pack hits on benign text that are accepted (term -> reason). Anything else is a regression.
ACCEPTED = {
    ("ndps-narcotics", "ganja"): "news report of a seizure: a topical mention, not noise",
    ("ndps-narcotics", "opium"): "history lesson: a topical mention",
    ("murder-missing-person", "kidnapped"): "film plot summary",
    ("murder-missing-person", "ransom"): "film plot summary",
    ("pocso-csam", "our little secret"): "joke between siblings; classic grooming phrase kept on purpose",
    ("cyber-stalking-harassment", "peecha nahi chhodunga"): "said jokingly among friends; classic stalking phrase",
    ("data-theft-insider", "ccleaner"): "IT-policy use of the tool; the tool's presence is what the examiner checks",
}
MAX_ATOMIC_RATE = 0.02     # strong-pack hits per benign message
MAX_MIXED_RATE = 0.06      # per composed benign document (several messages each)
MAX_OTHER_RATE = 0.02      # demo story + format corpus

POSITIVE = {
    "cyber-financial-fraud": ["sir otp bata do warna account band ho jayega",
                              "Your account will be blocked today, tell me the OTP you received",
                              "prepaid task complete karo, withdrawal ke liye pay tax to withdraw",
                              "aapka khata kiraye pe chahiye, commission milega, mule account",
                              "ओटीपी बताओ वरना खाता बंद हो जाएगा"],
    "ndps-narcotics": ["bhai 50 gram charas aur thoda malana cream chahiye", "chitta kitne ka hai aaj",
                       "गांजा पहुंच गया", "ਚਿੱਟਾ ਮਿਲ ਜਾਵੇਗਾ", "brown sugar ki puriya"],
    "pocso-csam": ["don't tell your parents about our chats", "ghar pe kisi ko mat batana ki hum baat karte hain"],
    "cheating-forgery": ["aadhaar bana do 500 mein", "edited aadhaar bhej raha hoon", "fake marksheet ready hai",
                         "PAN_card_template.psd"],
    "murder-missing-person": ["jaan se maar dunga tujhe", "how to dispose of a body", "फिरौती के 10 लाख"],
    "corruption-da": ["kitna dena hoga file pass karwa ne ke liye", "flat biwi ke naam pe le lo, hawala se paisa aayega"],
    "terror-uapa": ["detonator aur ammonium nitrate ka intezaam karo", "use a new sim and a burner phone"],
    "gambling-betting": ["master id chahiye 5 lakh limit", "aaj ka satta result bhejo", "खाईवाल को पैसे दे दो"],
    "cyber-stalking-harassment": ["i know where you live", "badnaam kar dunga tujhe", "installed mspy on her phone"],
    "data-theft-insider": ["forward to my gmail before my last day", "export all customers to a csv"],
}


def _other_docs():
    import demo.story as story

    def walk(o, out):
        if isinstance(o, str):
            out.append(o)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v, out)
        elif isinstance(o, (list, tuple, set)):
            for v in o:
                walk(v, out)
    strs: list[str] = []
    for k in sorted(dir(story)):
        if k.isupper():
            walk(getattr(story, k), strs)
    docs = [(f"demo-{i}", s) for i, s in enumerate(strs) if len(s) > 15]
    root = os.path.join(ROOT, "tests", "corpus", "files")
    txt = {".txt", ".eml", ".html", ".htm", ".csv", ".tsv", ".json", ".xml", ".md", ".yaml", ".rtf", ".vcf", ".ics"}
    for dp, _, fns in sorted(os.walk(root)):
        for fn in sorted(fns):
            if os.path.splitext(fn)[1].lower() in txt:
                with open(os.path.join(dp, fn), "rb") as f:
                    docs.append((f"corpus:{fn}", f.read(2_000_000).decode("utf-8", "replace")))
    return docs


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    bundled = S.bundled()
    all_docs = BC.docs()
    atoms = [d for d in all_docs if not d[0].startswith("mix-")]
    other = _other_docs()
    out = {}
    for tid, t in bundled.items():
        out[tid] = {"atomic": E.hit_rates(t, atoms), "mixed": E.hit_rates(t, all_docs), "other": E.hit_rates(t, other)}
    d = tmp_path_factory.mktemp("template-fp")
    with open(d / "hit_rates.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    lines = ["| Template | Benign messages: strong | Benign documents: strong | Demo + format corpus: strong | "
             "Context packs (benign messages) |", "|---|---:|---:|---:|---:|"]
    for tid, r in sorted(out.items()):
        ctx = max((p["rate"] for p in r["atomic"]["packs"] if p["strength"] == "context"), default=0.0)
        lines.append(f"| {tid} | {r['atomic']['strong_docs_hit']}/{r['atomic']['docs']} ({r['atomic']['strong_rate']:.1%}) "
                     f"| {r['mixed']['strong_docs_hit']}/{r['mixed']['docs']} ({r['mixed']['strong_rate']:.1%}) "
                     f"| {r['other']['strong_docs_hit']}/{r['other']['docs']} ({r['other']['strong_rate']:.1%}) "
                     f"| max {ctx:.1%} |")
    md = "\n".join(lines)
    (d / "hit_rates.md").write_text(md + "\n", encoding="utf-8")
    print("\nCase-template keyword packs - hit rates\n" + md)
    print(f"(full per-term report: {d / 'hit_rates.json'})")
    return out


def test_corpus_is_deterministic_and_benign_sized():
    a, b = BC.docs(), BC.docs()
    assert a == b and len(a) >= 400


@pytest.mark.parametrize("tid", sorted(S.bundled()))
def test_strong_packs_rarely_hit_benign_text(report, tid):
    r = report[tid]
    unexpected = [(x["term"], x["docs_hit"], [e["doc"] for e in x["examples"]]) for x in r["atomic"]["terms"]
                  if x["strength"] == "strong" and x["docs_hit"] and (tid, x["term"]) not in ACCEPTED]
    assert not unexpected, f"{tid}: noisy strong terms (move to a context pack or rephrase): {unexpected}"
    assert r["atomic"]["strong_rate"] <= MAX_ATOMIC_RATE
    assert r["mixed"]["strong_rate"] <= MAX_MIXED_RATE
    assert r["other"]["strong_rate"] <= MAX_OTHER_RATE, r["other"]["terms"][:5]


def test_accepted_residuals_still_exist(report):
    """Keep ACCEPTED honest: drop entries that no longer occur."""
    for (tid, term) in ACCEPTED:
        hit = {x["term"]: x["docs_hit"] for x in report[tid]["atomic"]["terms"]}
        assert hit.get(term), (tid, term)


@pytest.mark.parametrize("tid", sorted(POSITIVE))
def test_positive_samples_hit_strong_packs(tid):
    t = S.bundled()[tid]
    r = E.hit_rates(t, [(str(i), s) for i, s in enumerate(POSITIVE[tid])])
    assert r["strong_docs_hit"] == len(POSITIVE[tid]), [x for x in r["terms"] if x["docs_hit"]]


def test_context_packs_are_not_used_alone_for_priority_tags():
    """Rules built only on context packs must not use 'priority' / 'urgent' wording."""
    for t in S.bundled().values():
        strength = {p["id"]: p["strength"] for p in t["packs"]}
        strength.update({f"patterns:{p['id']}": p["strength"] for p in t["patterns"]})
        for r in t["rules"]:
            c = r["condition"]
            if c["type"] != "keyword_pack":
                continue
            if all(strength.get(x) == "context" for x in c["packs"]):
                label = (r["action"].get("tag_name") or r["action"].get("folder_name") or "").lower()
                assert "priority" not in label and "urgent" not in label, (t["id"], r["name"])
