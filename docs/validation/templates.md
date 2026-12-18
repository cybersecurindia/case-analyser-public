# Case templates by crime type

Feature `templates` — `analyser/features/templates.py` (API, apply / remove), `templates_store.py` (library,
validation, term conversion), `templates_eval.py` (hit-rate review), data in `analyser/data/templates/*.json`,
UI in `web/src/features/templates/` (Case Examiner › More views / Tools › Case templates; Case Processor new-case
wizard, step 1).

## What it does

A case template is a versioned JSON data file that bundles, for one crime type:

| Part | Becomes in the case |
|---|---|
| keyword packs (English, Hindi in Devanagari, romanised Hindi / Hinglish, a few regional-script terms) | one keyword list per pack, named `<template>: <pack>` |
| regex patterns (identifiers the entity extractors do not already produce) | one keyword list per pattern |
| priority-review rules | automation rules `[<template>] <rule>` (tag or finding folder) that run after processing |
| report sections | top-level finding folders (the court report outline) |
| investigative checklist | `tpl_checklist` rows the examiner answers (status + note) |
| processing preset | merged into Case Processor's options in the new-case wizard (examiner reviews it); never changes evidence already processed |
| artifact categories / entity types to look at first, processing notes, hash-set guidance, handling note | shown on the applied template card with links |

Bundled templates (all version 1.0.0, status **starter**):
cyber financial fraud (UPI / OTP / KYC, loan app, investment / task, sextortion, digital arrest, mule accounts),
NDPS, POCSO / CSAM (hash-set driven), cheating / impersonation / forgery (IT Act 66C / 66D), murder / missing person
(pattern of life), corruption / disproportionate assets, terrorism / UAPA (generic indicators only), online
gambling / betting, cyber-stalking / harassment, data theft / insider.

Entities already extracted by the engine (UPI IDs, Aadhaar / VID with Verhoeff, PAN, IFSC, bank accounts, vehicle
numbers, IMEI, phones, e-mail, URLs, BTC / ETH addresses, cards, IBAN) are referenced by type (rules and "look
first at" links), not re-implemented as regexes. Patterns add what is missing: UTR / RRN references with their
label, TRON / USDT-TRC20 addresses, .onion addresses, Telegram / WhatsApp links, APK names, AnyDesk IDs,
coordinates and map links, PGP blocks, file-transfer sites, design files named after IDs / stamps, sensitive data
file names, rupee / lakh / crore amounts.

## Method and guarantees

* **Apply** (at case creation, or later from Case templates): a preview shows, per object, *create* or *reuse*;
  nothing is written until the examiner confirms. Existing keyword lists, rules and folders with the same name are
  reused and never modified, so re-applying is idempotent. When the case already has items, the new keyword lists
  are scanned and the new rules run right away (normal `keywords` / `automation` jobs); otherwise they run when
  processing finishes (keyword scan in finalise, rules in the automation finalise hook).
* **Recorded**: every application stores the exact template JSON, its SHA-256 (canonical JSON: sorted keys,
  compact separators, UTF-8), version, source (bundled / user) and a change log of created vs reused objects
  (`tpl_applications`). Audited: `template.apply`, `keywords.create`, `automation.rule.create`,
  `finding.folder.create`, `template.checklist.update`, `template.checklist.export`, `template.remove`.
* **Remove**: deletes the keyword lists (and their hits) and rules that application created, and the folders it
  created only while they are empty; anything still referenced by another live application or rule is kept and
  listed. Tags already applied and findings stay. Checklist answers are copied into the removal record before the
  checklist rows are deleted.
* **Library**: bundled files are read-only; the examiner can import, copy, edit (a user copy with the same id
  overrides the bundled one on this workstation; deleting it restores the bundled one) and export templates. User
  templates live in `<data_dir>/templates/`; changes are appended to `<data_dir>/templates/audit.jsonl` with the
  old and new SHA-256. Every save is validated (ids, versions, every term and regex compiles, rules reference
  existing packs / patterns, entity types and categories exist, only whitelisted processing keys with correct types).
* **Indic scripts**: the literal keyword matcher treats vowel signs (matras) as word breaks, so `माल` also hit
  inside `मालिक` (owner). Template terms in Indic scripts (U+0900–U+0DFF) are therefore stored as regular
  expressions with script-aware boundaries; `चरस*` style prefix wildcards still work.
* **Reader edition / read-only cases**: applying, removing and library changes are refused in the reader edition;
  read-only (portable) cases refuse every write by the central guard; "Test on this case" is read-only and allowed.
* Item data is never modified. Keyword hits, pattern matches and rule tags are leads for review, never evidence.

## False-positive review of the keyword packs

Each pack is marked **strong** (drives priority-review rules) or **context** (expected to be noisy; a keyword list
for searching, never the basis of a "priority" / "urgent" tag). `tests/test_templates_fp.py` runs every pack and
pattern, with the keyword-list matcher, over:

1. a synthetic **benign** corpus (`tests/fixtures/templates/benign_corpus.py`, 160 single messages + 300 composed
   documents): bank / UPI SMS including "never share your OTP" warnings and UTR lines, Hinglish and Hindi family
   chat, a few Bengali / Tamil / Marathi / Punjabi lines, office e-mail and IT chatter, prescriptions, games,
   school, film and news — with deliberate hard negatives (a shop's *maal aa gaya*, wedding *lifafa*, *chai pani*,
   the district Doda, the first name Kush, *admin panel*, *kill the process*, printer cartridges, AirTags,
   *jaali* = mesh, welcome "account kits" …);
2. the demo story (`demo/story.py`) and the text files of the format corpus (`tests/corpus`);
3. a small **positive** set per template, so that tuning cannot silently remove the terms that matter.

The first run found 70+ strong terms hitting benign text; they were moved to context packs, rephrased or removed
(e.g. pharmaceutical names → "prescription; review context", remote-access tool names → context with their own
tag, *maal …* phrases → context, *chai pani / lifafa / कमीशन* → context, *kush*, *handler*, *the operation*,
*training camp*, *cartridges*, *admin panel*, *id le lo* removed). Result after tuning (strong packs only):

| Template | Benign messages | Benign documents | Demo + format corpus | Noisiest context pack (benign messages) |
|---|---:|---:|---:|---:|
| cheating-forgery | 0/160 (0.0%) | 0/460 (0.0%) | 0/401 (0.0%) | 3.8% |
| corruption-da | 0/160 (0.0%) | 0/460 (0.0%) | 0/401 (0.0%) | 6.9% |
| cyber-financial-fraud | 0/160 (0.0%) | 0/460 (0.0%) | 0/401 (0.0%) | 12.5% |
| cyber-stalking-harassment | 1/160 (0.6%) | 10/460 (2.2%) | 0/401 (0.0%) | 1.9% |
| data-theft-insider | 1/160 (0.6%) | 14/460 (3.0%) | 0/401 (0.0%) | 5.6% |
| gambling-betting | 0/160 (0.0%) | 0/460 (0.0%) | 0/401 (0.0%) | 8.1% |
| murder-missing-person | 1/160 (0.6%) | 17/460 (3.7%) | 0/401 (0.0%) | 1.9% |
| ndps-narcotics | 2/160 (1.2%) | 23/460 (5.0%) | 0/401 (0.0%) | 8.8% |
| pocso-csam | 1/160 (0.6%) | 11/460 (2.4%) | 0/401 (0.0%) | 5.6% |
| terror-uapa | 0/160 (0.0%) | 0/460 (0.0%) | 1/401 (0.2%) | 2.5% |

The remaining strong hits are accepted and listed with reasons in the test (news of a ganja seizure, a history
lesson on the Opium Wars, a film plot with "kidnapped / ransom", a sibling joke "our little secret", friends
joking "peecha nahi chhodunga", CCleaner used under IT policy; the format-corpus hit is a real PGP message). Any
new strong hit on the benign corpus fails the test. Run `pytest tests/test_templates_fp.py -s` to print the table;
the per-term report (with example snippets) is written as JSON next to it.

**Caveat — the benign corpus was used for tuning**, so these rates are optimistic. The demo / format corpora were
not used for tuning (0–0.2% strong hits) but are small and English-heavy. The per-case **Test on this case**
button (Case templates › Library › Test) computes the same per-term table on a real case without saving
anything; examiners should run it on a closed, unrelated case from their own region before relying on a pack.

## Limits

* Starter lists: chosen from public reporting on Indian cyber-crime and chat usage. Slang is regional and changes
  quickly; agencies must add local terms, names, code words and aliases (copy the template, edit, re-export).
  Regional-script terms are few and limited to well-attested spellings (Punjabi, Bengali, Tamil, Telugu,
  Malayalam, Gujarati); other languages are not covered.
* Keyword matching is literal (word-boundary) or regex; no stemming, transliteration variants or fuzzy matching
  (use the fuzzy search feature for that). Romanised Hindi spellings vary widely ("bata do / bta do").
* POCSO / CSAM: the template is hash-set driven. The tool ships no CSAM hash sets and has no nudity / age
  classifier; hash matches identify files already classified by the set owner and must be verified by authorised
  examiners. The keyword packs contain only grooming / secrecy phrases, no sexual terms.
* Terror / UAPA: deliberately no religious, political or ethnic terms (bias risk); case-specific names must be added
  locally. Possession of material is not proof of membership or intent.
* Patterns are not validated beyond their shape (TRON addresses are not checksum-verified; UTR / RRN numbers are
  only recognised next to their label).
* The processing preset only reaches Case Processor through the new-case wizard; for "add evidence" or
  reprocessing the examiner sets options by hand (the applied card lists the recommendations).
* Hit rates on synthetic text say little about recall; recall must be measured on real, annotated case data.

## Needs validation on real data

* Hit rates of every strong pack on real, closed, unrelated cases from several states (false positives), and on
  real cases of the crime type (recall), with the "Test on this case" report kept for the record.
* Review of the Hindi / Hinglish / regional terms by native speakers from the regions where the lists will be used.
* Whether the report sections and checklists match each agency's charge-sheet / FSL report structure.
* Performance of applying many lists to very large cases (each list is one scan of the full-text index).

## Reproducibility

Every application stores the full template JSON and its SHA-256 in the case; the audit record carries id, version,
hash, source, what was included and every object created or reused. Matching is deterministic (same template +
same case index → same hits). Template files are plain JSON under version control; the library change log
records every local edit with old / new hashes.
