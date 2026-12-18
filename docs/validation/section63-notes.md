# Section 63 certificate template — sources, assumptions and open points

The Court readiness page (Tools › Court readiness) generates a **draft template** (DOCX + PDF + per-file hash list
CSV) to help the agency prepare the certificate required for electronic records. This note records what the
template is based on and what the software deliberately does not do.

## Legal basis (to be confirmed by the agency's legal counsel)

* Bharatiya Sakshya Adhiniyam, 2023 (BSA), Section 63 — admissibility of electronic records; it replaces Section 65B
  of the Indian Evidence Act, 1872. The BSA was published in the Gazette of India in December 2023 and came into
  force on 1 July 2024. *(Act number, Gazette date and commencement notification: to be verified against the
  official Gazette text.)*
* Section 63(4) requires a certificate to accompany the electronic record each time it is submitted for admission;
  the certificate is to be signed by the person in charge of the computer / communication device or of the
  management of the relevant activities **and** by an expert, in the form specified in the **Schedule** to the Act.
* Our understanding of the Schedule's form: a certificate in two parts — **Part A, to be filled by the party** and
  **Part B, to be filled by the expert** — each with the identity of the deponent, the device / digital record
  source (with tick boxes for source types such as computer / storage media, DVR, mobile, flash drive, CD/DVD,
  server, cloud, other), device particulars (make & model, colour, serial number, IMEI / UIN / UID / MAC / cloud ID,
  other information), a statement about the device / source and its operation, the hash value(s) of the record and
  the algorithm used (with the hash report enclosed), and name, signature, date, time (IST, 24-hour) and place.

## What the template contains

* A boxed notice on the first page: draft template, not a certificate; the software certifies nothing; the wording
  must come from the official Schedule and be reviewed by legal counsel; every blank must be completed by the signer.
* Neutral headings ("Part A — to be completed by the party", "Part B — to be completed by the expert") and
  **placeholders** where the statutory statements belong ("Insert here the statement of Part A exactly as
  prescribed in the Schedule …"). The statutory text itself is **not reproduced**, because we could not verify the
  exact wording against the official Gazette text from the build environment.
* Pre-filled facts the software holds, each marked as pre-filled and to be checked: case name / number / agency /
  offence / examiner; evidence sources with label, custodian, source path, date added, item count, size and the
  **source manifest SHA-256**; disk-image acquisition hashes and verification status where present; processing
  tool name, version and build; hash algorithms (SHA-256 primary, MD5 also recorded); audit-log chain head.
* Annex 1 (hash report): evidence sources and up to 1,000 original files with SHA-256; the complete list is the
  CSV generated alongside, whose SHA-256 is printed in the certificate.
* Annex 2: produced outputs in the case `exports` folder with the SHA-256 computed at generation and whether it
  matches the hash recorded when the output was produced.
* Annex 3: integrity status at generation (audit chain verification, chain head, integrity flags).
* Blank, highlighted fields for everything only the signers know: deponent / expert identity, device particulars,
  ownership / control, the statements, signatures, date, time (IST) and place.

## Assumptions

* "Hash value(s) of the electronic record" for a logical folder is represented by the **source manifest SHA-256**
  (SHA-256 over the sorted lines `relative path TAB size TAB SHA-256` of every original file) plus the per-file
  list. Whether the court / agency prefers per-file hashes, a container hash (e.g. of a forensic image) or both is a
  legal / procedural decision; the template provides all available values.
* Times in the draft are UTC with IST shown for the generation time; the signer enters date and time (IST) at
  signing.
* The expert in Part B may be the examiner who used this tool; the tool's processing description (B.1) is offered
  as a draft for the expert to adopt, amend or delete.

## Open points for legal counsel / the agency (not decided by the software)

1. Exact statutory wording of Part A and Part B (insert verbatim from the official Schedule).
2. Who signs Part A for each evidence source (person in charge of the device / activities) and who signs Part B
   (expert) — and whether one certificate per device or per submission is required.
3. Which hash values are to be stated (manifest hash, per-file, image hash, output hash) and the format of the
   enclosed hash report.
4. Whether the "expert" in Part B must be an examiner notified under Section 79A of the Information Technology Act,
   2000, or otherwise qualified, for the agency's cases.
5. Language / translation requirements of the court.

## Sources consulted

* Bharatiya Sakshya Adhiniyam, 2023, Section 63 and the Schedule (certificate form) — knowledge of the published Act;
  the official text was **not** accessible from the build environment and must be checked.
* The previous practice under Section 65B(4) of the Indian Evidence Act, 1872, for the general structure of
  certificates for electronic records.
