# Case Analyser – 10-minute demo: "Operation Silver Harbour"

> **All data is synthetic.** People, companies, vessels, banks, accounts, phone numbers and
> websites are invented. E-mail domains are `.test` / `.example`, phones are reserved
> drama ranges, IBANs use invented bank codes, cards are public test numbers, and crypto
> addresses come from hashes of fictional strings.

## 0. Preparation (before the audience arrives)

```bash
python -m analyser demo-data --out ./demo_data            # ~250 files, ~31 MB, < 15 s
python -m demo.verify_demo_data ./demo_data               # optional self-check -> "ALL CHECKS PASSED"
python -m analyser serve --workspace ./cases              # http://127.0.0.1:8765
```

**OCR prerequisite:** Tesseract with the `eng` and `hin` language packs (Windows: UB-Mannheim installer, tick
*Hindi*; Linux: `apt-get install tesseract-ocr tesseract-ocr-hin`). Without it the scanned documents are
ingested but not text-searchable (Step 10 then shows "OCR unavailable"). The Hindi scan is generated only if a
Devanagari font is present (Windows: Nirmala UI – always present on Windows 10/11; Linux: `fonts-noto-core`).
To OCR phone screenshots too, tick **OCR pictures** (`ocr_images`) when adding the phone folder.

For a performance demo use `--scale 5` (adds ~8,000 filler files dated 2022-2023; the 2024 story does not change).

Password to supply during ingest: **`Harbour2024!`** (opens `Finance/Private/secure_ledger.7z`).
`Finance/Archive/old_backup_2023.7z` has an unknown password on purpose.

## 1. The story (1 minute)

Meridian Spares Trading LLP (MD **Ravi Mehta**) imports "pump parts" from Jebel Ali to Felixstowe.
Hidden inside the pump housings are counterfeit tablets supplied by **Viktor Lang** of Kestrel
Pharmachem FZE ("**the doctor**"). Code words: **"spare parts"** / **"blue gaskets"** = the tablets,
**"tea money"** = cash bribe for **"G"**, a contact at the dock gate, **"Silver Harbour"** = the route.
**Laura Finch** (finance controller at freight forwarder Northgate Freight) books the payments
through a German shell, **Baltic Rotor Components GmbH**, and structures cash deposits under GBP 10k.
**Sam Okoro** (clearance agent, Harbourline) handles customs. Proceeds are moved into Bitcoin through an OTC desk.

Key events: trial run SH-01 (Jan) → container **AULU5188300** on **MV Coral Duchess** is selected
for inspection on **13 March 2024**. G moves the exam to his shift and it is released at 06:10 on **14 March**
→ SH-05 container **AULU7704129** is held at the gate on **20 May 2024** (dogs). The group then
switches to Telegram, deletes chats, encrypts the ledger and deletes ERP rows at 02:01 on 21 May.

## 2. Evidence delivered (4 folders)

| Folder | Add as evidence: label / custodian | Contents |
|---|---|---|
| `Custodian_A_Ravi_Mehta/` | "Ravi – mailbox & laptop" / **Ravi Mehta** | Outlook-style .eml export (Inbox / Sent Items, ~150 messages), contracts v1-v3, investor deck, invoices, notes (one in Hindi), RTF profile, Downloads (HTML pages, harmless `.exe` stub), Chrome `History`, phone-synced photos, **Thunderbird profile** (`AppData/Thunderbird/.../Mail/Local Folders/Inbox` = mbox **without extension** + `Inbox.msf`, 5 private messages) |
| `Custodian_B_Laura_Finch/` | "Laura – mailbox & finance" / **Laura Finch** | `laura.finch_export.mbox` (~70 messages), loose duplicate .eml, shipment ledger XLSX, bank statement CSVs, **encrypted** `secure_ledger.7z`, unknown-password 7z, logs `.tar.gz` + `.gz`, **corrupt** zip, Firefox `places.sqlite`, `Mail/Private/laura_home.mboxrd` (mboxrd, `>From ` escaping), `Mail/Archive/mail_backup_2024-04.zip` (zip → mbox), `Finance/Scans/` (**mixed** text+scan PDF, **multipage TIFF** deposit slips) |
| `Phone_Extraction_Sam_Okoro/` | "Sam – phone extraction" / **Sam Okoro** | WhatsApp Android exports (3 chats incl. Hindi), iOS group export `_chat.txt`, Telegram `result.json`, `contacts.vcf`, `calendar.ics`, camera photos with GPS, PNG screenshots (one = chat with "G", text only in pixels) |
| `Seized_USB_Drive/` | "USB found at Ravi's home" / **Ravi Mehta** | `SILVER_HARBOUR/` (ledger copy, contract v3, price list, wallet file, container list, `scan_0042.jpg` = PDF), `Backups/archive.zip` (4-level nesting), `Backups/mail_export.7z` (7z → zip → mbox), `Scans/` (3 **image-only** PDFs: surrendered B/L, note from G, Hindi page), photo backup |

## 3. Walkthrough (clicks and expected results)

**Step 1 – Create case (30 s).** Create case "Operation Silver Harbour", examiner name.
Add the four folders as evidence (labels/custodians above). Supply password `Harbour2024!` in ingest options.
*Point out:* ingest runs in the background; the case is self-contained – you can unplug the source
drive afterwards (natives are copied into the case store).

**Step 2 – Overview / insights (1 min).** Expect roughly: ~465 items (≈390 files incl. nested, 74 folders),
~240 e-mails, 38 PDFs, 26 pictures, 5 chats, 5 mail stores. Callouts to show:
- **1 encrypted** item (`old_backup_2023.7z`), **1 corrupt** (`transfer_batch_0521.zip`).
- **~84 exact duplicates** (same e-mails in Ravi's mailbox and Laura's mbox/loose files; ledger and contract on the USB).
- **Most active pair:** Ravi Mehta ↔ Laura Finch (e-mail); Ravi Mehta ↔ Sam Okoro (WhatsApp).
- **Activity peak:** 13–14 March 2024.

**Step 3 – Keyword search (1.5 min).**
1. `"spare parts"` → ~50 items across all custodians (e-mails, notes, invoices, contracts, chats).
2. `NEAR("spare parts" shipment, 10)` → the "Clearance for KPCU3009817" e-mail thread (in both mailboxes),
   contracts v2/v3 (packaging clause) and Sam's WhatsApp chat with Ravi.
3. `"tea money"` → 7 items: manifest thread, Ravi's notes, WhatsApp, and the **decrypted** `true_ledger_2024.xlsx`.
4. `AULU5188300` → ~40 hits incl. Chrome history (container tracking URL), B/L PDF, manifest XLSX, chats.
5. Hindi: `माल` → Ravi's Hindi note `हिसाब_मार्च_2024.txt`, his March notes, and Sam's chat with driver Raju.
6. Shortcut filters: `cat:Chat custodian:"Sam Okoro" after:2024-03-13 before:2024-03-15`.

**Step 4 – Keyword list & matrix (1 min).** Create list "Silver Harbour" by pasting
`demo/keywords_operation_silver_harbour.txt` (contains the regex `/[A-Z]{3}U\d{7}/` – ISO 6346 container
numbers: 3-letter owner code + `U` + 6 digits + check digit). Open the **matrix**: "spare parts" and
"the doctor" concentrate in Email and Chat; the container regex hits Email, Spreadsheet, PDF, Web History, Chat;
`/BRC-2024-\d{3}/` hits only PDF/Email/CSV (Baltic Rotor invoices). Expect 16 distinct container numbers
(6 in the story, 10 legitimate bookings).

**Step 5 – Entities (1.5 min).** Filter type **IBAN** (6 distinct, all checksum-valid):
- **`DE28 9998 8877 0123 4567 89`** (Baltic Rotor, the shell) – appears in **all 4 evidence sources**:
  Ravi's invoices/e-mails/notes, Laura's ledger XLSX + bank CSV + encrypted true ledger, Sam's WhatsApp
  (Laura: "your bonus goes via the German company…" and the group chat "Pay balance to the German account"),
  and the USB ledger copy. → *The link between the "machine parts" invoices and the drug proceeds.*
- `GB34 TEST 4022 6677 3100 45` (Harbourline "consulting") – ledger, payment run CSV and Sam's chat.
- **BTC** `1Ftg6yqZ81LAyYAUxr6DzvwN21Vt74DppM` (the doctor's wallet) – OTC e-mail, notes, USB wallet file,
  WhatsApp group, Telegram, true ledger. Ravi's own wallet `1GShfbX9k3pnJSgjLan2CrpGGmTKe29FM5`.
- **ETH** `0x18a10adbba76b32f72201158224430289400bd6c` (the doctor) – OTC e-mail, notes, Telegram, ledger.
- **Cards** (test numbers): `4111 1111 1111 1111` (Ravi), `5555 5555 5555 4444` (Laura), `4000 0566 5566 5556` (prepaid card for G, in Laura→Sam chat).
- **IPs**: `203.0.113.45` (Ravi's home) in VPN log and ERP audit log `DELETE` at 02:01 on 21 May.

**Step 6 – Communications graph (1 min).** Show the triangle Ravi – Laura – Sam; Viktor ("Doc") on the edge.
Click the Ravi ↔ Sam edge: e-mail **and** WhatsApp channels, peaking 13–14 March. Note that Sam never
e-mails Viktor – that link only exists on Telegram (from 20 May).

**Step 7 – Timeline (1 min).** Spike on **13–14 March 2024** (inspection → release: ~90 events: e-mails,
WhatsApp, photos with GPS at the port/warehouse, Chrome searches "what happens when container is selected for
physical examination"). Second spike **20 May 2024** (held at gate → "Delete this chat and the group",
Chrome search "delete whatsapp group permanently", Telegram secret chat created). Then 21 May 02:01 ERP deletions
(`erp_logs_2024.tar.gz!/erp_audit.log`) and Laura's Firefox searches "how to password protect 7z file".

**Step 8 – Media & GPS (30 s).** Pictures with GPS: Sam's camera at Port of Felixstowe, dock gate,
warehouse "Unit 7" (14 March 07:55–08:03, boxes labelled "PH-200 (SP) row 14"), Heathrow (1 June);
Ravi's photos at Jebel Ali / Dubai airport (6–8 Feb – matches calendar "Jebel Ali trip – meet V").
The same release photo exists as the camera original (EXIF + GPS) **and** as a WhatsApp copy with EXIF stripped.

**Step 9 – Nested archives & traps (1 min).**
- Open `Seized_USB_Drive/Backups/archive.zip` → `backup.7z` → `old_mail.zip` → `2023-11-20 … Samples - spare parts.eml`
  → `Kestrel_price_list_Q4-2023.pdf` (**4 levels deep**): Nov 2023 price list for "blue gaskets"
  ("The doctor guarantees 98% look-alike packaging") – proves the scheme pre-dates the first shipment.
- `secure_ledger.7z` (password supplied) → `true_ledger_2024.xlsx`: real quantities (1.2 M units on SH-04),
  street value, splits (doctor 40 %, R.M. 35 %, L.F. 10 %, S.O. 8 %, G "tea money").
- `old_backup_2023.7z` → status **encrypted** (headers encrypted, unknown password) – never silently skipped.
- `transfer_batch_0521.zip` → status **corrupt** (truncated transfer).
- `scan_0042.jpg` → **extension mismatch**: it is a PDF – the only copy of B/L `AURL2405208` for the held container.
- `WalletSync_setup.exe` → category Executable (harmless 4 KiB stub, no code).
- Near-duplicates: contract v1 / v2 / v3 group together – compare: v3 changes the beneficiary to the DE IBAN.

**Step 10 – Scanned documents & OCR (1 min).** *Point out:* these files have **no text layer** – a
plain indexer sees only pictures. OCR runs automatically during ingest (Tesseract, English + Hindi).
1. `AULU5188300` → the hit list now also contains `Seized_USB_Drive/Scans/BL_AURL2403117_surrendered_scan.pdf`
   (image-only "surrendered original", stamp RELEASED, "Released at gate 14 March 2024 06:10").
   `RLS88412` (release code) → **only** that scan. Item detail → *Metadata*: `ocr.engine = tesseract`, confidence ~94 %.
2. `"exam moved to my shift"` → `Scans/scan_note_0313.pdf`, the note from **G** on ruled paper
   ("Tea money same as before, cash, no bank", new number +44 7700 900999 – same as G's WhatsApp contact).
3. `lang:hi has:ocr` → `Scans/hisaab_mai_2024_scan.pdf` (Hindi page, May accounts: container stopped at the gate,
   delete chats, move to Telegram, pay the doctor in Bitcoin). Search `बिटकॉइन` or `टेलीग्राम` finds it too.
4. `"review limit"` → `Finance/Scans/Payment_approval_BRC-2024-019_signed.pdf` – a **mixed** PDF: page 1 is
   born-digital (text layer), page 2 is the scanned signed approval ("pay via the German account. Split in two
   transfers under the review limit. L. Finch") – only page 2 is OCR'd. The DE IBAN on page 2 appears in Entities.
5. `"sort code" 0377` → `Finance/Scans/cash_deposit_slips_2024-03.tif` (3-page TIFF): three GBP 9,500 deposits
   on 18/19/20 March at branches 0412 / 0377 / 0519 = **structuring** (matches Ravi's notes "9.5k x4 different branches").
6. `"tea money tonight"` → `Screenshot_20240314-061602.png` (WhatsApp-style chat with "G gate":
   "its out. released 06:10") – requires *OCR pictures* on the phone evidence.

**Step 11 – Mail stores & nesting (1 min).**
- `Custodian_A_Ravi_Mehta/AppData/Thunderbird/.../Local Folders/Inbox` – no extension, detected by content as
  **Mail Store** and expanded into 5 messages (`Inbox!/0001 OTC trade confirmation 2024-03-19.eml` …):
  OTC desk converts GBP 38,000 cash to 0.71 BTC; Viktor's "next blue gaskets" e-mail from a private address.
  `Inbox.msf` (Thunderbird index) stays a plain file.
- `Mail/Private/laura_home.mboxrd` – 2 messages; the body line `>From the April lot onwards it is 10%.` is shown
  correctly (mboxrd `>>From` un-escaped by one level).
- `Mail/Archive/mail_backup_2024-04.zip!/ops_shared.mbox!/0001 Booking NGFU2206145 confirmed.eml` – depth 2.
- `Seized_USB_Drive/Backups/mail_export.7z!/mail_export.zip!/mailboxes/ops_private.mbox!/0001 gate rota May.eml`
  – depth 3: Sam tells Ravi "G is on nights 18-22 May. SH-05 must land in that window." Search `"G is on nights"`.
- **RAR / PST / OST:** the demo set contains none. RAR archives can only be *created* with the proprietary
  `rar` tool and no free library can *write* PST/OST (pypff/libpff, readpst and java-libpst are read-only;
  writers are commercial, e.g. Aspose.Email, or need Outlook/MAPI on Windows). To demo them, add your own
  sample `.rar` / `.pst` / `.ost` (e.g. a test mailbox exported from Outlook) as an extra evidence folder;
  they expand the same way (`file.pst!/Inbox/0001 ….eml`). Requires the optional `rarfile` + unrar and `pypff`.
  Quick alternative: add the source tree's `tests/fixtures/containers/` folder as evidence "Container samples"
  (public open-source test files, **not** case data – say so). With ingest password `password` you get RAR3/RAR5
  solid, multi-volume and encrypted archives, `dist-list.pst`, and `pstextractortest.ost.xz` → `.ost` →
  `Root - Mailbox/IPM_SUBTREE/Inbox/0007 text, jpg, pdf attachments.eml` → attachments (depth 3+).

**Step 12 – Tag & report (30 s).** Tag the true ledger, the release e-mail, the WhatsApp chat with Ravi,
the 4-level price-list PDF and `scan_0042.jpg` as **Relevant**; export the tagged set with `items.csv` and
show that the audit log recorded the export.

## 4. Quick reference

| Thing | Value |
|---|---|
| Key container / vessel | AULU5188300 (also AULU5188471) on MV Coral Duchess, B/L AURL2403117 |
| Held container | AULU7704129, B/L AURL2405208 (only in `scan_0042.jpg`) |
| Other story containers | KPCU3009817 (trial), AULU4021176 (Feb), NGFU2206145 (Apr) |
| Shell company IBAN | DE28 9998 8877 0123 4567 89 (Baltic Rotor Components GmbH) |
| Supplier invoices | BRC-2024-011 / 014 / 019 / 023 |
| Code words | spare parts, blue gaskets, the doctor, tea money, G, Silver Harbour |
| Hindi content | Ravi ↔ Priya e-mails "हिसाब - March", `हिसाब_मार्च_2024.txt`, WhatsApp with Raju Driver, scanned `hisaab_mai_2024_scan.pdf` (OCR) |
| Scans (OCR only) | B/L scan (`RLS88412`), note from G, Hindi page, mixed approval PDF, 3-page TIFF deposit slips, chat screenshot |
| Mail-store nesting | Thunderbird `Inbox` (no ext.), `.mboxrd`, zip → mbox, 7z → zip → mbox (depth 3) |
| Password | `Harbour2024!` |
