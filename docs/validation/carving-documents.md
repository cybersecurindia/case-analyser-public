# Carving: documents, mail and Tally (financial) data

Scope: `analyser/image/carve/carvers_docs.py` (carvers), `analyser/extract/parsers/tally.py` (Tally XML parser),
artifact types `finance.voucher` / `finance.ledger` (category Financial, `analyser/core/categories.py`, block
`# --- tally ---`). Tests: `tests/test_carve_docs.py`, `tests/test_carve_docs_tally.py` (all samples generated at
test time; the only stored samples used are the Apache-licensed PST/OST stores already in
`tests/fixtures/containers/pst`).

## 1. Principles applied

* The end of every carved file comes from the format's own structure: length fields in a header
  (PST/OST `ROOT.ibFileEof`, DBX file size, OneNote `cbExpectedFileLength`, CHM header section 0, DjVu IFF FORM size,
  dBase record count x record length, MS Write page counts, DOS-EPS section table), balanced structure (RTF groups,
  XML root element via the expat parser, iCalendar BEGIN/END components), closing markers (`</html>`, PostScript
  `%%EOF` outside embedded documents, vCard `END:VCARD`, MIME closing boundary) or record walks (Lotus 1-2-3).
* Each carve is validated a second way (CRCs, B-tree/AMap page types, root list magics, well-formedness, header
  control words, field descriptors, parsing with the repository's own DBX reader / Python's email parser).
* `valid` = complete structure that checks out; `partial` = start of a real file whose end is missing, overwritten
  or inconsistent (kept, reason in `detail`); `invalid` = header matched, content does not parse (dropped unless
  `keep_invalid`). Precision first: weak headers need a structural confirmation before anything is carved.
* Data is contiguous from the header (no fragment reassembly). Carved files never get an original name or path.
* Text formats end at the structural end plus one line break; a short unterminated text tail (slack that happens
  to be printable) is not included. Text scans grow from 4 KiB and stop at the first non-text byte, so false hits
  in large text areas are rejected cheaply.

## 2. Coverage

| Type (option) | Result types | Signature | End of file from | Validation | Known limits |
|---|---|---|---|---|---|
| `rtf` | rtf | `{\rtf1` + `\` / `{` / EOL, header control word (`\ansi`, `\mac`, `\pc`, `\fonttbl`, `\deffN`, `\ansicpgN`, `\ucN`, `\fbidis`, `\adeflangN`) in the first 256 bytes | group balance walk; escapes `\{ \} \\` and `\binN` raw data skipped; stops at a control byte outside `\bin` data or at another `{\rtf1` at a sector start | depth returns to 0, >= 3 control words | RTF without header control words is not carved; partial ends where the text run ends |
| `html` | html | `<!DOCTYPE html` / `<html` (any case, UTF-8 BOM allowed) followed by whitespace or `>`; `<head|body|title|meta|frameset` in the first 4 KiB | first `</html>`; an `<html` / `<!doctype html` at a later sector start ends an unclosed document | html.parser: >= 3 tags incl. head/body/title/frameset | pages starting with a comment are not carved; UTF-16 HTML not carved; partial = no `</html>` (needs DOCTYPE) |
| `xml` | xml, xhtml, svg, plist, kml, gpx, fb2, fodt/fods/fodp/fodg, wordml, spreadsheetml, tally | real XML declaration `<?xml version="1.x" ...?>` (UTF-8, UTF-8 BOM, UTF-16LE with / without BOM) | expat parse to the close of the root element (byte index of the end tag) | well-formed up to the root close; type from root element / namespace | XML without declaration is not carved (except Tally `<ENVELOPE>`); partial = not well-formed / truncated, needs >= 3 elements |
| `tally` | tally (ext xml) | `<ENVELOPE>` (ASCII, UTF-8 BOM, UTF-16LE with / without BOM); also XML documents whose root is ENVELOPE | as `xml` (numeric references XML forbids, e.g. Tally's `&#4;`, blanked with equal length so offsets stay exact) | well-formed + Tally markers (TALLYMESSAGE / TALLYREQUEST / IMPORTDATA / REQUESTDESC / REQUESTDATA / VOUCHER / LEDGER, or >= 3 DSP* report tags) | binary Tally files are not carved (section 4) |
| `ps` | ps, eps | `%!PS-Adobe-N.N`; DOS EPS binary header `C5 D0 D3 C6` | DSC walk to the last top-level `%%EOF` (64 KiB look-ahead); `%%BeginDocument/%%EndDocument` nesting, `%%BeginBinary:` / `%%BeginData: N Bytes` skipped; stops at another `%!PS-Adobe` at a sector start or an all-zero sector. DOS EPS: max(section offset + length) | DSC comments present (%%BoundingBox / %%Pages / %%Creator / %%Title / showpage); DOS EPS: PostScript section starts with `%!PS-Adobe` and has `%%EOF`/showpage | PS without `%%EOF`: partial to the end of the text run |
| `wpd` | wpd | `FF 57 50 43` + product 1 (WordPerfect), file type 0x0A (document), major 0 (5.x) or 2 (6+) | **not stored in the format**: first all-zero sector after the document area / next carved file | header fields | always `partial` (end estimated, may include trailing slack) |
| `wri` | wri | `31 BE 00 00 00 AB` / `32 BE 00 00 00 AB` | `pnMac` x 128; if 0 (written by Word): font-name table at `pnFfntb` walked (else the file ends at `pnFfntb`) | fcMac inside the text pages, pn* pointers ordered, text area printable | Word-for-DOS `DB A5` files not carved here |
| `onenote` | onenote (ext one / onetoc2) | file-type GUID of .one / .onetoc2 + file-format GUID at +48 | `cbExpectedFileLength` (+196; legacy +100) | root file node list fragment header magic and footer magic ([MS-ONESTORE]) | |
| `djvu` | djvu | `AT&TFORM` + DJVU/DJVM/DJVI/THUM | 12 + FORM size | top-level chunk walk reaches the declared end | |
| `chm` | chm | `ITSF` v2/v3 | header section 0 file size | ITSP directory header at the directory offset | |
| `lotus` | lotus (ext wk1) | BOF record `00 00 02 00` + version 0x0404/0x0405/0x0406 | record walk to the EOF record (type 1, length 0) | record types / lengths plausible | WK3/WK4/123 not carved |
| `vcf` | vcf | `BEGIN:VCARD` + EOL | consecutive `BEGIN:VCARD .. END:VCARD` cards | each card has VERSION and FN/N | a cut last card makes the file partial |
| `ics` | ics, vcs | `BEGIN:VCALENDAR` + EOL | balanced BEGIN/END to `END:VCALENDAR` | components nest correctly, VERSION present | |
| `pst` | pst, ost | `!BDN` + client `SM`/`SO` | `ROOT.ibFileEof` (ANSI wVer 14/15, Unicode >= 23, Unicode 4k-page >= 36) | header CRCs (dwCRCPartial, dwCRCFull) with the [MS-PST] CRC; BBT root (0x80), NBT root (0x81), first and last AMap (0x84) and up to 64 evenly spaced AMaps: page type + page CRC. A failing page => partial "not contiguous from the header or overwritten" | ANSI page CRC accepted over the 500/496-byte variants (no public ANSI sample); a fragmented store is flagged, not reassembled |
| `dbx` | dbx | OE5/6 message / folders store signature (8 bytes, 20 checked) | file size at 0x7C; if missing: end of the indexed objects (partial) | index tree walk (analyser/extract/mailformats/dbx.py): indexed items == item count (0xC4); unindexed (deleted) message chains counted | |
| `mbox` | mbox | `From ` line with a weekday and a 19xx/20xx year (classic, Thunderbird `From - ...`, Eudora), followed by a valid RFC 5322 header block | From_ separated messages; last message: closing MIME boundary, else the next sector-aligned mail header block / end of the text run | every counted message has From + >= 3 mail headers; From_ lines without a header block are body text | messages are not split out here (the mbox container does that downstream) |
| `emlx` | emlx | decimal byte count line (sector starts only) | count + RFC 5322 message + Apple property list to `</plist>` | headers parse; plist trailer present | aligned-only |
| `dbf` | dbf | version byte 0x03/0x83/0x8B/0xF5/0x30/0x31/0x32/0x04 (sector starts only) | header length + record count x record length (+ 0x1A) | valid date, field descriptors (names, types, lengths summing to the record length), 0x0D terminator, deletion flags of the first 50 records | aligned-only; memo files (.dbt/.fpt) not carved |

Aligned-only types (`emlx`, `dbf`) use `ALIGNED_SIGNATURES` (`carvers.ALIGNED_SIGNATURES`, consumed by
`scanner._signatures` only when alignment is 512/4096); they are off by default.

Validation against real files (local, not committed; Apache Tika / java-libpst test documents): PST/OST x 6 (ANSI
none available; Unicode 512-byte and 4k-page OST): exact length, all page checks pass; CHM, DjVu, dBase, Lotus WK1,
MS Write, OneNote 2010/2016, three RTF (incl. 1.2 MB with embedded objects), Word 2003 XML, Excel 2003 XML,
generic XML, XHTML, five mbox variants (mboxo/mboxrd/mboxcl2/Takeout/Tika complex), two EMLX, iCalendar: all
carved byte-identical from noise and flagged valid. One vCalendar sample that is itself malformed
(`PRIORITY:3END:VEVENT`) is correctly flagged partial. WordPerfect 5.1 / 6 samples: partial with the document
intact at the start (end estimated, as designed).

## 3. Mail: improvements for the core owner (not wired automatically)

* `carvers_docs.carve_eml` is a drop-in replacement for `carvers.carve_email` (eml only; mbox is handled by
  `carve_mbox`, which already takes precedence for `From ` sectors when the `mbox` type is selected). It ends a
  message at, in order: `Content-Length` (exact), the closing boundary of the top-level multipart, or the end of the
  text run cut at the next sector-aligned mail header block / From_ line. The current core carver glues
  consecutive deleted messages in one text run into one "valid" file (the second message is then skipped);
  `test_improved_eml_splits_consecutive_messages` shows the difference.
* `carvers_docs.zip_kind_ext(names, mimetype, head)` reuses `analyser.extract.formats.zip_kind`: XPS/OXPS, ODG, ODB,
  iWork Pages/Numbers/Keynote, VSDX, XLSB, HWPX, IDML, legacy StarOffice, iBooks. `carvers._zip_kind` currently
  returns plain `zip` for these.
* `carvers_docs.pdf_structure(data)` checks the `/Prev` cross-reference chain of incrementally updated PDFs and the
  linearization dictionary's `/L` (file length) for a carved PDF (truncation shows up as `/L` > carved length).

## 4. Tally (TallyPrime / Tally.ERP 9)

What is public and what was implemented:

| Item | Public information | Implemented |
|---|---|---|
| XML exports (Export > XML (Data Interchange), XML server/ODBC-over-HTTP responses, import files) | Tally developer reference / sample XML: ENVELOPE / HEADER / TALLYREQUEST / BODY / IMPORTDATA / REQUESTDESC / REPORTNAME / STATICVARIABLES / REQUESTDATA / TALLYMESSAGE with VOUCHER (ALLLEDGERENTRIES.LIST / LEDGERENTRIES.LIST, LEDGERNAME, ISDEEMEDPOSITIVE, AMOUNT, BILLALLOCATIONS.LIST, BANKALLOCATIONS.LIST, ALLINVENTORYENTRIES.LIST) and LEDGER masters | carved (`tally`), parsed to `finance.voucher` / `finance.ledger` |
| Report XML (a displayed report exported as XML, DSP* tags) | structure visible in exports | Day Book rows read best-effort (DSPVCHDATE, DSPVCHLEDACCOUNT, DSPVCHTYPE, DSPVCHDRAMT, DSPVCHCRAMT); other reports counted only |
| Company data folder (numbered folder, e.g. `10000/`): Company, CmpSave, Manager, TranMgr, LinkMgr with `.900` (Tally.ERP 9, TallyPrime 1.x-2.1) or `.1800` (TallyPrime 3.0+) | Tally help lists the files and their roles (company profile, backup copy, masters, transactions, links); **the binary layout is not published** | recognised by name only (`tally.tally_binary_kind`); not carved, not parsed |
| Backups `TBK900.001` (ERP 9), `TBK1800_<company>.001` (TallyPrime up to 6.2), `TDBK1800_<company>.001` (TallyPrime 7.0+, per third-party guide) | file names only; format not published | recognised by name only |
| Excel / CSV / ODBC exports | ordinary spreadsheets | handled by the generic spreadsheet extractors (no Tally-specific parsing) |

No lengths of binary Tally files were guessed: carving them would need the internal structure, which is not public.
Examiners should restore a copied company folder / backup into a licensed Tally installation (read-only copy) or
ask the suspect organisation for an XML export, and process that export here.

Parser details (`parse_tally_xml(opener, name, size, limit) -> (artifacts, comms, meta)`; `run(...)` hook):

* Streaming (1 MiB chunks, incremental decoder; UTF-16 with BOM, UTF-8, cp1252 fallback); XML declaration removed,
  forbidden numeric references (`&#4;`) and control characters removed, element prefixes (`UDF:`) flattened.
* `finance.voucher` data: voucher_type, number, date (plain YYYY-MM-DD; `ts` = 00:00 UTC of that date), party,
  party_gstin, amount (party entry, else total debit), total_debit / total_credit / balanced, narration, reference,
  ledger_entries [{ledger, amount, dr_cr, amount_raw, bills, bank [{transactiontype, instrumentnumber,
  instrumentdate, paymentfavouring, ...}], via}], inventory [{item, qty, rate, amount}], cancelled / optional /
  invoice, guid, remote_id, alter_id, master_id, place_of_supply, company.
* `finance.ledger` data: name, group (PARENT), gstin (PARTYGSTIN / GSTIN / latest LEDGSTREGDETAILS), pan
  (INCOMETAXNUMBER), opening_balance + opening_dr_cr, address, state, pincode, country, mailing_name,
  gst_registration_type, phone, mobile, contact, email, bank_account, ifsc, bank_account_holder, company.
* Sign convention: Tally XML writes debits negative; `ISDEEMEDPOSITIVE=Yes` = debit. Amounts are stored absolute
  with Dr/Cr and the raw string is kept.
* meta.tally: format (data interchange | report), report name, request, company (SVCURRENTCOMPANY or COMPANY master),
  company_details (gstin, pan, state, books_from ...), period (SVFROMDATE/SVTODATE, else min/max voucher date),
  counts per object type, vouchers, ledgers, truncated_at, error (a truncated export keeps every complete object).
* comms: always empty (postings are not communications).
* Text: one line per voucher / ledger (party, GSTIN, PAN, narration, cheque numbers ...) so search and the Indian
  identifier extraction (GSTIN, PAN, IFSC, phone) work on the export.

Limits: field names were taken from Tally's published XML samples and real-world export structure; tags that
differ between releases (e.g. TallyPrime 3+ dated GST registration / mailing details) are read when present.
Multi-currency amounts use the base-currency value after `=`. Report-format exports other than Day Book are not
turned into vouchers.

## 5. Precision and performance checks (tests)

* Decoy headers (`<?xml` without a declaration, `<html>` fragments, `{\rtf1` without header words, `!BDN` with a
  bad CRC, `\xffWPC` with wrong product, CHM/DjVu headers with impossible sizes, `BEGIN:VCARD` without END, From
  lines without dates, ENVELOPE without Tally markers, DBX signature with nothing behind it): nothing reported in
  aligned and unaligned mode. 4 MiB of random data and 1 MiB of zeros: nothing reported.
* Planted deleted files on the synthetic MBR disk image (NTFS p1, FAT16 p5; free space filled with noise): RTF,
  UTF-16 Tally export, PST, OneNote, mbox, vCard, XML and DBX recovered byte-identical, no other hits; the image is
  not modified.
* Adversarial text (7 MB of words mixing every text signature): aligned scan 1.3 s; unaligned 28 s (about 200,000
  signature hits, each rejected after a few hundred bytes).
